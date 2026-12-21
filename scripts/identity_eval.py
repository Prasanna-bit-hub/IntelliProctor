r"""Measure how well the identity check tells people apart, using your own photos.

    .\venv\Scripts\python.exe scripts\identity_eval.py C:\path\to\photos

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

It runs the same SFace model the browser runs. To find the eyes, nose and mouth corners it
uses OpenCV's YuNet face detector (the browser uses MediaPipe, so the numbers can differ a
little). The first run downloads YuNet (233 KB, MIT licence) into models\ and checks its
SHA-256. Your photos stay on this computer, and the script never prints the embeddings.
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import os
import sys
import urllib.request
from dataclasses import dataclass
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
SFACE = ROOT / "intelliproctor" / "static" / "models" / "face_recognition_sface_2021dec_int8.onnx"
YUNET = ROOT / "models" / "face_detection_yunet_2023mar.onnx"
YUNET_URL = ("https://huggingface.co/opencv/face_detection_yunet/resolve/main/"
             "face_detection_yunet_2023mar.onnx")
YUNET_SHA256 = "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"
YUNET_SIZE = 232_589
DEFAULT_THRESHOLD = 0.363  # matches intelliproctor.config.DEFAULT_IDENTITY_THRESHOLD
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
    def __init__(self, detector: Path, model: Path = SFACE):
        cv2 = _cv2()
        self.detector = cv2.FaceDetectorYN.create(str(detector), "", (320, 320), 0.8)
        self.recognizer = cv2.FaceRecognizerSF.create(str(model), "")

    def embed(self, image: np.ndarray) -> tuple[np.ndarray | None, int]:
        """The embedding of the largest face, and how many faces were found."""
        h, w = image.shape[:2]
        self.detector.setInputSize((w, h))
        _, found = self.detector.detect(image)
        if found is None or not len(found):
            return None, 0
        face = max(found, key=lambda f: f[2] * f[3])
        aligned = self.recognizer.alignCrop(image, face)
        return self.recognizer.feature(aligned).reshape(-1).copy(), len(found)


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
    args = parser.parse_args(argv)
    if not args.photos.is_dir():
        parser.error(f"{args.photos} isn't a folder")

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


if __name__ == "__main__":
    # Names come from folder names. When the output goes to a file, Windows writes it in a
    # code page that may not have every letter: show those as escapes rather than crash.
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="backslashreplace")
    sys.exit(main())
