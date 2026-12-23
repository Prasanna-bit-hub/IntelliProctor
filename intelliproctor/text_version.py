"""The text version of the questions. Questions are drawn as pictures, which makes them harder
to copy or to hand to an AI tool, and which a screen reader can't read. An admin can let a
candidate ID have them as normal text instead, for one drive, before or during the exam.

It's looked up each time a question is sent, so a change applies from the next one on.
"""

from __future__ import annotations

from sqlalchemy import select

from .access import key_of
from .audit import log_entry
from .extensions import db
from .models import CandidateAccess, Exam, ExamSession, candidate_key, iso, utcnow
from .validation import ExamError


def _row(exam_id: int | None, key: str) -> CandidateAccess | None:
    if exam_id is None:
        return None
    return db.session.scalar(select(CandidateAccess).where(
        CandidateAccess.exam_id == exam_id, CandidateAccess.candidate_key == key))


def _dict(row: CandidateAccess) -> dict:
    return {"id": row.id, "candidate_id": row.candidate_id, "by": row.text_version_by,
            "at": iso(row.text_version_at)}


def allowed(session: ExamSession) -> dict | None:
    """Who gave this candidate the text version and when, or None if they see pictures."""
    row = _row(session.exam_id, key_of(session))
    return _dict(row) if row is not None and row.text_version else None


def listed(exam: Exam) -> list[dict]:
    rows = sorted((r for r in exam.access_rows if r.text_version), key=lambda r: r.candidate_key)
    return [_dict(row) for row in rows]


def set_for(exam: Exam, candidate_id, on: bool, actor: str) -> ExamSession | None:
    """Turn it on or off for a candidate ID. Returns their running session, if they have one."""
    typed = candidate_id.strip() if isinstance(candidate_id, str) else ""
    if not typed or len(typed) > 64:
        raise ExamError("Enter the candidate ID, as on their invitation.", "candidate_id")
    key = candidate_key(typed)
    row = next((r for r in exam.access_rows if r.candidate_key == key), None)
    if row is None:
        row = CandidateAccess(candidate_key=key, candidate_id=typed, status="allowed",
                              extra_attempts=0, text_version=False)
        exam.access_rows.append(row)
    if bool(row.text_version) == on:
        return None
    row.text_version, row.text_version_by, row.text_version_at = on, actor, utcnow()
    live = next((s for s in db.session.scalars(select(ExamSession).where(
        ExamSession.exam_id == exam.id, ExamSession.status == "live"))
        if key_of(s) == key), None)
    if live is not None:
        log_entry(live, "text_version_on" if on else "text_version_off", actor=actor)
    return live
