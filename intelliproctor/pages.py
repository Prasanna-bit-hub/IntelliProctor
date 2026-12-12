"""Candidate-facing HTML pages (the full flow is built in Phase 3)."""

from flask import Blueprint, render_template

bp = Blueprint("pages", __name__)


@bp.get("/")
def index():
    return render_template("candidate/index.html")
