"""Development-only pages (never registered when APP_ENV=production)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

from flask import Blueprint, abort, render_template, send_file

bp = Blueprint("dev", __name__, url_prefix="/dev")
SAMPLES = {"zidane.jpg", "bus.jpg"}


def _sample_dir() -> Path | None:
    spec = importlib.util.find_spec("ultralytics")
    if spec is None or not spec.origin:
        return None
    return Path(spec.origin).parent / "assets"


@bp.get("/detectors")
def detectors():
    """Runs FaceLandmarker and the YOLO worker on sample photos (no camera needed)."""
    return render_template("dev/detectors.html")


@bp.get("/sample/<name>")
def sample(name: str):
    folder = _sample_dir()
    if name not in SAMPLES or folder is None or not (folder / name).exists():
        abort(404)
    return send_file(folder / name, mimetype="image/jpeg")
