"""CSV export of an exam's results, one row per candidate session.

Every figure comes from the same functions as the admin pages and the PDF: marks from
``grading``, integrity from ``scoring`` (via ``score_session``) and the outcome from
``outcome``. Text cells that a spreadsheet would read as a formula are neutralised.
"""

from __future__ import annotations

import csv
import io
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from . import access
from .extensions import db
from .grading import format_marks
from .identity import identity_state
from .models import Exam, ExamSession
from .outcome import LABELS as OUTCOME_LABELS
from .outcome import session_outcome
from .services import score_session, status_label

VERDICT_LABELS = {"CLEAN": "Clean", "REVIEW": "Review", "FLAGGED": "Flagged"}
IDENTITY_ISSUES = {"mismatch": "face mismatch", "roster": "not the roster photo",
                   "liveness": "liveness not confirmed", "not_checked": "no check-in face",
                   "id_waiting": "waiting for an ID decision", "id_review": "ID needs review",
                   "id_mismatch": "ID mismatch", "id_rejected": "ID rejected"}


def identity_cell(session: ExamSession) -> str:
    state, issues = identity_state(session)
    if state == "ok":
        return "Same person throughout"
    if state == "warn":
        return "Needs a look: " + ", ".join(IDENTITY_ISSUES.get(i, i) for i in issues)
    return "Not checked"
FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def safe_cell(value: str) -> str:
    """Stop spreadsheets running a candidate's name as a formula (CSV injection)."""
    return f"'{value}" if value.startswith(FORMULA_START) else value


EMAIL_STATUS = {"queued": "Waiting to send", "sending": "Sending", "sent": "Sent",
                "failed": "Failed", "skipped": "Not sent (test address)", "dropped": "Held back"}


def _section_columns(sessions) -> list[str]:
    """Every section name in these sessions, in the order they first appear. None when
    there's only one: its marks are the paper's."""
    names: list[str] = []
    for s in sessions:
        for section in s.section_results or []:
            if section["name"] not in names:
                names.append(section["name"])
    return names if len(names) > 1 else []


def results_csv(exam: Exam, tz: ZoneInfo | None, track_id: int | None = None) -> str:
    """One row per session; only one track's when ``track_id`` is given."""
    zone = tz.key.replace("_", " ") if tz else "UTC"

    def when(value: datetime | None) -> str:
        if value is None:
            return ""
        return value.replace(tzinfo=UTC).astimezone(tz or UTC).strftime("%Y-%m-%d %H:%M:%S")

    query = (select(ExamSession).where(ExamSession.exam_id == exam.id)
             .options(selectinload(ExamSession.events), selectinload(ExamSession.emails))
             .order_by(ExamSession.created_at))
    if track_id is not None:
        query = query.where(ExamSession.track_id == track_id)
    sessions = db.session.scalars(query).all()
    sections = _section_columns(sessions)
    out = io.StringIO()
    writer = csv.writer(out)
    attempts = access.summaries(sessions)
    writer.writerow(["Name", "Candidate ID", "Attempt", "Email", "Track", "Marks", "Out of",
                     "Percent", "Result", *[f"{name} (marks)" for name in map(safe_cell, sections)],
                     "Integrity", "Verdict", "Identity", "Outcome", "Outcome set by",
                     "Result email", "Status", "Resumes", "Times locked",
                     f"Started ({zone})", f"Ended ({zone})"])
    for s in sessions:
        score = score_session(s)
        outcome = session_outcome(s)
        graded = s.graded_at is not None
        marks_by_section = {r["name"]: f"{format_marks(r['awarded'])} of {format_marks(r['total'])}"
                            for r in s.section_results or []}
        result_emails = [e for e in s.emails if e.kind in ("result", "correction")]
        email_state = (EMAIL_STATUS.get(result_emails[-1].status, result_emails[-1].status)
                       if result_emails else "Not released")
        writer.writerow([
            safe_cell(s.candidate_name),
            safe_cell(s.candidate_id),
            # Words, because a spreadsheet reads "1/2" as a date.
            f"{attempts[s.id]['attempt']} of {attempts[s.id]['attempts']}",
            safe_cell(s.email or ""),
            safe_cell(s.track_name or ""),
            format_marks(s.marks_awarded) if graded else "",
            format_marks(s.marks_total) if graded else "",
            format_marks(s.percent) if graded else "",
            ("Pass" if s.passed else "Fail") if graded else "Not marked",
            *[marks_by_section.get(name, "") for name in sections],
            score.score,
            VERDICT_LABELS.get(score.verdict, score.verdict),
            identity_cell(s),
            OUTCOME_LABELS.get(outcome.value, "Not decided"),
            safe_cell(s.outcome_overridden_by) if outcome.override else "Calculated",
            email_state,
            status_label(s),
            s.resume_count or 0,
            s.lock_count or 0,
            when(s.started_at),
            when(s.ended_at),
        ])
    db.session.rollback()  # score_session refreshed cached columns; this export changes nothing
    return out.getvalue()
