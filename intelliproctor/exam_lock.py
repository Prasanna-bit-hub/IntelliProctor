"""Locking the exam: the candidate left it (or opened something beside it), so nothing more is
shown or saved until a reviewer decides.

* The candidate's page notices and asks for the lock (they left, something covers the page, or the
  camera saw a phone in several frames in a row); from then on the server enforces it. A
  locked session gets no questions or images and can't save, open a section, start or submit,
  from any tab or browser. Reloading the page during the exam is itself a reason to lock.
* Locking stops the clock the way an emergency resume does: ``paused_since`` is set, and the
  time until the candidate is back in the exam is added to their deadline.
* What caused it becomes an event, so it costs points, shows on the timeline and carries the
  photo like any other. Rules with ``locks_exam`` in rules.json are the reasons.
* Only a reviewer unlocks (or ends the exam). The candidate then goes back to fullscreen,
  passes the check from before the start, and ``/start`` restarts the clock.

A page that a determined candidate has tampered with can simply not ask. The heartbeats
(heartbeats.py) and the reload check catch the easy ways of doing that, not all of them.
"""

from __future__ import annotations

import logging
from datetime import datetime

from sqlalchemy import func, select

from .audit import log_entry
from .extensions import db, socketio
from .models import Event, ExamSession, SessionLock, iso, utcnow
from .rules import lock_reasons, rule_for
from .services import close_open_events, event_dict, settle_lock

log = logging.getLogger(__name__)

NOTE_MAX = 500
RELOADED = "page_reloaded"
VIEWPORT_FIELDS = ("width", "height", "screen_width", "screen_height", "zoom")


class LockError(ValueError):
    def __init__(self, code: str, message: str, status: int = 409):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


def clean_viewport(value) -> dict | None:
    """A viewport as the page measured it: known numbers only. It's evidence, not a decision."""
    if not isinstance(value, dict):
        return None
    out = {}
    for key in VIEWPORT_FIELDS:
        number = value.get(key)
        if isinstance(number, int | float) and not isinstance(number, bool) \
                and 0 <= number <= 100_000:
            out[key] = round(float(number), 2)
    if isinstance(value.get("fullscreen"), bool):
        out["fullscreen"] = value["fullscreen"]
    return out or None


def current_lock(session: ExamSession) -> SessionLock | None:
    if session.lock_id is None:
        return None
    return next((x for x in session.locks if x.id == session.lock_id), None)


def lock_exam(session: ExamSession, lock_id: str, reason: str, *, at: datetime | None = None,
              before: dict | None = None, after: dict | None = None,
              meta: dict | None = None) -> tuple[SessionLock, Event | None]:
    """Lock the exam. Returns the lock, and its event when this call made it: sending the same
    lock again, or another while one waits, changes nothing."""
    if reason not in lock_reasons():
        raise LockError("unknown_lock_reason", "That isn’t a reason to lock the exam.", 400)
    known = db.session.get(SessionLock, lock_id)
    if known is not None:
        if known.session_id != session.id:
            raise LockError("lock_conflict", "Lock id already used for something else.")
        return known, None
    waiting = current_lock(session)
    if waiting is not None:
        return waiting, None
    if session.started_at is None or session.paused_since is not None:
        raise LockError("exam_not_running", "The exam isn’t running, so there’s nothing to lock.")
    if db.session.get(Event, lock_id) is not None:
        raise LockError("lock_conflict", "Lock id already used for something else.")

    now = utcnow()
    # A page that was offline says when it happened. Believe it only back to its last heartbeat:
    # the clock stops from then, so an earlier time would be a way to get more of it.
    at = min(max(at or now, session.last_heartbeat_at or session.started_at, session.started_at),
             now)
    close_open_events(session, at)
    rule = rule_for(reason)
    event = Event(id=lock_id, session_id=session.id, type=reason, severity=rule["severity"],
                  started_at=at, duration_ms=0, ongoing=False,
                  meta={**(meta or {}), "locked_exam": True})
    session.events.append(event)
    lock = SessionLock(id=lock_id, reason=reason, event_id=lock_id, locked_at=at,
                       viewport_before=before, viewport_after=after)
    session.locks.append(lock)
    session.lock_id = lock.id
    session.lock_count = (session.lock_count or 0) + 1
    session.paused_since = at
    log_entry(session, "locked", at=at, reason=reason, before=before, after=after)
    return lock, event


def unlock(session: ExamSession, admin_email: str, note: str | None = None) -> SessionLock:
    """A reviewer lets the candidate back in. The clock stays stopped until they pass the check."""
    if session.status != "live" or session.lock_id is None:
        raise LockError("not_locked", "This exam isn’t locked any more.")
    now = utcnow()
    lock = settle_lock(session, "unlocked", admin_email, now)
    if lock is not None:
        lock.note = note
    session.last_seen_at = now  # they have a few minutes to come back
    log_entry(session, "unlocked", actor=admin_email, at=now, note=note,
              score=session.integrity_score)
    return lock


def back_in_exam(session: ExamSession, at: datetime) -> None:
    """The candidate passed the check after an unlock: note it on the lock."""
    last = session.locks[-1] if session.locks else None
    if last is not None and last.decision == "unlocked" and last.resumed_at is None:
        last.resumed_at = at


# --------------------------------------------------------------------------- what pages see

def candidate_view(session: ExamSession) -> dict:
    """What the locked screen polls. The reason is what they did, never a score."""
    lock = current_lock(session)
    return {"status": session.status, "locked": lock is not None,
            "resuming": (session.status == "live" and lock is None
                         and session.paused_since is not None),
            "reason": lock.reason if lock else None}


def lock_summary(session: ExamSession) -> dict | None:
    lock = current_lock(session)
    if lock is None:
        return None
    return {"id": lock.id, "reason": lock.reason, "at": iso(lock.locked_at),
            "label": (rule_for(lock.reason) or {}).get("label", lock.reason)}


def lock_dicts(session: ExamSession) -> list[dict]:
    """The session's locks for reviewers, oldest first, each with its photo's address."""
    events = {e.id: e for e in session.events}
    out = []
    for lock in session.locks:
        event = events.get(lock.event_id)
        shown = event_dict(event) if event is not None else {}
        out.append({
            "id": lock.id, "reason": lock.reason,
            "label": (rule_for(lock.reason) or {}).get("label", lock.reason),
            "locked_at": iso(lock.locked_at), "event_id": lock.event_id,
            "snapshot_url": shown.get("snapshot_url"), "meta": shown.get("meta", {}),
            "detail": shown.get("detail", ""), "question": shown.get("question"),
            "viewport_before": lock.viewport_before, "viewport_after": lock.viewport_after,
            "decision": lock.decision, "decided_at": iso(lock.decided_at),
            "decided_by": lock.decided_by, "note": lock.note, "resumed_at": iso(lock.resumed_at),
        })
    return out


def locked_count() -> int:
    return db.session.scalar(select(func.count()).select_from(ExamSession).where(
        ExamSession.lock_id.is_not(None), ExamSession.status == "live")) or 0


def announce(kind: str, session: ExamSession, reason: str | None = None) -> None:
    """Tell every reviewer's page: an exam locked (toast and count), or one was settled."""
    payload = {"kind": kind, "session_id": session.id, "waiting": locked_count(),
               "candidate_name": session.candidate_name,
               "label": (rule_for(reason or "") or {}).get("label")}
    try:
        socketio.emit("lock", payload, namespace="/admin")
    except Exception:  # never let a socket hiccup fail the request
        log.exception("socket emit failed")
