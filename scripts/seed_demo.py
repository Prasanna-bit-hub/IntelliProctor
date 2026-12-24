"""Fill the local database with demo sessions (for screenshots and trying the admin UI).

    python scripts/seed_demo.py            # add demo sessions
    python scripts/seed_demo.py --clear    # remove previous demo sessions first
    python scripts/seed_demo.py --remove   # only remove them

Refuses to run when APP_ENV=production. Demo sessions use candidate IDs starting with "DEMO-",
so only those are ever removed. Snapshots are drawn stand-ins, not photos of anyone.
"""

from __future__ import annotations

import argparse
import io
import sys
import uuid
from datetime import timedelta
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from intelliproctor import create_app  # noqa: E402
from intelliproctor.exams import DEMO_CODE, build_paper, find_exam, policy_of  # noqa: E402
from intelliproctor.extensions import db  # noqa: E402
from intelliproctor.models import Event, ExamSession, candidate_key, utcnow  # noqa: E402
from intelliproctor.rules import load_rules  # noqa: E402
from intelliproctor.services import delete_session, grade_session, score_session  # noqa: E402
from intelliproctor.storage import snapshot_key  # noqa: E402

# name, candidate id, minutes ago started, minutes long (None = still live), right answers out
# of 5 (None = not submitted), events: (type, seconds after start, duration seconds)
DEMO = [
    ("Priya Raman", "DEMO-2041", 3, None, None, [("gaze_away", 40, 3)]),
    ("Tomás Okafor", "DEMO-2042", 11, None, None, [("no_face", 120, 9), ("phone_detected", 300, 6),
                                                   ("tab_hidden", 420, 14)]),
    ("Mei Lin", "DEMO-1988", 52, 20, 5, []),
    ("Jonas Weber", "DEMO-1990", 75, 20, 4, [("head_down", 200, 4), ("talking", 610, 3)]),
    ("Amara Nwosu", "DEMO-1975", 130, 18, 3, [("multiple_people", 95, 8), ("no_face", 400, 12),
                                              ("tab_hidden", 700, 21), ("copy_paste", 720, 0)]),
    ("Lucía Fernández", "DEMO-1969", 190, 20, 4, [("gaze_away", 300, 12), ("head_turned", 520, 14),
                                                  ("fullscreen_exit", 800, 6)]),
    ("Sam Carter", "DEMO-1950", 1500, 19, 2, [("context_menu", 60, 0)]),
]


def draw_snapshot(event_type: str) -> bytes:
    """A simple drawn scene that shows what each event means."""
    img = Image.new("RGB", (640, 480), "#c9ccd2")
    d = ImageDraw.Draw(img)
    d.rectangle((0, 330, 640, 480), fill="#a9adb6")
    d.rectangle((430, 60, 590, 210), fill="#e4e8ee", outline="#8f949e", width=6)
    img = img.filter(ImageFilter.GaussianBlur(5))
    d = ImageDraw.Draw(img)

    def person(x: int, scale: float = 1.0, look: int = 0, drop: int = 0, shirt: str = "#4d5a72"):
        def box(cx, cy, w, h):
            return (x + (cx - w) * scale, 240 + (cy - h) * scale,
                    x + (cx + w) * scale, 240 + (cy + h) * scale)
        d.ellipse(box(0, 270, 150, 150), fill=shirt)
        d.rectangle(box(0, 85 + drop, 28, 45), fill="#b98a6c")
        d.ellipse(box(0, 10 + drop, 72, 92), fill="#c99a7b")
        d.pieslice(box(0, 0 + drop, 78, 98), 180, 360, fill="#3a322d")
        for side in (-1, 1):
            d.ellipse(box(side * 27 + look, 18 + drop, 8, 6), fill="#26211e")
        d.line([(x + (-18 + look) * scale, 240 + (58 + drop) * scale),
                (x + (18 + look) * scale, 240 + (58 + drop) * scale)], fill="#7c4f3c", width=4)

    if event_type == "multiple_people":
        person(470, 0.8, shirt="#7a5c4a")
    if event_type not in ("no_face",):
        person(300, 1.0, look={"gaze_away": 30, "head_turned": 38}.get(event_type, 0),
               drop=45 if event_type == "head_down" else 0)
    if event_type == "phone_detected":
        d.rounded_rectangle((395, 250, 455, 365), 10, fill="#1d1f24")
        d.rounded_rectangle((401, 258, 449, 355), 5, fill="#5d7fb8")
    buffer = io.BytesIO()
    img.save(buffer, "JPEG", quality=82)
    return buffer.getvalue()


# Every demo candidate checked their face in; this one's liveness check didn't pass, so the
# Identity column has one real problem to show.
LIVENESS_FAILED = {"DEMO-1975"}


def demo_liveness(cid: str) -> dict:
    if cid in LIVENESS_FAILED:
        return {"passed": False, "attempts": 3, "blinks": 0, "left_deg": 6.0, "right_deg": 4.5,
                "ms": 21000}
    return {"passed": True, "attempts": 1, "blinks": 2, "left_deg": 24.0, "right_deg": 22.5,
            "ms": 6400}


def demo_answers(exam, right: int | None) -> dict:
    """The first `right` questions answered correctly, the rest wrongly or left blank."""
    answers = {}
    for i, q in enumerate(exam.questions):
        if right is None:
            break
        if i < right:
            answers[q.id] = q.correct_index
        elif i % 2:
            answers[q.id] = (q.correct_index + 1) % len(q.options)
    return answers


def seed(clear: bool, remove_only: bool = False) -> None:
    app = create_app()
    if app.config["PRODUCTION"]:
        raise SystemExit("Refusing to seed demo data in production.")
    rules = load_rules()["rules"]
    with app.app_context():
        if clear or remove_only:
            old = db.session.scalars(
                db.select(ExamSession).where(ExamSession.candidate_id.like("DEMO-%"))
            ).all()
            for session in old:
                delete_session(session)
            print(f"Removed {len(old)} demo sessions.")
            if remove_only:
                return
        storage = app.extensions["snapshot_storage"]
        exam = find_exam(DEMO_CODE)
        if exam is None or not exam.questions:
            raise SystemExit(f"The {DEMO_CODE} exam is missing or has no questions.")
        now = utcnow()
        for name, cid, ago, length, right, events in DEMO:
            started = now - timedelta(minutes=ago)
            session_id = str(uuid.uuid4())
            track = exam.tracks[0]
            paper = build_paper(exam, session_id, track)
            session = ExamSession(
                id=session_id, candidate_name=name, candidate_id=cid,
                # A reserved test domain, so a demo session can never be emailed for real.
                email=f"{cid.lower()}@example.invalid",
                candidate_key=candidate_key(cid), attempt_no=1,
                track_id=track.id, track_name=track.name,
                exam_id=exam.id, exam_code=exam.code, exam_name=exam.name,
                duration_min=exam.duration_min, paper=paper, policy=policy_of(exam, track),
                created_at=started - timedelta(minutes=1), started_at=started,
                last_seen_at=now if length is None else started + timedelta(minutes=length),
                status="live" if length is None else "completed",
                ended_at=None if length is None else started + timedelta(minutes=length),
                client_info={"demo": True, "timezone": "Europe/London", "screen": "1920x1080",
                             "checks": {"browser": "Chrome 140", "camera": "1280x720",
                                        "engine": {"face": "GPU", "objects": "webgpu"}}},
                calibration={"yaw": 1.2, "pitch": -3.4, "samples": 28},
                answers=demo_answers(exam, right),
                identity_enrolled_at=started - timedelta(seconds=30),
                liveness=demo_liveness(cid),
            )
            for etype, at, secs in events:
                event = Event(
                    id=str(uuid.uuid4()), type=etype, severity=rules[etype]["severity"],
                    started_at=started + timedelta(seconds=at), duration_ms=secs * 1000,
                    ongoing=False, confidence=0.9,
                )
                if rules[etype]["snapshot"]:
                    event.snapshot_url = snapshot_key(session.id, event.id)
                    storage.save(event.snapshot_url, draw_snapshot(etype))
                session.events.append(event)
            db.session.add(session)
            if session.status != "live":
                grade_session(session)
            score_session(session)
        db.session.commit()
        print(f"Added {len(DEMO)} demo sessions for exam {exam.code}.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--clear", action="store_true", help="remove earlier demo sessions first")
    parser.add_argument("--remove", action="store_true", help="remove demo sessions and stop")
    args = parser.parse_args()
    seed(args.clear, args.remove)
