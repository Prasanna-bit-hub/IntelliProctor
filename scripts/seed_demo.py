"""Fill the local database with demo sessions (for screenshots and trying the admin UI).

    python scripts/seed_demo.py            # add demo sessions
    python scripts/seed_demo.py --clear    # remove previous demo sessions first

Refuses to run when APP_ENV=production. Demo sessions use candidate IDs starting with "DEMO-"
so --clear only removes those. No snapshots are created.
"""

from __future__ import annotations

import argparse
import sys
import uuid
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from intelliproctor import create_app  # noqa: E402
from intelliproctor.extensions import db  # noqa: E402
from intelliproctor.models import Event, ExamSession, utcnow  # noqa: E402
from intelliproctor.rules import load_rules  # noqa: E402
from intelliproctor.services import score_session  # noqa: E402

# name, candidate id, minutes ago started, minutes long (None = still live), events
# events: (type, seconds after start, duration seconds)
DEMO = [
    ("Priya Raman", "DEMO-2041", 3, None, [("gaze_away", 40, 3)]),
    ("Tomás Okafor", "DEMO-2042", 11, None, [("no_face", 120, 9), ("phone_detected", 300, 6),
                                             ("tab_hidden", 420, 14)]),
    ("Mei Lin", "DEMO-1988", 52, 20, []),
    ("Jonas Weber", "DEMO-1990", 75, 20, [("head_down", 200, 4), ("talking", 610, 3)]),
    ("Amara Nwosu", "DEMO-1975", 130, 18, [("multiple_people", 95, 8), ("no_face", 400, 12),
                                           ("tab_hidden", 700, 21), ("copy_paste", 720, 0)]),
    ("Lucía Fernández", "DEMO-1969", 190, 20, [("gaze_away", 300, 12), ("head_turned", 520, 14),
                                               ("fullscreen_exit", 800, 6)]),
    ("Sam Carter", "DEMO-1950", 1500, 19, [("context_menu", 60, 0)]),
]


def seed(clear: bool) -> None:
    app = create_app()
    if app.config["PRODUCTION"]:
        raise SystemExit("Refusing to seed demo data in production.")
    rules = load_rules()["rules"]
    with app.app_context():
        if clear:
            for s in db.session.scalars(
                db.select(ExamSession).where(ExamSession.candidate_id.like("DEMO-%"))
            ):
                db.session.delete(s)
            db.session.commit()
        exam_code, exam = next(iter(app.config["EXAMS"].items()))
        now = utcnow()
        for name, cid, ago, length, events in DEMO:
            started = now - timedelta(minutes=ago)
            session = ExamSession(
                id=str(uuid.uuid4()), candidate_name=name, candidate_id=cid,
                exam_code=exam_code, exam_name=exam["name"], duration_min=exam["duration_min"],
                created_at=started - timedelta(minutes=1), started_at=started,
                last_seen_at=now if length is None else started + timedelta(minutes=length),
                status="live" if length is None else "completed",
                ended_at=None if length is None else started + timedelta(minutes=length),
                client_info={"demo": True},
            )
            for etype, at, secs in events:
                session.events.append(Event(
                    id=str(uuid.uuid4()), type=etype, severity=rules[etype]["severity"],
                    started_at=started + timedelta(seconds=at), duration_ms=secs * 1000,
                    ongoing=False, confidence=0.9,
                ))
            db.session.add(session)
            score_session(session)
        db.session.commit()
        print(f"Added {len(DEMO)} demo sessions for exam {exam_code}.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--clear", action="store_true", help="remove earlier demo sessions first")
    seed(parser.parse_args().clear)
