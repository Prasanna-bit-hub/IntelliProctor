"""Configuration, read from the environment (and a local .env file in development).

Every secret and deployment-specific value comes from here; nothing is hardcoded in
the app. See .env.example for the full list.
"""

from __future__ import annotations

import logging
import os
import secrets
from collections.abc import Mapping
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
ROOT_DIR = PACKAGE_DIR.parent

DEFAULT_EXAM_MINUTES = 20
DEV_EXAM_CODES = "DEMO-101=Sample Exam:20"

log = logging.getLogger(__name__)


def _bool(value: str | None, default: bool = False) -> bool:
    if value is None or value == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _int(value: str | None, default: int) -> int:
    try:
        return int(value) if value not in (None, "") else default
    except ValueError:
        return default


def _float(value: str | None, default: float) -> float:
    try:
        return float(value) if value not in (None, "") else default
    except ValueError:
        return default


# OpenCV's published cosine-similarity threshold for SFace (tuned on LFW). Webcam frames are
# harder than LFW, so measure your own with scripts/identity_eval.py before tightening it.
DEFAULT_IDENTITY_THRESHOLD = 0.363
# The ID check compares the face on a card (small, old, often glary) with the live face, so it
# needs its own, lower bands. Starting values, not measurements: measure yours with
# scripts/identity_eval.py --id.
DEFAULT_ID_MATCH_THRESHOLD = 0.30
DEFAULT_ID_WEAK_THRESHOLD = 0.20


def _band(value: str | None, default: float) -> float:
    return min(max(_float(value, default), 0.05), 0.95)


def normalize_database_url(url: str) -> str:
    """Point postgres URLs (as Supabase/Render print them) at the psycopg 3 driver."""
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        url = "postgresql+psycopg://" + url[len("postgresql://"):]
    return url


def engine_options(url: str) -> dict:
    """Connection pool settings for the given (normalised) database URL."""
    # hide_parameters: a failed query's values never reach a log (face embeddings, names).
    options: dict = {"pool_pre_ping": True, "hide_parameters": True}
    if url.startswith("postgresql"):
        # Supabase's session pooler gives a small project only a few connections, and a
        # deploy briefly runs the old and the new server side by side.
        options.update(pool_size=4, max_overflow=2, pool_recycle=300,
                       connect_args={"connect_timeout": 10})
    return options


def parse_exam_codes(raw: str) -> dict[str, dict]:
    """Parse ``CODE=Name[:minutes]`` pairs separated by commas.

    >>> parse_exam_codes("DEMO-101=Sample Exam:20")["DEMO-101"]["duration_min"]
    20
    """
    exams: dict[str, dict] = {}
    for part in (raw or "").split(","):
        part = part.strip()
        if not part:
            continue
        code, _, rest = part.partition("=")
        code = code.strip().upper()
        if not code:
            continue
        name = rest.strip() or code
        minutes = DEFAULT_EXAM_MINUTES
        head, sep, tail = name.rpartition(":")
        if sep and tail.strip().isdigit():
            name, minutes = head.strip() or code, max(1, int(tail))
        exams[code] = {"code": code, "name": name, "duration_min": minutes}
    return exams


def build_config(env: Mapping[str, str] | None = None) -> dict:
    env = os.environ if env is None else env
    app_env = (env.get("APP_ENV") or "development").strip().lower()
    production = app_env == "production"

    default_db = f"sqlite:///{(ROOT_DIR / 'instance' / 'intelliproctor.db').as_posix()}"
    database_url = normalize_database_url((env.get("DATABASE_URL") or default_db).strip())

    exam_codes = env.get("EXAM_CODES")
    if exam_codes is None and not production:
        exam_codes = DEV_EXAM_CODES

    return {
        "APP_ENV": app_env,
        "PRODUCTION": production,
        "SECRET_KEY": env.get("SECRET_KEY") or None,
        "SQLALCHEMY_DATABASE_URI": database_url,
        "SQLALCHEMY_ENGINE_OPTIONS": engine_options(database_url),
        # Storage: "local" (uploads/ folder) or "supabase" (private bucket + signed URLs)
        "STORAGE_BACKEND": (env.get("STORAGE_BACKEND") or "local").strip().lower(),
        "UPLOAD_DIR": env.get("UPLOAD_DIR") or str(ROOT_DIR / "uploads"),
        "SUPABASE_URL": (env.get("SUPABASE_URL") or "").rstrip("/"),
        "SUPABASE_SECRET_KEY": env.get("SUPABASE_SECRET_KEY") or "",
        "SUPABASE_BUCKET": env.get("SUPABASE_BUCKET") or "snapshots",
        "SIGNED_URL_TTL": _int(env.get("SIGNED_URL_TTL"), 300),
        # Admin seeded on boot from env
        "ADMIN_EMAIL": (env.get("ADMIN_EMAIL") or "").strip().lower(),
        "ADMIN_PASSWORD": env.get("ADMIN_PASSWORD") or "",
        # Public origin, e.g. https://intelliproctor.onrender.com (locks Socket.IO CORS).
        # Render provides its own URL, so this is only needed for a custom domain.
        "APP_ORIGIN": (env.get("APP_ORIGIN") or env.get("RENDER_EXTERNAL_URL") or "").rstrip("/"),
        # Only read on the first start, to create exams; after that they live in the database.
        "EXAMS": parse_exam_codes(exam_codes or ""),
        "RETENTION_DAYS": _int(env.get("RETENTION_DAYS"), 30),
        # Identity check: two faces whose embeddings' cosine similarity is below this aren't
        # the same person. Kept on the server; the candidate's browser never sees it.
        "IDENTITY_THRESHOLD": _band(env.get("IDENTITY_THRESHOLD"), DEFAULT_IDENTITY_THRESHOLD),
        # ID check: a card face at or above ID_MATCH_THRESHOLD matches; from ID_WEAK_THRESHOLD
        # it's weak (carry on, for review); below, no match. Server only, like the above.
        "ID_MATCH_THRESHOLD": (id_match := _band(env.get("ID_MATCH_THRESHOLD"),
                                                 DEFAULT_ID_MATCH_THRESHOLD)),
        "ID_WEAK_THRESHOLD": min(_band(env.get("ID_WEAK_THRESHOLD"), DEFAULT_ID_WEAK_THRESHOLD),
                                 id_match),
        # ID photos are deleted this many days after the result is released (or after
        # RETENTION_DAYS from the exam, if no result is ever released).
        "ID_RETENTION_DAYS": max(_int(env.get("ID_RETENTION_DAYS"), 7), 0),
        "RETENTION_ON_STARTUP": _bool(env.get("RETENTION_ON_STARTUP"), True),
        "STALE_SESSION_MINUTES": _int(env.get("STALE_SESSION_MINUTES"), 10),
        "MAX_SNAPSHOT_BYTES": _int(env.get("MAX_SNAPSHOT_BYTES"), 750_000),
        "MAX_CONTENT_LENGTH": 1_000_000,
        # Email to candidates (receipts and results). mailjet | brevo | resend | console;
        # console writes each email to EMAIL_OUTBOX_DIR instead of sending it, and is the
        # default locally.
        "EMAIL_PROVIDER": (env.get("EMAIL_PROVIDER")
                           or ("brevo" if production else "console")).strip().lower(),
        "EMAIL_API_KEY": (env.get("EMAIL_API_KEY") or "").strip(),
        "EMAIL_API_SECRET": (env.get("EMAIL_API_SECRET") or "").strip(),  # Mailjet only
        "EMAIL_FROM": (env.get("EMAIL_FROM") or "").strip(),
        "EMAIL_FROM_NAME": (env.get("EMAIL_FROM_NAME") or "IntelliProctor").strip(),
        "EMAIL_MAX_PER_MINUTE": max(1, _int(env.get("EMAIL_MAX_PER_MINUTE"), 30)),
        "EMAIL_OUTBOX_DIR": env.get("EMAIL_OUTBOX_DIR") or str(ROOT_DIR / "instance" / "outbox"),
        # auto_clear drives: how long after a submit a clean result goes out by itself.
        "RESULT_AUTO_RELEASE_MINUTES": _int(env.get("RESULT_AUTO_RELEASE_MINUTES"), 30),
        "TRUSTED_PROXIES": _int(env.get("TRUSTED_PROXIES"), 1 if production else 0),
        # Header holding the visitor's address, e.g. CF-Connecting-IP behind Cloudflare. Only
        # set it when the host in front always overwrites it; otherwise visitors can fake it.
        "CLIENT_IP_HEADER": (env.get("CLIENT_IP_HEADER") or "").strip(),
        # Rate limiting (single worker, so in-memory storage is consistent)
        "RATELIMIT_ENABLED": _bool(env.get("RATELIMIT_ENABLED"), True),
        "RATELIMIT_STORAGE_URI": env.get("RATELIMIT_STORAGE_URI") or "memory://",
        "RATELIMIT_HEADERS_ENABLED": True,
        # Cookies
        "SESSION_COOKIE_HTTPONLY": True,
        "SESSION_COOKIE_SAMESITE": "Lax",
        "SESSION_COOKIE_SECURE": production,
        "REMEMBER_COOKIE_HTTPONLY": True,
        "REMEMBER_COOKIE_SECURE": production,
        "PREFERRED_URL_SCHEME": "https" if production else "http",
        "WTF_CSRF_TIME_LIMIT": None,
        "TEMPLATES_AUTO_RELOAD": not production,
    }


def finalize_secret_key(config: dict) -> None:
    """Require SECRET_KEY in production; generate a throwaway one in development."""
    if config.get("SECRET_KEY"):
        return
    if config.get("PRODUCTION"):
        raise RuntimeError("SECRET_KEY must be set when APP_ENV=production")
    config["SECRET_KEY"] = secrets.token_urlsafe(32)
    log.warning("SECRET_KEY not set; using a random key (sessions reset on restart).")
