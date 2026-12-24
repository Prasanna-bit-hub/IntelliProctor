import io
import os
import re
import time
import uuid
from datetime import timedelta

import pytest
from PIL import Image
from sqlalchemy import create_engine, text

from intelliproctor import create_app
from intelliproctor.config import engine_options, normalize_database_url
from intelliproctor.extensions import db, limiter
from intelliproctor.models import ExamSession

ADMIN_EMAIL = "admin@example.com"
ADMIN_PASSWORD = "correct-horse-battery"
ENV_VARS = (
    "APP_ENV", "SECRET_KEY", "DATABASE_URL", "STORAGE_BACKEND", "UPLOAD_DIR", "SUPABASE_URL",
    "SUPABASE_SECRET_KEY", "ADMIN_EMAIL", "ADMIN_PASSWORD", "APP_ORIGIN", "EXAM_CODES",
    "RETENTION_DAYS", "RENDER_EXTERNAL_URL", "CLIENT_IP_HEADER", "TRUSTED_PROXIES",
    "EMAIL_PROVIDER", "EMAIL_API_KEY", "EMAIL_API_SECRET", "EMAIL_FROM", "EMAIL_FROM_NAME",
    "EMAIL_MAX_PER_MINUTE",
    "EMAIL_OUTBOX_DIR", "RESULT_AUTO_RELEASE_MINUTES", "IDENTITY_THRESHOLD",
    "ID_MATCH_THRESHOLD", "ID_WEAK_THRESHOLD", "ID_RETENTION_DAYS",
)


# Set to run the whole suite on Postgres instead of SQLite (CI does). It is wiped for each
# app, so only a database on this machine is accepted.
TEST_DATABASE_URL = normalize_database_url(os.environ.get("TEST_DATABASE_URL", ""))


def empty_postgres(url):
    engine = create_engine(url)
    assert engine.url.host in ("localhost", "127.0.0.1"), "TEST_DATABASE_URL must be local"
    with engine.begin() as conn:
        conn.execute(text("DROP SCHEMA public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    engine.dispose()


def make_app(tmp_path, **overrides):
    if TEST_DATABASE_URL:
        empty_postgres(TEST_DATABASE_URL)
    database_url = TEST_DATABASE_URL or f"sqlite:///{(tmp_path / 'test.db').as_posix()}"
    config = {
        "TESTING": True,
        "SECRET_KEY": "test-secret",
        "SQLALCHEMY_DATABASE_URI": database_url,
        "SQLALCHEMY_ENGINE_OPTIONS": engine_options(database_url),
        "UPLOAD_DIR": str(tmp_path / "uploads"),
        "STORAGE_BACKEND": "local",
        "ADMIN_EMAIL": ADMIN_EMAIL,
        "ADMIN_PASSWORD": ADMIN_PASSWORD,
        "EXAMS": {"DEMO-101": {"code": "DEMO-101", "name": "Sample Exam", "duration_min": 20}},
        "RATELIMIT_ENABLED": False,
        "RETENTION_ON_STARTUP": False,
        "EMAIL_PROVIDER": "console",
        "EMAIL_OUTBOX_DIR": str(tmp_path / "outbox"),
    }
    config.update(overrides)
    return create_app(config)


def reset_limits():
    if getattr(limiter, "_storage", None) is not None:
        limiter.reset()


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for var in ENV_VARS:
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def app(tmp_path):
    application = make_app(tmp_path)
    reset_limits()
    yield application
    with application.app_context():
        db.session.remove()
        db.engine.dispose()


@pytest.fixture
def client(app):
    return app.test_client()


# --------------------------------------------------------------------------- helpers

def csrf_from(html: str) -> str:
    match = re.search(r'name="csrf_token" type="hidden" value="([^"]+)"', html) or re.search(
        r'<meta name="csrf-token" content="([^"]+)"', html
    )
    assert match, "no CSRF token in page"
    return match.group(1)


def login(client, email=ADMIN_EMAIL, password=ADMIN_PASSWORD, next_url=None):
    page = client.get("/admin/login")
    token = csrf_from(page.get_data(as_text=True))
    url = "/admin/login" + (f"?next={next_url}" if next_url else "")
    return client.post(url, data={"email": email, "password": password, "csrf_token": token})


@pytest.fixture
def admin_client(app):
    c = app.test_client()
    resp = login(c)
    assert resp.status_code == 302
    page = c.get("/admin/sessions").get_data(as_text=True)
    c.csrf = csrf_from(page)
    return c


def new_candidate(client, **fields):
    body = {"candidate_name": "Ada Lovelace", "candidate_id": "S-1001",
            "exam_code": "DEMO-101", "consent": True,
            "email": "ada@example.com", "email_confirm": "ada@example.com"}
    body.update(fields)
    resp = client.post("/api/sessions", json=body)
    assert resp.status_code == 201, resp.get_json()
    data = resp.get_json()
    return data["session_id"], {"Authorization": f"Bearer {data['token']}"}


def start_exam(client, session_id, headers):
    resp = client.post(f"/api/sessions/{session_id}/start", headers=headers,
                       json={"calibration": {"yaw": 1.5, "pitch": -2.0, "samples": 30}})
    assert resp.status_code == 200, resp.get_json()
    return resp.get_json()


def backdate_session(app, session_id, minutes=10):
    """Pretend the exam began a while ago, so multi-second events are plausible."""
    with app.app_context():
        session = db.session.get(ExamSession, session_id)
        session.created_at -= timedelta(minutes=minutes)
        session.started_at -= timedelta(minutes=minutes)
        db.session.commit()


@pytest.fixture
def candidate(app, client):
    session_id, headers = new_candidate(client)
    start_exam(client, session_id, headers)
    backdate_session(app, session_id)
    return session_id, headers


def now_ms() -> int:
    return int(time.time() * 1000)


def event_body(event_type="gaze_away", event_id=None, duration_ms=2000, ongoing=True,
               age_ms=None, clock_offset_ms=0, **extra):
    client_now = now_ms() + clock_offset_ms
    age = duration_ms if age_ms is None else age_ms
    body = {
        "id": event_id or str(uuid.uuid4()),
        "type": event_type,
        "started_at": client_now - age,
        "client_now": client_now,
        "duration_ms": duration_ms,
        "ongoing": ongoing,
    }
    body.update(extra)
    return body


def jpeg_bytes(width=64, height=48, color=(200, 120, 40), fmt="JPEG") -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buf, fmt)
    return buf.getvalue()


def get_paper(client, session_id, headers) -> dict:
    resp = client.get(f"/api/sessions/{session_id}/paper", headers=headers)
    assert resp.status_code == 200, resp.get_json()
    return resp.get_json()


def open_question(client, session_id, headers, question_id):
    return client.post(f"/api/sessions/{session_id}/questions/{question_id}/open", headers=headers)


def read_questions(client, session_id, headers) -> list[dict]:
    """Every question as the candidate reads it: opened one by one, in the paper's order."""
    out = []
    for item in get_paper(client, session_id, headers)["questions"]:
        resp = open_question(client, session_id, headers, item["id"])
        assert resp.status_code == 200, resp.get_json()
        out.append(resp.get_json()["question"])
    return out


def save_answer(client, session_id, headers, question_id, option):
    return client.put(f"/api/sessions/{session_id}/answers/{question_id}", headers=headers,
                      json={"option": option})


def admin_json(admin_client, method, url, json=None):
    return admin_client.open(url, method=method, json=json,
                             headers={"X-CSRFToken": admin_client.csrf})


def make_single_track(admin_client, exam_id):
    """Trim a new drive (the eight standard tracks, with placeholders) to one track holding
    no questions, the way a plain exam starts. Returns the drive's detail."""
    url = f"/admin/api/exams/{exam_id}"
    for track in admin_client.get(url).get_json()["exam"]["tracks"][1:]:
        resp = admin_json(admin_client, "DELETE", f"{url}/tracks/{track['id']}")
        assert resp.status_code == 200, resp.get_json()
    for q in admin_client.get(url).get_json()["exam"]["questions"]:
        resp = admin_json(admin_client, "DELETE", f"{url}/questions/{q['id']}")
        assert resp.status_code == 200, resp.get_json()
    return admin_client.get(url).get_json()["exam"]
