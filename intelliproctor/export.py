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

from .extensions import db
from .grading import format_marks
from .models import Exam, ExamSession
from .outcome import LABELS as OUTCOME_LABELS
from .outcome import session_outcome
from .services import score_session

STATUS_LABELS = {"live": "Live", "completed": "Submitted", "terminated": "Ended early",
                 "auto_ended": "Ended automatically"}
VERDICT_LABELS = {"CLEAN": "Clean", "REVIEW": "Review", "FLAGGED": "Flagged"}
FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


def safe_cell(value: str) -> str:
    """Stop spreadsheets running a candidate's name as a formula (CSV injection)."""
    return f"'{value}" if value.startswith(FORMULA_START) else value


def results_csv(exam: Exam, tz: ZoneInfo | None) -> str:
    zone = tz.key.replace("_", " ") if tz else "UTC"

    def when(value: datetime | None) -> str:
        if value is None:
            return ""
        return value.replace(tzinfo=UTC).astimezone(tz or UTC).strftime("%Y-%m-%d %H:%M:%S")

    sessions = db.session.scalars(
        select(ExamSession).where(ExamSession.exam_id == exam.id)
        .options(selectinload(ExamSession.events)).order_by(ExamSession.created_at)
    ).all()
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(["Name", "Candidate ID", "Marks", "Out of", "Percent", "Result",
                     "Integrity", "Verdict", "Outcome", "Outcome set by", "Status", "Resumes",
                     f"Started ({zone})", f"Ended ({zone})"])
    for s in sessions:
        score = score_session(s)
        outcome = session_outcome(s)
        graded = s.graded_at is not None
        writer.writerow([
            safe_cell(s.candidate_name),
            safe_cell(s.candidate_id),
            format_marks(s.marks_awarded) if graded else "",
            format_marks(s.marks_total) if graded else "",
            format_marks(s.percent) if graded else "",
            ("Pass" if s.passed else "Fail") if graded else "Not marked",
            score.score,
            VERDICT_LABELS.get(score.verdict, score.verdict),
            OUTCOME_LABELS.get(outcome.value, "Not decided"),
            safe_cell(s.outcome_overridden_by) if outcome.override else "Calculated",
            STATUS_LABELS.get(s.status, s.status),
            0,  # emergency resumes arrive with the resume feature
            when(s.started_at),
            when(s.ended_at),
        ])
    db.session.rollback()  # score_session refreshed cached columns; this export changes nothing
    return out.getvalue()
