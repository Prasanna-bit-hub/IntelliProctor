from datetime import timedelta
from pathlib import Path

from conftest import ADMIN_EMAIL, csrf_from, event_body, jpeg_bytes, login, new_candidate

from intelliproctor.cli import seed_admin
from intelliproctor.extensions import db, socketio
from intelliproctor.models import Admin, Event, ExamSession, utcnow
from intelliproctor.scoring import compute_score


def add_event(client, session_id, headers, **kw):
    body = event_body(**kw)
    resp = client.post(f"/api/sessions/{session_id}/events", headers=headers, json=body)
    assert resp.status_code in (200, 201), resp.get_json()
    return body["id"]


# --------------------------------------------------------------------------- auth

def test_admin_pages_require_login(client):
    resp = client.get("/admin/sessions")
    assert resp.status_code == 302 and "/admin/login" in resp.headers["Location"]
    api = client.get("/admin/api/sessions")
    assert api.status_code == 401 and api.get_json()["error"] == "unauthorized"
    assert client.get("/admin/snapshots/whatever").status_code == 401


def test_the_components_bench_is_for_admins_and_has_every_part(client, admin_client):
    resp = client.get("/admin/components")
    assert resp.status_code == 302 and "/admin/login" in resp.headers["Location"]
    page = admin_client.get("/admin/components").get_data(as_text=True)
    for n in range(1, 11):
        assert f"{n:02d} / 10" in page
    for name in ("Toggle squash", "Hold to confirm", "Magnetic", "Tab pill glide",
                 "Skeleton handoff", "Button to progress", "Origin-aware menu",
                 "Search expand", "Velocity tilt", "Liquid shield"):
        assert name in page
    # Real controls underneath: a switch, a held button with its description, a slider.
    assert 'role="switch" aria-checked="true"' in page
    assert "Press and hold for 1 second." in page and 'type="range"' in page


def test_admin_is_seeded_from_env_with_a_hashed_password(app):
    with app.app_context():
        admin = db.session.query(Admin).filter_by(email=ADMIN_EMAIL).one()
        assert admin.password_hash != "correct-horse-battery"
        assert admin.check_password("correct-horse-battery")
        seed_admin(ADMIN_EMAIL, "a-new-password-123")  # env value changed -> password reset
        assert admin.check_password("a-new-password-123")
        assert db.session.query(Admin).count() == 1


def test_login_rejects_bad_credentials(client):
    resp = login(client, password="wrong")
    assert resp.status_code == 401
    assert "don&#39;t match" in resp.get_data(as_text=True)
    assert login(client, email="nobody@example.com").status_code == 401
    assert client.get("/admin/api/sessions").status_code == 401


def test_login_requires_csrf_token(client):
    resp = client.post("/admin/login", data={"email": ADMIN_EMAIL,
                                             "password": "correct-horse-battery"})
    assert resp.status_code == 400


def test_login_success_and_safe_redirects(client):
    resp = login(client, next_url="//evil.example.com/")
    assert resp.status_code == 302
    assert resp.headers["Location"] == "/admin/sessions"
    assert client.get("/admin/api/sessions").status_code == 200


def test_logout(admin_client):
    page = admin_client.get("/admin/sessions").get_data(as_text=True)
    resp = admin_client.post("/admin/logout", data={"csrf_token": csrf_from(page)})
    assert resp.status_code == 302
    assert admin_client.get("/admin/api/sessions").status_code == 401


# --------------------------------------------------------------------------- sessions API

def test_sessions_list_shows_live_score_and_counts(admin_client, client, candidate):
    session_id, headers = candidate
    add_event(client, session_id, headers, event_type="no_face", duration_ms=8000, ongoing=False)
    data = admin_client.get("/admin/api/sessions").get_json()
    row = data["sessions"][0]
    assert row["id"] == session_id
    assert row["integrity_score"] == 88 and row["verdict"] == "REVIEW"
    assert row["event_count"] == 1
    assert row["severity_counts"] == {"high": 1, "medium": 0, "low": 0}
    assert row["phase"] == "exam"
    # The drive's line for Eligible, which the list colours integrity below.
    assert row["min_integrity"] == 70
    assert data["counts"] == {"CLEAN": 0, "REVIEW": 1, "FLAGGED": 0, "live": 1, "all": 1}
    assert admin_client.get("/admin/api/sessions?verdict=CLEAN").get_json()["sessions"] == []


def test_session_detail_score_matches_the_score_function(admin_client, client, app, candidate):
    session_id, headers = candidate
    add_event(client, session_id, headers, event_type="no_face", duration_ms=8000, ongoing=False)
    add_event(client, session_id, headers, event_type="gaze_away", duration_ms=6000, ongoing=False)
    detail = admin_client.get(f"/admin/api/sessions/{session_id}").get_json()
    with app.app_context():
        expected = compute_score(db.session.get(ExamSession, session_id).events)
    assert detail["score"]["score"] == expected.score == 85  # 100 - 12 - 3
    assert detail["session"]["integrity_score"] == expected.score
    assert [b["explanation"] for b in detail["score"]["breakdown"]] == [
        "−12: No face visible, 8 s total",
        "−3: Looking away from screen, 6 s total",
    ]
    assert len(detail["events"]) == 2
    assert admin_client.get("/admin/api/sessions/does-not-exist").status_code == 404


def test_stale_live_sessions_are_terminated(admin_client, client, app):
    session_id, _ = new_candidate(client)
    with app.app_context():
        session = db.session.get(ExamSession, session_id)
        session.last_seen_at = utcnow() - timedelta(minutes=30)
        db.session.commit()
    row = admin_client.get("/admin/api/sessions").get_json()["sessions"][0]
    assert row["status"] == "terminated"


# --------------------------------------------------------------------------- mutations

def test_verdict_override_requires_csrf_and_a_note(admin_client, candidate):
    session_id, _ = candidate
    url = f"/admin/api/sessions/{session_id}/verdict"
    assert admin_client.post(url, json={"verdict": "FLAGGED", "note": "x"}).status_code == 400
    csrf = {"X-CSRFToken": admin_client.csrf}
    resp = admin_client.post(url, json={"verdict": "FLAGGED"}, headers=csrf)
    assert resp.status_code == 400 and resp.get_json()["error"] == "note_required"
    assert admin_client.post(url, json={"verdict": "MAYBE", "note": "x"},
                             headers=csrf).status_code == 400

    resp = admin_client.post(url, json={"verdict": "FLAGGED", "note": "Phone visible"},
                             headers=csrf)
    body = resp.get_json()
    assert body["session"]["verdict"] == "FLAGGED"
    assert body["session"]["computed_verdict"] == "CLEAN"
    assert admin_client.get("/admin/api/sessions?verdict=FLAGGED").get_json()["sessions"]

    cleared = admin_client.post(url, json={"verdict": None}, headers=csrf).get_json()
    assert cleared["session"]["verdict"] == "CLEAN"
    assert cleared["session"]["verdict_override"] is None


def test_delete_session_removes_events_and_snapshots(admin_client, client, app, candidate):
    session_id, headers = candidate
    event_id = add_event(client, session_id, headers, event_type="no_face", duration_ms=3000)
    client.post(f"/api/sessions/{session_id}/events/{event_id}/snapshot", data=jpeg_bytes(),
                headers={**headers, "Content-Type": "image/jpeg"})
    stored = Path(app.config["UPLOAD_DIR"]) / session_id / f"{event_id}.jpg"
    assert stored.exists()

    url = f"/admin/api/sessions/{session_id}"
    assert admin_client.delete(url).status_code == 400  # no CSRF header
    resp = admin_client.delete(url, headers={"X-CSRFToken": admin_client.csrf})
    assert resp.get_json() == {"deleted": True, "snapshots_removed": 1}
    assert not stored.exists() and not stored.parent.exists()
    with app.app_context():
        assert db.session.get(ExamSession, session_id) is None
        assert db.session.get(Event, event_id) is None


def test_terminate_stops_the_candidate(admin_client, client, candidate):
    session_id, headers = candidate
    resp = admin_client.post(f"/admin/api/sessions/{session_id}/terminate",
                             headers={"X-CSRFToken": admin_client.csrf})
    assert resp.get_json()["session"]["status"] == "terminated"
    late = client.post(f"/api/sessions/{session_id}/events", headers=headers, json=event_body())
    assert late.status_code == 409
    beat = client.post(f"/api/sessions/{session_id}/heartbeat", headers=headers)
    assert beat.get_json()["status"] == "terminated"


def test_snapshot_route_serves_evidence_to_admins_only(admin_client, client, candidate):
    session_id, headers = candidate
    event_id = add_event(client, session_id, headers, event_type="no_face", duration_ms=3000)
    client.post(f"/api/sessions/{session_id}/events/{event_id}/snapshot", data=jpeg_bytes(),
                headers={**headers, "Content-Type": "image/jpeg"})
    resp = admin_client.get(f"/admin/snapshots/{event_id}")
    assert resp.status_code == 200 and resp.mimetype == "image/jpeg"
    assert resp.data[:3] == b"\xff\xd8\xff"
    assert "private" in resp.headers["Cache-Control"]
    assert client.get(f"/admin/snapshots/{event_id}").status_code == 401
    assert admin_client.get("/admin/snapshots/missing").status_code == 404


# --------------------------------------------------------------------------- realtime

def test_anonymous_sockets_are_refused(app):
    sock = socketio.test_client(app, namespace="/admin")
    assert not sock.is_connected("/admin")


def test_admin_socket_receives_live_events(app, admin_client, client, candidate):
    session_id, headers = candidate
    sock = socketio.test_client(app, namespace="/admin", flask_test_client=admin_client)
    assert sock.is_connected("/admin")
    sock.get_received("/admin")
    add_event(client, session_id, headers, event_type="no_face", duration_ms=8000, ongoing=False)
    updates = [m for m in sock.get_received("/admin") if m["name"] == "session:update"]
    assert updates, "no live update received"
    payload = updates[-1]["args"][0]
    assert payload["session"]["id"] == session_id
    assert payload["session"]["integrity_score"] == 88
    assert payload["event"]["type"] == "no_face" and payload["event"]["duration_ms"] == 8000
    sock.disconnect("/admin")
