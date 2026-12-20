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
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename
from wtforms import PasswordField, StringField
from wtforms.validators import DataRequired, Length

from .exams import result_breakdown
from .extensions import db, limiter, login_manager, socketio
from .models import VERDICTS, Admin, Event, Exam, ExamSession, iso, utcnow
from .outcome import OUTCOMES
from .report import build_report
from .services import (
    cleanup_snapshots,
    delete_session,
    end_session,
    event_dict,
    notify_admins,
    score_session,
    session_counts,
    session_summary,
    sweep_stale_sessions,
)
from .storage import StorageError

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
    if request.path.startswith(("/admin/api/", "/admin/snapshots/")) or request.is_json:
        return jsonify({"error": "unauthorized", "message": "Please sign in."}), 401
    return redirect(url_for("admin.login", next=request.full_path.rstrip("?")))


def _safe_next(target: str | None) -> str:
    if target and target.startswith("/") and not target.startswith("//") and "\\" not in target:
        return target
    return url_for("admin.sessions_page")


def _get_session(session_id: str, with_events: bool = True) -> ExamSession:
    query = select(ExamSession).where(ExamSession.id == session_id)
    if with_events:
        query = query.options(selectinload(ExamSession.events))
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
    query = select(ExamSession).options(selectinload(ExamSession.events))
    if verdict in VERDICTS:
        query = query.where(ExamSession.final_verdict == verdict)
    if status in ("live", "completed", "terminated"):
        query = query.where(ExamSession.status == status)
    query = query.order_by(ExamSession.created_at.desc()).limit(500)
    sessions = db.session.scalars(query).all()
    return jsonify({
        "sessions": [session_summary(s) for s in sessions],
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
        "calibration": session.calibration,
        "client_info": session.client_info,
        "answers": session.answers,
    })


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
    session.verdict_override = verdict
    session.override_note = _override_note(data, bool(verdict))
    session.overridden_at = utcnow() if verdict else None
    session.overridden_by = current_user.email if verdict else None
    result = score_session(session)
    db.session.commit()
    notify_admins(session, result=result)
    return jsonify({"session": session_summary(session, result), "score": result.to_dict()})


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
    result = score_session(session)
    db.session.commit()
    notify_admins(session, result=result)
    return jsonify({"session": session_summary(session, result)})


@bp.post("/api/sessions/<session_id>/terminate")
@login_required
def api_terminate(session_id: str):
    session = _get_session(session_id)
    if session.status == "live":
        result = end_session(session, "terminated")
        db.session.commit()
        notify_admins(session, result=result)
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
    storage = current_app.extensions["snapshot_storage"]
    try:
        signed = storage.signed_url(event.snapshot_url)
        if signed:
            resp = redirect(signed)
            resp.headers["Cache-Control"] = "no-store"
            return resp
        data = storage.read(event.snapshot_url)
    except StorageError:
        abort(502)
    if data is None:
        abort(404)
    resp = send_file(io.BytesIO(data), mimetype="image/jpeg", max_age=300)
    resp.headers["Cache-Control"] = "private, max-age=300"
    return resp
