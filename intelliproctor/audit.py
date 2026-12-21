"""The session log: what the proctoring system and reviewers did to a session.

Warnings, the auto-end, emergency requests and their decisions, and reviewers' changes are
recorded here. The detail page, the timeline and the PDF all read :func:`log_dict`, so they
describe each entry in the same words. Entries never change the integrity score.
"""

from __future__ import annotations

from datetime import datetime

from .models import ExamSession, SessionLog, iso, utcnow
from .outcome import LABELS as OUTCOME_LABELS

SYSTEM, CANDIDATE = "system", "candidate"

TITLES = {
    "warning": "Warning shown",
    "final_warning": "Final warning shown",
    "warning_acknowledged": "Final warning acknowledged",
    "auto_ended": "Exam ended automatically",
    "ended_by_admin": "Ended by a reviewer",
    "connection_lost": "Ended: the candidate's page stopped responding",
    "resume_requested": "Emergency request sent",
    "resume_cancelled": "Emergency request withdrawn",
    "resume_approved": "Resume approved",
    "resume_declined": "Resume declined",
    "resumed": "Back in the exam",
    "verdict_changed": "Verdict changed",
    "outcome_changed": "Outcome changed",
    "result_released": "Result emailed",
    "result_corrected": "Correction emailed",
    "result_held": "Result email held back",
    "email_resent": "Email sent again",
}

VERDICT_WORDS = {"CLEAN": "Clean", "REVIEW": "Review", "FLAGGED": "Flagged"}


def log_entry(session: ExamSession, kind: str, *, actor: str = SYSTEM, score: int | None = None,
              note: str | None = None, at: datetime | None = None, **data) -> SessionLog:
    entry = SessionLog(kind=kind, actor=actor, score=score, note=note, at=at or utcnow(),
                       data=data or None)
    session.log.append(entry)
    return entry


def _minutes(seconds: int) -> str:
    seconds = max(int(seconds), 0)
    if seconds < 60:
        return f"{seconds} s"
    minutes, rest = divmod(seconds, 60)
    return f"{minutes} min {rest} s" if rest else f"{minutes} min"


def describe(entry: SessionLog) -> str:
    """One plain sentence about the entry, for reviewers."""
    data = entry.data or {}
    score = entry.score
    match entry.kind:
        case "warning":
            return f"Integrity fell to {score}. The candidate was asked to keep their face in view."
        case "final_warning":
            return (f"Integrity fell to {score}. The candidate was told one more serious issue "
                    "would end the exam.")
        case "warning_acknowledged":
            return "The candidate confirmed they had read the final warning."
        case "auto_ended":
            return (f"Integrity fell to {score}, below this session's limit of "
                    f"{data.get('threshold')}. The answers saved so far were marked.")
        case "ended_by_admin":
            return "The answers saved so far were marked."
        case "connection_lost":
            return "No contact from the candidate's page, so the session was closed."
        case "resume_requested":
            return f"Integrity {score} when sent."
        case "resume_approved" | "resumed":
            parts = []
            if data.get("threshold") is not None:
                parts.append(f"From now on the exam ends below {data['threshold']}.")
            if data.get("stopped_seconds") is not None:
                parts.append(f"Stopped for {_minutes(data['stopped_seconds'])}, added to the "
                             "candidate's time.")
            if data.get("rewarned"):
                parts.append("The final warning was shown again; the exam ends if integrity "
                             "falls any further.")
            return " ".join(parts)
        case "verdict_changed":
            new = VERDICT_WORDS.get(data.get("verdict"), "the calculated verdict")
            return f"Set to {new}." if data.get("verdict") else "Back to the calculated verdict."
        case "outcome_changed":
            new = OUTCOME_LABELS.get(data.get("outcome"))
            return f"Set to {new}." if new else "Back to the calculated outcome."
        case "result_released":
            return f"The result went to the candidate: {_shortlisted(data)}."
        case "result_corrected":
            return (f"The outcome changed after the result was sent, so the candidate was told: "
                    f"{_shortlisted(data)}.")
        case "result_held":
            return ("The outcome changed to Needs review before the result went out, so it "
                    "wasn't sent. Release it again once it's decided.")
        case "email_resent":
            return f"The {data.get('email', 'email')} email was sent again."
    return ""


def _shortlisted(data: dict) -> str:
    return "shortlisted" if data.get("shortlisted") else "not shortlisted"


def log_dict(entry: SessionLog) -> dict:
    return {
        "id": entry.id,
        "at": iso(entry.at),
        "kind": entry.kind,
        "title": TITLES.get(entry.kind, entry.kind.replace("_", " ").capitalize()),
        "text": describe(entry),
        "actor": entry.actor,
        "score": entry.score,
        "note": entry.note,
        "data": entry.data or {},
    }
