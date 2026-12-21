"""Admin pages for the emails to candidates: a preview of each kind of email, and a view of
any email that was queued or sent. Every route needs a signed-in admin.

An email is shown inside a sandboxed frame from its own URL, with a Content-Security-Policy
that allows its inline styles and nothing else: the admin pages' own policy stays strict.
"""

from __future__ import annotations

from flask import (
    Blueprint,
    abort,
    current_app,
    make_response,
    render_template,
    request,
    url_for,
)
from flask_login import login_required

from . import email_content, mail
from .admin import LogoutForm
from .extensions import db
from .models import EmailLog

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
