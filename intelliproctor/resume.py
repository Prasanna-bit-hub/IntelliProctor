"""Emergency resume: a stopped candidate asks to continue, and a reviewer decides.

* A candidate may ask only when the server stopped the exam (integrity too low, or their
  page stopped responding), never after submitting or after a reviewer ended it.
* One request waits at a time, at most ``MAX_REQUESTS`` per session, and none once the exam's
  ``max_resumes`` have been used.
* Resuming makes the session live again, paused until the candidate has redone the camera
  check and calibration. The stopped time is added to their deadline, the answers they saved
  come back, and the auto-end limit drops 15 points (see ladder.auto_end_threshold).
* A reviewer can also resume any session the server or a reviewer ended, from its page.
"""

from __future__ import annotations

import logging

from sqlalchemy import func, select

from . import access
from .audit import CANDIDATE, log_entry
from .extensions import db, socketio
from .ladder import auto_end_threshold
from .models import ExamSession, ResumeRequest, iso, utcnow

MAX_REQUESTS = 3
REASON_MAX = 300
NOTE_MAX = 500
STOPPED_BY_SERVER = ("auto_end", "connection_lost")
log = logging.getLogger(__name__)
RESUMABLE_STATUSES = ("terminated", "auto_ended")


class ResumeError(ValueError):
    def __init__(self, code: str, message: str, status: int = 409):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def pending_request(session: ExamSession) -> ResumeRequest | None:
    return next((r for r in session.resume_requests if r.status == "pending"), None)


def resumes_left(session: ExamSession) -> int:
    allowed = int((session.policy or {}).get("max_resumes", 1))
    return max(allowed - (session.resume_count or 0), 0)


def request_problem(session: ExamSession) -> ResumeError | None:
    """Why this candidate can't send a request now, or None if they can."""
    if session.status == "live":
        return ResumeError("session_live", "Your exam is still running.")
    if session.end_reason not in STOPPED_BY_SERVER:
        return ResumeError("not_resumable", "This exam can't be resumed from here. Contact "
                           "whoever runs your exam.")
    if pending_request(session):
        return ResumeError("request_pending", "Your request is with the exam team already.")
    if resumes_left(session) == 0 or len(session.resume_requests) >= MAX_REQUESTS:
        return ResumeError("no_resumes_left", "No more emergency requests are possible for "
                           "this exam. Contact whoever runs your exam.")
    return None


def candidate_view(session: ExamSession) -> dict:
    """The stopped screen's state. Shows the reviewer's note only when they declined."""
    latest = session.resume_requests[-1] if session.resume_requests else None
    request = None
    if latest is not None:
        request = {"status": latest.status, "requested_at": iso(latest.requested_at),
                   "note": latest.note if latest.status == "declined" else None}
    return {"status": session.status, "end_reason": session.end_reason,
            "resuming": session.status == "live" and session.paused_since is not None,
            "can_request": request_problem(session) is None, "request": request}


def request_resume(session: ExamSession, reason: str) -> ResumeRequest:
    problem = request_problem(session)
    if problem:
        raise problem
    request = ResumeRequest(reason=reason, score=session.integrity_score, status="pending",
                            requested_at=utcnow())
    session.resume_requests.append(request)
    log_entry(session, "resume_requested", actor=CANDIDATE, at=request.requested_at,
              score=session.integrity_score, note=reason)
    return request


def resume_problem(session: ExamSession) -> ResumeError | None:
    """Why a reviewer can't resume this session, or None if they can."""
    if session.status not in RESUMABLE_STATUSES:
        return ResumeError("not_resumable", "Only a session that was ended early can be resumed."
                           if session.status == "completed" else "This session is still live.")
    if session.end_reason == "id_rejected":
        return ResumeError("id_rejected", "This candidate’s ID was rejected, so the exam can’t "
                           "be resumed.")
    facts = access.session_facts(session)
    if facts.block is not None:
        return ResumeError("id_blocked", "This candidate ID is blocked. Unblock it first.")
    if access.newer_attempt(session, facts):
        return ResumeError("superseded", "This candidate has a newer attempt, so this one can’t "
                           "be resumed.")
    return None


def resume_session(session: ExamSession, admin_email: str,
                   note: str | None) -> ResumeRequest | None:
    """Put a stopped session back to live, paused until the candidate is checked again."""
    problem = resume_problem(session)
    if problem:
        raise problem
    # They carry on with this attempt instead of the fresh one that unflagging gave.
    access.withdraw_grant(session, access.session_facts(session), admin_email)
    now = utcnow()
    request = pending_request(session)
    if request is not None:
        request.status, request.decided_at, request.decided_by = "approved", now, admin_email
        request.note = note
    # Already stopped when it ended (locked, or still redoing the check): count from then.
    session.paused_since = session.paused_since or session.ended_at or now
    session.status, session.end_reason, session.ended_at = "live", None, None
    session.last_seen_at = now  # the candidate has a few minutes to come back
    session.resume_count = (session.resume_count or 0) + 1
    # Marked again when it ends; until then the list shows how far along it is.
    session.graded_at = session.marks_awarded = session.marks_total = None
    session.percent = session.passed = None
    log_entry(session, "resume_approved", actor=admin_email, at=now, note=note,
              score=session.integrity_score, threshold=auto_end_threshold(session),
              request_id=request.id if request else None)
    return request


def decline_request(session: ExamSession, admin_email: str, note: str) -> ResumeRequest:
    request = pending_request(session)
    if request is None:
        raise ResumeError("no_request", "There's no request waiting for this session.")
    request.status, request.decided_at, request.decided_by = "declined", utcnow(), admin_email
    request.note = note
    log_entry(session, "resume_declined", actor=admin_email, at=request.decided_at, note=note,
              score=session.integrity_score, request_id=request.id)
    return request


def request_dict(request: ResumeRequest) -> dict:
    return {"id": request.id, "session_id": request.session_id, "status": request.status,
            "requested_at": iso(request.requested_at), "reason": request.reason,
            "score": request.score, "decided_at": iso(request.decided_at),
            "decided_by": request.decided_by, "note": request.note}


def announce(kind: str, session: ExamSession, request: ResumeRequest | None) -> None:
    """Tell every reviewer's page: a new request (toast and badge) or a decision."""
    pending = db.session.scalar(select(func.count()).select_from(ResumeRequest)
                                .where(ResumeRequest.status == "pending"))
    payload = {"kind": kind, "session_id": session.id, "pending": pending or 0,
               "candidate_name": session.candidate_name,
               "request": request_dict(request) if request else None}
    try:
        socketio.emit("emergency", payload, namespace="/admin")
    except Exception:
        log.exception("socket emit failed")
