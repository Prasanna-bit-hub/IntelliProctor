"""IntelliProctor: browser-side AI proctoring with a small Flask API behind it."""

from __future__ import annotations

import logging
import threading

from dotenv import load_dotenv
from flask import Flask, jsonify, request
from sqlalchemy import text
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix

from .config import ROOT_DIR, build_config, finalize_secret_key
from .database import prepare_database
from .extensions import csrf, db, limiter, login_manager, socketio
from .storage import build_storage

# Socket.IO handlers must be registered before the first socketio.init_app(): handlers
# declared afterwards attach only to that one server, and later apps would lose them.
from . import realtime  # noqa: E402,F401  isort: skip

log = logging.getLogger(__name__)

JSON_PREFIXES = ("/api/", "/admin/api/")
LONG_CACHE_PREFIXES = ("/static/models/", "/static/vendor/")


def create_app(test_config: dict | None = None) -> Flask:
    if test_config is None:
        load_dotenv(ROOT_DIR / ".env")
    config = build_config()
    if test_config:
        config.update(test_config)
    finalize_secret_key(config)

    app = Flask(__name__, instance_path=str(ROOT_DIR / "instance"))
    app.config.update(config)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    if app.config["SQLALCHEMY_DATABASE_URI"].startswith("sqlite:///"):
        (ROOT_DIR / "instance").mkdir(exist_ok=True)

    proxies = app.config["TRUSTED_PROXIES"]
    if proxies:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=proxies, x_proto=proxies)

    db.init_app(app)
    csrf.init_app(app)
    limiter.init_app(app)
    login_manager.init_app(app)
    login_manager.login_view = "admin.login"
    login_manager.session_protection = "strong"
    origins = [app.config["APP_ORIGIN"]] if app.config["APP_ORIGIN"] else None
    socketio.init_app(app, async_mode="threading", cors_allowed_origins=origins)
    app.extensions["snapshot_storage"] = build_storage(app.config)

    from . import admin, api, email_admin, exam_admin, heartbeats, id_admin, pages, results
    from .access import number_old_sessions
    from .cli import register_cli, seed_admin
    from .exams import attach_legacy_sessions, seed_exams
    from .models import utcnow
    from .tracks import ensure_structure

    # Silence from before this process was listening isn't held against anyone.
    app.extensions[heartbeats.WATCHING_SINCE] = utcnow()

    app.register_blueprint(api.bp)
    app.register_blueprint(admin.bp)
    app.register_blueprint(exam_admin.bp)
    app.register_blueprint(email_admin.bp)
    app.register_blueprint(id_admin.bp)
    results.register(app)
    app.register_blueprint(pages.bp)
    if not app.config["PRODUCTION"]:
        from . import devtools

        app.register_blueprint(devtools.bp)
    register_cli(app)
    _register_error_handlers(app)
    _register_security_headers(app)

    with app.app_context():
        prepare_database()
        seed_admin(app.config["ADMIN_EMAIL"], app.config["ADMIN_PASSWORD"])
        seed_exams(app.config["EXAMS"])
        attach_legacy_sessions()
        number_old_sessions()
        ensure_structure()

    return app


def start_background_jobs(app: Flask) -> None:
    """Start the retention cleanup, the email sender and the heartbeat watcher in the process
    that serves requests.

    Not called from create_app(): under ``gunicorn --preload`` that runs in the parent
    process, and threads don't survive the fork. See gunicorn.conf.py and app.py.
    """
    from .heartbeats import start_watcher
    from .mail import start_sender

    if app.config["RETENTION_ON_STARTUP"]:
        threading.Thread(target=_startup_cleanup, args=(app,), daemon=True).start()
    start_sender(app)
    start_watcher(app)


def _startup_cleanup(app: Flask) -> None:
    from .services import cleanup_snapshots

    with app.app_context():
        try:
            cleanup_snapshots()
        except Exception:
            log.exception("startup retention cleanup failed")


def _register_error_handlers(app: Flask) -> None:
    @app.errorhandler(HTTPException)
    def http_error(exc: HTTPException):
        if request.path.startswith(JSON_PREFIXES):
            if exc.response is not None and exc.response.mimetype == "application/json":
                return exc.response
            name = (exc.name or "error").lower().replace(" ", "_")
            return jsonify({"error": name, "message": exc.description}), exc.code
        return exc

    @app.get("/healthz")
    def healthz():
        db.session.execute(text("SELECT 1"))
        return jsonify({"ok": True})


def _register_security_headers(app: Flask) -> None:
    supabase = app.config["SUPABASE_URL"] if app.config["STORAGE_BACKEND"] == "supabase" else ""
    cdn = "https://cdn.jsdelivr.net"

    def csp() -> str:
        host = request.host
        ws = f"wss://{host}" if request.is_secure else f"ws://{host}"
        return "; ".join([
            "default-src 'self'",
            f"script-src 'self' 'wasm-unsafe-eval' {cdn}",
            "worker-src 'self' blob:",
            f"connect-src 'self' {ws} {cdn}",
            f"img-src 'self' data: blob: {supabase}".strip(),
            "media-src 'self' blob: mediastream:",
            "style-src 'self'",
            "font-src 'self'",
            "object-src 'none'",
            "base-uri 'self'",
            "form-action 'self'",
            "frame-ancestors 'none'",
        ])

    @app.after_request
    def security_headers(resp):
        headers = resp.headers
        headers.setdefault("X-Content-Type-Options", "nosniff")
        headers.setdefault("Referrer-Policy", "same-origin")
        headers.setdefault("X-Frame-Options", "DENY")
        headers.setdefault(
            "Permissions-Policy",
            "camera=(self), microphone=(self), fullscreen=(self), geolocation=(), payment=()",
        )
        if resp.mimetype == "text/html":
            headers.setdefault("Content-Security-Policy", csp())
        if app.config["PRODUCTION"]:
            headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
        if request.path.startswith(LONG_CACHE_PREFIXES) and resp.status_code == 200:
            headers["Cache-Control"] = "public, max-age=31536000, immutable"
        return resp
