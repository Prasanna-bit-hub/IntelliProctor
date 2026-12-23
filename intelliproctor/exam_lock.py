"""Locking the exam: the candidate left it (or opened something beside it), so nothing more is
shown or saved until that's settled. The drive's ``lock_mode`` says how:

* **strict**: every lock waits for a reviewer.
* **grace**: the first brief exit is forgiven by :func:`come_back`; every other lock waits for a
  reviewer. Only reasons marked ``forgivable`` in rules.json qualify, and only when the page
  passes the check from before the start again within ``grace_away_seconds``. The server
  measures that; the page can't send a duration. Until then ``grace_until`` is set, and
  reviewers aren't asked.
* **flag_only**: nothing locks. Each one is recorded, with its photo, as a high event.

What a lock does, in strict and grace:

* The candidate's page notices and asks for the lock (they left, something covers the page, or the
  camera saw a phone in several frames in a row); from then on the server enforces it. A
  locked session gets no questions or images and can't save, open a section, start or submit,
  from any tab or browser. Reloading the page during the exam is itself a reason to lock.
* Locking stops the clock the way an emergency resume does: ``paused_since`` is set, and the
  time until the candidate is back in the exam is added to their deadline.
* What caused it becomes an event, so it costs points, shows on the timeline and carries the
  photo like any other. Rules with ``locks_exam`` in rules.json are the reasons.
* A page that goes quiet for a minute is locked by the server (heartbeats.py). When it's back,
  what it saw meanwhile still counts: a side panel becomes the reason, and is never forgiven or
  unlocked with an outage.
* Once a lock waits for a reviewer, only a reviewer unlocks it (or ends the exam). The candidate
  then goes back to fullscreen, passes the check from before the start, and ``/start`` restarts
  the clock.

A page that a determined candidate has tampered with can simply not ask, or call a side panel a
reload. The heartbeats, the reload check and the page's size on return catch the easy ways of
doing that, not all of them.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from sqlalchemy import func, or_, select

from .audit import log_entry
from .extensions import db, socketio
from .models import LOCK_MODES, Event, ExamSession, SessionLock, iso, utcnow
from .rules import (
    grace_settings,
    heartbeat_settings,
    load_rules,
    lock_reasons,
    lock_settings,
    outage_settings,
    rule_for,
)
from .scoring import BRIEF_EXIT
from .services import close_open_events, event_dict, settle_lock

log = logging.getLogger(__name__)

NOTE_MAX = 500
RELOADED = "page_reloaded"
SILENT = "heartbeat_gap"  # the server's own reason: the page has gone quiet
OUTAGE_REASONS = (SILENT, RELOADED)
STRICT, GRACE, FLAG_ONLY = LOCK_MODES
MODE_LABELS = {STRICT: "Strict", GRACE: "Grace", FLAG_ONLY: "Flag only"}
# A page that's still there is heard from this often; a little more, for a slow network.
SLACK_S = 5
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


def mode_of(session: ExamSession) -> str:
    """The drive's lock mode now. A change applies to the next lock, whoever is in the exam."""
    mode = session.exam.lock_mode if session.exam is not None else None
    return mode if mode in LOCK_MODES else GRACE


def brief_exits_left(session: ExamSession) -> int:
    if mode_of(session) != GRACE:
        return 0
    return max(0, grace_settings()["grace_per_session"] - (session.brief_exits or 0))


def client_reasons() -> frozenset[str]:
    """The reasons a page may give. The others are the server's own."""
    return frozenset(r for r in lock_reasons() if not load_rules()["rules"][r].get("server_only"))


def _forgivable(reason: str) -> bool:
    return bool((rule_for(reason) or {}).get("forgivable"))


def current_lock(session: ExamSession) -> SessionLock | None:
    if session.lock_id is None:
        return None
    return next((x for x in session.locks if x.id == session.lock_id), None)


def in_grace(session: ExamSession, now: datetime | None = None) -> bool:
    """Locked, but a brief exit so far: it isn't waiting for a reviewer yet."""
    lock = current_lock(session)
    return (lock is not None and lock.grace_until is not None
            and (now or utcnow()) <= lock.grace_until)


def lock_exam(session: ExamSession, lock_id: str, reason: str, *, at: datetime | None = None,
              began: datetime | None = None, before: dict | None = None,
              after: dict | None = None,
              meta: dict | None = None) -> tuple[SessionLock, Event | None]:
    """Lock the exam, or only record it where the drive says so. Returns the lock, and its event
    when this call made one: sending the same lock again changes nothing. ``began``: when what
    caused it started, for a page that had been quiet for a while."""
    if reason not in lock_reasons():
        raise LockError("unknown_lock_reason", "That isn’t a reason to lock the exam.", 400)
    known = db.session.get(SessionLock, lock_id)
    if known is not None:
        if known.session_id != session.id:
            raise LockError("lock_conflict", "Lock id already used for something else.")
        return known, None
    seen = db.session.get(Event, lock_id)
    if seen is not None and seen.session_id != session.id:
        raise LockError("lock_conflict", "Lock id already used for something else.")
    if session.started_at is None:
        raise LockError("exam_not_running", "The exam isn’t running, so there’s nothing to lock.")

    now = utcnow()
    # A page that was offline says when it happened. Believe it only back to its last heartbeat:
    # the clock stops from then, so an earlier time would be a way to get more of it.
    heard = session.last_heartbeat_at or session.started_at
    at = min(max(at or now, heard, session.started_at), now)
    if reason == RELOADED:
        # Told by the page that came back, if the one that left couldn't. That one had gone by
        # the time its next heartbeat was due.
        due = heard + timedelta(milliseconds=heartbeat_settings()["interval_ms"], seconds=SLACK_S)
        at = min(at, max(due, session.started_at))

    if session.paused_since is not None:
        return _while_stopped(session, lock_id, reason, seen, at=at, now=now, before=before,
                              after=after, meta=meta)
    if seen is not None:
        raise LockError("lock_conflict", "Lock id already used for something else.")

    mode = mode_of(session)
    event = _event(session, lock_id, reason, at, began, meta)
    lock = SessionLock(id=lock_id, reason=reason, event_id=lock_id, locked_at=at, mode=mode,
                       viewport_before=before, viewport_after=after)
    session.locks.append(lock)
    if mode == FLAG_ONLY:
        event.severity = "high"
        lock.decision, lock.decided_at = "flagged", now
        session.flagged_exits = (session.flagged_exits or 0) + 1
        if reason == RELOADED:
            session.page_id = None  # the next page to start isn't one more reload
        log_entry(session, "exit_flagged", at=at, reason=reason, before=before, after=after)
        return lock, event
    close_open_events(session, at)
    session.lock_id = lock.id
    session.lock_count = (session.lock_count or 0) + 1
    session.paused_since = at
    until = at + timedelta(seconds=grace_settings()["grace_away_seconds"])
    if _forgivable(reason) and brief_exits_left(session) and now < until:
        lock.grace_until = until
    log_entry(session, "locked", at=at, reason=reason, before=before, after=after)
    return lock, event


def _event(session: ExamSession, event_id: str, reason: str, at: datetime,
           began: datetime | None, meta: dict | None) -> Event:
    began = min(began or at, at)
    event = Event(id=event_id, session_id=session.id, type=reason,
                  severity=rule_for(reason)["severity"], started_at=began,
                  duration_ms=int((at - began).total_seconds() * 1000), ongoing=False,
                  meta={**(meta or {}), "locked_exam": True})
    session.events.append(event)
    return event


def _while_stopped(session: ExamSession, event_id: str, reason: str, seen: Event | None, *,
                   at: datetime, now: datetime, before: dict | None, after: dict | None,
                   meta: dict | None) -> tuple[SessionLock, Event | None]:
    """A lock reported while the exam is stopped already. Mostly it changes nothing. But a page
    that lost its connection was locked by the server, which couldn't know what the page saw:
    that is recorded now, and something that is never forgiven becomes the reason."""
    last = session.locks[-1] if session.locks else None
    waiting = current_lock(session)
    if waiting is None and (last is None or last.reason != SILENT or last.resumed_at is not None):
        raise LockError("exam_not_running", "The exam isn’t running, so there’s nothing to lock.")
    serious = not _forgivable(reason)
    if seen is not None or not (last.reason == SILENT or serious and _forgivable(last.reason)):
        return waiting or last, None
    event = _event(session, event_id, reason, at, None, meta)
    if not serious:
        return waiting or last, event
    if waiting is None:  # let back in before the page could tell: lock it again
        waiting = SessionLock(id=event_id, locked_at=now, mode=mode_of(session))
        session.locks.append(waiting)
        session.lock_id = waiting.id
        session.lock_count = (session.lock_count or 0) + 1
    waiting.reason, waiting.event_id = reason, event_id
    waiting.viewport_before, waiting.viewport_after = before, after
    waiting.grace_until = None
    log_entry(session, "lock_reason", at=now, reason=reason, before=before, after=after)
    return waiting, event


# --------------------------------------------------------------------------- a brief exit

def _missing_width(view: dict) -> float:
    """How much narrower than the screen the page is (engine/leave-watch.js, missingWidth)."""
    return max(0.0, 1 - (view["width"] / view["height"])
               / (view["screen_width"] / view["screen_height"]))


def passes_check(view: dict | None, start: dict | None, overlay: float) -> bool:
    """The check from before the start, on what the page measured as it came back: fullscreen,
    as wide as the screen and as it was at the start, with nothing over it. The page measures,
    so a tampered one can lie here; the size at the start is the server's copy."""
    limits = lock_settings()
    if view is None or view.get("fullscreen") is not True or overlay >= limits["overlay_share"]:
        return False
    if not all(view.get(key) for key in VIEWPORT_FIELDS):
        return False
    if _missing_width(view) > limits["screen_tolerance"]:
        return False
    if start and all(start.get(key) for key in VIEWPORT_FIELDS):
        shape = 1 - (view["width"] / view["height"]) / (start["width"] / start["height"])
        width = 1 - view["width"] * view["zoom"] / (start["width"] * start["zoom"])
        # Both, as in the page: zooming changes the one, a menu bar the other.
        if min(shape, width) > limits["shrink_tolerance"]:
            return False
    return True


def come_back(session: ExamSession, view: dict | None, overlay: float,
              now: datetime | None = None) -> bool:
    """The page is back and says how it looks. True if that was a brief exit, now forgiven: the
    candidate goes on to ``/start``, which restarts the clock. False if it's too late, or was
    never one: the lock waits for a reviewer. A page that doesn't pass the check may try again
    until its time is up."""
    now = now or utcnow()
    lock = current_lock(session)
    if lock is None or not in_grace(session, now):
        return False
    if not passes_check(view, session.start_view or lock.viewport_before, overlay):
        raise LockError("check_not_passed", "Go back to fullscreen, with nothing open beside or "
                                            "over the exam.")
    settle_lock(session, "forgiven", None, now)
    lock.away_seconds = round((now - lock.locked_at).total_seconds(), 1)
    lock.return_view = view
    event = next((e for e in session.events if e.id == lock.event_id), None)
    if event is not None:  # it costs what a brief exit costs, not what the reason would
        event.type, event.severity = BRIEF_EXIT, rule_for(BRIEF_EXIT)["severity"]
        event.duration_ms = int((now - event.started_at).total_seconds() * 1000)
        event.meta = {**(event.meta or {}), "reason": lock.reason, "away_s": lock.away_seconds}
    session.lock_count = max((session.lock_count or 0) - 1, 0)
    session.brief_exits = (session.brief_exits or 0) + 1
    session.last_seen_at = now
    log_entry(session, "brief_exit", at=now, reason=lock.reason, away_seconds=lock.away_seconds)
    return True


def end_grace(session: ExamSession, now: datetime | None = None) -> bool:
    """True, once, when a brief exit has lasted too long: from now on it waits for a reviewer."""
    lock = current_lock(session)
    if lock is None or lock.grace_until is None or in_grace(session, now):
        return False
    lock.grace_until = None
    return True


# --------------------------------------------------------------------------- a reviewer's decision

def unlock(session: ExamSession, admin_email: str, note: str | None = None,
           outage: bool = False) -> SessionLock:
    """A reviewer lets the candidate back in. The clock stays stopped until they pass the check.
    ``outage``: together with others, after what looks like a network outage."""
    if session.status != "live" or session.lock_id is None:
        raise LockError("not_locked", "This exam isn’t locked any more.")
    now = utcnow()
    lock = settle_lock(session, "unlocked", admin_email, now)
    if lock is not None:
        lock.note, lock.outage = note, outage
    session.last_seen_at = now  # they have a few minutes to come back
    log_entry(session, "unlocked", actor=admin_email, at=now, note=note,
              score=session.integrity_score, **({"outage": True} if outage else {}))
    return lock


def back_in_exam(session: ExamSession, at: datetime) -> None:
    """The candidate passed the check after an unlock or a brief exit: note it on the lock."""
    last = session.locks[-1] if session.locks else None
    if last is not None and last.decision in ("unlocked", "forgiven") and last.resumed_at is None:
        last.resumed_at = at
        if last.away_seconds is None:
            last.away_seconds = round((at - last.locked_at).total_seconds(), 1)


# --------------------------------------------------------------------------- a network outage

def waiting_sessions(now: datetime | None = None) -> list[ExamSession]:
    """The locked exams a reviewer has to settle, the longest wait first."""
    return list(db.session.scalars(
        select(ExamSession).join(SessionLock, SessionLock.id == ExamSession.lock_id)
        .where(ExamSession.status == "live", _waiting(now or utcnow()))
        .order_by(SessionLock.locked_at, ExamSession.id)))


def _waiting(now: datetime):
    return or_(SessionLock.grace_until.is_(None), SessionLock.grace_until < now)


def _bursts(times: list[datetime], at_least: int, window: timedelta) -> list[tuple[int, int]]:
    """(first, last) indexes of every run in which ``at_least`` of the sorted times fall within
    the window. Runs that share a time are one."""
    out: list[tuple[int, int]] = []
    for i in range(len(times) - at_least + 1):
        j = i + at_least - 1
        if times[j] - times[i] <= window:
            if out and i <= out[-1][1]:
                out[-1] = (out[-1][0], j)
            else:
                out.append((i, j))
    return out


def outages(waiting: list[ExamSession]) -> list[dict]:
    """Drives in which many exams locked at once because the page went quiet or was reloaded:
    probably the network, not the candidates. Settled ones count towards how many it was; only
    ``waiting`` ones can still be unlocked."""
    limits = outage_settings()
    window = timedelta(seconds=limits["outage_window_seconds"])
    held = {}  # {drive: {lock id: session}}
    for session in waiting:
        lock = current_lock(session)
        if session.exam_id is not None and lock is not None and lock.reason in OUTAGE_REASONS:
            held.setdefault(session.exam_id, {})[lock.id] = session
    out = []
    for exam_id, sessions in held.items():
        since = min(current_lock(s).locked_at for s in sessions.values()) - window
        rows = db.session.execute(
            select(SessionLock.id, SessionLock.session_id, SessionLock.locked_at)
            .join(ExamSession, SessionLock.session_id == ExamSession.id)
            .where(ExamSession.exam_id == exam_id, SessionLock.reason.in_(OUTAGE_REASONS),
                   func.coalesce(SessionLock.mode, STRICT) != FLAG_ONLY,
                   SessionLock.locked_at >= since)
            .order_by(SessionLock.locked_at)).all()
        rows = list({row.session_id: row for row in rows}.values())  # one each: the latest
        rows.sort(key=lambda row: row.locked_at)
        for first, last in _bursts([r.locked_at for r in rows], limits["outage_min_sessions"],
                                   window):
            group = rows[first:last + 1]
            still = [row.id for row in group if row.id in sessions]
            if still:
                out.append({"exam_id": exam_id, "exam_name": sessions[still[0]].exam_name,
                            "sessions": len(group), "locks": still,
                            "first_at": iso(group[0].locked_at),
                            "last_at": iso(group[-1].locked_at),
                            "within_window": group[-1].locked_at - group[0].locked_at <= window,
                            "window_s": limits["outage_window_seconds"]})
    return sorted(out, key=lambda x: x["first_at"])


# --------------------------------------------------------------------------- what pages see

def candidate_view(session: ExamSession) -> dict:
    """What the locked screen polls. The reason is what they did, never a score. ``brief``: it
    can still be forgiven, if the page passes the check now."""
    lock = current_lock(session)
    view = {"status": session.status, "locked": lock is not None,
            "resuming": (session.status == "live" and lock is None
                         and session.paused_since is not None),
            "reason": lock.reason if lock else None}
    return {**view, "brief": True} if in_grace(session) else view


def lock_summary(session: ExamSession) -> dict | None:
    """The lock that waits for a reviewer, or None."""
    lock = current_lock(session)
    if lock is None or in_grace(session):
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
            # A brief exit's details are this lock's own: the reason, and the time away.
            "detail": "" if shown.get("type") == BRIEF_EXIT else shown.get("detail", ""),
            "question": shown.get("question"),
            "viewport_before": lock.viewport_before, "viewport_after": lock.viewport_after,
            "decision": lock.decision, "decided_at": iso(lock.decided_at),
            "decided_by": lock.decided_by, "note": lock.note, "resumed_at": iso(lock.resumed_at),
            "mode": lock.mode or STRICT, "mode_label": MODE_LABELS[lock.mode or STRICT],
            "away_seconds": lock.away_seconds, "outage": bool(lock.outage),
            "settled": settled_text(lock, brief=lock.id == session.lock_id and in_grace(session)),
        })
    return out


def settled_text(lock: SessionLock, brief: bool = False) -> str:
    """How a lock was settled and by whom, without a full stop: the pages and the PDF add when."""
    by = f" by {lock.decided_by}" if lock.decided_by else ""
    match lock.decision:
        case "unlocked":
            return f"Unlocked{by}{' after a possible network outage' if lock.outage else ''}"
        case "ended":
            return f"Exam ended{by}"
        case "forgiven":
            return "Forgiven automatically as a brief exit"
        case "flagged":
            return "Recorded only, so the exam went on"
    return "Not waiting for you yet: it can still be a brief exit" if brief \
        else "Waiting for a decision"


def locked_count() -> int:
    """How many wait for a reviewer."""
    return db.session.scalar(
        select(func.count()).select_from(ExamSession)
        .join(SessionLock, SessionLock.id == ExamSession.lock_id)
        .where(ExamSession.status == "live", _waiting(utcnow()))) or 0


def announce_waiting(session: ExamSession) -> None:
    """Tell the reviewers that an exam waits for them, if it does: not a brief exit so far, nor
    one that was only recorded."""
    lock = current_lock(session)
    if lock is not None and not in_grace(session):
        announce("locked", session, lock.reason)


def announce(kind: str, session: ExamSession, reason: str | None = None) -> None:
    """Tell every reviewer's page: an exam locked (toast and count), or one was settled."""
    payload = {"kind": kind, "session_id": session.id, "waiting": locked_count(),
               "candidate_name": session.candidate_name,
               "label": (rule_for(reason or "") or {}).get("label")}
    try:
        socketio.emit("lock", payload, namespace="/admin")
    except Exception:  # never let a socket hiccup fail the request
        log.exception("socket emit failed")
