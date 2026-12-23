"""Candidate-facing JSON API.

The browser does all detection locally and sends only events and JPEG snapshots.
Every call after session creation carries a signed per-session bearer token, so the
API uses no cookies and is exempt from CSRF.
"""

from __future__ import annotations

import functools
import json
import re
import uuid
from datetime import timedelta

from flask import Blueprint, abort, current_app, g, jsonify, make_response, request

from . import (
    access,
    ai_browsers,
    exam_lock,
    heartbeats,
    id_verification,
    question_clock,
    section_clock,
    text_version,
)
from .audit import CANDIDATE, SYSTEM, log_entry
from .candidate_list import listed
from .exams import (
    ExamError,
    assign_track,
    candidate_paper,
    find_exam,
    normalize_answers,
    paper_item,
    policy_of,
    previous_track,
    question_content,
)
from .extensions import client_ip, csrf, db, limiter
from .identity import (
    IdentityError,
    attempts_left,
    enroll,
    judge_liveness,
    record_check,
    store_photo,
)
from .ladder import apply_ladder, in_exam, rearm_final_warning
from .mail import queue_receipt
from .models import Event, ExamSession, Question, candidate_key, iso, new_uuid, utcnow
from .resume import REASON_MAX, ResumeError, announce, candidate_view, request_resume
from .rules import load_rules, public_rules
from .services import (
    SnapshotError,
    announce_duplicate,
    answers_open,
    clean_snapshot,
    end_session,
    make_session_token,
    notify_admins,
    read_session_token,
    score_session,
    session_deadline,
    session_guard,
    store_snapshot,
    sweep_stale_sessions,
)
from .storage import StorageError
from .tracks import active_questions, offered_tracks
from .validation import clean_email, mask_email

bp = Blueprint("api", __name__, url_prefix="/api")
csrf.exempt(bp)

MAX_EVENT_MS = 6 * 3600 * 1000
CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")

LOCKED = "Your exam is locked. Someone running it has to unlock it before you can go on."


def one_at_a_time(view):
    """For views that move the warning ladder or the exam lock (services.session_guard)."""
    @functools.wraps(view)
    def wrapper(session_id: str, *args, **kwargs):
        with session_guard(session_id):
            return view(session_id, *args, **kwargs)
    return wrapper


def _session_key() -> str:
    return (request.view_args or {}).get("session_id") or client_ip()


def fail(http_status: int, error: str, message: str | None = None, **extra):
    body = {"error": error, "message": message or error.replace("_", " ")}
    body.update(extra)
    abort(make_response(jsonify(body), http_status))


def json_body() -> dict:
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        fail(400, "invalid_json", "Expected a JSON object.")
    return data


def clean_text(value, field: str, max_len: int, required: bool = True) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        fail(400, "invalid_field", f"{field} must be text.", field=field)
    value = CONTROL_CHARS.sub("", value).strip()
    if required and not value:
        fail(400, "missing_field", f"{field} is required.", field=field)
    if len(value) > max_len:
        fail(400, "invalid_field", f"{field} is too long.", field=field)
    return value


def small_dict(value, field: str, max_chars: int = 2000) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict):
        fail(400, "invalid_field", f"{field} must be an object.", field=field)
    try:
        encoded = json.dumps(value)
    except (TypeError, ValueError):
        fail(400, "invalid_field", f"{field} is not serialisable.", field=field)
    if len(encoded) > max_chars:
        fail(400, "invalid_field", f"{field} is too large.", field=field)
    return value


def number(value, field: str, lo: float, hi: float, required: bool = True) -> float | None:
    if value is None and not required:
        return None
    if isinstance(value, bool) or not isinstance(value, int | float):
        fail(400, "invalid_field", f"{field} must be a number.", field=field)
    if not lo <= value <= hi:
        fail(400, "invalid_field", f"{field} is out of range.", field=field)
    return float(value)


def authed_session(session_id: str, allow_closed: bool = False,
                   allow_locked: bool = False) -> ExamSession:
    """The session this request's token is for. A locked exam refuses everything except the
    few calls that say otherwise: asking about the lock, and sending evidence."""
    header = request.headers.get("Authorization", "")
    token = header[7:].strip() if header.startswith("Bearer ") else ""
    token_session = read_session_token(token) if token else None
    if not token_session:
        fail(401, "invalid_token", "Missing or expired session token.")
    if token_session != session_id:
        fail(403, "wrong_session", "Token does not match this session.")
    # Inside one_at_a_time, load it fresh and hold its row until the request commits.
    lock = g.get("serialized_session") == session_id
    session = db.session.get(ExamSession, session_id, with_for_update=lock)
    if session is None:
        fail(404, "session_not_found")
    if session.status != "live" and not allow_closed:
        fail(409, "session_closed", "This session has ended.", status=session.status)
    if session.lock_id is not None and not allow_locked:
        fail(409, "exam_locked", LOCKED)
    session.last_seen_at = utcnow()
    return session


# --------------------------------------------------------------------------- rules

@bp.get("/rules")
def rules():
    resp = make_response(jsonify(public_rules()))
    resp.headers["Cache-Control"] = "no-cache"
    resp.add_etag()
    return resp.make_conditional(request)


# --------------------------------------------------------------------------- sessions

def _open_exam(code: str):
    exam = find_exam(code)
    if exam is None:
        fail(404, "unknown_exam_code", "That exam code isn't recognised. Check it and try again.",
             field="exam_code")
    if not exam.active or not offered_tracks(exam):
        fail(409, "exam_closed", "This exam isn't open for check-in. Check the code with "
             "whoever runs your exam.", field="exam_code")
    return exam


def _not_listed():
    fail(403, "not_listed", "Your candidate ID isn't on this exam's list. Check it, or ask "
         "whoever runs your exam.", field="candidate_id")


def _listed_track(exam, entry):
    """The track an ``assigned`` drive's list gives this candidate, if it's offered."""
    offered = {t.id: t for t in offered_tracks(exam)}
    if entry is None:
        _not_listed()
    if entry.track_id not in offered:
        fail(409, "no_track", "There's no track for you in this exam yet. Ask whoever runs "
             "your exam.", field="candidate_id")
    return offered[entry.track_id]


@bp.post("/checkin/lookup")
@limiter.limit("30 per minute; 300 per hour")
def checkin_lookup():
    """While the candidate types: is this ID on the drive's list, and where does their result
    go? The email is masked: enough to recognise, not to read."""
    data = json_body()
    code = clean_text(data.get("exam_code"), "exam_code", 32).upper()
    candidate_id = clean_text(data.get("candidate_id"), "candidate_id", 64)
    exam = _open_exam(code)
    entry = listed(exam, candidate_key(candidate_id))
    assigned = exam.selection_mode == "assigned"
    return jsonify({
        "listed": entry is not None,
        "email": mask_email(entry.email) if entry and entry.email else None,
        "track": entry.track.name if assigned and entry and entry.track else None,
        "assigned": assigned,
        # Said while they type, so a wrong ID is caught before the whole form is filled in.
        "roster_only": assigned or exam.roster_only,
        "on_roster": access.on_roster(exam, candidate_key(candidate_id)),
    })


@bp.post("/sessions")
# Generous on purpose: a whole exam room can share one address.
@limiter.limit("60 per minute; 600 per hour")
def create_session():
    data = json_body()
    name = clean_text(data.get("candidate_name"), "candidate_name", 120)
    candidate_id = clean_text(data.get("candidate_id"), "candidate_id", 64)
    code = clean_text(data.get("exam_code"), "exam_code", 32).upper()
    if data.get("consent") is not True:
        fail(400, "consent_required", "Please confirm the monitoring notice to continue.")
    exam = _open_exam(code)
    tracks = offered_tracks(exam)
    key = candidate_key(candidate_id)
    entry = listed(exam, key)
    if exam.roster_only and not access.on_roster(exam, key):
        _not_listed()
    assigned = _listed_track(exam, entry) if exam.selection_mode == "assigned" else None

    # Results go by email. A listed address wins and can't be changed here.
    if entry is not None and entry.email:
        email = entry.email
    else:
        email = clean_email(data.get("email"))
        if email is None:
            fail(400, "invalid_field", "Enter your email address, like name@example.com.",
                 field="email")
        confirm = data.get("email_confirm")
        if not isinstance(confirm, str) or confirm.strip().casefold() != email.casefold():
            fail(400, "invalid_field", "The two email addresses don't match.",
                 field="email_confirm")

    sweep_stale_sessions()  # a page that went away long ago doesn't hold the ID
    with access.candidate_lock(exam.code, key):
        facts = access.facts_for(exam.code, key)
        decision = facts.decision
        if decision.state != "open":
            returning = _own_live_session(facts) if decision.state == "live" else None
            if returning is not None:
                return _checked_in(returning, resumed=True)
            _refuse(facts, decision.state, name)
        session = _new_session(exam, facts, decision, name=name, candidate_id=candidate_id,
                               email=email, assigned=assigned, tracks=tracks,
                               client_info=small_dict(data.get("client_info"), "client_info"))
    notify_admins(session)
    _notify_previous(session)
    return _checked_in(session), 201


def _new_session(exam, facts, decision, *, name, candidate_id, email, assigned, tracks,
                 client_info) -> ExamSession:
    session = ExamSession(
        id=new_uuid(),
        candidate_name=name,
        candidate_id=candidate_id,
        candidate_key=facts.key,
        exam_id=exam.id,
        exam_code=exam.code,
        exam_name=exam.name,
        duration_min=exam.duration_min,
        policy=policy_of(exam),
        email=email,
        client_info=client_info,
    )
    access.number_attempt(session, facts)
    # One track per candidate per drive; with a single track there is nothing to choose.
    track = (previous_track(exam, facts.key) or assigned
             or (tracks[0] if len(tracks) == 1 else None))
    if track is not None:
        assign_track(session, exam, track)
    db.session.add(session)
    if decision.uses_grant:
        access.use_grant(facts)
    ai_browsers.note(session, request.headers)
    db.session.flush()
    score_session(session)
    db.session.commit()
    return session


def _own_live_session(facts) -> ExamSession | None:
    """The candidate's running session, when this browser still holds its token: they closed
    the tab, say, and are checking in again on the same computer."""
    header = request.headers.get("Authorization", "")
    held = read_session_token(header[7:].strip()) if header.startswith("Bearer ") else None
    if held is None or not any(s.id == held and s.status == "live" for s in facts.sessions):
        return None
    session = db.session.get(ExamSession, held)
    session.last_seen_at = utcnow()
    db.session.commit()
    return session


def _refuse(facts, state: str, typed_name: str):
    """Turn a check-in away. The reviewers see why; the candidate doesn't."""
    event = None
    if state == "live":
        live = next(s for s in reversed(facts.sessions) if s.status == "live")
        session = db.session.get(ExamSession, live.id)
        event = access.log_duplicate(session, typed_name)
        score_session(session)
    else:
        session = access.log_refused(facts)
    db.session.commit()
    if session is not None:
        notify_admins(session, event)
    if event is not None:
        announce_duplicate(session)
    status, code, message = access.REFUSALS[state]
    extra = {}
    if code == "attempt_blocked":
        extra["reference"] = access.reference(facts.code, facts.key)
    elif state == "live":
        extra["field"] = "candidate_id"
    fail(status, code, message, **extra)


def _notify_previous(session: ExamSession) -> None:
    """The attempt before this one is no longer the latest, so its row changes too."""
    previous = (db.session.get(ExamSession, session.previous_session_id)
                if session.previous_session_id else None)
    if previous is not None:
        notify_admins(previous)


def _checked_in(session: ExamSession, resumed: bool = False):
    return jsonify({
        "resumed": resumed,
        "session_id": session.id,
        "token": make_session_token(session.id),
        "exam": {"code": session.exam_code, "name": session.exam_name,
                 "duration_min": session.duration_min,
                 "question_count": len((session.paper or {}).get("questions", []))},
        "track": {"id": session.track_id, "name": session.track_name} if session.track_id
        else None,
        "choose_track": session.paper is None,
        "id_check": id_verification.required(session),
        "email": mask_email(session.email),
        "rules_version": load_rules()["version"],
    })


def _track_card(track) -> dict:
    """What the role picker shows about a track: its sections and how much is in each."""
    sections = []
    for section in track.sections:
        pool = len(active_questions(section))
        sections.append({"name": section.name,
                         "questions": min(section.draw_count or pool, pool),
                         "time_limit_min": section.time_limit_min,
                         "question_limit_s": section.question_limit_s})
    return {"id": track.id, "name": track.name, "sections": sections,
            "questions": sum(s["questions"] for s in sections)}


@bp.get("/sessions/<session_id>/tracks")
@limiter.limit("30 per minute", key_func=_session_key)
def tracks(session_id: str):
    """The tracks this candidate can choose from, and the one they have, if any."""
    session = authed_session(session_id)
    exam = session.exam
    db.session.commit()
    return jsonify({
        "tracks": [_track_card(t) for t in offered_tracks(exam)] if exam else [],
        "current": session.track_id,
        "duration_min": session.duration_min,
        "locked": session.started_at is not None,
    })


@bp.put("/sessions/<session_id>/track")
@limiter.limit("20 per minute", key_func=_session_key)
@one_at_a_time
def choose_track(session_id: str):
    """{"track_id": n}. Only before the exam starts, and only one track per drive."""
    session = authed_session(session_id)
    exam = session.exam
    track_id = json_body().get("track_id")
    track = next((t for t in offered_tracks(exam) if t.id == track_id), None) if exam else None
    if track is None or isinstance(track_id, bool):
        fail(400, "invalid_field", "Choose one of the tracks shown.", field="track_id")
    if exam.selection_mode == "assigned":
        fail(409, "track_assigned", "Your track is set by the candidate list.")
    earlier = previous_track(exam, session.candidate_key or "", exclude=session.id)
    if earlier is not None and earlier.id != track.id:
        fail(409, "track_fixed", f"You've already taken this exam as {earlier.name}, so that's "
             "your track.")
    try:
        assign_track(session, exam, track)
    except ExamError as exc:
        fail(exc.status, exc.code, exc.message)
    db.session.commit()
    notify_admins(session)
    return jsonify({"track": {"id": track.id, "name": track.name},
                    "question_count": len(session.paper["questions"])})


@bp.post("/sessions/<session_id>/start")
@limiter.limit("10 per minute", key_func=_session_key)
@one_at_a_time
def start_exam(session_id: str):
    """Start the exam, or go back to it after a resume or an unlock. ``page_id`` names this load
    of the page: a different one while the exam runs means it was reloaded, or opened again
    somewhere else, and that locks it."""
    session = authed_session(session_id)
    if not session.paper:
        fail(409, "choose_track", "Choose your track before the exam starts.")
    if session.started_at is None and not id_verification.settled(session):
        fail(409, "id_check_required", "Finish the ID check before the exam starts.")
    data = json_body()
    calibration = small_dict(data.get("calibration"), "calibration", 1000)
    for key, value in calibration.items():
        if isinstance(value, bool) or not isinstance(value, int | float):
            fail(400, "invalid_field", f"calibration.{key} must be a number.", field="calibration")
    page_id = _page_id(data.get("page_id"))
    now = utcnow()
    if session.started_at is None:
        session.started_at = now
        session.calibration = calibration
        checks = small_dict(data.get("checks"), "checks", 2000)
        if checks:
            session.client_info = {**(session.client_info or {}), "checks": checks}
        as_text = text_version.allowed(session)
        if as_text:
            log_entry(session, "text_version_on", actor=as_text["by"] or SYSTEM, at=now)
    elif session.paused_since is not None:
        # Back after an emergency resume: the clock restarts now, with the stopped time added.
        stopped = int((now - session.paused_since).total_seconds())
        session.paused_seconds = (session.paused_seconds or 0) + max(stopped, 0)
        session.paused_since = None
        rewarned = rearm_final_warning(session, now)
        log_entry(session, "resumed", actor=CANDIDATE, at=now, score=session.integrity_score,
                  stopped_seconds=max(stopped, 0), rewarned=rewarned)
        exam_lock.back_in_exam(session, now)
    elif session.page_id != page_id:
        # In a drive that only records, page_id is empty when the page that left said so itself.
        if session.page_id is not None or not _reload_recorded(session):
            _lock(session, new_uuid(), exam_lock.RELOADED)
        if session.lock_id is not None:
            fail(409, "exam_locked", LOCKED)
    session.page_id = page_id
    view = exam_lock.clean_viewport(data.get("view"))
    if view is not None:
        session.start_view = view
    session.last_heartbeat_at = now
    db.session.commit()
    notify_admins(session)
    return jsonify({
        "started_at": iso(session.started_at),
        "ends_at": iso(session_deadline(session)),
        "duration_min": session.duration_min,
        "server_now": iso(utcnow()),
    })


def _reload_recorded(session: ExamSession) -> bool:
    last = session.locks[-1] if session.locks else None
    return last is not None and (last.reason, last.decision) == (exam_lock.RELOADED, "flagged")


def _page_id(value) -> str | None:
    if value is None:
        return None
    try:
        return str(uuid.UUID(str(value)))
    except ValueError:
        fail(400, "invalid_field", "page_id must be a UUID.", field="page_id")


# --------------------------------------------------------------------------- the lock

def _lock(session: ExamSession, lock_id: str, reason: str, **details) -> bool:
    """Lock the exam (or record it), commit and tell the reviewers. False if this was known."""
    try:
        _, event = exam_lock.lock_exam(session, lock_id, reason, **details)
    except exam_lock.LockError as exc:
        fail(exc.status, exc.code, exc.message)
    result = score_session(session)
    db.session.commit()
    if event is not None:
        notify_admins(session, event, result)
        exam_lock.announce_waiting(session)
    return event is not None


def _grace_over(session: ExamSession) -> None:
    """Commit, and tell the reviewers if a brief exit has just become too long to be one."""
    over = exam_lock.end_grace(session)
    db.session.commit()
    if over:
        notify_admins(session)
        exam_lock.announce_waiting(session)


@bp.get("/sessions/<session_id>/lock")
@limiter.limit("60 per minute", key_func=_session_key)
@one_at_a_time
def lock_state(session_id: str):
    """The locked screen polls this while a reviewer decides."""
    session = authed_session(session_id, allow_closed=True, allow_locked=True)
    _grace_over(session)
    resp = jsonify(exam_lock.candidate_view(session))
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp.post("/sessions/<session_id>/lock")
@limiter.limit("60 per minute", key_func=_session_key)
@one_at_a_time
def lock(session_id: str):
    """The candidate left the exam: {"id", "reason", "started_at", "client_now",
    "viewport_before", "viewport_after", "meta"}. Safe to send again. Where the drive only
    records, the answer says so with ``flagged`` and the exam goes on."""
    session = authed_session(session_id, allow_closed=True, allow_locked=True)
    if session.status != "live":
        db.session.commit()
        return jsonify(exam_lock.candidate_view(session))
    data = json_body()
    try:
        lock_id = str(uuid.UUID(str(data.get("id"))))
    except ValueError:
        fail(400, "invalid_field", "id must be a UUID.", field="id")
    reason = data.get("reason")
    if not isinstance(reason, str) or reason not in exam_lock.client_reasons():
        fail(400, "unknown_lock_reason", "That isn’t a reason to lock the exam.")
    client_started = number(data.get("started_at"), "started_at", 0, 1e14)
    client_now = number(data.get("client_now"), "client_now", 0, 1e14)
    age_ms = min(max(client_now - client_started, 0), MAX_EVENT_MS)
    created = _lock(session, lock_id, reason, at=utcnow() - timedelta(milliseconds=age_ms),
                    before=exam_lock.clean_viewport(data.get("viewport_before")),
                    after=exam_lock.clean_viewport(data.get("viewport_after")),
                    meta=small_dict(data.get("meta"), "meta"))
    view = exam_lock.candidate_view(session)
    if any(x.id == lock_id and x.decision == "flagged" for x in session.locks):
        view["flagged"] = True
    return jsonify(view), (201 if created else 200)


@bp.post("/sessions/<session_id>/lock/return")
@limiter.limit("60 per minute", key_func=_session_key)
@one_at_a_time
def lock_return(session_id: str):
    """The candidate's page is back and passed the check: {"view", "overlay"}. The server decides
    whether that was a brief exit, by its own clock. This can't lift a lock that waits for a
    reviewer; the answer then still says ``locked``."""
    session = authed_session(session_id, allow_closed=True, allow_locked=True)
    data = json_body()
    overlay = number(data.get("overlay"), "overlay", 0, 1)
    try:
        forgiven = (session.status == "live"
                    and exam_lock.come_back(session, exam_lock.clean_viewport(data.get("view")),
                                            overlay))
    except exam_lock.LockError as exc:
        db.session.commit()
        fail(exc.status, exc.code, exc.message)
    if forgiven:
        result = score_session(session)
        db.session.commit()
        event = db.session.get(Event, session.locks[-1].event_id)
        notify_admins(session, event, result)
    else:
        _grace_over(session)
    return jsonify(exam_lock.candidate_view(session))


@bp.post("/sessions/<session_id>/heartbeat")
@limiter.limit("60 per minute", key_func=_session_key)
@one_at_a_time
def heartbeat(session_id: str):
    session = authed_session(session_id, allow_closed=True, allow_locked=True)
    gap = heartbeats.heard_from(session) if session.status == "live" else None
    ended = in_exam(session) and apply_ladder(session, score_session(session))
    db.session.commit()
    if ended or gap is not None:
        notify_admins(session, gap)
    if gap is not None:
        exam_lock.announce_waiting(session)
    return jsonify(candidate_state(session))


def candidate_state(session: ExamSession) -> dict:
    """What the candidate's page acts on. Never the score: only the warning it must show, and
    whether to check a face in ("enroll"), compare it during the exam ("check") or neither."""
    body = {"status": session.status}
    if session.status == "live":
        body["warning"] = session.warning_level or 0
        body["acknowledged"] = session.final_warning_ack_at is not None
        body["locked"] = session.lock_id is not None
        body["started"] = session.started_at is not None
        body["resuming"] = session.paused_since is not None and session.lock_id is None
        body["lock_mode"] = exam_lock.mode_of(session)
        body["brief_exits_left"] = exam_lock.brief_exits_left(session)
        body["identity"] = ("enroll" if session.started_at is None
                            else "check" if session.face_reference is not None else "off")
        if session.started_at is None and id_verification.required(session):
            body["id_check"] = id_verification.candidate_view(session)["state"]
        if session.paper is None:
            body["choose_track"] = True
    return body


@bp.post("/sessions/<session_id>/warning/ack")
@limiter.limit("10 per minute", key_func=_session_key)
@one_at_a_time
def acknowledge_warning(session_id: str):
    """The candidate read the final warning. Recorded once, for the reviewers."""
    session = authed_session(session_id)
    if session.warning_level >= 2 and session.final_warning_ack_at is None:
        session.final_warning_ack_at = utcnow()
        log_entry(session, "warning_acknowledged", actor=CANDIDATE,
                  at=session.final_warning_ack_at, score=session.integrity_score)
        db.session.commit()
        notify_admins(session)
    else:
        db.session.commit()
    return jsonify(candidate_state(session))


@bp.get("/sessions/<session_id>/emergency")
@limiter.limit("40 per minute", key_func=_session_key)
def emergency_state(session_id: str):
    """The stopped screen polls this while a reviewer decides."""
    session = authed_session(session_id, allow_closed=True)
    db.session.commit()
    resp = jsonify(candidate_view(session))
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp.post("/sessions/<session_id>/emergency")
@limiter.limit("5 per hour", key_func=_session_key)
def emergency_request(session_id: str):
    """Ask to continue an exam the server stopped. One request waits at a time."""
    session = authed_session(session_id, allow_closed=True)
    reason = clean_text(json_body().get("reason"), "reason", REASON_MAX)
    try:
        request_ = request_resume(session, reason)
    except ResumeError as exc:
        fail(exc.status, exc.code, exc.message)
    db.session.commit()
    notify_admins(session)
    announce("new", session, request_)
    return jsonify(candidate_view(session)), 201


@bp.post("/sessions/<session_id>/finish")
@limiter.limit("10 per minute", key_func=_session_key)
@one_at_a_time
def finish(session_id: str):
    session = authed_session(session_id, allow_closed=True)
    if session.status != "live":
        db.session.commit()
        return jsonify(_finished(session))
    data = json_body()
    submitted = small_dict(data.get("answers"), "answers", 20000)
    if answers_open(session):
        # Saved answers stand; what the page sends at the end fills any gap the autosave
        # missed (it was offline, or the page predates an upgrade). Not where the section or
        # the question itself has closed, or was never opened.
        now = utcnow()
        late = {qid: v for qid, v in normalize_answers(session, submitted).items()
                if _answer_refusal(session, paper_item(session, qid), now) is None}
        session.answers = {**(session.answers or {}), **late}
    result = end_session(session, "completed", reason="submitted")
    queue_receipt(session)
    db.session.commit()
    notify_admins(session, result=result)
    return jsonify(_finished(session))


def _finished(session) -> dict:
    """What the candidate learns at the end: that it's over. Never marks, integrity,
    verdict or outcome: results go by email, after review."""
    return {"status": session.status}


# --------------------------------------------------------------------------- questions

@bp.get("/sessions/<session_id>/paper")
@limiter.limit("30 per minute", key_func=_session_key)
def paper(session_id: str):
    """The outline of this candidate's paper: their questions' order, sections, marks and the
    answers saved so far. What a question says is sent when they open it."""
    session = authed_session(session_id)
    _in_the_exam(session)
    if not session.paper:
        fail(409, "no_paper", "This session has no questions.")
    db.session.commit()
    return _paper_response(session)


def _in_the_exam(session: ExamSession) -> None:
    """Questions only while the clock runs: not before the start, and not between a reviewer
    letting the candidate back in and the candidate passing the check."""
    if session.started_at is None:
        fail(409, "exam_not_started", "The questions open when the exam starts.")
    if session.paused_since is not None:
        fail(409, "exam_paused", "The questions open again once you're back in the exam.")


def _paper_response(session: ExamSession):
    now = utcnow()
    data = candidate_paper(session, section_clock.unopened(session))
    for question in data["questions"]:
        question.update(question_clock.item_view(session, paper_item(session, question["id"]), now))
    data["sections"] = section_clock.sections_view(session, now)
    data["watermark"] = [session.candidate_id, session.id]
    return _private({**data, "server_now": iso(now)})


def _private(data: dict):
    resp = jsonify(data)
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp.post("/sessions/<session_id>/sections/<int:section_id>/open")
@limiter.limit("30 per minute", key_func=_session_key)
@one_at_a_time
def open_section(session_id: str, section_id: int):
    """Open a section with a time limit, which starts its clock, and send the paper with its
    questions."""
    session = authed_session(session_id)
    _in_the_exam(session)
    try:
        section_clock.open_section(session, section_id, utcnow())
    except LookupError:
        fail(404, "section_not_found")
    except PermissionError:
        fail(409, "time_up", "Time is up, so sections can't be opened any more.")
    db.session.commit()
    notify_admins(session)
    return _paper_response(session)


# Why a question can't be shown, or its answer can't change.
CLOSED = {
    "section_not_open": "Open this section before answering its questions.",
    "section_closed": "Time is up for this section, so its answers can't change any more.",
    "question_not_open": "Open this question before answering it.",
    "question_closed": "Time is up for this question, so its answer can't change any more.",
    "time_up": "Time is up, so answers can't change any more.",
}


def _answer_refusal(session: ExamSession, item: dict, at) -> str | None:
    """Why this question's answer can't change now, besides the exam's own end, or None."""
    section = section_clock.section_open_for_answers(session, item.get("section"), at)
    if section is not None:
        return "section_not_open" if section == "not_open" else section
    return question_clock.answer_refusal(session, item, at)


@bp.post("/sessions/<session_id>/questions/<question_id>/open")
@limiter.limit("120 per minute", key_func=_session_key)
@one_at_a_time
def open_question(session_id: str, question_id: str):
    """What one question says, sent when the candidate goes to it and only while its answer can
    still change. Starts its clock if its section limits the time for each question."""
    session = authed_session(session_id)
    _in_the_exam(session)
    item = paper_item(session, question_id)
    question = db.session.get(Question, question_id) if item else None
    if question is None:
        fail(404, "question_not_found")
    now = utcnow()
    refused = question_clock.refusal(session, item, now)
    if refused:
        fail(409, refused, CLOSED[refused])
    question_clock.open_question(session, item, now)
    as_text = text_version.allowed(session) is not None
    db.session.commit()
    return _private({"question": question_content(question, item), "as_text": as_text,
                     **question_clock.item_view(session, item, now), "server_now": iso(now)})


@bp.get("/sessions/<session_id>/questions/<question_id>/image")
@limiter.limit("120 per minute", key_func=_session_key)
def question_image(session_id: str, question_id: str):
    """A question's image, only while the candidate can see the question."""
    session = authed_session(session_id)
    _in_the_exam(session)
    item = paper_item(session, question_id)
    if item is None or question_clock.entry_of(session, question_id) is None \
            or question_clock.refusal(session, item, utcnow()):
        fail(404, "image_not_found")
    question = db.session.get(Question, question_id)
    db.session.commit()
    if question is None or not question.image:
        fail(404, "image_not_found")
    try:
        data = current_app.extensions["snapshot_storage"].read(question.image)
    except StorageError:
        fail(502, "storage_unavailable", "The image didn't load. Try again.")
    if data is None:
        fail(404, "image_not_found")
    resp = make_response(data)
    resp.headers["Content-Type"] = "image/jpeg"
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp.put("/sessions/<session_id>/answers/<question_id>")
@limiter.limit("240 per minute", key_func=_session_key)
def save_answer(session_id: str, question_id: str):
    """Autosave one answer: {"option": <option id> | null}, or for a question with several
    correct answers {"option": [<option id>, ...] | null}."""
    session = authed_session(session_id)
    if session.started_at is None:
        fail(409, "exam_not_started", "Answers are saved once the exam has started.")
    item = paper_item(session, question_id)
    if item is None:
        fail(404, "question_not_found")
    option = json_body().get("option", "missing")
    if item.get("multi"):
        if option is not None and (
                not isinstance(option, list) or len(option) > len(item["options"])
                or any(isinstance(v, bool) or not isinstance(v, int) or v not in item["options"]
                       for v in option)):
            fail(400, "invalid_field", "option must be a list of the question's options, or "
                 "null.", field="option")
        option = (sorted(set(option)) or None) if option is not None else None
    elif option is not None and (isinstance(option, bool) or not isinstance(option, int)
                                 or option not in item["options"]):
        fail(400, "invalid_field", "option must be one of the question's options, or null.",
             field="option")
    if session.paused_since is not None:
        fail(409, "exam_paused", "Answers are saved again once you're back in the exam.")
    now = utcnow()
    if not answers_open(session, now):
        fail(409, "time_up", CLOSED["time_up"])
    closed = _answer_refusal(session, item, now)
    if closed:
        fail(409, closed, CLOSED[closed], section=item.get("section"))
    # Lock the row: two quick answers must not overwrite each other's update.
    db.session.refresh(session, with_for_update=True)
    if session.lock_id is not None:  # locked in the meantime
        fail(409, "exam_locked", LOCKED)
    session.answers = {**(session.answers or {}), question_id: option}
    question_clock.note_answer(session, question_id, now)
    db.session.commit()
    return jsonify({"saved": True, "question_id": question_id, "option": option})


# --------------------------------------------------------------------------- events

@bp.post("/sessions/<session_id>/events")
@limiter.limit("240 per minute", key_func=_session_key)
@one_at_a_time
def upsert_event(session_id: str):
    """Create or update one event. The client sends it when a rule's persistence window
    is crossed (ongoing=true) and again when the condition clears (ongoing=false). While the
    exam is locked, what the page saw before the lock can still arrive; nothing after it."""
    session = authed_session(session_id, allow_locked=True)
    if session.started_at is None:
        fail(409, "exam_not_started", "Events are only accepted once the exam has started.")
    data = json_body()

    try:
        event_id = str(uuid.UUID(str(data.get("id"))))
    except ValueError:
        fail(400, "invalid_field", "id must be a UUID.", field="id")
    event_type = data.get("type")
    rule = load_rules()["rules"].get(event_type) if isinstance(event_type, str) else None
    if rule is None or rule.get("server_only"):
        fail(400, "unknown_event_type", field="type")
    if rule.get("locks_exam"):
        fail(400, "locks_exam", "This one locks the exam, so it goes to /lock.", field="type")

    client_started = number(data.get("started_at"), "started_at", 0, 1e14)
    client_now = number(data.get("client_now"), "client_now", 0, 1e14)
    duration = int(number(data.get("duration_ms"), "duration_ms", 0, MAX_EVENT_MS))
    ongoing = data.get("ongoing")
    if not isinstance(ongoing, bool):
        fail(400, "invalid_field", "ongoing must be true or false.", field="ongoing")
    confidence = number(data.get("confidence"), "confidence", 0, 1, required=False)
    meta = small_dict(data.get("meta"), "meta")

    # Re-anchor the client's timestamps on the server clock to cancel clock skew.
    now = utcnow()
    age_ms = int(min(max(client_now - client_started, 0), MAX_EVENT_MS))
    started_at = max(now - timedelta(milliseconds=age_ms), session.started_at)
    until = session.paused_since if session.lock_id is not None else now
    if started_at > until:
        fail(409, "exam_locked", LOCKED)
    max_duration = int((until - started_at).total_seconds() * 1000) + 2000
    duration = min(duration, max_duration)

    event = db.session.get(Event, event_id)
    created = event is None
    if created:
        event = Event(
            id=event_id,
            session_id=session.id,
            type=event_type,
            severity=rule["severity"],
            started_at=started_at,
            duration_ms=duration,
            ongoing=ongoing,
            confidence=confidence,
            meta=meta or None,
        )
        # Append through the relationship only: adding to the db session first would let the
        # lazy load autoflush it and the collection would then hold the event twice.
        session.events.append(event)
    else:
        if event.session_id != session.id or event.type != event_type:
            fail(409, "event_conflict", "Event id already used for something else.")
        event.duration_ms = max(event.duration_ms, duration)
        event.ongoing = event.ongoing and ongoing
        if confidence is not None:
            event.confidence = max(event.confidence or 0.0, confidence)
        if meta:
            event.meta = {**(event.meta or {}), **meta}

    result = score_session(session)
    if apply_ladder(session, result, now):
        result = score_session(session)
    db.session.commit()
    notify_admins(session, event, result)
    return jsonify({"id": event.id, "severity": event.severity, "created": created,
                    "proctoring": candidate_state(session)}), (201 if created else 200)


# --------------------------------------------------------------------------- identity
# The browser measures; these decide. Embeddings arrive here and are never sent back.

def _jpeg_upload() -> bytes:
    if (request.mimetype or "") != "image/jpeg":
        fail(415, "unsupported_media_type", "Photos must be sent as image/jpeg.")
    try:
        return clean_snapshot(request.get_data(cache=False),
                              current_app.config["MAX_SNAPSHOT_BYTES"])
    except SnapshotError as exc:
        fail(400, "invalid_snapshot", str(exc))


@bp.post("/sessions/<session_id>/identity/liveness")
@limiter.limit("20 per minute", key_func=_session_key)
def identity_liveness(session_id: str):
    """The blinks and head turns the browser measured. The server decides if they pass."""
    session = authed_session(session_id)
    try:
        result = judge_liveness(session, json_body().get("report"))
    except IdentityError as exc:
        fail(exc.status, exc.code, exc.message)
    db.session.commit()
    return jsonify({"passed": result["passed"], "attempts_left": attempts_left(session)})


@bp.post("/sessions/<session_id>/identity/enroll")
@limiter.limit("10 per minute", key_func=_session_key)
def identity_enroll(session_id: str):
    """Store the check-in reference: {"embeddings": [three lists of 128 numbers]}."""
    session = authed_session(session_id)
    try:
        event = enroll(session, json_body().get("embeddings"))
    except IdentityError as exc:
        fail(exc.status, exc.code, exc.message)
    result = score_session(session)
    db.session.commit()
    notify_admins(session, event, result)
    return jsonify({"enrolled": True}), 201


@bp.post("/sessions/<session_id>/identity/photo/<kind>")
@limiter.limit("10 per minute", key_func=_session_key)
def identity_photo(session_id: str, kind: str):
    """The check-in photo, or the optional ID card photo (kind: checkin | id_card)."""
    session = authed_session(session_id)
    data = _jpeg_upload()
    try:
        store_photo(session, kind, data)
    except IdentityError as exc:
        fail(exc.status, exc.code, exc.message)
    except StorageError:
        fail(502, "storage_unavailable", "Couldn't store the photo. Try again.")
    db.session.commit()
    return jsonify({"ok": True}), 201


# --------------------------------------------------------------------------- ID document
# The browser photographs the ID from the live camera only (there is no upload of a file)
# and embeds the faces; id_verification decides. Photos come one at a time, as image/jpeg,
# and then the attempt. The candidate never gets a score back.

@bp.get("/sessions/<session_id>/id-check")
@limiter.limit("40 per minute", key_func=_session_key)
@one_at_a_time
def id_check_state(session_id: str):
    """Where the ID check stands. The waiting screen asks this every few seconds."""
    session = authed_session(session_id, allow_closed=True)
    event = id_verification.expire_hold(session)
    if event is not None:
        result = score_session(session)
        db.session.commit()
        notify_admins(session, event, result)
        id_verification.announce(session, "timed_out")
    else:
        db.session.commit()
    return jsonify(id_verification.candidate_view(session))


@bp.post("/sessions/<session_id>/id-check/photo/<kind>")
@limiter.limit("20 per minute", key_func=_session_key)
@one_at_a_time
def id_check_photo(session_id: str, kind: str):
    """One photo for the next attempt (kind: card | together), as image/jpeg."""
    session = authed_session(session_id)
    data = _jpeg_upload()
    try:
        id_verification.store_photo(session, kind, data)
    except IdentityError as exc:
        fail(exc.status, exc.code, exc.message)
    except StorageError:
        fail(502, "storage_unavailable", "Couldn't store the photo. Try again.")
    db.session.commit()
    return jsonify({"ok": True}), 201


@bp.post("/sessions/<session_id>/id-check")
@limiter.limit("10 per minute", key_func=_session_key)
@one_at_a_time
def id_check_submit(session_id: str):
    """The attempt, after both photos: {"document", "masked_confirmed", "card_embedding"
    (or "unreadable": true), "together_embedding"}. Answers retake, wait or carry on."""
    session = authed_session(session_id)
    now = utcnow()
    try:
        v, retry, event = id_verification.submit(session, json_body(), now)
    except IdentityError as exc:
        fail(exc.status, exc.code, exc.message)
    result = score_session(session)
    db.session.commit()
    notify_admins(session, event, result)
    if v.state in ("held", "review", "allowed"):
        id_verification.announce(session, "waiting" if v.state == "held" else "review")
    return jsonify(id_verification.candidate_view(session, retry))


@bp.post("/sessions/<session_id>/identity/check")
@limiter.limit("20 per minute", key_func=_session_key)
@one_at_a_time
def identity_check(session_id: str):
    """One comparison during the exam: {"embedding", "trigger", "yaw", "face_width"}. The reply
    asks for the frame only when it opened an "Identity mismatch"."""
    session = authed_session(session_id)
    now = utcnow()
    try:
        _check, event, created = record_check(session, json_body(), now)
    except IdentityError as exc:
        fail(exc.status, exc.code, exc.message)
    result = score_session(session)
    if event is not None and apply_ladder(session, result, now):
        result = score_session(session)
    db.session.commit()
    if event is not None:
        notify_admins(session, event, result)
    body = {"ok": True, "proctoring": candidate_state(session)}
    if created:
        body["snapshot_for"] = event.id
    return jsonify(body)


@bp.post("/sessions/<session_id>/events/<event_id>/snapshot")
@limiter.limit("30 per minute", key_func=_session_key)
def upload_snapshot(session_id: str, event_id: str):
    session = authed_session(session_id, allow_locked=True)
    event = db.session.get(Event, event_id)
    if event is None or event.session_id != session.id:
        fail(404, "event_not_found")
    if event.snapshot_url:
        fail(409, "snapshot_exists", "This event already has a snapshot.")
    if (request.mimetype or "") != "image/jpeg":
        fail(415, "unsupported_media_type", "Snapshots must be sent as image/jpeg.")
    try:
        data = clean_snapshot(request.get_data(cache=False),
                              current_app.config["MAX_SNAPSHOT_BYTES"])
    except SnapshotError as exc:
        fail(400, "invalid_snapshot", str(exc))
    try:
        store_snapshot(event, data)
    except StorageError:
        fail(502, "storage_unavailable", "Couldn't store the snapshot. It will be retried.")
    db.session.commit()
    notify_admins(session, event)
    return jsonify({"ok": True}), 201
