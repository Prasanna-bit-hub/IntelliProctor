"""The warning ladder and the auto-end, decided by the server after every event and heartbeat.

Ending an exam on a false positive would be unfair, so the candidate is warned twice first:

1. Integrity below 70: a firm notice to keep their face in view.
2. Below 60: a final warning they must acknowledge.
3. The exam ends when integrity is below the session's limit (the exam's ``auto_end_below``,
   15 points lower for each emergency resume) **and** has fallen further since the final
   warning, at least 10 seconds after it. So one sudden drop, say from 75 to 45, brings the
   final warning, never an immediate end. After a resume, "further" is measured from the
   score the candidate came back with, and they see the final warning again.

The browser only shows what the server decides; it never decides anything itself.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from .audit import log_entry
from .models import ExamSession, utcnow
from .scoring import ScoreResult
from .services import end_session

WARN_BELOW = 70
FINAL_BELOW = 60
DEFAULT_AUTO_END_BELOW = 50
RESUME_THRESHOLD_DROP = 15
FINAL_WARNING_GAP = timedelta(seconds=10)


def auto_end_threshold(session: ExamSession) -> int:
    """The score below which this session ends: lower by 15 for each resume, never below 0."""
    base = int((session.policy or {}).get("auto_end_below", DEFAULT_AUTO_END_BELOW))
    return max(0, base - RESUME_THRESHOLD_DROP * (session.resume_count or 0))


def in_exam(session: ExamSession) -> bool:
    """Live, started, and not paused while the candidate redoes the check after a resume."""
    return (session.status == "live" and session.started_at is not None
            and session.paused_since is None)


def rearm_final_warning(session: ExamSession, now: datetime) -> bool:
    """After a resume, measure "fallen further" from where the candidate is now.

    Otherwise a candidate resumed below the lowered limit would be stopped again at once. A
    candidate who had the final warning sees it again. True when it was shown again.
    """
    if session.warning_level < 2:
        return False
    session.final_warning_at = now
    session.final_warning_score = session.integrity_score
    session.final_warning_ack_at = None
    return True


def apply_ladder(session: ExamSession, result: ScoreResult, now: datetime | None = None) -> bool:
    """Raise the warning level or end the session. True when it ended the session."""
    if not in_exam(session):
        return False
    now = now or utcnow()
    score = result.score
    if session.warning_level < 1 and score < WARN_BELOW:
        session.warning_level = 1
        log_entry(session, "warning", score=score, at=now)
    if session.warning_level < 2 and score < FINAL_BELOW:
        session.warning_level = 2
        session.final_warning_at = now
        session.final_warning_score = score
        log_entry(session, "final_warning", score=score, at=now)
        return False  # never end on the update that brought the final warning
    threshold = auto_end_threshold(session)
    warned_at = session.final_warning_at or now
    warned_score = session.final_warning_score if session.final_warning_score is not None else 100
    if (session.warning_level >= 2 and score < threshold and score < warned_score
            and now - warned_at >= FINAL_WARNING_GAP):
        final = end_session(session, "auto_ended", at=now, reason="auto_end")
        log_entry(session, "auto_ended", score=final.score, at=now, threshold=threshold)
        return True
    return False
