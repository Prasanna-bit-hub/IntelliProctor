"""Candidate-facing pages. The whole candidate flow is one page driven by ES modules, so the
camera stream and the loaded models survive from the system check into the exam."""

from flask import Blueprint, current_app, render_template, request

bp = Blueprint("pages", __name__)


@bp.get("/")
def index():
    code = (request.args.get("code") or "").strip().upper()[:32]
    return render_template(
        "candidate/index.html",
        exam_code=code,
        retention_days=current_app.config["RETENTION_DAYS"],
    )
