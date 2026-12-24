"""Admin area: login, session pages and the JSON API behind them.

Every route here requires an authenticated admin. State-changing requests are
CSRF-protected (form field for HTML forms, X-CSRFToken header for fetch calls).
"""

from __future__ import annotations

import io

from flask import (
    Blueprint,
    abort,
    current_app,
    jsonify,
    redirect,
    render_template,
    request,
    send_file,
    url_for,
)
from flask_login import current_user, login_required, login_user, logout_user
from flask_wtf import FlaskForm
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename
from wtforms import PasswordField, StringField
from wtforms.validators import DataRequired, Length

from . import access, exam_lock, mail, question_clock, results, text_version
from .audit import log_dict, log_entry
from .exams import result_breakdown
from .extensions import db, limiter, login_manager, socketio
from .identity import PHOTO_KINDS, identity_detail
from .ladder import auto_end_threshold
from .models import (
    VERDICTS,
    Admin,
    CandidateAccess,
    Event,
    Exam,
    ExamSession,
    ResumeRequest,
    RosterPhoto,
    iso,
    utcnow,
)
from .outcome import OUTCOMES, session_outcome
from .report import build_report
from .resume import (
    NOTE_MAX,
    ResumeError,
    announce,
    decline_request,
    request_dict,
    resume_problem,
    resume_session,
    resumes_left,
)
from .services import (
    cleanup_snapshots,
    delete_session,
    end_session,
    event_dict,
    notify_admins,
    score_session,
    session_counts,
    session_guard,
    session_summary,
    status_label,
    sweep_stale_sessions,
)
from .storage import StorageError
from .validation import ExamError

bp = Blueprint("admin", __name__, url_prefix="/admin")

# Compared against when the email is unknown, so response time doesn't reveal accounts.
_DUMMY_HASH = generate_password_hash("not-a-real-password")


class LoginForm(FlaskForm):
    email = StringField("Email", validators=[DataRequired(), Length(max=255)])
    password = PasswordField("Password", validators=[DataRequired(), Length(max=200)])


class LogoutForm(FlaskForm):
    pass


@login_manager.user_loader
def load_admin(admin_id: str) -> Admin | None:
    try:
        return db.session.get(Admin, int(admin_id))
    except (TypeError, ValueError):
        return None


@login_manager.unauthorized_handler
def unauthorized():
    if request.path.startswith(("/admin/api/", "/admin/snapshots/", "/admin/identity/",
                                "/admin/roster-photos/", "/admin/question-images/")) \
            or request.is_json:
        return jsonify({"error": "unauthorized", "message": "Please sign in."}), 401
    return redirect(url_for("admin.login", next=request.full_path.rstrip("?")))


def _safe_next(target: str | None) -> str:
    if target and target.startswith("/") and not target.startswith("//") and "\\" not in target:
        return target
    return url_for("admin.sessions_page")


def _get_session(session_id: str, with_events: bool = True) -> ExamSession:
    query = select(ExamSession).where(ExamSession.id == session_id)
    if with_events:
        query = query.options(selectinload(ExamSession.events),
                              selectinload(ExamSession.identity_checks))
    session = db.session.scalar(query)
    if session is None:
        abort(404)
    return session


# --------------------------------------------------------------------------- auth

@bp.route("/login", methods=["GET", "POST"])
@limiter.limit("10 per minute", methods=["POST"])
def login():
    if current_user.is_authenticated:
        return redirect(_safe_next(request.args.get("next")))
    form = LoginForm()
    error = None
    if form.validate_on_submit():
        email = form.email.data.strip().lower()
        admin = db.session.scalar(select(Admin).where(Admin.email == email))
        if admin is not None and admin.check_password(form.password.data):
            login_user(admin)
            return redirect(_safe_next(request.args.get("next")))
        if admin is None:
            check_password_hash(_DUMMY_HASH, form.password.data)
        error = "That email and password don't match an admin account."
    elif request.method == "POST":
        error = "Please enter your email and password."
    status = 401 if error and request.method == "POST" else 200
    return render_template("admin/login.html", form=form, error=error), status


@bp.post("/logout")
@login_required
def logout():
    form = LogoutForm()
    if form.validate_on_submit():
        logout_user()
    return redirect(url_for("admin.login"))


# --------------------------------------------------------------------------- pages

@bp.app_context_processor
def pending_emergencies():
    """On every admin page: the count on the Sessions link, and why emails aren't going
    out, if they aren't."""
    admin_page = request.blueprint in ("admin", "exam_admin", "email_admin", "id_admin")
    if not current_user.is_authenticated or not admin_page:
        return {}
    count = db.session.scalar(
        select(func.count()).select_from(ResumeRequest).where(ResumeRequest.status == "pending")
    )
    from .id_verification import queue_count  # it builds on the identity module

    return {"pending_emergencies": count or 0, "locked_exams": exam_lock.locked_count(),
            "email_notice": mail.admin_notice(), "id_queue": queue_count()}


@bp.get("/")
@login_required
def index():
    return redirect(url_for("admin.sessions_page"))


@bp.get("/sessions")
@login_required
def sessions_page():
    origin = current_app.config["APP_ORIGIN"] or request.host_url.rstrip("/")
    open_exams = db.session.scalars(
        select(Exam).where(Exam.active.is_(True)).order_by(Exam.code)
    ).all()
    exam_links = [
        {"name": exam.name, "code": exam.code, "url": f"{origin}/?code={exam.code}"}
        for exam in open_exams if exam.questions
    ]
    return render_template("admin/sessions.html", logout_form=LogoutForm(), exam_links=exam_links,
                           retention_days=current_app.config["RETENTION_DAYS"])


@bp.get("/components")
@login_required
def components_page():
    """Every interaction of the design system on one bench, for checking and demos."""
    return render_template("admin/components.html", logout_form=LogoutForm())


@bp.get("/sessions/<session_id>")
@login_required
def session_page(session_id: str):
    session = _get_session(session_id, with_events=False)
    return render_template("admin/session_detail.html", session=session,
                           logout_form=LogoutForm())


@bp.get("/sessions/<session_id>/report.pdf")
@login_required
def session_report(session_id: str):
    session = _get_session(session_id)
    pdf = build_report(session, request.args.get("tz"))
    who = secure_filename(session.candidate_id) or session.id[:8]
    resp = send_file(io.BytesIO(pdf), mimetype="application/pdf", as_attachment=True,
                     download_name=f"session-report-{who}.pdf")
    resp.headers["Cache-Control"] = "no-store"
    return resp


# --------------------------------------------------------------------------- JSON API

@bp.get("/api/sessions")
@login_required
def api_sessions():
    sweep_stale_sessions()
    verdict = (request.args.get("verdict") or "").upper()
    status = (request.args.get("status") or "").lower()
    query = select(ExamSession).options(selectinload(ExamSession.events),
                                        selectinload(ExamSession.resume_requests))
    if verdict in VERDICTS:
        query = query.where(ExamSession.final_verdict == verdict)
    if status in ("live", "completed", "terminated", "auto_ended"):
        query = query.where(ExamSession.status == status)
    query = query.order_by(ExamSession.created_at.desc()).limit(500)
    sessions = db.session.scalars(query).all()
    attempts = access.summaries(sessions)
    return jsonify({
        "sessions": [session_summary(s, access=attempts[s.id]) for s in sessions],
        "counts": session_counts(),
    })


@bp.get("/api/sessions/<session_id>")
@login_required
def api_session(session_id: str):
    session = _get_session(session_id)
    result = score_session(session)
    return jsonify({
        "session": session_summary(session, result),
        "score": result.to_dict(),
        "events": [event_dict(e) for e in session.events],
        "override_note": session.override_note,
        "overridden_at": iso(session.overridden_at),
        "overridden_by": session.overridden_by,
        "outcome_note": session.outcome_note,
        "outcome_overridden_at": iso(session.outcome_overridden_at),
        "outcome_overridden_by": session.outcome_overridden_by,
        "breakdown": result_breakdown(session),
        "log": [log_dict(entry) for entry in session.log],
        "auto_end_below": auto_end_threshold(session),
        "locks": exam_lock.lock_dicts(session),
        "text_version": text_version.allowed(session),
        "resume_requests": [request_dict(r) for r in session.resume_requests],
        "resumes_left": resumes_left(session),
        "can_resume": resume_problem(session) is None,
        "access": _access_detail(session),
        "identity": identity_detail(session),
        "calibration": session.calibration,
        "client_info": session.client_info,
        "answers": session.answers,
        "questions": {"path": question_clock.path(session),
                      "times": question_clock.times(session)},
    })


def _access_detail(session: ExamSession) -> dict:
    """The candidate ID's attempts in this drive, what blocks it, the decisions made about it
    and the ones a reviewer can make now."""
    facts = access.session_facts(session)
    sessions = access.chain(session)
    return {
        **facts.summary(session),
        "block": facts.block,
        "extra": facts.extra,
        "chain": [_attempt_dict(s, session) for s in sessions],
        "history": access.history(sessions),
        "actions": access.actions(session, facts),
    }


def _attempt_dict(session: ExamSession, shown: ExamSession) -> dict:
    result = score_session(session)
    outcome = session_outcome(session)
    return {"id": session.id, "attempt": session.attempt_no or 1,
            "candidate_name": session.candidate_name, "current": session.id == shown.id,
            "counts": access.is_attempt(session), "status": session.status,
            "status_label": status_label(session), "created_at": iso(session.created_at),
            "started_at": iso(session.started_at), "score": result.score,
            "verdict": result.verdict, "outcome": outcome.value, "outcome_label": outcome.label}


def _override_note(data: dict, setting: bool) -> str | None:
    """A reviewer's note: required when setting an override, at most 1000 characters."""
    note = data.get("note")
    if note is not None and (not isinstance(note, str) or len(note) > 1000):
        abort(_json_error(400, "invalid_note", "Keep the note under 1000 characters."))
    if setting and not (note or "").strip():
        abort(_json_error(400, "note_required", "Add a short note explaining the override."))
    return note.strip() if setting else None


def _json_error(status: int, code: str, message: str):
    resp = jsonify({"error": code, "message": message})
    resp.status_code = status
    return resp


@bp.post("/api/sessions/<session_id>/verdict")
@login_required
def api_override_verdict(session_id: str):
    session = _get_session(session_id)
    data = request.get_json(silent=True) or {}
    verdict = data.get("verdict")
    if verdict is not None and verdict not in VERDICTS:
        return jsonify({"error": "invalid_verdict"}), 400
    return _set_verdict(session, verdict, _override_note(data, bool(verdict)))


def _set_verdict(session: ExamSession, verdict: str | None, note: str | None):
    """The one way a reviewer's verdict is set, from Change verdict or from Unflag: the
    outcome, the result email and the candidate's attempts all follow it."""
    actor = current_user.email
    with access.candidate_lock(session.exam_code, access.key_of(session)):
        was = score_session(session).verdict
        session.verdict_override = verdict
        session.override_note = note
        session.overridden_at = utcnow() if verdict else None
        session.overridden_by = actor if verdict else None
        log_entry(session, "verdict_changed", actor=actor, note=note, verdict=verdict)
        result = score_session(session)
        db.session.flush()
        granted = access.after_verdict_change(session, was, actor, note)
        results.after_outcome_change(session, actor)
        db.session.commit()
    mail.wake()
    notify_admins(session, result=result)
    return jsonify({"session": session_summary(session, result), "score": result.to_dict(),
                    "granted": granted})


# --------------------------------------------------------------------------- access decisions

@bp.post("/api/sessions/<session_id>/access/<action>")
@login_required
def api_access(session_id: str, action: str):
    """unflag {verdict: CLEAN|REVIEW, note} | retake {note} | block {note, all_exams?} |
    unblock {note}. Every one needs a note; access.py decides what each may do."""
    if action not in ("unflag", "retake", "block", "unblock"):
        abort(404)
    session = _get_session(session_id)
    data = request.get_json(silent=True)
    data = data if isinstance(data, dict) else {}
    actor = current_user.email
    try:
        if action == "unflag":
            verdict = data.get("verdict", "CLEAN")
            if verdict not in ("CLEAN", "REVIEW"):
                raise access.AccessError("invalid_verdict", "Choose Clean or Review.", 400)
            if score_session(session).verdict != "FLAGGED":
                raise access.AccessError("not_flagged", "This session isn’t flagged any more.")
            return _set_verdict(session, verdict, access.clean_note(data.get("note")))
        with access.candidate_lock(session.exam_code, access.key_of(session)):
            if action == "retake":
                access.allow_retake(session, actor, data.get("note"))
            elif action == "block":
                access.block(session, actor, data.get("note"), data.get("all_exams") is True)
            else:
                access.unblock(session, actor, data.get("note"))
            db.session.commit()
    except access.AccessError as exc:
        db.session.rollback()
        return _json_error(exc.status, exc.code, exc.message)
    notify_admins(session)
    return jsonify({"session": session_summary(session)})


@bp.post("/api/sessions/<session_id>/text-version")
@login_required
def api_text_version(session_id: str):
    """{"on": true | false}: this candidate gets the questions as normal text, or as pictures
    again, from the next question they open."""
    session = _get_session(session_id)
    data = request.get_json(silent=True)
    on = data.get("on") if isinstance(data, dict) else None
    if not isinstance(on, bool):
        return _json_error(400, "invalid_field", "on must be true or false.")
    if session.exam is None:
        return _json_error(409, "no_exam", "This session’s exam was deleted.")
    try:
        text_version.set_for(session.exam, session.candidate_id, on, current_user.email)
    except ExamError as exc:
        db.session.rollback()
        return _json_error(exc.status, exc.code, exc.message)
    db.session.commit()
    notify_admins(session)
    return jsonify({"session": session_summary(session)})


@bp.get("/api/access/blocked")
@login_required
def api_blocked():
    """Every candidate ID a reviewer has blocked, those without a session here included."""
    return jsonify({"blocked": access.blocked_rows()})


@bp.post("/api/access/blocked/<int:row_id>/unblock")
@login_required
def api_unblock_row(row_id: int):
    row = db.session.get(CandidateAccess, row_id)
    if row is None:
        abort(404)
    data = request.get_json(silent=True)
    try:
        session = access.unblock_row(row, current_user.email,
                                     data.get("note") if isinstance(data, dict) else None)
    except access.AccessError as exc:
        db.session.rollback()
        return _json_error(exc.status, exc.code, exc.message)
    db.session.commit()
    if session is not None:
        notify_admins(session)
    return jsonify({"blocked": access.blocked_rows()})


@bp.post("/api/sessions/<session_id>/outcome")
@login_required
def api_override_outcome(session_id: str):
    """Set (or clear, with null) the reviewer's outcome. Only once the exam has ended."""
    session = _get_session(session_id)
    data = request.get_json(silent=True) or {}
    outcome = data.get("outcome")
    if outcome is not None and outcome not in OUTCOMES:
        return jsonify({"error": "invalid_outcome", "message": "Choose an outcome."}), 400
    if session.status == "live":
        return jsonify({"error": "session_live",
                        "message": "The outcome can be changed once the exam has ended."}), 409
    session.outcome_override = outcome
    session.outcome_note = _override_note(data, bool(outcome))
    session.outcome_overridden_at = utcnow() if outcome else None
    session.outcome_overridden_by = current_user.email if outcome else None
    log_entry(session, "outcome_changed", actor=current_user.email,
              note=session.outcome_note, outcome=outcome)
    result = score_session(session)
    results.after_outcome_change(session, current_user.email)
    db.session.commit()
    mail.wake()
    notify_admins(session, result=result)
    return jsonify({"session": session_summary(session, result)})


@bp.post("/api/sessions/<session_id>/terminate")
@login_required
def api_terminate(session_id: str):
    """End a running exam: {note?}. Also the other way to settle a locked one."""
    note = _decision_note(request.get_json(silent=True) or {}, required=False)
    with session_guard(session_id):
        session = _held_session(session_id)
        locked = exam_lock.current_lock(session)
        if session.status == "live":
            result = end_session(session, "terminated", reason="admin", by=current_user.email)
            if locked is not None:
                locked.note = note
            log_entry(session, "ended_by_admin", actor=current_user.email, score=result.score,
                      note=note)
            db.session.commit()
            notify_admins(session, result=result)
            if locked is not None:
                exam_lock.announce("ended", session)
        return jsonify({"session": session_summary(session)})


# --------------------------------------------------------------------------- locked exams

def _held_session(session_id: str) -> ExamSession:
    """Read fresh, and held until the commit. Inside session_guard, so a decision can't cross
    with something the candidate's page is sending."""
    session = db.session.get(ExamSession, session_id, with_for_update=True)
    if session is None:
        abort(404)
    return session


@bp.get("/api/locks")
@login_required
def api_locks():
    """Exams locked and waiting for a reviewer, the longest wait first, and which of them look
    like a network outage. Brief exits aren't here: nobody has to decide those."""
    now = utcnow()
    waiting = exam_lock.waiting_sessions(now)
    items = []
    for session in waiting:
        locks = exam_lock.lock_dicts(session)
        current = next((x for x in locks if x["id"] == session.lock_id), None)
        if current is not None:
            waited = now - exam_lock.current_lock(session).locked_at
            items.append({"lock": current, "session": session_summary(session),
                          "waited_s": max(int(waited.total_seconds()), 0),
                          "earlier": [x for x in locks if x["id"] != session.lock_id]})
    body = {"locked": items}
    groups = exam_lock.outages(waiting)
    if groups:
        body["outages"] = groups
    return jsonify(body)


def _unlock(session: ExamSession, note: str | None, outage: bool = False):
    """The one place in the app where a waiting lock is lifted. Inside session_guard."""
    exam_lock.unlock(session, current_user.email, note, outage=outage)
    result = score_session(session)
    db.session.commit()
    notify_admins(session, result=result)
    exam_lock.announce("unlocked", session)
    return result


@bp.post("/api/sessions/<session_id>/unlock")
@login_required
def api_unlock(session_id: str):
    """Let a locked candidate back in: {note?}."""
    note = _decision_note(request.get_json(silent=True) or {}, required=False)
    with session_guard(session_id):
        session = _held_session(session_id)
        try:
            result = _unlock(session, note)
        except exam_lock.LockError as exc:
            db.session.rollback()
            return _json_error(exc.status, exc.code, exc.message)
        return jsonify({"session": session_summary(session, result)})


@bp.post("/api/locks/unlock-outage")
@login_required
def api_unlock_outage():
    """Let back in the candidates that a network outage locked: {locks: [lock id], note}. Only
    locks that are part of a possible outage now, whatever the list says: one that has since been
    settled, or turned out to be a side panel, is skipped."""
    data = request.get_json(silent=True) or {}
    note = _decision_note(data, required=True,
                          ask="Add a short note, such as what happened to the network.")
    wanted = data.get("locks")
    if not isinstance(wanted, list) or not all(isinstance(x, str) for x in wanted):
        return _json_error(400, "invalid_locks", "Say which locks to lift.")
    waiting = exam_lock.waiting_sessions()
    part = {lock_id for group in exam_lock.outages(waiting) for lock_id in group["locks"]}
    chosen = [(s.id, s.lock_id) for s in waiting if s.lock_id in part and s.lock_id in set(wanted)]
    db.session.rollback()  # each one is read again under its own lock
    done = []
    for session_id, lock_id in chosen:
        with session_guard(session_id):
            session = _held_session(session_id)
            lock = exam_lock.current_lock(session)
            if session.status != "live" or lock is None or lock.id != lock_id \
                    or lock.reason not in exam_lock.OUTAGE_REASONS:
                db.session.rollback()
                continue
            _unlock(session, note, outage=True)
            done.append(session_id)
    return jsonify({"unlocked": len(done), "skipped": len(set(wanted)) - len(done)})


# --------------------------------------------------------------------------- emergency resume

EVENTS_BEFORE_STOP = 5


@bp.get("/api/emergency")
@login_required
def api_emergency():
    """Requests waiting for a decision, oldest first, with what happened before the stop."""
    pending = db.session.scalars(
        select(ResumeRequest).where(ResumeRequest.status == "pending")
        .order_by(ResumeRequest.requested_at)
    ).all()
    items = []
    for request_ in pending:
        session = request_.session
        stopped = session.ended_at or request_.requested_at
        before = [e for e in session.events if e.started_at <= stopped][-EVENTS_BEFORE_STOP:]
        items.append({**request_dict(request_), "session": session_summary(session),
                      "stopped_at": iso(session.ended_at), "resumes_left": resumes_left(session),
                      "auto_end_below": auto_end_threshold(session),
                      "events_before": [event_dict(e) for e in before]})
    return jsonify({"requests": items})


def _decision_note(data: dict, required: bool,
                   ask: str = "Add a short note. The candidate sees it, so say what they should "
                              "do.") -> str | None:
    note = data.get("note")
    if note is not None and not isinstance(note, str):
        abort(_json_error(400, "invalid_note", "The note must be text."))
    note = (note or "").strip()
    if len(note) > NOTE_MAX:
        abort(_json_error(400, "invalid_note", f"Keep the note under {NOTE_MAX} characters."))
    if required and not note:
        abort(_json_error(400, "note_required", ask))
    return note or None


@bp.post("/api/sessions/<session_id>/resume")
@login_required
def api_resume(session_id: str):
    """Resume a stopped session: approves the waiting request, or resumes it directly."""
    session = _get_session(session_id)
    note = _decision_note(request.get_json(silent=True) or {}, required=False)
    try:
        decided = resume_session(session, current_user.email, note)
    except ResumeError as exc:
        return _json_error(exc.status, exc.code, exc.message)
    result = score_session(session)
    db.session.commit()
    notify_admins(session, result=result)
    announce("approved", session, decided)
    return jsonify({"session": session_summary(session, result)})


@bp.post("/api/sessions/<session_id>/decline")
@login_required
def api_decline(session_id: str):
    session = _get_session(session_id)
    note = _decision_note(request.get_json(silent=True) or {}, required=True)
    try:
        decided = decline_request(session, current_user.email, note)
    except ResumeError as exc:
        return _json_error(exc.status, exc.code, exc.message)
    db.session.commit()
    notify_admins(session)
    announce("declined", session, decided)
    return jsonify({"session": session_summary(session)})


@bp.delete("/api/sessions/<session_id>")
@login_required
def api_delete(session_id: str):
    session = _get_session(session_id)
    try:
        removed = delete_session(session)
    except StorageError:
        return jsonify({"error": "storage_unavailable",
                        "message": "Couldn't delete the snapshots; nothing was removed."}), 502
    socketio.emit("session:deleted", {"id": session_id}, namespace="/admin")
    return jsonify({"deleted": True, "snapshots_removed": removed})


@bp.post("/api/retention/cleanup")
@login_required
def api_retention_cleanup():
    try:
        purged = cleanup_snapshots()
    except StorageError:
        return jsonify({"error": "storage_unavailable",
                        "message": "Couldn't reach snapshot storage; nothing was deleted."}), 502
    return jsonify({"purged": purged, "days": current_app.config["RETENTION_DAYS"]})


# --------------------------------------------------------------------------- evidence

@bp.get("/snapshots/<event_id>")
@login_required
def snapshot(event_id: str):
    event = db.session.get(Event, event_id)
    if event is None or not event.snapshot_url:
        abort(404)
    return _stored_photo(event.snapshot_url)


@bp.get("/identity/<session_id>/<kind>.jpg")
@login_required
def identity_photo(session_id: str, kind: str):
    """The check-in photo or the ID card photo of a session."""
    session = _get_session(session_id, with_events=False)
    key = getattr(session, PHOTO_KINDS[kind]) if kind in PHOTO_KINDS else None
    if not key:
        abort(404)
    return _stored_photo(key)


@bp.get("/roster-photos/<int:photo_id>.jpg")
@login_required
def roster_photo(photo_id: int):
    photo = db.session.get(RosterPhoto, photo_id)
    if photo is None:
        abort(404)
    return _stored_photo(photo.photo)


def _stored_photo(key: str):
    """A private photo: a short-lived signed URL from Supabase, or streamed from disk."""
    storage = current_app.extensions["snapshot_storage"]
    try:
        signed = storage.signed_url(key)
        if signed:
            resp = redirect(signed)
            resp.headers["Cache-Control"] = "no-store"
            return resp
        data = storage.read(key)
    except StorageError:
        abort(502)
    if data is None:
        abort(404)
    resp = send_file(io.BytesIO(data), mimetype="image/jpeg", max_age=300)
    resp.headers["Cache-Control"] = "private, max-age=300"
    return resp
