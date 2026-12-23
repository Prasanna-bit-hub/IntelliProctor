"""Timed sections. A section with a time limit stays closed until the candidate opens it,
then runs on its own clock: its questions are hidden before, and its answers are fixed
after. The exam's own deadline still applies, and time the exam was stopped (an emergency
resume) is added back, as it is for the exam. A section that limits the time for each question
(question_clock.py) is opened the same way, so the first question's clock is no surprise.

``session.section_clock`` holds, per opened section id (as a string):
``{"opened_at": <iso>, "paused_seconds": <the exam's stopped seconds when it opened>}``.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from .models import ExamSession, iso
from .services import ANSWER_GRACE, answers_open, paused_time, session_deadline


def _parse(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(tzinfo=None)


def paper_section(session: ExamSession, section_id) -> dict | None:
    for section in (session.paper or {}).get("sections") or []:
        if section["id"] == section_id:
            return section
    return None


def is_timed(section: dict | None) -> bool:
    return bool(section and section.get("time_limit_min"))


def needs_opening(section: dict | None) -> bool:
    return is_timed(section) or bool(section and section.get("question_limit_s"))


def opened_at(session: ExamSession, section_id) -> datetime | None:
    entry = (session.section_clock or {}).get(str(section_id))
    return _parse(entry["opened_at"]) if entry else None


def section_deadline(session: ExamSession, section: dict, at: datetime | None = None):
    """When a timed section's answers close; None for an untimed or unopened one."""
    entry = (session.section_clock or {}).get(str(section["id"]))
    if not is_timed(section) or not entry:
        return None
    stopped_since = paused_time(session, at) - timedelta(seconds=entry.get("paused_seconds", 0))
    own = (_parse(entry["opened_at"]) + timedelta(minutes=section["time_limit_min"])
           + max(stopped_since, timedelta(0)))
    exam = session_deadline(session, at)
    return min(own, exam) if exam else own


def unopened(session: ExamSession) -> frozenset:
    """Sections the candidate has to open first and hasn't: nothing about their questions is
    sent."""
    return frozenset(s["id"] for s in (session.paper or {}).get("sections") or []
                     if needs_opening(s) and opened_at(session, s["id"]) is None)


def section_open_for_answers(session: ExamSession, section_id, at: datetime) -> str | None:
    """None if answers in this section can change now, else why not: "not_open" or
    "section_closed"."""
    if section_id in unopened(session):
        return "not_open"
    section = paper_section(session, section_id)
    deadline = section_deadline(session, section, at) if section else None
    return None if deadline is None or at <= deadline + ANSWER_GRACE else "section_closed"


def open_section(session: ExamSession, section_id, at: datetime) -> None:
    """Open a section, which starts its clock (once; opening it again changes nothing)."""
    section = paper_section(session, section_id)
    if section is None or not needs_opening(section):
        raise LookupError(section_id)
    if opened_at(session, section_id) is not None:
        return
    if not answers_open(session, at):
        raise PermissionError("closed")
    session.section_clock = {
        **(session.section_clock or {}),
        str(section_id): {"opened_at": iso(at),
                          "paused_seconds": int(paused_time(session, at).total_seconds())},
    }


def sections_view(session: ExamSession, at: datetime) -> list[dict]:
    """The paper's sections as the candidate's page shows them."""
    out = []
    closed = unopened(session)
    for section in (session.paper or {}).get("sections") or []:
        deadline = section_deadline(session, section, at)
        out.append({
            "id": section["id"],
            "name": section["name"],
            "questions": section["questions"],
            "time_limit_min": section.get("time_limit_min"),
            "question_limit_s": section.get("question_limit_s"),
            "opened": section["id"] not in closed,
            "ends_at": iso(deadline) if deadline else None,
            "closed": bool(deadline and at > deadline),
        })
    return out
