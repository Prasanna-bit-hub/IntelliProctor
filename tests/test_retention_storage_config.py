import runpy
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
import requests
from conftest import event_body, jpeg_bytes

from intelliproctor.config import (
    ROOT_DIR,
    build_config,
    engine_options,
    finalize_secret_key,
    normalize_database_url,
    parse_exam_codes,
)
from intelliproctor.extensions import db
from intelliproctor.models import Event
from intelliproctor.services import cleanup_snapshots
from intelliproctor.storage import LocalStorage, StorageError, SupabaseStorage, snapshot_key

SID = "11111111-1111-4111-8111-111111111111"
EID = "22222222-2222-4222-8222-222222222222"


# --------------------------------------------------------------------------- retention

def _event_with_snapshot(client, session_id, headers):
    body = event_body("no_face", duration_ms=3000)
    client.post(f"/api/sessions/{session_id}/events", headers=headers, json=body)
    client.post(f"/api/sessions/{session_id}/events/{body['id']}/snapshot", data=jpeg_bytes(),
                headers={**headers, "Content-Type": "image/jpeg"})
    return body["id"]


def test_retention_deletes_only_old_snapshots(client, app, candidate):
    session_id, headers = candidate
    old_id = _event_with_snapshot(client, session_id, headers)
    new_id = _event_with_snapshot(client, session_id, headers)
    uploads = Path(app.config["UPLOAD_DIR"]) / session_id
    with app.app_context():
        db.session.get(Event, old_id).started_at -= timedelta(days=45)
        db.session.commit()
        assert cleanup_snapshots(days=30, dry_run=True) == 1
        assert (uploads / f"{old_id}.jpg").exists()
        assert cleanup_snapshots(days=30) == 1
        old = db.session.get(Event, old_id)
        assert old.snapshot_url is None and old.meta["snapshot_purged"] is True
        assert db.session.get(Event, new_id).snapshot_url
    assert not (uploads / f"{old_id}.jpg").exists()
    assert (uploads / f"{new_id}.jpg").exists()


def test_cleanup_cli(app, client, candidate):
    session_id, headers = candidate
    _event_with_snapshot(client, session_id, headers)
    runner = app.test_cli_runner()
    result = runner.invoke(args=["cleanup-snapshots", "--days", "0", "--dry-run"])
    assert "Would delete 1 snapshot(s)" in result.output
    result = runner.invoke(args=["cleanup-snapshots", "--days", "0"])
    assert "Deleted 1 snapshot(s)" in result.output


# --------------------------------------------------------------------------- storage

def test_local_storage_refuses_unsafe_keys(tmp_path):
    store = LocalStorage(tmp_path)
    for key in ("../evil.jpg", f"{SID}/../../x.jpg", f"{SID}/{EID}.png", "a/b.jpg", ""):
        with pytest.raises(StorageError):
            store.save(key, b"x")
    key = snapshot_key(SID, EID)
    store.save(key, b"data")
    assert store.read(key) == b"data"
    assert store.delete_many([key, "../nope.jpg"]) == 1
    assert store.read(key) is None


class FakeResponse:
    def __init__(self, status=200, body=None, content=b""):
        self.status_code, self._body, self.content, self.text = status, body or {}, content, ""

    def json(self):
        return self._body


class FakeHTTP:
    def __init__(self, responses=None):
        self.calls, self.responses = [], responses or {}

    def _record(self, method, url, **kw):
        self.calls.append((method, url, kw))
        return self.responses.get(method, FakeResponse())

    def post(self, url, **kw):
        return self._record("POST", url, **kw)

    def get(self, url, **kw):
        return self._record("GET", url, **kw)

    def delete(self, url, **kw):
        return self._record("DELETE", url, **kw)


def test_supabase_new_secret_key_goes_in_apikey_header_only():
    http = FakeHTTP()
    store = SupabaseStorage("https://abc.supabase.co/", "sb_secret_xyz", "snapshots", http=http)
    store.save(snapshot_key(SID, EID), b"jpeg")
    method, url, kw = http.calls[0]
    assert url == f"https://abc.supabase.co/storage/v1/object/snapshots/{SID}/{EID}.jpg"
    assert kw["headers"]["apikey"] == "sb_secret_xyz"
    assert "Authorization" not in kw["headers"]
    assert kw["headers"]["Content-Type"] == "image/jpeg"


def test_supabase_legacy_jwt_also_sends_bearer():
    store = SupabaseStorage("https://abc.supabase.co", "eyJhbGciOi.legacy", "b", http=FakeHTTP())
    assert store.headers["Authorization"] == "Bearer eyJhbGciOi.legacy"


def test_supabase_signed_url_and_delete():
    http = FakeHTTP({"POST": FakeResponse(body={"signedURL": "/object/sign/b/k?token=t"})})
    store = SupabaseStorage("https://abc.supabase.co", "sb_secret_x", "b", ttl=120, http=http)
    url = store.signed_url(snapshot_key(SID, EID))
    assert url == "https://abc.supabase.co/storage/v1/object/sign/b/k?token=t"
    assert http.calls[0][2]["json"] == {"expiresIn": 120}
    assert store.delete_many([snapshot_key(SID, EID), "bad"]) == 1
    assert http.calls[-1][2]["json"] == {"prefixes": [f"{SID}/{EID}.jpg"]}


def test_supabase_errors_raise():
    http = FakeHTTP({"POST": FakeResponse(status=500)})
    store = SupabaseStorage("https://abc.supabase.co", "sb_secret_x", "b", http=http)
    with pytest.raises(StorageError):
        store.save(snapshot_key(SID, EID), b"x")


def test_supabase_being_unreachable_is_a_storage_error():
    class Offline(FakeHTTP):
        def _record(self, *args, **kw):
            raise requests.ConnectionError("no route to host")

    store = SupabaseStorage("https://abc.supabase.co", "sb_secret_x", "b", http=Offline())
    key = snapshot_key(SID, EID)
    for call in (lambda: store.save(key, b"x"), lambda: store.read(key),
                 lambda: store.signed_url(key), lambda: store.delete_many([key])):
        with pytest.raises(StorageError):
            call()


# --------------------------------------------------------------------------- config

def test_database_url_normalisation():
    assert normalize_database_url("postgres://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
    assert normalize_database_url("postgresql://u:p@h/db") == "postgresql+psycopg://u:p@h/db"
    assert normalize_database_url("sqlite:///x.db") == "sqlite:///x.db"


def test_postgres_pool_stays_small_and_sqlite_is_left_alone():
    options = engine_options("postgresql+psycopg://u:p@h/db")
    assert options["pool_size"] + options["max_overflow"] <= 6
    assert engine_options("sqlite:///x.db") == {"pool_pre_ping": True, "hide_parameters": True}
    config = build_config({"DATABASE_URL": " postgres://u:p@h/db\n"})
    assert config["SQLALCHEMY_DATABASE_URI"] == "postgresql+psycopg://u:p@h/db"
    assert config["SQLALCHEMY_ENGINE_OPTIONS"]["pool_size"]


def test_origin_defaults_to_the_render_url():
    render = {"RENDER_EXTERNAL_URL": "https://app.onrender.com"}
    assert build_config(render)["APP_ORIGIN"] == "https://app.onrender.com"
    custom = {**render, "APP_ORIGIN": "https://exams.example.org/"}
    assert build_config(custom)["APP_ORIGIN"] == "https://exams.example.org"


def test_gunicorn_worker_drops_inherited_connections_and_starts_cleanup(app, monkeypatch):
    """Render preloads the app; a worker must not reuse the parent's connections."""
    hooks = runpy.run_path(str(ROOT_DIR / "gunicorn.conf.py"))
    started = []
    monkeypatch.setattr("intelliproctor.start_background_jobs", started.append)
    with app.app_context():
        pool = db.engine.pool
        hooks["post_worker_init"](SimpleNamespace(wsgi=app))
        assert db.engine.pool is not pool
        assert db.session.scalar(db.select(db.func.count()).select_from(Event)) == 0
    assert started == [app]


def test_exam_code_parsing():
    exams = parse_exam_codes("demo-101=Sample Exam:30, CS-2=Algorithms ,BAD=, =x")
    assert exams["DEMO-101"] == {"code": "DEMO-101", "name": "Sample Exam", "duration_min": 30}
    assert exams["CS-2"]["name"] == "Algorithms" and exams["CS-2"]["duration_min"] == 20
    assert exams["BAD"]["name"] == "BAD"
    assert "" not in exams


def test_production_requires_secret_key_and_explicit_exam_codes():
    config = build_config({"APP_ENV": "production"})
    assert config["EXAMS"] == {}
    assert config["SESSION_COOKIE_SECURE"] is True
    with pytest.raises(RuntimeError):
        finalize_secret_key(config)
    dev = build_config({})
    assert "DEMO-101" in dev["EXAMS"]
    finalize_secret_key(dev)
    assert dev["SECRET_KEY"]
