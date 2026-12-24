"""Releasing results by email: the one place that decides whether a session's result can go
out, sends it, and corrects it when the outcome changes afterwards.

* ``manual`` drives: an admin releases results, one session at a time or many at once after
  a preview. A session whose outcome is Needs review can't be released until a person
  decides it.
* ``auto_clear`` drives: a result goes out by itself RESULT_AUTO_RELEASE_MINUTES after the
  candidate submits, but only when nothing about the session needs a person: verdict Clean,
  no identity issue, never locked, nothing recorded that a person should look at, a
  calculated outcome of Eligible or Not eligible, no reviewer change. Everything else waits
  for an admin. A rejection that a proctoring flag is part of is never sent automatically.
* After a result has gone out, a change of outcome (a reviewer's verdict or outcome) sends
  a correction, and the session log says so.
"""

from __future__ import annotations

from datetime import timedelta

from flask import current_app
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from . import access
from .audit import log_entry
from .email_content import NotReady, correction_data, result_data
from .extensions import db
from .identity import identity_state
from .mail import queue_email
from .models import EmailLog, Exam, ExamSession, iso, utcnow
from .outcome import ELIGIBLE, NEEDS_REVIEW, NOT_ELIGIBLE, session_outcome
from .services import notify_admins, score_session

RESULT_KINDS = ("result", "correction")
# How far back the automatic release looks, so it doesn't re-read every old session.
AUTO_LOOKBACK = timedelta(days=7)

STATE_TEXT = {
    "ready": "Ready to send.",
    "released": "Result already sent.",
    "live": "The exam is still going.",
    "no_email": "No email address: this candidate checked in before results went by email.",
    "not_marked": "Not marked, so there’s no result to send.",
    "needs_review": "Needs review: decide the outcome first.",
    "newer_attempt": "A newer attempt counts instead, so this result isn’t sent.",
}


class ReleaseError(Exception):
    def __init__(self, state: str):
        super().__init__(STATE_TEXT.get(state, state))
        self.state = state


def release_state(session: ExamSession, past: bool | None = None) -> str:
    """Whether this session's result can be released now: one of STATE_TEXT's keys. ``past``:
    whether the candidate has a newer attempt, when the caller knows already."""
    if session.status == "live":
        return "live"
    if session.results_released_at is not None:
        return "released"
    if not session.email:
        return "no_email"
    if access.newer_attempt(session) if past is None else past:
        return "newer_attempt"
    outcome = session_outcome(session).value
    if outcome == NEEDS_REVIEW:
        return "needs_review"
    if outcome not in (ELIGIBLE, NOT_ELIGIBLE):
        return "not_marked"
    return "ready"


def flagged_rejection(session: ExamSession) -> bool:
    """Not eligible, and a proctoring flag is part of why: the verdict is Flagged or the exam
    was ended automatically for low integrity."""
    return (session_outcome(session).value == NOT_ELIGIBLE
            and (session.final_verdict == "FLAGGED" or session.status == "auto_ended"))


def auto_release_ok(session: ExamSession) -> bool:
    """Whether an auto_clear drive may send this result with nobody looking."""
    return (session.status == "completed"  # submitted, not ended for them
            and session.final_verdict == "CLEAN"
            and session.verdict_override is None and session.outcome_override is None
            and identity_state(session)[0] != "warn"
            and not session.review_reasons
            and release_state(session) == "ready"
            and not flagged_rejection(session))


def result_emails(session: ExamSession) -> list[EmailLog]:
    """The session's result and correction emails, oldest first (one not saved yet last)."""
    return sorted((e for e in session.emails if e.kind in RESULT_KINDS),
                  key=lambda e: (e.id is None, e.id or 0))


def release(session: ExamSession, actor: str) -> EmailLog:
    """Queue the result email. Raises ReleaseError when it can't go yet (the caller commits)."""
    state = release_state(session)
    if state != "ready":
        raise ReleaseError(state)
    try:
        data = result_data(session)
    except NotReady:
        raise ReleaseError("not_marked") from None
    session.results_released_at = utcnow()
    session.results_released_by = actor
    entry = queue_email(session, "result", data, by=actor)
    log_entry(session, "result_released", actor=actor, shortlisted=data["shortlisted"])
    return entry


def after_outcome_change(session: ExamSession, actor: str) -> EmailLog | None:
    """Call after anything that can change a released session's outcome. A result that
    hasn't gone out yet is brought up to date (or held, while the outcome is Needs review);
    one that has gone out gets a correction when shortlisted-or-not has changed."""
    emails = [e for e in result_emails(session) if e.status != "dropped"]
    if session.results_released_at is None or not emails:
        return None
    last = emails[-1]
    outcome = session_outcome(session).value
    decided = outcome in (ELIGIBLE, NOT_ELIGIBLE)
    shortlisted = outcome == ELIGIBLE
    if last.status in ("queued", "failed", "skipped"):
        # The candidate hasn't got it: send the right result instead of correcting it.
        if last.kind == "correction":
            was = bool((last.data or {}).get("was_shortlisted"))
            if decided and shortlisted != was:
                last.data = {**result_data(session), "was_shortlisted": was}
            else:  # back to what they were told, or undecided: they keep what they have
                last.status, last.next_attempt_at = "dropped", None
                last.error = "Not sent: the outcome went back before it went out."
            return None
        if decided:
            last.data = result_data(session)
            return None
        last.status, last.next_attempt_at = "dropped", None
        last.error = "Not sent: the outcome changed to Needs review before it went out."
        session.results_released_at = session.results_released_by = None
        log_entry(session, "result_held", actor=actor)
        return None
    if not decided or bool((last.data or {}).get("shortlisted")) == shortlisted:
        return None
    entry = queue_email(session, "correction", correction_data(session, last.data or {}),
                        by=actor)
    log_entry(session, "result_corrected", actor=actor, shortlisted=shortlisted)
    return entry


def resend(entry: EmailLog, actor: str) -> EmailLog:
    """Send an email again, as a new email with the same content, to the session's current
    address. Only the receipt and the latest result or correction can be sent again."""
    session = entry.session
    latest = result_emails(session)
    if entry.kind in RESULT_KINDS and (not latest or latest[-1].id != entry.id):
        raise ReleaseError("superseded")
    if entry.status not in ("sent", "failed", "skipped"):
        raise ReleaseError("not_sendable")
    if not session.email:
        raise ReleaseError("no_email")
    copy = queue_email(session, entry.kind, dict(entry.data or {}), by=actor)
    log_entry(session, "email_resent", actor=actor, email=entry.kind)
    return copy


def email_dict(entry: EmailLog) -> dict:
    return {
        "id": entry.id, "kind": entry.kind, "status": entry.status, "to": entry.to_address,
        "attempts": entry.attempts or 0, "error": entry.error, "provider": entry.provider,
        "created_at": iso(entry.created_at), "sent_at": iso(entry.sent_at),
        "next_attempt_at": iso(entry.next_attempt_at), "created_by": entry.created_by,
        "shortlisted": (entry.data or {}).get("shortlisted"),
        "preview_url": f"/admin/emails/{entry.id}.html",
    }


def email_summary(session: ExamSession, past: bool | None = None) -> dict:
    """For the sessions list and the session page: where this session's result email is."""
    emails = result_emails(session)
    last = emails[-1] if emails else None
    state = release_state(session, past)
    return {
        "address": session.email,
        "release": state,
        "release_text": STATE_TEXT.get(state, ""),
        "released_at": iso(session.results_released_at),
        "released_by": session.results_released_by,
        "result_status": last.status if last else None,
        "result_kind": last.kind if last else None,
        "flagged_rejection": flagged_rejection(session),
    }


# --------------------------------------------------------------------------- automatic release

def auto_release_due(now=None) -> int:
    """auto_clear drives: queue the results that are due and need nobody. Returns how many."""
    now = now or utcnow()
    cutoff = now - timedelta(minutes=current_app.config["RESULT_AUTO_RELEASE_MINUTES"])
    sessions = db.session.scalars(
        select(ExamSession).join(Exam, ExamSession.exam_id == Exam.id)
        .where(Exam.release_policy == "auto_clear", ExamSession.status == "completed",
               ExamSession.results_released_at.is_(None), ExamSession.email.is_not(None),
               ExamSession.ended_at <= cutoff, ExamSession.ended_at >= now - AUTO_LOOKBACK)
        .options(selectinload(ExamSession.events), selectinload(ExamSession.emails))
    ).all()
    released = []
    for session in sessions:
        score_session(session)  # the cached verdict, up to date
        if auto_release_ok(session):
            try:
                release(session, "system")
            except (ReleaseError, NotReady):
                continue
            released.append(session)
    db.session.commit()
    for session in released:
        notify_admins(session)
    return len(released)


def register(app) -> None:
    """Run the automatic release on the email sender's clock."""
    app.extensions.setdefault("email_jobs", []).append(auto_release_due)


# --------------------------------------------------------------------------- figures per track

def track_stats(exam: Exam) -> list[dict]:
    """For each of the drive's tracks: candidates, how many were marked, their average
    percentage and how many are shortlisted (outcome Eligible), of those marked. A candidate
    counts once, by their latest attempt."""
    from decimal import ROUND_HALF_UP, Decimal

    from .grading import format_marks

    sessions = db.session.scalars(
        select(ExamSession).where(ExamSession.exam_id == exam.id)
        .options(selectinload(ExamSession.events))
    ).all()
    latest = {sid for sid, a in access.summaries(sessions).items() if a["latest"]}
    rows = []
    for track in exam.tracks:
        mine = [s for s in sessions if s.track_id == track.id and s.id in latest]
        for s in mine:
            score_session(s)
        marked = [s for s in mine if s.percent is not None and s.status != "live"]
        shortlisted = sum(1 for s in marked if session_outcome(s).value == ELIGIBLE)
        average = (sum((Decimal(s.percent) for s in marked), Decimal(0)) / len(marked)
                   if marked else None)
        rows.append({
            "id": track.id, "name": track.name, "enabled": track.enabled,
            "candidates": len(mine), "marked": len(marked),
            "average_percent": (format_marks(average.quantize(Decimal("0.1"), ROUND_HALF_UP))
                                if average is not None else None),
            "shortlisted": shortlisted,
            "shortlisted_percent": (format_marks(Decimal(shortlisted * 100 / len(marked))
                                                 .quantize(Decimal("0.1"), ROUND_HALF_UP))
                                    if marked else None),
        })
    db.session.rollback()  # score_session refreshed cached columns; this only reads
    return rows
