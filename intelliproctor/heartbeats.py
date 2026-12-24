"""Noticing an exam page that has gone quiet.

The page sends a heartbeat every ``heartbeat.interval_ms`` (rules.json). When none has arrived
for ``heartbeat.flag_after_ms`` during the exam, the exam locks with "Lost contact with the exam
page" (exam_lock.py). In a drive that only records, the event opens instead, and the next
heartbeat closes it with how long it lasted. It costs no points, because a dropped connection
isn't misconduct, but a person should look: a blocked connection also hides everything else the
page would have reported.

The server was asleep or restarting for part of a gap? Only the time since it started counts.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta

from flask import Flask, current_app
from sqlalchemy import or_, select

from . import exam_lock
from .extensions import db
from .models import Event, ExamSession, SessionLock, new_uuid, utcnow
from .rules import heartbeat_settings
from .services import notify_admins, score_session, session_guard

log = logging.getLogger(__name__)

GAP = exam_lock.SILENT
CHECK_SECONDS = 10
WATCHING_SINCE = "heartbeats_watched_since"  # in app.extensions


def _quiet_since(session: ExamSession) -> datetime:
    heard = session.last_heartbeat_at or session.started_at
    return max(heard, session.started_at, current_app.extensions[WATCHING_SINCE])


def _limit() -> timedelta:
    return timedelta(milliseconds=heartbeat_settings()["flag_after_ms"])


def _open_gap(session: ExamSession) -> Event | None:
    return next((e for e in reversed(session.events) if e.type == GAP and e.ongoing), None)


def _running(session: ExamSession) -> bool:
    return (session.status == "live" and session.started_at is not None
            and session.paused_since is None)


def _lost(session: ExamSession, now: datetime) -> Event:
    """Lock the exam from now. The clock ran while the page was quiet: cutting the connection
    mustn't be a way to get more time."""
    _, event = exam_lock.lock_exam(session, new_uuid(), GAP, at=now, began=_quiet_since(session))
    event.ongoing = session.lock_id is None  # only recorded: it lasts until the page is back
    return event


def heard_from(session: ExamSession, now: datetime | None = None) -> Event | None:
    """A heartbeat arrived. Returns the gap it ended, if it ended one. The gap may be one that
    the watcher hadn't got to, and then it can have locked the exam."""
    now = now or utcnow()
    gap = None
    if _running(session):
        gap = _open_gap(session)
        if gap is None and now - _quiet_since(session) > _limit():
            gap = _lost(session, now)
        if gap is not None:
            gap.duration_ms = int((now - gap.started_at).total_seconds() * 1000)
            gap.ongoing = False
    session.last_heartbeat_at = now
    return gap


def lock_quiet_sessions(now: datetime | None = None) -> int:
    """Lock every running exam that has gone quiet, or record it. Returns how many."""
    now = now or utcnow()
    cutoff = now - _limit()
    quiet = db.session.scalars(select(ExamSession.id).where(
        ExamSession.status == "live", ExamSession.started_at < cutoff,
        ExamSession.paused_since.is_(None),
        or_(ExamSession.last_heartbeat_at.is_(None), ExamSession.last_heartbeat_at < cutoff),
    )).all()
    db.session.rollback()  # each one is read again under its own lock
    found = 0
    for session_id in quiet:
        with session_guard(session_id):
            session = db.session.get(ExamSession, session_id, with_for_update=True)
            if session is None or not _running(session) or _open_gap(session) is not None \
                    or now - _quiet_since(session) <= _limit():
                db.session.rollback()
                continue
            event = _lost(session, now)
            result = score_session(session)
            db.session.commit()
            notify_admins(session, event, result)
            exam_lock.announce_waiting(session)
            found += 1
    return found


def ask_about_long_exits(now: datetime | None = None) -> int:
    """A brief exit that has lasted too long waits for a reviewer. The candidate's page usually
    says so first; this is for one that was closed."""
    now = now or utcnow()
    over = db.session.scalars(
        select(ExamSession.id).join(SessionLock, SessionLock.id == ExamSession.lock_id)
        .where(ExamSession.status == "live", SessionLock.grace_until < now)).all()
    db.session.rollback()
    asked = 0
    for session_id in over:
        with session_guard(session_id):
            session = db.session.get(ExamSession, session_id, with_for_update=True)
            if session is None or not exam_lock.end_grace(session, now):
                db.session.rollback()
                continue
            db.session.commit()
            notify_admins(session)
            exam_lock.announce_waiting(session)
            asked += 1
    return asked


def start_watcher(app: Flask) -> threading.Thread:
    """Started from start_background_jobs() only."""

    def run():
        while True:
            time.sleep(CHECK_SECONDS)
            with app.app_context():
                try:
                    lock_quiet_sessions()
                    ask_about_long_exits()
                except Exception:
                    log.exception("heartbeat check failed")
                finally:
                    db.session.remove()

    thread = threading.Thread(target=run, name="heartbeat-watcher", daemon=True)
    thread.start()
    return thread
