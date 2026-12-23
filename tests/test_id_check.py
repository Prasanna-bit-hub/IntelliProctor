"""The ID document check: settings, the three bands, the start gate, the waiting room
(approve, reject and block, retake, time out), allow_and_flag, Aadhaar, the roster photo,
privacy and retention. Faces are made-up vectors; the browser's part is tested in tests/js."""

import csv
import io
import json
from datetime import timedelta

from conftest import admin_json, get_paper, jpeg_bytes, new_candidate, start_exam
from test_identity import enroll, liveness, near, unit, upload_roster

from intelliproctor import id_verification as idv
from intelliproctor.exams import DEMO_CODE, find_exam
from intelliproctor.extensions import db
from intelliproctor.models import ExamSession, IdVerification, SessionLog, utcnow
from intelliproctor.services import cleanup_snapshots

MATCH, WEAK, NO_MATCH = 0.5, 0.25, 0.05  # around the default bands, 0.30 and 0.20


def enable_id(app, **settings):
    """Turn the ID check on for the sample exam (it ships off), with these settings."""
    with app.app_context():
        exam = find_exam(DEMO_CODE)
        exam.id_check = True
        for name, value in settings.items():
            setattr(exam, name, value)
        db.session.commit()


def checked_in(client, **fields):
    """Liveness passed and the face checked in; the exam hasn't started."""
    session_id, headers = new_candidate(client, **fields)
    assert liveness(client, session_id, headers).get_json()["passed"] is True
    assert enroll(client, session_id, headers).status_code == 201
    return session_id, headers


def reference(app, session_id):
    with app.app_context():
        return list(db.session.get(ExamSession, session_id).face_reference)


def card_like(app, session_id, cos, seed=99):
    """A card face whose similarity with this session's checked-in face is ``cos``."""
    return near(reference(app, session_id), cos, seed)


def photos(client, session_id, headers):
    jpeg = {**headers, "Content-Type": "image/jpeg"}
    for kind in ("card", "together"):
        resp = client.post(f"/api/sessions/{session_id}/id-check/photo/{kind}", headers=jpeg,
                           data=jpeg_bytes())
        assert resp.status_code == 201, resp.get_json()


def attempt(app, client, session_id, headers, cos=MATCH, document="college_id",
            together=0.9, take_photos=True, **extra):
    """Both photos, then the attempt. ``cos`` None: no face could be read on the card."""
    if take_photos:
        photos(client, session_id, headers)
    body = {"document": document, "together_embedding": card_like(app, session_id, together, 7)}
    if cos is None:
        body["unreadable"] = True
    else:
        body["card_embedding"] = card_like(app, session_id, cos)
    body.update(extra)
    return client.post(f"/api/sessions/{session_id}/id-check", headers=headers, json=body)


def state(client, session_id, headers):
    return client.get(f"/api/sessions/{session_id}/id-check", headers=headers).get_json()


def can_start(client, session_id, headers):
    return client.post(f"/api/sessions/{session_id}/start", headers=headers,
                       json={"calibration": {}}).status_code


def row(app, session_id) -> IdVerification:
    with app.app_context():
        v = db.session.scalar(db.select(IdVerification).filter_by(session_id=session_id))
        db.session.expunge(v)
        return v


def events(app, session_id):
    with app.app_context():
        session = db.session.get(ExamSession, session_id)
        return [(e.type, e.severity) for e in session.events]


def log_kinds(app, session_id):
    with app.app_context():
        return [e.kind for e in db.session.scalars(
            db.select(SessionLog).filter_by(session_id=session_id).order_by(SessionLog.id))]


def decide(admin_client, session_id, action, body=None):
    return admin_json(admin_client, "POST", f"/admin/api/sessions/{session_id}/id-check/{action}",
                      body or {})


def queue(admin_client):
    items = admin_client.get("/admin/api/id-checks").get_json()["items"]
    return [i["session"]["id"] for i in items]


def summary(admin_client, session_id):
    return admin_client.get(f"/admin/api/sessions/{session_id}").get_json()["session"]


# --------------------------------------------------------------------------- settings

def test_new_drives_ask_for_an_id_and_the_sample_exam_doesnt(app, admin_client):
    resp = admin_json(admin_client, "POST", "/admin/api/exams", {"name": "Campus", "code": "C-1"})
    exam = resp.get_json()["exam"]
    assert (exam["id_check"], exam["id_policy"], exam["id_approval_timeout_min"]) == (
        True, "hold_for_approval", 10)
    assert exam["id_documents"] == ["college_id", "aadhaar", "driving_licence", "pan", "passport"]
    demo = admin_client.get("/admin/api/exams/1").get_json()["exam"]
    assert demo["id_check"] is False
    url = f"/admin/api/exams/{exam['id']}"
    for bad in ([], ["college_id", "voter_id"], "college_id"):
        resp = admin_json(admin_client, "PATCH", url, {"id_documents": bad})
        assert resp.status_code == 400, bad
    resp = admin_json(admin_client, "PATCH", url, {"id_documents": ["passport", "college_id"],
                                                   "id_policy": "allow_and_flag",
                                                   "id_approval_timeout_min": 5})
    exam = resp.get_json()["exam"]
    assert exam["id_documents"] == ["college_id", "passport"]  # always college ID first
    assert admin_json(admin_client, "PATCH", url, {"id_policy": "ask_later"}).status_code == 400
    assert admin_json(admin_client, "PATCH", url,
                      {"id_approval_timeout_min": 0}).status_code == 400


def test_a_drive_without_the_check_asks_nothing(app, client):
    session_id, headers = checked_in(client)
    assert state(client, session_id, headers) == {"required": False, "state": "done"}
    resp = attempt(app, client, session_id, headers, take_photos=False)
    assert resp.status_code == 409 and resp.get_json()["error"] == "id_check_off"
    assert can_start(client, session_id, headers) == 200


def test_sessions_keep_the_settings_they_checked_in_with(app, client, admin_client):
    enable_id(app, id_documents=["college_id", "passport"])
    session_id, headers = checked_in(client)
    enable_id(app, id_check=False)  # changed after this candidate checked in
    view = state(client, session_id, headers)
    assert view["required"] is True and view["state"] == "capture"
    assert view["documents"] == [{"kind": "college_id", "label": "College ID card"},
                                 {"kind": "passport", "label": "Passport"}]
    resp = attempt(app, client, session_id, headers, document="aadhaar", masked_confirmed=True)
    assert resp.status_code == 400 and resp.get_json()["error"] == "invalid_document"


# --------------------------------------------------------------------------- the bands

def test_a_match_carries_on_and_the_exam_can_start(app, client, admin_client):
    enable_id(app)
    session_id, headers = checked_in(client)
    assert can_start(client, session_id, headers) == 409  # not before the ID check
    heartbeat = client.post(f"/api/sessions/{session_id}/heartbeat", headers=headers).get_json()
    assert heartbeat["id_check"] == "capture"
    resp = attempt(app, client, session_id, headers, cos=MATCH)
    assert resp.status_code == 200
    assert resp.get_json()["state"] == "done"
    v = row(app, session_id)
    assert (v.state, v.band, v.document) == ("passed", "match", "college_id")
    assert v.card_photo and v.together_photo and not v.pending_card
    assert events(app, session_id) == []
    assert session_id not in queue(admin_client)
    assert can_start(client, session_id, headers) == 200
    # Photos only during check-in.
    jpeg = {**headers, "Content-Type": "image/jpeg"}
    late = client.post(f"/api/sessions/{session_id}/id-check/photo/card", headers=jpeg,
                       data=jpeg_bytes())
    assert late.status_code == 409 and late.get_json()["error"] == "id_check_closed"


def test_a_weak_match_carries_on_for_a_reviewer_without_costing_points(app, client, admin_client):
    enable_id(app)
    session_id, headers = checked_in(client)
    assert attempt(app, client, session_id, headers, cos=WEAK).get_json()["state"] == "done"
    assert row(app, session_id).state == "review"
    assert events(app, session_id) == [("id_check_review", "medium")]
    detail = summary(admin_client, session_id)
    assert detail["integrity_score"] == 100
    assert "id_review" in detail["identity"]["issues"]
    assert queue(admin_client) == [session_id]
    assert can_start(client, session_id, headers) == 200
    assert decide(admin_client, session_id, "approve").status_code == 200
    assert queue(admin_client) == []
    assert "id_review" not in summary(admin_client, session_id)["identity"]["issues"]


def test_no_match_asks_again_then_waits_for_a_person(app, client, admin_client):
    enable_id(app)
    session_id, headers = checked_in(client)
    first = attempt(app, client, session_id, headers, cos=NO_MATCH).get_json()
    assert first["state"] == "capture" and first["tries_left"] == 2
    assert "couldn’t match the photo on your ID" in first["message"]
    # A new attempt needs new photos.
    again = attempt(app, client, session_id, headers, cos=NO_MATCH, take_photos=False)
    assert again.status_code == 409 and again.get_json()["error"] == "photos_missing"
    attempt(app, client, session_id, headers, cos=NO_MATCH)
    third = attempt(app, client, session_id, headers, cos=NO_MATCH).get_json()
    assert third["state"] == "waiting"
    assert "similarity" not in json.dumps(third) and "band" not in third
    assert row(app, session_id).state == "held"
    assert can_start(client, session_id, headers) == 409
    assert state(client, session_id, headers)["state"] == "waiting"
    assert queue(admin_client) == [session_id]
    item = admin_client.get("/admin/api/id-checks").get_json()["items"][0]["id_check"]
    assert item["band"] == "no_match" and item["why"] == "no_match" and item["needs_decision"]
    assert "id_held" in log_kinds(app, session_id)


def test_the_face_beside_the_card_must_be_the_checked_in_face(app, client):
    enable_id(app)
    session_id, headers = checked_in(client)
    resp = attempt(app, client, session_id, headers, cos=MATCH, together=0.1).get_json()
    assert resp["state"] == "capture"
    assert "next to your ID" in resp["message"]


def test_an_unreadable_card_goes_to_the_drives_policy_at_once(app, client):
    enable_id(app)
    session_id, headers = checked_in(client)
    assert attempt(app, client, session_id, headers, cos=None).get_json()["state"] == "waiting"
    assert row(app, session_id).why == "unreadable"


# --------------------------------------------------------------------------- reviewers

def test_approving_a_waiting_candidate_lets_them_start(app, client, admin_client):
    enable_id(app)
    session_id, headers = checked_in(client)
    attempt(app, client, session_id, headers, cos=None)
    resp = decide(admin_client, session_id, "approve", {"note": "Same person, older photo."})
    assert resp.status_code == 200
    assert state(client, session_id, headers)["state"] == "done"
    assert can_start(client, session_id, headers) == 200
    v = row(app, session_id)
    assert (v.state, v.decided_by, v.decision_note) == (
        "approved", "admin@example.com", "Same person, older photo.")
    assert events(app, session_id) == []  # approved in time: no flag
    assert decide(admin_client, session_id, "approve").status_code == 409


def test_rejecting_ends_the_session_and_blocks_the_id_and_the_card(app, client, admin_client):
    enable_id(app)
    session_id, headers = checked_in(client)
    attempt(app, client, session_id, headers, cos=NO_MATCH, document="college_id")
    attempt(app, client, session_id, headers, cos=NO_MATCH)
    attempt(app, client, session_id, headers, cos=NO_MATCH)
    card = card_like(app, session_id, NO_MATCH)  # the card this candidate showed
    assert decide(admin_client, session_id, "reject").status_code == 400  # needs a reason
    resp = decide(admin_client, session_id, "reject", {"reason": "Not the person on the card."})
    assert resp.status_code == 200
    detail = summary(admin_client, session_id)
    assert (detail["status"], detail["end_reason"]) == ("terminated", "id_rejected")
    assert detail["outcome"] == "not_eligible"
    assert "id_rejected" in log_kinds(app, session_id)
    view = state(client, session_id, headers)
    assert view["state"] == "rejected" and "can’t take this exam" in view["message"]
    # The same candidate ID can't check in again.
    blocked = client.post("/api/sessions", json={
        "candidate_name": "Ada Lovelace", "candidate_id": " s-1001 ", "exam_code": DEMO_CODE,
        "consent": True, "email": "ada@example.com", "email_confirm": "ada@example.com"})
    assert blocked.status_code == 403 and blocked.get_json()["error"] == "attempt_blocked"
    # Nor can the same card under another candidate ID.
    other, other_headers = checked_in(client, candidate_id="S-2002")
    photos(client, other, other_headers)
    resp = client.post(f"/api/sessions/{other}/id-check", headers=other_headers, json={
        "document": "college_id", "card_embedding": card,
        "together_embedding": card_like(app, other, 0.9, 7)})
    assert resp.get_json()["state"] == "rejected"
    assert summary(admin_client, other)["end_reason"] == "id_rejected"


def test_asking_for_a_retake_gives_fresh_tries(app, client, admin_client):
    enable_id(app)
    session_id, headers = checked_in(client)
    attempt(app, client, session_id, headers, cos=None)
    assert decide(admin_client, session_id, "retake").status_code == 200
    view = state(client, session_id, headers)
    assert view["state"] == "capture" and view["tries_left"] == 3
    assert view["message"] == "A reviewer asked you to take your ID photos again."
    assert attempt(app, client, session_id, headers, cos=MATCH).get_json()["state"] == "done"
    start_exam(client, session_id, headers)
    late = decide(admin_client, session_id, "retake")
    assert late.status_code == 409 and late.get_json()["error"] == "exam_started"


def test_a_wait_nobody_answers_carries_on_flagged(app, client, admin_client):
    enable_id(app, id_approval_timeout_min=10)
    session_id, headers = checked_in(client)
    attempt(app, client, session_id, headers, cos=None)
    assert state(client, session_id, headers)["state"] == "waiting"
    with app.app_context():
        v = db.session.scalar(db.select(IdVerification).filter_by(session_id=session_id))
        v.held_at = utcnow() - timedelta(minutes=11)
        db.session.commit()
    assert state(client, session_id, headers)["state"] == "done"
    assert row(app, session_id).state == "allowed"
    assert events(app, session_id) == [("id_mismatch", "high")]
    assert summary(admin_client, session_id)["verdict"] == "FLAGGED"
    assert "id_timed_out" in log_kinds(app, session_id)
    assert queue(admin_client) == [session_id]  # a reviewer still looks afterwards
    assert can_start(client, session_id, headers) == 200


def test_the_queue_times_out_waits_too(app, client, admin_client):
    enable_id(app, id_approval_timeout_min=1)
    session_id, headers = checked_in(client)
    attempt(app, client, session_id, headers, cos=None)
    with app.app_context():
        v = db.session.scalar(db.select(IdVerification).filter_by(session_id=session_id))
        v.held_at = utcnow() - timedelta(minutes=2)
        db.session.commit()
    items = admin_client.get("/admin/api/id-checks").get_json()["items"]
    assert items[0]["id_check"]["state"] == "allowed"


def test_allow_and_flag_carries_on_with_a_high_event(app, client, admin_client):
    enable_id(app, id_policy="allow_and_flag")
    session_id, headers = checked_in(client)
    for _ in range(3):
        resp = attempt(app, client, session_id, headers, cos=NO_MATCH).get_json()
    assert resp["state"] == "done"
    assert events(app, session_id) == [("id_mismatch", "high")]
    detail = summary(admin_client, session_id)
    assert detail["verdict"] == "FLAGGED" and "id_mismatch" in detail["identity"]["issues"]
    assert can_start(client, session_id, headers) == 200


# --------------------------------------------------------------------------- Aadhaar

def test_aadhaar_must_be_masked_and_a_visible_number_is_deleted_at_once(app, client,
                                                                        admin_client):
    enable_id(app)
    session_id, headers = checked_in(client)
    resp = attempt(app, client, session_id, headers, document="aadhaar")
    assert resp.status_code == 400 and resp.get_json()["error"] == "aadhaar_not_masked"
    resp = attempt(app, client, session_id, headers, document="aadhaar", masked_confirmed=True,
                   cos=WEAK, take_photos=False)  # the photos from above are still waiting
    assert resp.get_json()["state"] == "done"
    keys = [row(app, session_id).card_photo, row(app, session_id).together_photo]
    resp = decide(admin_client, session_id, "delete-photos")
    assert resp.status_code == 200
    with app.app_context():
        storage = app.extensions["snapshot_storage"]
        assert not any(storage.read(key) for key in keys)  # now, not at retention
    v = row(app, session_id)
    assert v.card_photo is None and v.images_deleted_reason == "number_visible"
    assert "id_photo_deleted" in log_kinds(app, session_id)
    view = state(client, session_id, headers)
    assert view["state"] == "capture" and "Cover the first 8 digits" in view["message"]
    assert admin_client.get(f"/admin/id-photos/{session_id}/card.jpg").status_code == 404


def test_only_an_aadhaar_photo_is_deleted_that_way(app, client, admin_client):
    enable_id(app)
    session_id, headers = checked_in(client)
    attempt(app, client, session_id, headers, cos=WEAK, document="passport")
    resp = decide(admin_client, session_id, "delete-photos")
    assert resp.status_code == 409 and resp.get_json()["error"] == "not_aadhaar"


# --------------------------------------------------------------------------- roster photo

def test_the_roster_photo_outranks_the_card(app, client, admin_client):
    enable_id(app)
    # The roster photo matches the face: a card that doesn't carries on, for review.
    assert upload_roster(admin_client, "S-1001", unit(1)).status_code == 201
    session_id, headers = checked_in(client)
    assert attempt(app, client, session_id, headers, cos=NO_MATCH).get_json()["state"] == "done"
    assert row(app, session_id).why == "roster_vouches"
    # The roster photo doesn't match: even a matching card waits for a person.
    assert upload_roster(admin_client, "S-2002", unit(5)).status_code == 201
    other, other_headers = checked_in(client, candidate_id="S-2002")
    assert attempt(app, client, other, other_headers, cos=MATCH).get_json()["state"] == "waiting"
    assert row(app, other).why == "roster"


# --------------------------------------------------------------------------- privacy

def test_there_is_no_way_to_upload_a_file(app, client):
    page = client.get("/").get_data(as_text=True)
    assert 'type="file"' not in page
    enable_id(app)
    session_id, headers = checked_in(client)
    resp = client.post(f"/api/sessions/{session_id}/id-check/photo/card", headers=headers,
                       data=jpeg_bytes())
    assert resp.status_code == 415  # raw image/jpeg from the camera only, no form uploads
    jpeg = {**headers, "Content-Type": "image/jpeg"}
    resp = client.post(f"/api/sessions/{session_id}/id-check/photo/passport", headers=jpeg,
                       data=jpeg_bytes())
    assert resp.status_code == 404


def test_id_photos_and_faces_never_reach_candidates_emails_or_csvs(app, client, admin_client):
    enable_id(app)
    session_id, headers = checked_in(client)
    attempt(app, client, session_id, headers, cos=WEAK)
    start_exam(client, session_id, headers)
    get_paper(client, session_id, headers)
    candidate_text = json.dumps([
        state(client, session_id, headers),
        client.post(f"/api/sessions/{session_id}/heartbeat", headers=headers).get_json(),
        get_paper(client, session_id, headers),
        client.post(f"/api/sessions/{session_id}/finish", headers=headers, json={}).get_json(),
    ])
    for word in ("id-photos", "card_photo", "similarity", "band", "weak", "review", "0.25"):
        assert word not in candidate_text, word
    with app.app_context():
        emails = [e.data for e in db.session.get(ExamSession, session_id).emails]
        exam_id = find_exam(DEMO_CODE).id
    assert "id-photos" not in json.dumps(emails) and "card" not in json.dumps(emails)
    text = admin_client.get(f"/admin/exams/{exam_id}/results.csv").get_data(as_text=True)
    assert "id-photos" not in text and "/admin/" not in text
    identity = list(csv.DictReader(io.StringIO(text.lstrip("\ufeff"))))[0]["Identity"]
    assert identity  # says it needs a look, in words
    # Reviewers see the photos; nobody else does, and no response holds the card's face.
    detail = admin_client.get(f"/admin/api/sessions/{session_id}").get_data(as_text=True)
    card = card_like(app, session_id, WEAK)
    assert all(f"{x:.6f}" not in detail for x in card)
    assert "card_embedding" not in detail
    assert app.test_client().get(f"/admin/id-photos/{session_id}/card.jpg").status_code in (
        302, 401)
    photo = admin_client.get(f"/admin/id-photos/{session_id}/together.jpg")
    assert photo.status_code == 200 and photo.mimetype == "image/jpeg"


# --------------------------------------------------------------------------- retention

def test_id_photos_go_7_days_after_release_or_at_retention(app, client, admin_client):
    enable_id(app)
    released, headers = checked_in(client)
    attempt(app, client, released, headers, cos=MATCH)
    recent, recent_headers = checked_in(client, candidate_id="S-2002")
    attempt(app, client, recent, recent_headers, cos=MATCH)
    never, never_headers = checked_in(client, candidate_id="S-3003")
    attempt(app, client, never, never_headers, cos=MATCH)
    keys = {sid: [row(app, sid).card_photo, row(app, sid).together_photo]
            for sid in (released, recent, never)}
    with app.app_context():
        now = utcnow()
        db.session.get(ExamSession, released).results_released_at = now - timedelta(days=8)
        db.session.get(ExamSession, recent).results_released_at = now - timedelta(days=6)
        db.session.get(ExamSession, never).created_at = now - timedelta(days=31)
        db.session.commit()
        assert cleanup_snapshots(dry_run=True) >= 6
        cleanup_snapshots()
        storage = app.extensions["snapshot_storage"]
        assert not any(storage.read(k) for k in keys[released] + keys[never])
        assert all(storage.read(k) for k in keys[recent])
    for sid, gone in ((released, True), (recent, False), (never, True)):
        v = row(app, sid)
        assert (v.card_photo is None) is gone
        assert (v.card_embedding is None) is gone
        assert (v.images_deleted_reason == "retention") is gone


def test_deleting_a_session_deletes_its_id_photos(app, client, admin_client):
    enable_id(app)
    session_id, headers = checked_in(client)
    attempt(app, client, session_id, headers, cos=MATCH)
    keys = [row(app, session_id).card_photo, row(app, session_id).together_photo]
    assert admin_json(admin_client, "DELETE", f"/admin/api/sessions/{session_id}").status_code \
        == 200
    with app.app_context():
        storage = app.extensions["snapshot_storage"]
        assert not any(storage.read(k) for k in keys)
        assert db.session.query(IdVerification).count() == 0


def test_bands_come_from_server_settings(app, client):
    enable_id(app)
    app.config["ID_MATCH_THRESHOLD"] = 0.6  # a setting: the same card is now only weak
    session_id, headers = checked_in(client)
    attempt(app, client, session_id, headers, cos=MATCH)
    assert row(app, session_id).band == "weak"
    with app.app_context():
        assert idv.bands() == (0.6, 0.2)


# --------------------------------------------------------------------------- check-in again

def test_checking_the_face_in_again_means_checking_the_id_again(app, client):
    enable_id(app)
    session_id, headers = checked_in(client)
    assert attempt(app, client, session_id, headers, cos=MATCH).get_json()["state"] == "done"
    # A reload goes through the face check-in again: someone else could take over here.
    assert liveness(client, session_id, headers).get_json()["passed"] is True
    assert enroll(client, session_id, headers, face=unit(5)).status_code == 201
    view = state(client, session_id, headers)
    assert view["state"] == "capture" and "checked your face in again" in view["message"]
    assert can_start(client, session_id, headers) == 409
    assert "id_recheck" in log_kinds(app, session_id)


def test_no_new_face_check_in_while_a_reviewer_decides(app, client):
    enable_id(app)
    session_id, headers = checked_in(client)
    attempt(app, client, session_id, headers, cos=None)
    assert liveness(client, session_id, headers).get_json()["passed"] is True
    resp = enroll(client, session_id, headers)
    assert resp.status_code == 409 and resp.get_json()["error"] == "id_waiting"


def test_without_a_check_in_face_the_id_goes_to_a_person(app, client):
    enable_id(app)
    session_id, headers = new_candidate(client)  # the face check-in never worked
    photos(client, session_id, headers)
    resp = client.post(f"/api/sessions/{session_id}/id-check", headers=headers, json={
        "document": "college_id", "card_embedding": unit(3), "together_embedding": unit(4)})
    assert resp.get_json()["state"] == "waiting"
    v = row(app, session_id)
    assert (v.why, v.band, v.similarity) == ("no_checkin_face", None, None)


def test_check_in_says_whether_an_id_is_needed(app, client):
    body = {"candidate_name": "Ada", "candidate_id": "S-9", "exam_code": DEMO_CODE,
            "consent": True, "email": "ada@example.com", "email_confirm": "ada@example.com"}
    assert client.post("/api/sessions", json=body).get_json()["id_check"] is False
    enable_id(app)
    assert client.post("/api/sessions", json={**body, "candidate_id": "S-10"}).get_json()[
        "id_check"] is True


# --------------------------------------------------------------------------- admin pages

def test_the_queue_page_and_its_badge(app, client, admin_client):
    enable_id(app)
    page = admin_client.get("/admin/id-checks")
    assert page.status_code == 200
    assert 'id="id-count"' in page.get_data(as_text=True)
    assert app.test_client().get("/admin/id-checks").status_code in (302, 401)
    session_id, headers = checked_in(client)
    attempt(app, client, session_id, headers, cos=None)
    html = admin_client.get("/admin/sessions").get_data(as_text=True)
    assert '<span class="nav-count" title="IDs waiting for a reviewer" id="id-count">1</span>' \
        in html
    assert "(1 ID needs a decision)" in html


def test_the_pdf_and_csv_describe_the_id_check_without_its_photos(app, client, admin_client):
    from pypdf import PdfReader

    enable_id(app)
    session_id, headers = checked_in(client)
    attempt(app, client, session_id, headers, cos=WEAK, document="passport")
    pdf = admin_client.get(f"/admin/sessions/{session_id}/report.pdf")
    assert pdf.status_code == 200
    reader = PdfReader(io.BytesIO(pdf.data))
    text = " ".join(page.extract_text() for page in reader.pages)
    assert "ID check" in text and "Carried on with a weak match" in text and "Passport" in text
    assert "until they’re deleted" in text
    images = sum(len(page.images) for page in reader.pages)
    with app.app_context():
        exam_id = find_exam(DEMO_CODE).id
    csv_text = admin_client.get(f"/admin/exams/{exam_id}/results.csv").get_data(as_text=True)
    assert "ID needs review" in csv_text
    # No more photos than the check-in photo (the roster has none here): the ID photos stay out.
    assert images <= 1


def test_drive_settings_show_and_save_the_id_check(app, admin_client):
    page = admin_client.get("/admin/exams/1").get_data(as_text=True)
    assert 'name="id_documents" value="aadhaar"' in page and 'name="id_policy"' in page
    resp = admin_json(admin_client, "PATCH", "/admin/api/exams/1",
                      {"id_check": True, "id_documents": ["college_id"],
                       "id_policy": "allow_and_flag", "id_approval_timeout_min": 15})
    exam = resp.get_json()["exam"]
    assert (exam["id_check"], exam["id_documents"], exam["id_policy"],
            exam["id_approval_timeout_min"]) == (True, ["college_id"], "allow_and_flag", 15)


def test_the_queue_puts_people_waiting_now_first(app, client, admin_client):
    enable_id(app, id_approval_timeout_min=10)
    flagged, flagged_headers = checked_in(client)
    attempt(app, client, flagged, flagged_headers, cos=None)
    with app.app_context():
        v = db.session.scalar(db.select(IdVerification).filter_by(session_id=flagged))
        v.held_at = utcnow() - timedelta(minutes=11)  # waited first, then carried on
        db.session.commit()
    state(client, flagged, flagged_headers)
    waiting, waiting_headers = checked_in(client, candidate_id="S-2002")
    attempt(app, client, waiting, waiting_headers, cos=None)
    assert queue(admin_client) == [waiting, flagged]


def test_a_rejected_id_cant_be_resumed(app, client, admin_client):
    enable_id(app)
    session_id, headers = checked_in(client)
    attempt(app, client, session_id, headers, cos=None)
    decide(admin_client, session_id, "reject", {"reason": "Different person."})
    detail = admin_client.get(f"/admin/api/sessions/{session_id}").get_json()
    assert detail["can_resume"] is False
    resp = admin_json(admin_client, "POST", f"/admin/api/sessions/{session_id}/resume",
                      {"note": "Let them try again"})
    assert resp.status_code == 409 and resp.get_json()["error"] == "id_rejected"
    assert summary(admin_client, session_id)["status"] == "terminated"


def test_the_candidate_page_asks_for_a_masked_aadhaar_only(client):
    page = client.get("/").get_data(as_text=True)
    assert 'class="aadhaar__mask"' in page  # the guide covers the first 8 digits
    assert "first 8 digits covered" in page and "1234" not in page
    assert 'id="idcheck-masked"' in page and "My Aadhaar number is masked" in page
    assert "Cover the first 8 digits of your Aadhaar number" in page
