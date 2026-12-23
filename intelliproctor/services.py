"""Session lifecycle helpers shared by the candidate API, admin views, CLI and PDF."""

from __future__ import annotations

import io
import logging
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta

from flask import current_app, g
from itsdangerous import BadSignature, URLSafeTimedSerializer
from PIL import Image, UnidentifiedImageError
from sqlalchemy import func, select

from . import access as access_rules
from . import event_text
from .audit import log_entry
from .exams import grade_session, paper_questions, result_summary
from .extensions import db, socketio
from .identity import identity_keys, identity_state, purge_identity
from .models import VERDICTS, Event, ExamSession, SessionLock, iso, utcnow
from .outcome import DEFAULT_MIN_INTEGRITY, session_outcome
from .rules import load_rules
from .scoring import ScoreResult, compute_score
from .storage import StorageError

log = logging.getLogger(__name__)

TOKEN_SALT = "intelliproctor.candidate-session"  # noqa: S105 (namespace, not a secret)
TOKEN_MAX_AGE = 12 * 3600
# Answers still count this long after the deadline (a slow network, a last click).
ANSWER_GRACE = timedelta(seconds=120)
JPEG_MAGIC = b"\xff\xd8\xff"
MAX_SNAPSHOT_SIDE = 1280


# --------------------------------------------------------------------------- tokens

def _serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt=TOKEN_SALT)


def make_session_token(session_id: str) -> str:
    return _serializer().dumps(session_id)


def read_session_token(token: str) -> str | None:
    try:
        value = _serializer().loads(token, max_age=TOKEN_MAX_AGE)
    except BadSignature:
        return None
    return value if isinstance(value, str) else None


# --------------------------------------------------------------------------- one at a time

# A candidate's page can send an event, a heartbeat and an identity check at the same moment, a
# reviewer can unlock it, and the heartbeat watcher can flag it; each reads the session's state
# and changes it. Without this, two requests that both read "warned once" would both show and
# log the final warning. So they run one at a time per session: a lock in this process (the app
# runs as one, and it covers SQLite), and the session's row locked until commit (Postgres,
# should there ever be more processes; see api.authed_session).
_SESSION_LOCKS = [threading.Lock() for _ in range(256)]


@contextmanager
def session_guard(session_id: str):
    with _SESSION_LOCKS[hash(session_id) % len(_SESSION_LOCKS)]:
        g.serialized_session = session_id
        try:
            yield
        finally:
            g.pop("serialized_session", None)


# --------------------------------------------------------------------------- scoring

def score_session(session: ExamSession) -> ScoreResult:
    """Compute and cache the score. Every caller (UI, socket, PDF) goes through here."""
    result = compute_score(session.events, load_rules(), override=session.verdict_override)
    session.integrity_score = result.score
    session.final_verdict = result.verdict
    session.review_reasons = _review_reasons(session, result) or None
    return result


def _review_reasons(session: ExamSession, result: ScoreResult) -> list[str]:
    """Why a person should look at this session whatever its score, as clauses."""
    def times(n: int) -> str:
        return "once" if n == 1 else f"{n} times"

    reasons = []
    if session.lock_count:
        reasons.append(f"the exam was locked {times(session.lock_count)}")
    if session.brief_exits:
        reasons.append(f"the candidate left the exam briefly {times(session.brief_exits)}")
    if session.flagged_exits:
        reasons.append("something that locks an exam elsewhere was recorded "
                       f"{times(session.flagged_exits)}")
    return reasons + [f"“{label}” was recorded" for label in result.to_review]


# --------------------------------------------------------------------------- serialisers

def session_summary(session: ExamSession, result: ScoreResult | None = None,
                    access: dict | None = None) -> dict:
    """``access`` is the session's entry from access.summaries(), when a whole list is read."""
    from .exam_lock import lock_summary  # these build on this module
    from .ladder import auto_end_threshold
    from .results import email_summary

    access = access or access_rules.summary(session)
    result = result or score_session(session)
    return {
        "id": session.id,
        "candidate_name": session.candidate_name,
        "candidate_id": session.candidate_id,
        "exam_code": session.exam_code,
        "exam_name": session.exam_name,
        "track_name": session.track_name,
        "status": session.status,
        "phase": phase_of(session),
        "created_at": iso(session.created_at),
        "started_at": iso(session.started_at),
        "ended_at": iso(session.ended_at),
        "last_seen_at": iso(session.last_seen_at),
        "integrity_score": result.score,
        # The drive's line for Eligible, as the session started with it (pages colour below it).
        "min_integrity": int((session.policy or {}).get("eligibility_min_integrity",
                                                         DEFAULT_MIN_INTEGRITY)),
        "verdict": result.verdict,
        "computed_verdict": result.computed_verdict,
        "verdict_override": session.verdict_override,
        "end_reason": session.end_reason,
        "locked": lock_summary(session),
        "lock_count": session.lock_count or 0,
        "brief_exits": session.brief_exits or 0,
        "flagged_exits": session.flagged_exits or 0,
        "warning_level": session.warning_level or 0,
        "resume_count": session.resume_count or 0,
        "auto_end_below": auto_end_threshold(session),
        "resume_pending": any(r.status == "pending" for r in session.resume_requests),
        "result": result_summary(session),
        "identity": dict(zip(("state", "issues"), identity_state(session), strict=True)),
        **session_outcome(session).to_dict(),
        "email": email_summary(session, past=access["state"] == "past"),
        "access": access,
        "event_count": len(session.events),
        "severity_counts": {
            level: sum(1 for e in session.events if e.severity == level)
            for level in ("high", "medium", "low")
        },
    }


STATUS_LABELS = {"completed": "Submitted", "auto_ended": "Ended automatically"}
END_REASON_LABELS = {"admin": "Ended by a reviewer", "connection_lost": "Connection lost",
                     "id_rejected": "Ended: ID rejected"}


def status_label(session: ExamSession, live: str = "Live") -> str:
    """How a session ended, in the same words on the pages, in the PDF and in the CSV."""
    if session.status == "live":
        return live
    return (STATUS_LABELS.get(session.status) or END_REASON_LABELS.get(session.end_reason or "")
            or "Ended early")


def phase_of(session: ExamSession) -> str:
    from .exam_lock import in_grace  # it builds on this module

    if session.status != "live":
        return session.status
    if session.lock_id is not None:
        return "away" if in_grace(session) else "locked"
    if session.paused_since is not None:
        return "resuming"  # let back in; redoing the check before the exam
    return "exam" if session.started_at else "setup"


def event_dict(event: Event) -> dict:
    from .question_clock import number_at  # it builds on this module

    rule = load_rules()["rules"].get(event.type, {})
    return {
        "id": event.id,
        "session_id": event.session_id,
        "type": event.type,
        "label": rule.get("label", event.type),
        "severity": event.severity,
        "started_at": iso(event.started_at),
        "duration_ms": event.duration_ms,
        "ongoing": event.ongoing,
        "confidence": event.confidence,
        "has_snapshot": bool(event.snapshot_url),
        "snapshot_url": f"/admin/snapshots/{event.id}" if event.snapshot_url else None,
        "meta": event.meta or {},
        "detail": event_text.detail(event),
        "question": number_at(event.session, event.started_at),
    }


# --------------------------------------------------------------------------- realtime

def notify_admins(session: ExamSession, event: Event | None = None,
                  result: ScoreResult | None = None) -> None:
    """Push a live update to every authenticated admin socket."""
    payload = {"session": session_summary(session, result)}
    if event is not None:
        payload["event"] = event_dict(event)
    try:
        socketio.emit("session:update", payload, namespace="/admin")
    except Exception:  # never let a socket hiccup fail the candidate's request
        log.exception("socket emit failed")


def announce_duplicate(session: ExamSession) -> None:
    """Alert every reviewer's page: someone tried to check in as a candidate in the exam."""
    try:
        socketio.emit("access", {"kind": "duplicate", "session_id": session.id,
                                 "candidate_name": session.candidate_name,
                                 "candidate_id": session.candidate_id}, namespace="/admin")
    except Exception:
        log.exception("socket emit failed")


# --------------------------------------------------------------------------- lifecycle

def paused_time(session: ExamSession, at: datetime | None = None) -> timedelta:
    """Time the exam was stopped and then resumed: it doesn't count against the candidate."""
    paused = timedelta(seconds=session.paused_seconds or 0)
    if session.paused_since is not None:
        paused += max((at or utcnow()) - session.paused_since, timedelta(0))
    return paused


def session_deadline(session: ExamSession, at: datetime | None = None) -> datetime | None:
    if session.started_at is None:
        return None
    return (session.started_at + timedelta(minutes=session.duration_min)
            + paused_time(session, at))


def answers_open(session: ExamSession, at: datetime | None = None) -> bool:
    """Can the candidate still change answers? Until the deadline, plus a short grace."""
    at = at or utcnow()
    deadline = session_deadline(session, at)
    return (session.status == "live" and session.paused_since is None and deadline is not None
            and at <= deadline + ANSWER_GRACE)


def close_open_events(session: ExamSession, at: datetime) -> None:
    for event in session.events:
        if event.ongoing:
            elapsed = int((at - event.started_at).total_seconds() * 1000)
            event.duration_ms = max(event.duration_ms, min(max(elapsed, 0), 6 * 3600 * 1000))
            event.ongoing = False


def settle_lock(session: ExamSession, decision: str, by: str | None,
                at: datetime) -> SessionLock | None:
    """Close the current lock with one of LOCK_DECISIONS. None if the exam isn't locked."""
    lock = next((x for x in session.locks if x.id == session.lock_id), None)
    session.lock_id = None
    if lock is not None:
        lock.decision, lock.decided_at, lock.decided_by = decision, at, by
        lock.grace_until = None
    return lock


def end_session(session: ExamSession, status: str, at: datetime | None = None,
                reason: str | None = None, by: str | None = None) -> ScoreResult:
    """Close the session, mark its answers and score it. ``reason`` is one of END_REASONS and
    ``by`` the reviewer who ended it, if one did."""
    from . import answer_patterns  # it builds on this module

    at = at or utcnow()
    close_open_events(session, at)
    if session.lock_id is not None:
        settle_lock(session, "ended", by, at)
    session.status = status
    session.end_reason = reason
    session.ended_at = session.ended_at or at
    result = grade_session(session)
    answer_patterns.note(session, paper_questions(session), result)
    return score_session(session)


def sweep_stale_sessions() -> list[ExamSession]:
    """Mark live sessions that stopped sending heartbeats as terminated. Not locked ones:
    closing the page mustn't be a way out of a lock, so they wait for a reviewer."""
    minutes = current_app.config["STALE_SESSION_MINUTES"]
    cutoff = utcnow() - timedelta(minutes=minutes)
    stale = db.session.scalars(
        select(ExamSession).where(ExamSession.status == "live", ExamSession.lock_id.is_(None),
                                  ExamSession.last_seen_at < cutoff)
    ).all()
    for session in stale:
        end_session(session, "terminated", at=session.last_seen_at, reason="connection_lost")
        log_entry(session, "connection_lost", at=session.last_seen_at,
                  score=session.integrity_score)
    if stale:
        db.session.commit()
        for session in stale:
            notify_admins(session)
    return stale


def delete_session(session: ExamSession) -> int:
    keys = [e.snapshot_url for e in session.events if e.snapshot_url] + identity_keys(session)
    removed = current_app.extensions["snapshot_storage"].delete_many(keys) if keys else 0
    access_rules.forget_session(session)
    db.session.delete(session)
    db.session.commit()
    return removed


def cleanup_snapshots(days: int | None = None, dry_run: bool = False) -> int:
    """Delete evidence snapshots and face data (check-in references, check-in, ID card and
    roster photos) older than the retention window, and the ID check's photos on their own,
    shorter clock (ID_RETENTION_DAYS after the result is released). Returns how many items
    that was."""
    from .id_verification import purge_id_photos

    days = current_app.config["RETENTION_DAYS"] if days is None else days
    cutoff = utcnow() - timedelta(days=days)
    events = db.session.scalars(
        select(Event).where(Event.snapshot_url.is_not(None), Event.started_at < cutoff)
    ).all()
    faces = purge_identity(cutoff, dry_run=dry_run) + purge_id_photos(dry_run=dry_run)
    if faces and not dry_run:
        db.session.commit()
        log.info("retention: deleted %d face data items older than %d days", faces, days)
    if dry_run or not events:
        return len(events) + faces
    storage = current_app.extensions["snapshot_storage"]
    storage.delete_many([e.snapshot_url for e in events])
    for event in events:
        event.snapshot_url = None
        event.meta = {**(event.meta or {}), "snapshot_purged": True}
    db.session.commit()
    log.info("retention: purged %d snapshots older than %d days", len(events), days)
    return len(events) + faces


def session_counts() -> dict:
    """Totals for the filter bar: every verdict (zero-filled), live sessions and all."""
    rows = db.session.execute(
        select(ExamSession.final_verdict, func.count()).group_by(ExamSession.final_verdict)
    ).all()
    counts = dict.fromkeys(VERDICTS, 0)
    counts.update({verdict: n for verdict, n in rows if verdict in counts})
    counts["live"] = db.session.scalar(
        select(func.count()).select_from(ExamSession).where(ExamSession.status == "live")
    ) or 0
    counts["all"] = db.session.scalar(select(func.count()).select_from(ExamSession)) or 0
    return counts


# --------------------------------------------------------------------------- snapshots

class SnapshotError(ValueError):
    pass


def clean_snapshot(data: bytes, max_bytes: int) -> bytes:
    """Validate an uploaded JPEG and re-encode it (drops metadata and any payload)."""
    if not data:
        raise SnapshotError("empty upload")
    if len(data) > max_bytes:
        raise SnapshotError("snapshot too large")
    if not data.startswith(JPEG_MAGIC):
        raise SnapshotError("not a JPEG")
    try:
        with Image.open(io.BytesIO(data)) as probe:
            if probe.format != "JPEG":
                raise SnapshotError("not a JPEG")
            probe.verify()
        with Image.open(io.BytesIO(data)) as img:
            if img.width < 16 or img.height < 16 or img.width * img.height > 4096 * 4096:
                raise SnapshotError("unreasonable image size")
            img = img.convert("RGB")
            img.thumbnail((MAX_SNAPSHOT_SIDE, MAX_SNAPSHOT_SIDE))
            out = io.BytesIO()
            img.save(out, "JPEG", quality=80, optimize=True)
            return out.getvalue()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as exc:
        raise SnapshotError("corrupt image") from exc


def store_snapshot(event: Event, data: bytes) -> None:
    from .storage import snapshot_key

    key = snapshot_key(event.session_id, event.id)
    try:
        current_app.extensions["snapshot_storage"].save(key, data)
    except StorageError:
        log.exception("snapshot upload failed")
        raise
    event.snapshot_url = key
