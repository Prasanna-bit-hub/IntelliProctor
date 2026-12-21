r"""Measure how well the identity check tells people apart, using your own photos.

    .\venv\Scripts\python.exe scripts\identity_eval.py C:\path\to\photos
    .\venv\Scripts\python.exe scripts\identity_eval.py --id C:\path\to\id-photos

Put a few photos of each person in a folder named after them, like a webcam would see them
(face on, decent light, one face per photo):

    photos\
      asha\   1.jpg  2.jpg  3.jpg
      ben\    1.jpg  2.jpg
      chen\   ...

Every photo is compared with every other one. Two photos of the same person should match;
two photos of different people shouldn't. At the server's threshold (IDENTITY_THRESHOLD,
default 0.363) the script reports:

  false rejects  same person, below the threshold: the check would count a failure
  false matches  different people, at or above it: a swap would go unnoticed

and the same two rates for a range of thresholds, so you can choose another one. During an
exam "Identity mismatch" needs two failed checks in a row, so one false reject alone raises
nothing.

It needs OpenCV, which the app itself doesn't:

    .\venv\Scripts\pip.exe install -r requirements-eval.txt

ID documents (--id)
------------------
This measures the ID check: the face on a candidate's ID card against their live face. Give
each person a card\ folder and a live\ folder:

    id-photos\
      asha\   card\  1.jpg 2.jpg        her ID, held up to the webcam and cropped to the card
              live\  1.jpg 2.jpg 3.jpg  her at the webcam
      ben\    ...

Each card photo goes through the browser's capture checks first (sharpness, glare, a face on
the card, the face big enough; the limits are identity.id_card in rules.json), and the ones
the browser would refuse are listed with the reason. The rest are compared with every live
photo: the same person's should match, other people's shouldn't. The report shows how many
pairs land in each band at ID_MATCH_THRESHOLD and ID_WEAK_THRESHOLD (defaults 0.30 and
0.20), a table of thresholds, and the bands these photos suggest. About 15 to 20 people, with
two card photos and three live photos each, is enough to start; use the webcams the drive
will use.

It runs the same SFace model the browser runs. To find the eyes, nose and mouth corners it
uses OpenCV's YuNet face detector, as the browser's ID check does (for live faces the browser
uses MediaPipe, so those numbers can differ a little). YuNet ships with the app in
intelliproctor\static\models\ (233 KB, MIT licence); the script checks its SHA-256. Your
photos stay on this computer, and the script never prints the embeddings.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import itertools
import os
import sys
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SFACE = ROOT / "intelliproctor" / "static" / "models" / "face_recognition_sface_2021dec_int8.onnx"
YUNET = ROOT / "intelliproctor" / "static" / "models" / "face_detection_yunet_2023mar.onnx"
YUNET_URL = ("https://huggingface.co/opencv/face_detection_yunet/resolve/main/"
             "face_detection_yunet_2023mar.onnx")
YUNET_SHA256 = "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"
YUNET_SIZE = 232_589
DEFAULT_THRESHOLD = 0.363  # matches intelliproctor.config.DEFAULT_IDENTITY_THRESHOLD
DEFAULT_ID_MATCH = 0.30  # matches intelliproctor.config.DEFAULT_ID_MATCH_THRESHOLD
DEFAULT_ID_WEAK = 0.20  # matches intelliproctor.config.DEFAULT_ID_WEAK_THRESHOLD
# The bands the report suggests: at most this share of different people reach "match", and
# at most this share of the same person fall to "no match".
TARGET_FALSE_MATCH = 0.005
TARGET_FALSE_REJECT = 0.05
# Fewer pairs than this can't measure those rates (0.5% of 200 is one pair).
MIN_IMPOSTOR_PAIRS = 200
MIN_GENUINE_PAIRS = 20
PHOTO_TYPES = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
MAX_SIDE = 1280


@dataclass(frozen=True)
class Pair:
    a: str
    b: str
    similarity: float


# --------------------------------------------------------------------------- the maths

def cosine(a: np.ndarray, b: np.ndarray) -> float:
    return float(a @ b / (np.linalg.norm(a) * np.linalg.norm(b)))


def make_pairs(faces: dict[str, dict[str, np.ndarray]]) -> tuple[list[Pair], list[Pair]]:
    """(genuine, impostor): every pair of photos of one person, and of two different people.
    `faces` maps person -> {photo name: embedding}."""
    genuine, impostor = [], []
    people = sorted(faces)
    for person in people:
        for (a, va), (b, vb) in itertools.combinations(sorted(faces[person].items()), 2):
            genuine.append(Pair(a, b, cosine(va, vb)))
    for p, q in itertools.combinations(people, 2):
        for (a, va), (b, vb) in itertools.product(sorted(faces[p].items()),
                                                  sorted(faces[q].items())):
            impostor.append(Pair(a, b, cosine(va, vb)))
    return genuine, impostor


def rates(genuine: list[Pair], impostor: list[Pair], threshold: float) -> tuple[float, float]:
    """(false reject rate, false match rate) at `threshold`, as fractions. A pair at exactly
    the threshold matches, as on the server."""
    frr = sum(p.similarity < threshold for p in genuine) / len(genuine) if genuine else 0.0
    fmr = sum(p.similarity >= threshold for p in impostor) / len(impostor) if impostor else 0.0
    return frr, fmr


def sweep(genuine: list[Pair], impostor: list[Pair], lo=0.20, hi=0.60, step=0.025):
    steps = int(round((hi - lo) / step))
    return [(round(lo + i * step, 3), *rates(genuine, impostor, lo + i * step))
            for i in range(steps + 1)]


# --------------------------------------------------------------------------- the models

def fetch_yunet(path: Path = YUNET) -> Path:
    """Download YuNet once, and refuse it unless it's byte-for-byte the published file."""
    if path.exists() and hashlib.sha256(path.read_bytes()).hexdigest() == YUNET_SHA256:
        return path
    print(f"Downloading the YuNet face detector ({YUNET_SIZE // 1000} KB) from Hugging Face...")
    with urllib.request.urlopen(YUNET_URL, timeout=60) as response:  # noqa: S310 (fixed https URL)
        data = response.read(YUNET_SIZE + 1)
    if len(data) != YUNET_SIZE or hashlib.sha256(data).hexdigest() != YUNET_SHA256:
        raise SystemExit("The downloaded face detector isn't the expected file, so it wasn't used.")
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    tmp.write_bytes(data)
    tmp.replace(path)
    return path


def _cv2():
    try:
        import cv2
    except ImportError:
        raise SystemExit("This script needs OpenCV. Install it with:\n"
                         "  .\\venv\\Scripts\\pip.exe install -r requirements-eval.txt") from None
    return cv2


def read_image(path: Path) -> np.ndarray | None:
    cv2 = _cv2()
    # np.fromfile + imdecode, because cv2.imread can't open non-ASCII paths on Windows.
    image = cv2.imdecode(np.fromfile(str(path), dtype=np.uint8), cv2.IMREAD_COLOR)
    if image is None:
        return None
    scale = MAX_SIDE / max(image.shape[:2])
    if scale < 1:
        image = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    return image


class Embedder:
    def __init__(self, detector: Path, model: Path = SFACE, score: float = 0.8):
        cv2 = _cv2()
        self.detector = cv2.FaceDetectorYN.create(str(detector), "", (320, 320), score)
        self.recognizer = cv2.FaceRecognizerSF.create(str(model), "")

    def faces(self, image: np.ndarray) -> list:
        h, w = image.shape[:2]
        self.detector.setInputSize((w, h))
        _, found = self.detector.detect(image)
        return [] if found is None else list(found)

    def embed_face(self, image: np.ndarray, face) -> np.ndarray:
        aligned = self.recognizer.alignCrop(image, face)
        return self.recognizer.feature(aligned).reshape(-1).copy()

    def embed(self, image: np.ndarray) -> tuple[np.ndarray | None, int]:
        """The embedding of the largest face, and how many faces were found."""
        found = self.faces(image)
        if not found:
            return None, 0
        face = max(found, key=lambda f: f[2] * f[3])
        return self.embed_face(image, face), len(found)


def load_faces(folder: Path, embedder: Embedder) -> tuple[dict, list[str]]:
    faces: dict[str, dict[str, np.ndarray]] = {}
    notes = []
    for person_dir in sorted(p for p in folder.iterdir() if p.is_dir()):
        for photo in sorted(person_dir.iterdir()):
            if photo.suffix.lower() not in PHOTO_TYPES:
                continue
            name = f"{person_dir.name}/{photo.name}"
            image = read_image(photo)
            if image is None:
                notes.append(f"{name}: couldn't read the image, skipped")
                continue
            vector, count = embedder.embed(image)
            if vector is None:
                notes.append(f"{name}: no face found, skipped")
                continue
            if count > 1:
                notes.append(f"{name}: {count} faces, used the largest")
            faces.setdefault(person_dir.name, {})[name] = vector
    return faces, notes


# --------------------------------------------------------------------------- ID documents

def id_card_settings() -> dict:
    """identity.id_card from rules.json, with the app's defaults. rules.py is loaded by its
    path, so this doesn't start the app."""
    spec = importlib.util.spec_from_file_location(
        "intelliproctor_rules", ROOT / "intelliproctor" / "rules.py")
    rules = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rules)
    return rules.identity_settings(rules.load_rules())["id_card"]


# The capture checks, as static/js/engine/id-card.js computes them.

def gray_of(image: np.ndarray) -> np.ndarray:
    """BGR -> luminance, 0..255, as floats (OpenCV's weights)."""
    image = image.astype(np.float64)
    return 0.114 * image[..., 0] + 0.587 * image[..., 1] + 0.299 * image[..., 2]


def laplacian_variance(gray: np.ndarray) -> float:
    """The variance of the 4-neighbour Laplacian over the inner pixels."""
    if gray.shape[0] < 3 or gray.shape[1] < 3:
        return 0.0
    lap = (gray[:-2, 1:-1] + gray[2:, 1:-1] + gray[1:-1, :-2] + gray[1:-1, 2:]
           - 4 * gray[1:-1, 1:-1])
    return float(lap.var())


def glare_fraction(gray: np.ndarray, level: float) -> float:
    return float((gray >= level).mean()) if gray.size else 0.0


def card_problems(sharpness: float, glare: float, face_height: float | None,
                  settings: dict) -> list[str]:
    """What the browser would refuse a close-up for, in the same order as cardProblems."""
    problems = []
    if sharpness < settings["min_sharpness"]:
        problems.append("blurry")
    if glare > settings["max_glare"]:
        problems.append("glare")
    if face_height is None:
        problems.append("no_face")
    elif face_height < settings["min_face_height"]:
        problems.append("too_far")
    return problems


@dataclass(frozen=True)
class CardCheck:
    name: str
    sharpness: float
    glare: float
    face_height: float | None  # the largest face's height, as a share of the photo's
    problems: tuple[str, ...]


def measure_card(image: np.ndarray, embedder: Embedder, settings: dict,
                 name: str) -> tuple[CardCheck, np.ndarray | None]:
    """The capture checks for one card photo, and its face's embedding if it passes them."""
    cv2 = _cv2()
    h, w = image.shape[:2]
    width = int(settings["metric_width"])
    small = cv2.resize(image, (width, max(1, round(h * width / w))), interpolation=cv2.INTER_AREA)
    gray = gray_of(small)
    sharpness = laplacian_variance(gray)
    glare = glare_fraction(gray, settings["glare_level"])
    found = embedder.faces(image)
    face = max(found, key=lambda f: f[2] * f[3]) if found else None
    face_height = float(face[3]) / h if face is not None else None
    problems = tuple(card_problems(sharpness, glare, face_height, settings))
    check = CardCheck(name, sharpness, glare, face_height, problems)
    if problems or face is None:
        return check, None
    return check, embedder.embed_face(image, face)


def load_id_photos(folder: Path, live: Embedder, card: Embedder, settings: dict):
    """(cards, lives, checks, notes): cards and lives map person -> {photo: embedding}."""
    cards: dict[str, dict[str, np.ndarray]] = {}
    lives: dict[str, dict[str, np.ndarray]] = {}
    checks: list[CardCheck] = []
    notes = []
    for person_dir in sorted(p for p in folder.iterdir() if p.is_dir()):
        person = person_dir.name
        if not (person_dir / "card").is_dir() or not (person_dir / "live").is_dir():
            notes.append(f"{person}: needs a card folder and a live folder, skipped")
            continue
        for kind in ("card", "live"):
            for photo in sorted((person_dir / kind).iterdir()):
                if photo.suffix.lower() not in PHOTO_TYPES:
                    continue
                name = f"{person}/{kind}/{photo.name}"
                image = read_image(photo)
                if image is None:
                    notes.append(f"{name}: couldn't read the image, skipped")
                    continue
                if kind == "card":
                    check, vector = measure_card(image, card, settings, name)
                    checks.append(check)
                    if vector is not None:
                        cards.setdefault(person, {})[name] = vector
                    continue
                vector, count = live.embed(image)
                if vector is None:
                    notes.append(f"{name}: no face found, skipped")
                    continue
                lives.setdefault(person, {})[name] = vector
    return cards, lives, checks, notes


def make_id_pairs(cards: dict, lives: dict) -> tuple[list[Pair], list[Pair]]:
    """(genuine, impostor): each card photo against each live photo of the same person, and
    of every other person."""
    genuine, impostor = [], []
    for person, card_photos in sorted(cards.items()):
        for other, live_photos in sorted(lives.items()):
            target = genuine if other == person else impostor
            for (a, va), (b, vb) in itertools.product(sorted(card_photos.items()),
                                                      sorted(live_photos.items())):
                target.append(Pair(a, b, cosine(va, vb)))
    return genuine, impostor


def band_counts(pairs: list[Pair], match: float, weak: float) -> tuple[int, int, int]:
    """(match, weak, no match), as the server bands a card: match at or above `match`, weak
    at or above `weak`, no match below."""
    hit = sum(p.similarity >= match for p in pairs)
    low = sum(p.similarity < weak for p in pairs)
    return hit, len(pairs) - hit - low, low


def suggest_bands(genuine: list[Pair], impostor: list[Pair],
                  max_false_match: float = TARGET_FALSE_MATCH,
                  max_false_reject: float = TARGET_FALSE_REJECT,
                  step: float = 0.005) -> tuple[float | None, float | None]:
    """(match, weak) from these pairs. Match: the lowest threshold that lets through at most
    `max_false_match` of different people. Weak: the highest that sends at most
    `max_false_reject` of the same person to "no match", but never above match."""
    grid = [round(0.05 + i * step, 3) for i in range(int(round(0.90 / step)) + 1)]
    match = next((t for t in grid if rates(genuine, impostor, t)[1] <= max_false_match), None)
    weak = max((t for t in grid if rates(genuine, impostor, t)[0] <= max_false_reject),
               default=None)
    if match is not None and weak is not None:
        weak = min(weak, match)
    return match, weak


def _spread(values: list[float], fmt: str) -> str:
    if not values:
        return "none"
    v = sorted(values)
    return (f"lowest {format(v[0], fmt)}, middle {format(v[len(v) // 2], fmt)}, "
            f"highest {format(v[-1], fmt)}")


def id_report(cards, lives, checks, genuine, impostor, match: float, weak: float,
              settings: dict) -> str:
    refused = [c for c in checks if c.problems]
    lines = [
        f"{len(checks)} card photos, {sum(len(v) for v in lives.values())} live photos, "
        f"{len(set(cards) | set(lives))} people.",
        "",
        "Capture checks on the card photos (limits from rules.json, identity.id_card):",
        f"  sharpness    {_spread([c.sharpness for c in checks], '.0f')}"
        f"   (needs {settings['min_sharpness']})",
        f"  glare        {_spread([c.glare * 100 for c in checks], '.1f')} %"
        f"   (at most {settings['max_glare'] * 100:.1f} %)",
        f"  face height  {_spread([c.face_height * 100 for c in checks if c.face_height], '.0f')} %"
        f"   (at least {settings['min_face_height'] * 100:.0f} %)",
        f"  the browser would refuse {len(refused)} of {len(checks)}",
    ]
    lines += [f"    {c.name}: {', '.join(c.problems)}" for c in refused]
    lines += [
        "",
        f"{len(genuine)} same-person pairs, {len(impostor)} different-people pairs.",
        "",
        f"Bands now: match at {match:.3f} or higher, weak from {weak:.3f}, no match below.",
        "                    match    weak    no match",
    ]
    for label, pairs in (("same person", genuine), ("different people", impostor)):
        if not pairs:
            continue
        counts = band_counts(pairs, match, weak)
        cells = "  ".join(f"{n:4d} {pct(n / len(pairs))}" for n in counts)
        lines.append(f"  {label:17s} {cells}")
    lines += ["", "threshold  false matches  false rejects"]
    for t, r, m in sweep(genuine, impostor, lo=0.10, hi=0.50):
        lines.append(f"  {t:.3f}       {pct(m)}         {pct(r)}")
    suggested_match, suggested_weak = suggest_bands(genuine, impostor)
    lines += ["", "Suggested from these photos:"]
    if len(impostor) < MIN_IMPOSTOR_PAIRS or len(genuine) < MIN_GENUINE_PAIRS:
        lines.append(f"  not yet: that needs {MIN_IMPOSTOR_PAIRS} different-people pairs and "
                     f"{MIN_GENUINE_PAIRS} same-person pairs (these photos give "
                     f"{len(impostor)} and {len(genuine)}). Add more people.")
    elif suggested_match is None or suggested_weak is None:
        lines.append("  none: no threshold meets the targets on these photos.")
    else:
        lines.append(f"  ID_MATCH_THRESHOLD={suggested_match:.3f}  "
                     f"ID_WEAK_THRESHOLD={suggested_weak:.3f}")
        if genuine:
            review = band_counts(genuine, suggested_match, suggested_weak)[1] / len(genuine)
            lines.append(f"  {pct(review).strip()} of same-person pairs would be weak and go to a "
                         "reviewer.")
            if review > 0.25:
                lines.append("  That's a lot of reviews: check the least alike pairs below for "
                             "blur, glare and old card photos.")
    if genuine:
        lines += ["", "Least alike card and live photos of the same person:"]
        lines += [f"  {p.similarity:.3f}  {p.a}  vs  {p.b}"
                  for p in sorted(genuine, key=lambda p: p.similarity)[:5]]
    if impostor:
        lines += ["", "Most alike card and live photos of different people:"]
        lines += [f"  {p.similarity:.3f}  {p.a}  vs  {p.b}"
                  for p in sorted(impostor, key=lambda p: -p.similarity)[:5]]
    return "\n".join(lines)


# --------------------------------------------------------------------------- report

def pct(x: float) -> str:
    return f"{x * 100:5.1f}%"


def report(faces, genuine, impostor, threshold: float) -> str:
    frr, fmr = rates(genuine, impostor, threshold)
    rejected = sum(p.similarity < threshold for p in genuine)
    matched = sum(p.similarity >= threshold for p in impostor)
    photos = sum(len(v) for v in faces.values())
    lines = [
        f"{len(faces)} people, {photos} photos: {len(genuine)} same-person pairs, "
        f"{len(impostor)} different-people pairs.",
        "",
        f"At the threshold {threshold:.3f}:",
        f"  false rejects  {pct(frr)}  ({rejected} of {len(genuine)})",
        f"  false matches  {pct(fmr)}  ({matched} of {len(impostor)})",
        "",
        "threshold  false matches  false rejects",
    ]
    rows = sweep(genuine, impostor)
    if all(abs(t - threshold) > 1e-9 for t, _, _ in rows):  # give the threshold its own row
        rows = sorted([*rows, (threshold, *rates(genuine, impostor, threshold))])
    for t, r, m in rows:
        mark = "  <- current" if abs(t - threshold) <= 1e-9 else ""
        lines.append(f"  {t:.3f}       {pct(m)}         {pct(r)}{mark}")
    if genuine:
        lines += ["", "Least alike photos of the same person (check them for blur, angle, light):"]
        lines += [f"  {p.similarity:.3f}  {p.a}  vs  {p.b}"
                  for p in sorted(genuine, key=lambda p: p.similarity)[:5]]
    if impostor:
        lines += ["", "Most alike photos of different people:"]
        lines += [f"  {p.similarity:.3f}  {p.a}  vs  {p.b}"
                  for p in sorted(impostor, key=lambda p: -p.similarity)[:5]]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("photos", type=Path,
                        help="a folder with one sub-folder of photos per person")
    parser.add_argument("--threshold", type=float,
                        default=float(os.environ.get("IDENTITY_THRESHOLD", DEFAULT_THRESHOLD)),
                        help="the similarity a match needs (default: IDENTITY_THRESHOLD or 0.363)")
    parser.add_argument("--id", action="store_true",
                        help="measure the ID check: card and live photos per person")
    parser.add_argument("--match", type=float,
                        default=float(os.environ.get("ID_MATCH_THRESHOLD", DEFAULT_ID_MATCH)),
                        help="with --id: where the match band starts (default: "
                             "ID_MATCH_THRESHOLD or 0.30)")
    parser.add_argument("--weak", type=float,
                        default=float(os.environ.get("ID_WEAK_THRESHOLD", DEFAULT_ID_WEAK)),
                        help="with --id: where the weak band starts (default: "
                             "ID_WEAK_THRESHOLD or 0.20)")
    args = parser.parse_args(argv)
    if not args.photos.is_dir():
        parser.error(f"{args.photos} isn't a folder")
    if args.id:
        return main_id(args)

    embedder = Embedder(fetch_yunet())
    faces, notes = load_faces(args.photos, embedder)
    for note in notes:
        print(note)
    if sum(len(v) for v in faces.values()) < 2:
        print("Need at least two photos with a face in them.")
        return 1
    genuine, impostor = make_pairs(faces)
    if notes:
        print()
    print(report(faces, genuine, impostor, args.threshold))
    if not genuine:
        print("\nAdd a second photo of someone to measure false rejects.")
    if not impostor:
        print("\nAdd photos of a second person to measure false matches.")
    return 0


def main_id(args) -> int:
    if not 0 < args.weak <= args.match < 1:
        print("--weak must be above 0 and no higher than --match.")
        return 2
    settings = id_card_settings()
    detector = fetch_yunet()
    cards, lives, checks, notes = load_id_photos(
        args.photos, Embedder(detector), Embedder(detector, score=settings["face_score"]),
        settings)
    for note in notes:
        print(note)
    if notes:
        print()
    if not checks or not lives:
        print("Need card photos and live photos: see --help for the folder layout.")
        return 1
    genuine, impostor = make_id_pairs(cards, lives)
    print(id_report(cards, lives, checks, genuine, impostor, args.match, args.weak, settings))
    return 0


if __name__ == "__main__":
    # Names come from folder names. When the output goes to a file, Windows writes it in a
    # code page that may not have every letter: show those as escapes rather than crash.
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="backslashreplace")
    sys.exit(main())
