"""Noticing an exam page that has gone quiet.

The page sends a heartbeat every ``heartbeat.interval_ms`` (rules.json). When none has arrived
for ``heartbeat.flag_after_ms`` during the exam, "Lost contact with the exam page" opens on the
session and the reviewers see it; the next heartbeat closes it with how long it lasted. It costs
no points, because a dropped connection isn't misconduct, but a person should look: a blocked
connection also hides everything else the page would have reported.

The server was asleep or restarting for part of a gap? Only the time since it started counts.
"""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timedelta

from flask import Flask, current_app
from sqlalchemy import or_, select

from .extensions import db
from .models import Event, ExamSession, new_uuid, utcnow
from .rules import heartbeat_settings, rule_for
from .services import notify_admins, score_session, session_guard

log = logging.getLogger(__name__)

GAP = "heartbeat_gap"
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


def _flag(session: ExamSession, now: datetime) -> Event:
    since = _quiet_since(session)
    event = Event(id=new_uuid(), type=GAP, severity=rule_for(GAP)["severity"], started_at=since,
                  duration_ms=int((now - since).total_seconds() * 1000), ongoing=True)
    session.events.append(event)
    return event


def heard_from(session: ExamSession, now: datetime | None = None) -> Event | None:
    """A heartbeat arrived. Returns the gap it ended, if it ended one."""
    now = now or utcnow()
    gap = None
    if _running(session):
        gap = _open_gap(session)
        if gap is None and now - _quiet_since(session) > _limit():
            gap = _flag(session, now)  # the watcher hadn't got to it
        if gap is not None:
            gap.duration_ms = int((now - gap.started_at).total_seconds() * 1000)
            gap.ongoing = False
    session.last_heartbeat_at = now
    return gap


def flag_quiet_sessions(now: datetime | None = None) -> int:
    """Open the event on every running exam that has gone quiet. Returns how many."""
    now = now or utcnow()
    cutoff = now - _limit()
    quiet = db.session.scalars(select(ExamSession.id).where(
        ExamSession.status == "live", ExamSession.started_at < cutoff,
        ExamSession.paused_since.is_(None),
        or_(ExamSession.last_heartbeat_at.is_(None), ExamSession.last_heartbeat_at < cutoff),
    )).all()
    db.session.rollback()  # each one is read again under its own lock
    flagged = 0
    for session_id in quiet:
        with session_guard(session_id):
            session = db.session.get(ExamSession, session_id, with_for_update=True)
            if session is None or not _running(session) or _open_gap(session) is not None \
                    or now - _quiet_since(session) <= _limit():
                db.session.rollback()
                continue
            event = _flag(session, now)
            result = score_session(session)
            db.session.commit()
            notify_admins(session, event, result)
            flagged += 1
    return flagged


def start_watcher(app: Flask) -> threading.Thread:
    """Started from start_background_jobs() only."""

    def run():
        while True:
            time.sleep(CHECK_SECONDS)
            with app.app_context():
                try:
                    flag_quiet_sessions()
                except Exception:
                    log.exception("heartbeat check failed")
                finally:
                    db.session.remove()

    thread = threading.Thread(target=run, name="heartbeat-watcher", daemon=True)
    thread.start()
    return thread
