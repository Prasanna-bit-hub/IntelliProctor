import uuid
from pathlib import Path

from conftest import (
    backdate_session,
    event_body,
    jpeg_bytes,
    make_app,
    new_candidate,
    reset_limits,
    start_exam,
)

from intelliproctor.extensions import db
from intelliproctor.models import Event, ExamSession
from intelliproctor.rules import public_rules
from intelliproctor.scoring import compute_score


def events_url(session_id):
    return f"/api/sessions/{session_id}/events"


# --------------------------------------------------------------------------- rules

def test_rules_endpoint_serves_rules_json_with_etag(client):
    resp = client.get("/api/rules")
    assert resp.status_code == 200
    assert resp.get_json() == public_rules()
    assert resp.headers["Cache-Control"] == "no-cache"
    again = client.get("/api/rules", headers={"If-None-Match": resp.headers["ETag"]})
    assert again.status_code == 304


# --------------------------------------------------------------------------- session creation

def test_create_session_returns_token_and_exam(client, app):
    resp = client.post("/api/sessions", json={
        "candidate_name": "  Ada\x07 Lovelace ", "candidate_id": "S-1",
        "exam_code": "demo-101", "consent": True,
        "email": " Ada@Example.COM ", "email_confirm": "ada@example.com",
    })
    assert resp.status_code == 201
    data = resp.get_json()
    assert data["exam"] == {"code": "DEMO-101", "name": "Sample Exam", "duration_min": 20,
                            "question_count": 5}
    assert data["token"]
    with app.app_context():
        session = db.session.get(ExamSession, data["session_id"])
        assert session.candidate_name == "Ada Lovelace"
        assert session.status == "live" and session.started_at is None
        assert session.email == "Ada@example.com"
    assert data["email"] == "A•••••@example.com" and data["choose_track"] is False
    assert data["track"]["name"] == "General"


def test_create_session_validates_input(client):
    base = {"candidate_name": "Ada", "candidate_id": "1", "exam_code": "DEMO-101", "consent": True,
            "email": "ada@example.com", "email_confirm": "ADA@example.com"}
    cases = [
        ({**base, "email": "ada@example"}, 400, "invalid_field"),
        ({**base, "email": None}, 400, "invalid_field"),
        ({**base, "email_confirm": "ada@example.org"}, 400, "invalid_field"),
        ({**base, "email_confirm": None}, 400, "invalid_field"),
        ({**base, "consent": False}, 400, "consent_required"),
        ({**base, "consent": "yes"}, 400, "consent_required"),
        ({**base, "exam_code": "NOPE"}, 404, "unknown_exam_code"),
        ({**base, "candidate_name": "   "}, 400, "missing_field"),
        ({**base, "candidate_name": "x" * 121}, 400, "invalid_field"),
        ({**base, "candidate_id": 42}, 400, "invalid_field"),
    ]
    for body, status, error in cases:
        resp = client.post("/api/sessions", json=body)
        assert resp.status_code == status, body
        assert resp.get_json()["error"] == error
    assert client.post("/api/sessions", data="not json").status_code == 400


# --------------------------------------------------------------------------- tokens

def test_session_endpoints_require_matching_token(client):
    session_id, headers = new_candidate(client)
    other_id, other_headers = new_candidate(client, candidate_id="S-2")
    url = f"/api/sessions/{session_id}/heartbeat"
    assert client.post(url).status_code == 401
    assert client.post(url, headers={"Authorization": "Bearer junk"}).status_code == 401
    assert client.post(url, headers=other_headers).status_code == 403
    assert client.post(url, headers=headers).status_code == 200


def test_start_is_idempotent_and_stores_calibration(client, app):
    session_id, headers = new_candidate(client)
    first = start_exam(client, session_id, headers)
    second = start_exam(client, session_id, headers)
    assert first["started_at"] == second["started_at"]
    assert first["duration_min"] == 20
    with app.app_context():
        assert db.session.get(ExamSession, session_id).calibration["yaw"] == 1.5


def test_start_rejects_non_numeric_calibration(client):
    session_id, headers = new_candidate(client)
    resp = client.post(f"/api/sessions/{session_id}/start", headers=headers,
                       json={"calibration": {"yaw": "left"}})
    assert resp.status_code == 400


# --------------------------------------------------------------------------- events

def test_events_rejected_before_exam_starts(client):
    session_id, headers = new_candidate(client)
    resp = client.post(events_url(session_id), headers=headers, json=event_body())
    assert resp.status_code == 409
    assert resp.get_json()["error"] == "exam_not_started"


def test_looking_away_five_seconds_is_one_event_with_its_duration(client, app, candidate):
    session_id, headers = candidate
    event_id = str(uuid.uuid4())
    # The engine reports the event once the 2 s persistence window is crossed ...
    start = client.post(events_url(session_id), headers=headers,
                        json=event_body("gaze_away", event_id, duration_ms=2000, ongoing=True))
    assert start.status_code == 201 and start.get_json()["created"] is True
    # ... and again when the candidate looks back, 5 s after it began.
    end = client.post(events_url(session_id), headers=headers,
                      json=event_body("gaze_away", event_id, duration_ms=5000, ongoing=False))
    assert end.status_code == 200 and end.get_json()["created"] is False

    with app.app_context():
        events = db.session.query(Event).filter_by(session_id=session_id).all()
        assert len(events) == 1
        assert events[0].duration_ms == 5000
        assert events[0].ongoing is False
        session = db.session.get(ExamSession, session_id)
        assert session.integrity_score == 98  # 5 s x 0.5 = 2.5 -> 97.5 -> 98


def test_severity_comes_from_rules_not_client(client, app, candidate):
    session_id, headers = candidate
    body = event_body("no_face", severity="low", duration_ms=3000)
    resp = client.post(events_url(session_id), headers=headers, json=body)
    assert resp.get_json()["severity"] == "high"
    with app.app_context():
        assert db.session.get(Event, body["id"]).severity == "high"


def test_duration_never_shrinks_and_ended_events_stay_ended(client, app, candidate):
    session_id, headers = candidate
    event_id = str(uuid.uuid4())
    client.post(events_url(session_id), headers=headers,
                json=event_body("head_turned", event_id, duration_ms=4000, ongoing=False))
    client.post(events_url(session_id), headers=headers,
                json=event_body("head_turned", event_id, duration_ms=2500, ongoing=True))
    with app.app_context():
        event = db.session.get(Event, event_id)
        assert (event.duration_ms, event.ongoing) == (4000, False)


def test_duration_is_clamped_to_the_server_clock(client, app, candidate):
    session_id, headers = candidate
    body = event_body("no_face", duration_ms=600_000, age_ms=1000)
    client.post(events_url(session_id), headers=headers, json=body)
    with app.app_context():
        assert db.session.get(Event, body["id"]).duration_ms <= 3500


def test_client_clock_skew_is_cancelled(client, app, candidate):
    session_id, headers = candidate
    body = event_body("gaze_away", duration_ms=3000, clock_offset_ms=3_600_000)  # 1 h fast
    client.post(events_url(session_id), headers=headers, json=body)
    with app.app_context():
        event = db.session.get(Event, body["id"])
        session = db.session.get(ExamSession, session_id)
        assert session.started_at <= event.started_at
        assert abs((event.created_at - event.started_at).total_seconds() - 3) < 2


def test_event_validation(client, candidate):
    session_id, headers = candidate
    bad = [
        event_body(event_type="teleporting"),
        {**event_body(), "id": "not-a-uuid"},
        {**event_body(), "duration_ms": -5},
        {**event_body(), "ongoing": "yes"},
        {**event_body(), "confidence": 3},
        {**event_body(), "meta": {"x": "y" * 3000}},
        {**event_body(), "started_at": "yesterday"},
    ]
    for body in bad:
        assert client.post(events_url(session_id), headers=headers, json=body).status_code == 400


def test_event_id_cannot_be_reused_by_another_session(client, app, candidate):
    session_id, headers = candidate
    other_id, other_headers = new_candidate(client, candidate_id="S-2")
    start_exam(client, other_id, other_headers)
    backdate_session(app, other_id)
    body = event_body()
    assert client.post(events_url(session_id), headers=headers, json=body).status_code == 201
    assert client.post(events_url(other_id), headers=other_headers, json=body).status_code == 409


# --------------------------------------------------------------------------- snapshots

def snapshot_url(session_id, event_id):
    return f"/api/sessions/{session_id}/events/{event_id}/snapshot"


def post_event(client, session_id, headers, **kw):
    body = event_body(**kw)
    assert client.post(events_url(session_id), headers=headers, json=body).status_code == 201
    return body["id"]


def test_snapshot_upload_is_validated_reencoded_and_stored(client, app, candidate):
    session_id, headers = candidate
    event_id = post_event(client, session_id, headers, event_type="no_face", duration_ms=3000)
    jpeg = jpeg_bytes()
    resp = client.post(snapshot_url(session_id, event_id), data=jpeg,
                       headers={**headers, "Content-Type": "image/jpeg"})
    assert resp.status_code == 201
    stored = Path(app.config["UPLOAD_DIR"]) / session_id / f"{event_id}.jpg"
    assert stored.exists() and stored.read_bytes()[:3] == b"\xff\xd8\xff"
    with app.app_context():
        assert db.session.get(Event, event_id).snapshot_url == f"{session_id}/{event_id}.jpg"
    again = client.post(snapshot_url(session_id, event_id), data=jpeg,
                        headers={**headers, "Content-Type": "image/jpeg"})
    assert again.status_code == 409


def test_snapshot_rejects_wrong_type_and_bad_bytes(client, app, candidate):
    session_id, headers = candidate
    event_id = post_event(client, session_id, headers)
    url = snapshot_url(session_id, event_id)
    jpeg_headers = {**headers, "Content-Type": "image/jpeg"}
    assert client.post(url, data=jpeg_bytes(fmt="PNG"),
                       headers={**headers, "Content-Type": "image/png"}).status_code == 415
    assert client.post(url, data=jpeg_bytes(fmt="PNG"), headers=jpeg_headers).status_code == 400
    assert client.post(url, data=b"\xff\xd8\xff" + b"garbage" * 50,
                       headers=jpeg_headers).status_code == 400
    assert client.post(url, data=b"", headers=jpeg_headers).status_code == 400
    app.config["MAX_SNAPSHOT_BYTES"] = 500
    assert client.post(url, data=jpeg_bytes(400, 300), headers=jpeg_headers).status_code == 400
    assert client.post(url, data=b"\xff" * 1_200_000, headers=jpeg_headers).status_code == 413


def test_snapshot_for_unknown_event_is_404(client, candidate):
    session_id, headers = candidate
    resp = client.post(snapshot_url(session_id, str(uuid.uuid4())), data=jpeg_bytes(),
                       headers={**headers, "Content-Type": "image/jpeg"})
    assert resp.status_code == 404


# --------------------------------------------------------------------------- finishing

def test_finish_closes_open_events_and_locks_the_session(client, app, candidate):
    session_id, headers = candidate
    body = event_body("no_face", duration_ms=3000, ongoing=True)
    client.post(events_url(session_id), headers=headers, json=body)
    first = client.get(f"/api/sessions/{session_id}/paper", headers=headers).get_json()
    question = first["questions"][0]
    answer = {question["id"]: question["options"][0]["id"]}
    resp = client.post(f"/api/sessions/{session_id}/finish", headers=headers,
                       json={"answers": answer})
    assert resp.get_json() == {"status": "completed"}  # no score shown to the candidate

    with app.app_context():
        session = db.session.get(ExamSession, session_id)
        assert session.status == "completed" and session.ended_at
        assert session.answers == answer
        assert session.graded_at is not None and session.marks_total == 5
        event = db.session.get(Event, body["id"])
        assert event.ongoing is False and event.duration_ms >= 3000
        assert session.integrity_score == compute_score(session.events).score

    late = client.post(events_url(session_id), headers=headers, json=event_body())
    assert late.status_code == 409 and late.get_json()["error"] == "session_closed"
    again = client.post(f"/api/sessions/{session_id}/finish", headers=headers, json={})
    assert again.status_code == 200
    beat = client.post(f"/api/sessions/{session_id}/heartbeat", headers=headers)
    assert beat.get_json()["status"] == "completed"


# --------------------------------------------------------------------------- rate limiting

def test_session_creation_is_rate_limited(tmp_path):
    app = make_app(tmp_path, RATELIMIT_ENABLED=True)
    reset_limits()
    client = app.test_client()
    body = {"candidate_name": "A", "candidate_id": "1", "exam_code": "DEMO-101", "consent": True,
            "email": "a@example.com", "email_confirm": "a@example.com"}
    codes = [client.post("/api/sessions", json={**body, "candidate_id": str(i)}).status_code
             for i in range(61)]
    assert codes[:60] == [201] * 60
    assert codes[60] == 429
    assert client.post("/api/sessions", json=body).get_json()["error"] == "too_many_requests"
    reset_limits()


def test_rate_limits_follow_the_visitor_not_the_proxy(tmp_path):
    """Behind Cloudflare every request has the same peer; the header tells visitors apart."""
    app = make_app(tmp_path, RATELIMIT_ENABLED=True, WTF_CSRF_ENABLED=False,
                   CLIENT_IP_HEADER="CF-Connecting-IP")
    reset_limits()
    client = app.test_client()

    def status(address):
        return client.post("/admin/login", data={}, headers={"CF-Connecting-IP": address}
                           ).status_code

    assert [status("203.0.113.7") for _ in range(11)][-1] == 429
    assert status("203.0.113.8") != 429
    assert [status("2001:db8::1") for _ in range(10)][-1] != 429
    assert status("2001:db8::2") == 429  # same /64, so the same visitor
    assert status("2001:db8:1::2") != 429
    reset_limits()


def test_visitor_address_header_is_ignored_unless_configured(tmp_path):
    app = make_app(tmp_path, RATELIMIT_ENABLED=True, WTF_CSRF_ENABLED=False)
    reset_limits()
    client = app.test_client()
    codes = [client.post("/admin/login", data={},
                         headers={"CF-Connecting-IP": f"203.0.113.{i}"}).status_code
             for i in range(11)]
    assert codes[-1] == 429
    reset_limits()


def test_security_headers_present(client):
    resp = client.get("/")
    csp = resp.headers["Content-Security-Policy"]
    assert "frame-ancestors 'none'" in csp and "script-src 'self'" in csp
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert "camera=(self)" in resp.headers["Permissions-Policy"]


def test_the_exam_shows_no_camera_preview(client):
    """The exam step has a "Proctoring active" marker, not a self-view. The detectors' video sits
    outside the steps (a hidden step is display:none) and is made transparent by CSS."""
    import re

    page = client.get("/").get_data(as_text=True)
    exam = page[page.index('id="step-exam"'):page.index('id="step-stopped"')]
    assert "Proctoring active" in exam and "<video" not in exam
    assert re.search(r'<video class="camera-feed" id="exam-camera"[^>]*aria-hidden="true"', page)
    css = client.get("/static/css/candidate.css").get_data(as_text=True)
    rule = css[css.index(".camera-feed {"):]
    rule = rule[:rule.index("}")]
    assert "opacity: 0" in rule and "width: 1px" in rule
    assert "display: none" not in rule and "visibility" not in rule


def test_dev_pages_are_not_registered_in_production(tmp_path):
    prod = make_app(tmp_path, APP_ENV="production", PRODUCTION=True)
    assert prod.test_client().get("/dev/detectors").status_code == 404


def test_models_and_vendor_files_get_long_cache_headers(client):
    resp = client.get("/static/models/yolov8n-320.onnx")
    assert resp.status_code == 200
    assert resp.headers["Cache-Control"] == "public, max-age=31536000, immutable"
    resp.close()
    vendor = client.get("/static/vendor/chart.js@4.6.3/chart.umd.min.js")
    assert "immutable" in vendor.headers["Cache-Control"]
    vendor.close()


def test_start_sends_the_server_clock_and_keeps_the_original_deadline(client):
    """The candidate's timer counts on the server's clock, and a refresh can't extend it."""
    session_id, headers = new_candidate(client)
    first = start_exam(client, session_id, headers)
    again = start_exam(client, session_id, headers)
    assert first["server_now"].endswith("Z")
    assert first["started_at"] <= first["server_now"] < first["ends_at"]
    assert again["ends_at"] == first["ends_at"]


def test_favicon_is_served(client):
    resp = client.get("/favicon.ico")
    assert resp.status_code == 200
    assert resp.mimetype == "image/svg+xml"
