"""Admin pages for the emails to candidates: a preview of each kind of email, a view of any
email that was queued or sent, releasing results (one session or many), and sending an email
again. Every route needs a signed-in admin. The decisions are in ``results``.

An email is shown inside a sandboxed frame from its own URL, with a Content-Security-Policy
that allows its inline styles and nothing else: the admin pages' own policy stays strict.
"""

from __future__ import annotations

from flask import (
    Blueprint,
    abort,
    current_app,
    jsonify,
    make_response,
    render_template,
    request,
    url_for,
)
from flask_login import current_user, login_required
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from . import access, email_content, mail, results
from .admin import LogoutForm
from .extensions import db
from .grading import format_marks
from .models import EmailLog, Exam, ExamSession
from .outcome import session_outcome
from .services import notify_admins, score_session

bp = Blueprint("email_admin", __name__, url_prefix="/admin")

SAMPLE_LABELS = {
    "receipt": "Receipt",
    "result-shortlisted": "Result: shortlisted",
    "result-not-shortlisted": "Result: not shortlisted",
    "correction": "Correction",
}
EMAIL_CSP = ("default-src 'none'; style-src 'unsafe-inline'; img-src data:; "
             "frame-ancestors 'self'; base-uri 'none'; form-action 'none'")


def email_response(html: str, dark: bool = False):
    """One email as a page for the preview frame, in light or dark colours whatever the
    admin's computer is set to."""
    html = html.replace("@media (prefers-color-scheme: dark)",
                        "@media all" if dark else "@media not all")
    resp = make_response(html)
    resp.headers["Content-Security-Policy"] = EMAIL_CSP
    resp.headers["X-Frame-Options"] = "SAMEORIGIN"
    resp.headers["Cache-Control"] = "no-store"
    return resp


def _dark() -> bool:
    return request.args.get("dark") == "1"


@bp.get("/emails")
@login_required
def preview_page():
    sample = request.args.get("sample", "result-shortlisted")
    if sample not in SAMPLE_LABELS:
        sample = "result-shortlisted"
    kind, data = email_content.SAMPLES[sample]
    subject, _, text = email_content.render(kind, data)
    config = current_app.config
    return render_template(
        "admin/emails.html", logout_form=LogoutForm(), samples=SAMPLE_LABELS, sample=sample,
        dark=_dark(), subject=subject, text=text,
        frame_url=url_for("email_admin.sample_html", sample=sample, dark="1" if _dark() else None),
        provider=config["EMAIL_PROVIDER"], sender=config["EMAIL_FROM"],
        sender_name=config["EMAIL_FROM_NAME"], problem=mail.setup_problem(),
        counts=mail.queue_counts(),
    )


@bp.get("/emails/samples/<sample>.html")
@login_required
def sample_html(sample: str):
    if sample not in SAMPLE_LABELS:
        abort(404)
    kind, data = email_content.SAMPLES[sample]
    return email_response(email_content.render(kind, data)[1], _dark())


@bp.get("/emails/<int:email_id>.html")
@login_required
def email_html(email_id: int):
    """An email to a candidate, as it was (or will be) sent."""
    entry = db.session.get(EmailLog, email_id) or abort(404)
    return email_response(email_content.render(entry.kind, entry.data or {})[1], _dark())


# --------------------------------------------------------------------------- results

def _session(session_id: str) -> ExamSession:
    session = db.session.scalar(
        select(ExamSession).where(ExamSession.id == session_id)
        .options(selectinload(ExamSession.events), selectinload(ExamSession.emails))
        .with_for_update()  # two clicks on Release can't both send
    )
    return session or abort(404)


def _error(status: int, code: str, message: str):
    return jsonify({"error": code, "message": message}), status


def _emails_body(session: ExamSession) -> dict:
    return {"email": results.email_summary(session),
            "emails": [results.email_dict(e) for e in reversed(session.emails)]}


@bp.get("/api/sessions/<session_id>/emails")
@login_required
def api_session_emails(session_id: str):
    session = _session(session_id)
    score_session(session)
    body = _emails_body(session)
    db.session.rollback()
    return jsonify(body)


@bp.post("/api/sessions/<session_id>/release")
@login_required
def api_release(session_id: str):
    session = _session(session_id)
    score_session(session)
    try:
        results.release(session, current_user.email)
    except results.ReleaseError as exc:
        db.session.rollback()
        return _error(409, exc.state, str(exc))
    db.session.commit()
    mail.wake()
    notify_admins(session)
    return jsonify(_emails_body(session))


@bp.post("/api/emails/<int:email_id>/resend")
@login_required
def api_resend(email_id: int):
    entry = db.session.get(EmailLog, email_id) or abort(404)
    try:
        results.resend(entry, current_user.email)
    except results.ReleaseError as exc:
        db.session.rollback()
        messages = {"superseded": "A newer result email replaced this one. Send that instead.",
                    "not_sendable": "This email is still waiting to go out."}
        return _error(409, exc.state, messages.get(exc.state, str(exc)))
    db.session.commit()
    mail.wake()
    return jsonify(_emails_body(entry.session))


@bp.get("/sessions/<session_id>/result-preview.html")
@login_required
def result_preview(session_id: str):
    """The result email this session would get if it were released now."""
    session = _session(session_id)
    score_session(session)
    try:
        data = email_content.result_data(session)
    except email_content.NotReady:
        db.session.rollback()
        abort(404)
    db.session.rollback()
    return email_response(email_content.render("result", data)[1], _dark())


def _release_rows(exam: Exam, track_id: int | None) -> list[dict]:
    sessions = db.session.scalars(
        select(ExamSession).where(ExamSession.exam_id == exam.id)
        .options(selectinload(ExamSession.events), selectinload(ExamSession.emails))
        .order_by(ExamSession.candidate_name, ExamSession.created_at)
    ).all()
    attempts = access.summaries(sessions)
    rows = []
    for s in sessions:
        if track_id is not None and s.track_id != track_id:
            continue
        score_session(s)
        outcome = session_outcome(s)
        summary = results.email_summary(s, past=attempts[s.id]["state"] == "past")
        rows.append({
            "id": s.id, "name": s.candidate_name, "candidate_id": s.candidate_id,
            "track": s.track_name, "status": s.status,
            "percent": format_marks(s.percent) if s.percent is not None else None,
            "outcome": outcome.value, "outcome_label": outcome.label,
            **summary,
        })
    db.session.rollback()  # score_session refreshed cached columns; this only reads
    return rows


def _track_arg(exam: Exam) -> int | None:
    raw = request.args.get("track") or (request.get_json(silent=True) or {}).get("track_id")
    if raw in (None, ""):
        return None
    try:
        track_id = int(raw)
    except (TypeError, ValueError):
        abort(404)
    if all(t.id != track_id for t in exam.tracks):
        abort(404)
    return track_id


@bp.get("/exams/<int:exam_id>/release")
@login_required
def release_page(exam_id: int):
    exam = db.session.get(Exam, exam_id) or abort(404)
    return render_template("admin/release.html", exam=exam, logout_form=LogoutForm(),
                           auto_minutes=current_app.config["RESULT_AUTO_RELEASE_MINUTES"])


@bp.get("/api/exams/<int:exam_id>/release")
@login_required
def api_release_rows(exam_id: int):
    exam = db.session.get(Exam, exam_id) or abort(404)
    rows = _release_rows(exam, _track_arg(exam))
    return jsonify({"rows": rows, "policy": exam.release_policy,
                    "tracks": [{"id": t.id, "name": t.name} for t in exam.tracks]})


@bp.post("/api/exams/<int:exam_id>/release")
@login_required
def api_release_many(exam_id: int):
    """Release the chosen sessions' results. Each is checked again; any that can't go yet
    are skipped and listed."""
    exam = db.session.get(Exam, exam_id) or abort(404)
    ids = (request.get_json(silent=True) or {}).get("session_ids")
    if not isinstance(ids, list) or not ids or len(ids) > 2000 \
            or not all(isinstance(i, str) for i in ids):
        return _error(400, "invalid_ids", "Choose at least one candidate.")
    sessions = db.session.scalars(
        select(ExamSession).where(ExamSession.exam_id == exam.id, ExamSession.id.in_(set(ids)))
        .options(selectinload(ExamSession.events), selectinload(ExamSession.emails))
        .with_for_update()
    ).all()
    released, skipped = [], []
    for session in sessions:
        score_session(session)
        try:
            results.release(session, current_user.email)
            released.append(session)
        except results.ReleaseError as exc:
            skipped.append({"id": session.id, "name": session.candidate_name,
                            "reason": str(exc)})
    db.session.commit()
    mail.wake()
    for session in released:
        notify_admins(session)
    return jsonify({"released": len(released), "skipped": skipped})


@bp.get("/api/exams/<int:exam_id>/track-stats")
@login_required
def api_track_stats(exam_id: int):
    exam = db.session.get(Exam, exam_id) or abort(404)
    return jsonify({"tracks": results.track_stats(exam)})
