"""Candidate-facing pages. The whole candidate flow is one page driven by ES modules, so the
camera stream and the loaded models survive from the system check into the exam."""

from flask import Blueprint, current_app, render_template, request

bp = Blueprint("pages", __name__)


@bp.get("/")
def index():
    code = (request.args.get("code") or "").strip().upper()[:32]
    return render_template("candidate/index.html", exam_code=code, **_retention())


@bp.get("/privacy")
def privacy():
    """What an exam sees and keeps, for anyone: linked from check-in and from every email."""
    return render_template("candidate/privacy.html", **_retention())


def _retention() -> dict:
    return {"retention_days": current_app.config["RETENTION_DAYS"],
            "id_retention_days": current_app.config["ID_RETENTION_DAYS"]}


@bp.get("/favicon.ico")
def favicon():
    """Pages link the SVG themselves; this is for tools that only ask for /favicon.ico."""
    return current_app.send_static_file("img/mark.svg")
