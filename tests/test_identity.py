"""Identity check: liveness, enrollment, the server's similarity decision, roster photos,
and keeping face data out of responses and logs."""

import csv
import io
import json
import logging
import math
import random
import re
from datetime import timedelta

import pytest
from conftest import admin_json, backdate_session, jpeg_bytes, new_candidate, start_exam
from pypdf import PdfReader

from intelliproctor.extensions import db
from intelliproctor.models import ExamSession, IdentityCheck, RosterPhoto
from intelliproctor.services import cleanup_snapshots

THRESHOLD = 0.363
PASSING = {"blinks": 2, "left_deg": 28.0, "right_deg": 31.5, "ms": 9000, "max_faces": 1}


def unit(seed: int) -> list[float]:
    rng = random.Random(seed)  # noqa: S311 (test vectors, not secrets)
    v = [rng.gauss(0, 1) for _ in range(128)]
    n = math.sqrt(sum(x * x for x in v))
    return [x / n for x in v]


def near(v: list[float], cos: float, seed: int = 99) -> list[float]:
    """A unit vector whose cosine similarity with ``v`` is exactly ``cos``."""
    u = unit(seed)
    dot = sum(a * b for a, b in zip(v, u, strict=True))
    u = [a - dot * b for a, b in zip(u, v, strict=True)]
    n = math.sqrt(sum(x * x for x in u))
    u = [x / n for x in u]
    s = math.sqrt(1 - cos * cos)
    return [cos * a + s * b for a, b in zip(v, u, strict=True)]


ME = unit(1)


def url(session_id, path):
    return f"/api/sessions/{session_id}/identity/{path}"


def liveness(client, session_id, headers, **report):
    return client.post(url(session_id, "liveness"), headers=headers,
                       json={"report": {**PASSING, **report}})


def enroll(client, session_id, headers, face=ME):
    frames = [near(face, 0.97, seed) for seed in (11, 12, 13)]
    return client.post(url(session_id, "enroll"), headers=headers, json={"embeddings": frames})


def check(client, session_id, headers, face=ME, trigger="interval", yaw=3.0, face_width=0.3):
    return client.post(url(session_id, "check"), headers=headers, json={
        "embedding": face, "trigger": trigger, "yaw": yaw, "face_width": face_width})


def stored(app, session_id) -> ExamSession:
    with app.app_context():
        session = db.session.get(ExamSession, session_id)
        db.session.expunge(session)
        return session


def checked_in(app, client, **fields):
    """A candidate who passed liveness, enrolled ME and started the exam."""
    session_id, headers = new_candidate(client, **fields)
    assert liveness(client, session_id, headers).get_json()["passed"] is True
    assert enroll(client, session_id, headers).status_code == 201
    start_exam(client, session_id, headers)
    backdate_session(app, session_id)
    return session_id, headers


def summary(admin_client, session_id) -> dict:
    return admin_client.get(f"/admin/api/sessions/{session_id}").get_json()


# --------------------------------------------------------------------------- the maths

def test_similarity_and_reference_maths(app):
    from intelliproctor.identity import IdentityError, mean_embedding, parse_embedding, similarity

    assert similarity(ME, ME) == pytest.approx(1)
    assert similarity(ME, near(ME, 0.5)) == pytest.approx(0.5, abs=1e-4)
    assert similarity(parse_embedding([x * 40 for x in ME]), ME) == pytest.approx(1)
    reference = mean_embedding([near(ME, 0.9, s) for s in (21, 22, 23)])
    assert math.isclose(sum(x * x for x in reference), 1, abs_tol=1e-5)
    assert similarity(reference, ME) > 0.9
    for bad in (None, [0.1] * 127, [0.0] * 128, ["x"] * 128, [float("nan")] + [0.1] * 127,
                [True] * 128):
        with pytest.raises(IdentityError) as caught:
            parse_embedding(bad)
        assert "0.1" not in caught.value.message  # an error never repeats the numbers


# --------------------------------------------------------------------------- liveness

def test_liveness_is_decided_on_the_server(app, client):
    session_id, headers = new_candidate(client)
    photo = liveness(client, session_id, headers, blinks=0, left_deg=4, right_deg=3)
    assert photo.get_json() == {"passed": False, "attempts_left": 2}
    assert liveness(client, session_id, headers, max_faces=2).get_json()["passed"] is False
    assert enroll(client, session_id, headers).get_json()["error"] == "liveness_required"
    passed = liveness(client, session_id, headers)
    assert passed.get_json() == {"passed": True, "attempts_left": 3}
    assert enroll(client, session_id, headers).status_code == 201
    # One liveness pass covers one enrollment.
    assert enroll(client, session_id, headers).get_json()["error"] == "liveness_required"
    session = stored(app, session_id)
    assert session.liveness["passed"] and session.liveness["attempts"] == 3
    bad = client.post(url(session_id, "liveness"), headers=headers, json={"report": {"blinks": 2}})
    assert bad.status_code == 400


def test_a_stale_liveness_pass_doesnt_count(app, client):
    session_id, headers = new_candidate(client)
    liveness(client, session_id, headers)
    with app.app_context():
        session = db.session.get(ExamSession, session_id)
        session.liveness = {**session.liveness, "at": "2020-01-01T00:00:00.000Z"}
        db.session.commit()
    assert enroll(client, session_id, headers).status_code == 409


def test_after_three_failed_tries_the_candidate_continues_and_reviewers_are_told(
        app, client, admin_client):
    session_id, headers = new_candidate(client)
    for left in (2, 1, 0):
        reply = liveness(client, session_id, headers, blinks=0, left_deg=left).get_json()
    assert reply == {"passed": False, "attempts_left": 0}
    assert enroll(client, session_id, headers).status_code == 201
    start_exam(client, session_id, headers)
    identity = summary(admin_client, session_id)["identity"]
    assert (identity["state"], identity["issues"]) == ("warn", ["liveness"])
    assert identity["liveness"]["passed"] is False and identity["liveness"]["attempts"] == 3


def test_enrollment_rules(app, client):
    session_id, headers = new_candidate(client)
    liveness(client, session_id, headers)
    mixed = [ME, ME, near(ME, 0.1)]  # someone else in one of the frames
    resp = client.post(url(session_id, "enroll"), headers=headers, json={"embeddings": mixed})
    assert resp.get_json()["error"] == "frames_disagree"
    resp = client.post(url(session_id, "enroll"), headers=headers, json={"embeddings": [ME]})
    assert resp.status_code == 400
    assert enroll(client, session_id, headers).status_code == 201
    # Checks start with the exam; enrollment closes when it starts.
    assert check(client, session_id, headers).get_json()["error"] == "exam_not_started"
    start_exam(client, session_id, headers)
    liveness_after = liveness(client, session_id, headers)
    assert liveness_after.get_json()["error"] == "enrollment_closed"
    assert enroll(client, session_id, headers).get_json()["error"] == "enrollment_closed"


def test_the_page_is_told_whether_to_enroll_or_check(app, client):
    session_id, headers = new_candidate(client)
    beat = lambda: client.post(f"/api/sessions/{session_id}/heartbeat",  # noqa: E731
                               headers=headers).get_json()["identity"]
    assert beat() == "enroll"
    liveness(client, session_id, headers)
    enroll(client, session_id, headers)
    assert beat() == "enroll"  # still in the setup: a reload enrolls again
    start_exam(client, session_id, headers)
    assert beat() == "check"
    assert check(client, session_id, headers, trigger="rejoin").status_code == 200


def test_a_session_that_skips_the_identity_check_is_marked(app, client, admin_client, candidate):
    session_id, headers = candidate
    heartbeat = client.post(f"/api/sessions/{session_id}/heartbeat", headers=headers)
    assert heartbeat.get_json()["identity"] == "off"
    assert check(client, session_id, headers).get_json()["error"] == "not_enrolled"
    identity = summary(admin_client, session_id)["identity"]
    assert (identity["state"], identity["issues"]) == ("warn", ["not_checked"])


# --------------------------------------------------------------------------- during the exam

def test_the_server_decides_with_its_own_threshold(app, client, admin_client):
    session_id, headers = checked_in(app, client)
    assert check(client, session_id, headers, near(ME, THRESHOLD + 0.01)).get_json() == {
        "ok": True, "proctoring": {"status": "live", "warning": 0, "acknowledged": False,
                                   "started": True, "locked": False, "resuming": False,
                                   "identity": "check", "lock_mode": "grace",
                                   "brief_exits_left": 1}}
    assert check(client, session_id, headers, near(ME, THRESHOLD - 0.01)).status_code == 200
    with app.app_context():
        results = [c.result for c in db.session.query(IdentityCheck).order_by(IdentityCheck.id)]
    assert results == ["match", "mismatch"]

    app.config["IDENTITY_THRESHOLD"] = 0.2  # a setting, so the same face now passes
    check(client, session_id, headers, near(ME, 0.3))
    assert stored(app, session_id).identity_failures == 0


def test_two_failures_in_a_row_raise_identity_mismatch(app, client, admin_client):
    session_id, headers = checked_in(app, client)
    friend = unit(7)
    first = check(client, session_id, headers, friend).get_json()
    assert "snapshot_for" not in first and stored(app, session_id).final_verdict == "CLEAN"
    second = check(client, session_id, headers, friend, trigger="face_back").get_json()
    event_id = second["snapshot_for"]
    third = check(client, session_id, headers, friend).get_json()
    assert "snapshot_for" not in third  # the same mismatch, still going on

    data = summary(admin_client, session_id)
    [event] = [e for e in data["events"] if e["type"] == "identity_mismatch"]
    assert event["id"] == event_id and event["ongoing"] and event["severity"] == "high"
    assert data["session"]["verdict"] == "FLAGGED"
    assert data["session"]["identity"] == {"state": "warn", "issues": ["mismatch"]}
    # The evidence photo goes through the normal snapshot upload.
    upload = client.post(f"/api/sessions/{session_id}/events/{event_id}/snapshot",
                         headers={**headers, "Content-Type": "image/jpeg"}, data=jpeg_bytes())
    assert upload.status_code == 201

    check(client, session_id, headers, ME)  # back: the mismatch ends
    [event] = [e for e in summary(admin_client, session_id)["events"]
               if e["type"] == "identity_mismatch"]
    assert not event["ongoing"]
    check(client, session_id, headers, friend)
    again = check(client, session_id, headers, friend).get_json()
    assert again["snapshot_for"] != event_id  # a second swap is a second event

    client.post(f"/api/sessions/{session_id}/finish", headers=headers, json={"answers": {}})
    assert summary(admin_client, session_id)["session"]["outcome"] == "not_eligible"
    # A reviewer can still override the verdict.
    resp = admin_json(admin_client, "POST", f"/admin/api/sessions/{session_id}/verdict",
                      {"verdict": "CLEAN", "note": "Same person, bad light. Checked the photos."})
    assert resp.get_json()["session"]["verdict"] == "CLEAN"


def test_the_identity_result_reaches_the_pdf_and_the_csv(app, client, admin_client):
    session_id, headers = checked_in(app, client)
    for _ in range(2):
        check(client, session_id, headers, unit(7))
    check(client, session_id, headers, ME, yaw=40)  # skipped: a bad angle

    pdf = admin_client.get(f"/admin/sessions/{session_id}/report.pdf").data
    text = " ".join(page.extract_text() for page in PdfReader(io.BytesIO(pdf)).pages)
    text = " ".join(text.split())
    assert "Flagged because of an identity problem, whatever the score." in text
    assert "Identity Needs a look." in text
    assert "only shows that the same person took the whole exam" in text  # no roster photo
    assert "3 checks: 0 matched, 2 didn’t match, 1 skipped" in text
    assert "Checks that didn’t match" in text and "isn’t proof of identity" in text

    rows = list(csv.DictReader(io.StringIO(
        admin_client.get("/admin/exams/1/results.csv").get_data(as_text=True))))
    assert [r["Identity"] for r in rows] == ["Needs a look: face mismatch"]


def test_one_failure_between_matches_is_not_a_mismatch(app, client):
    session_id, headers = checked_in(app, client)
    for face in (ME, unit(7), ME, unit(8), ME):
        assert "snapshot_for" not in check(client, session_id, headers, face).get_json()
    session = stored(app, session_id)
    assert session.final_verdict == "CLEAN" and session.identity_failures == 0


def test_bad_angles_and_small_faces_are_skipped(app, client, admin_client):
    session_id, headers = checked_in(app, client)
    friend = unit(7)
    check(client, session_id, headers, friend)
    check(client, session_id, headers, ME, yaw=31)  # turned away: neither match nor mismatch
    check(client, session_id, headers, ME, face_width=0.05)  # too far from the camera
    reply = check(client, session_id, headers, friend).get_json()
    assert "snapshot_for" in reply  # the skips didn't reset the run
    checks = summary(admin_client, session_id)["identity"]["checks"]
    assert [c["result"] for c in checks] == ["mismatch", "skipped", "skipped", "mismatch"]
    assert checks[1]["similarity"] is None
    bad = check(client, session_id, headers, ME, trigger="whenever")
    assert bad.status_code == 400


def test_the_candidate_cant_send_identity_events_themselves(app, client, candidate):
    from conftest import event_body

    session_id, headers = candidate
    for kind in ("identity_mismatch", "roster_mismatch"):
        resp = client.post(f"/api/sessions/{session_id}/events", headers=headers,
                           json=event_body(kind, ongoing=False))
        assert resp.status_code == 400


# --------------------------------------------------------------------------- photos

def test_checkin_and_id_card_photos_are_private(app, client, admin_client):
    session_id, headers = new_candidate(client)
    jpeg = {**headers, "Content-Type": "image/jpeg"}
    for kind in ("checkin", "id_card"):
        resp = client.post(url(session_id, f"photo/{kind}"), headers=jpeg, data=jpeg_bytes())
        assert resp.status_code == 201
    assert client.post(url(session_id, "photo/passport"), headers=jpeg,
                       data=jpeg_bytes()).status_code == 404
    assert client.post(url(session_id, "photo/checkin"), headers=headers,
                       data=b"x").status_code == 415
    assert client.get(f"/admin/identity/{session_id}/checkin.jpg").status_code == 401
    photo = admin_client.get(f"/admin/identity/{session_id}/id_card.jpg")
    assert photo.status_code == 200 and photo.mimetype == "image/jpeg"
    assert admin_client.get(f"/admin/identity/{session_id}/other.jpg").status_code == 404
    start_exam(client, session_id, headers)
    late = client.post(url(session_id, "photo/id_card"), headers=jpeg, data=jpeg_bytes())
    assert late.status_code == 409


# --------------------------------------------------------------------------- roster

def upload_roster(admin_client, candidate_id, face, exam_id=1):
    return admin_client.post(f"/admin/api/exams/{exam_id}/roster", headers={
        "X-CSRFToken": admin_client.csrf}, data={
        "candidate_id": candidate_id, "embedding": json.dumps(face),
        "photo": (io.BytesIO(jpeg_bytes()), f"{candidate_id}.jpg", "image/jpeg")})


def test_roster_photos_are_managed_per_exam(app, admin_client):
    resp = upload_roster(admin_client, "S-1001", ME)
    assert resp.status_code == 201
    photo = resp.get_json()["photo"]
    assert photo["candidate_id"] == "S-1001" and "embedding" not in photo
    assert upload_roster(admin_client, "s-1001 ", unit(5)).status_code == 200  # replaced
    listing = admin_client.get("/admin/api/exams/1/roster").get_json()
    assert [p["candidate_id"] for p in listing["photos"]] == ["s-1001"]
    assert admin_client.get(listing["photos"][0]["url"]).status_code == 200
    assert upload_roster(admin_client, "", ME).status_code == 400
    assert upload_roster(admin_client, "S-2", [0.1] * 12).status_code == 400
    no_csrf = admin_client.post("/admin/api/exams/1/roster", data={"candidate_id": "x"})
    assert no_csrf.status_code == 400
    gone = admin_json(admin_client, "DELETE", f"/admin/api/exams/1/roster/{photo['id']}")
    assert gone.status_code == 200
    assert admin_client.get("/admin/api/exams/1/roster").get_json()["photos"] == []


def test_check_in_must_match_the_roster_photo(app, client, admin_client):
    upload_roster(admin_client, "S-1001", near(ME, 0.6))
    upload_roster(admin_client, "S-2002", unit(5))  # a stand-in checks in as S-2002
    right, _ = checked_in(app, client, candidate_id="s-1001")
    wrong, _ = checked_in(app, client, candidate_id="S-2002")

    ok = summary(admin_client, right)
    assert ok["identity"]["state"] == "ok"
    assert ok["identity"]["roster"]["matched"] is True
    assert ok["identity"]["roster"]["similarity"] > 0.5 and ok["identity"]["roster"]["photo_url"]
    assert ok["session"]["verdict"] == "CLEAN"

    bad = summary(admin_client, wrong)
    assert bad["identity"]["issues"] == ["roster"] and bad["identity"]["roster"]["matched"] is False
    [event] = [e for e in bad["events"] if e["type"] == "roster_mismatch"]
    assert event["label"] == "Check-in face doesn’t match roster photo"
    assert event["severity"] == "high" and bad["session"]["verdict"] == "FLAGGED"


def test_without_a_roster_photo_only_sameness_is_checked(app, client, admin_client):
    session_id, _ = checked_in(app, client)
    roster = summary(admin_client, session_id)["identity"]["roster"]
    assert roster == {"photo_url": None, "similarity": None, "matched": None}


# --------------------------------------------------------------------------- privacy

def test_embeddings_never_appear_in_responses_or_logs(app, client, admin_client, caplog):
    caplog.set_level(logging.DEBUG)
    upload_roster(admin_client, "S-1001", near(ME, 0.6))
    bodies = []
    session_id, headers = new_candidate(client)
    bodies.append(liveness(client, session_id, headers).get_data(as_text=True))
    bodies.append(enroll(client, session_id, headers).get_data(as_text=True))
    start_exam(client, session_id, headers)
    backdate_session(app, session_id)
    for face in (ME, unit(7), unit(7)):
        bodies.append(check(client, session_id, headers, face).get_data(as_text=True))
    bad = client.post(url(session_id, "check"), headers=headers, json={
        "embedding": ME[:100], "trigger": "interval", "yaw": 0, "face_width": 0.3})
    bodies.append(bad.get_data(as_text=True))
    for path in (f"/admin/api/sessions/{session_id}", "/admin/api/sessions",
                 "/admin/api/exams/1/roster", "/admin/exams/1/results.csv"):
        bodies.append(admin_client.get(path).get_data(as_text=True))
    pdf = admin_client.get(f"/admin/sessions/{session_id}/report.pdf").data
    bodies.append("".join(page.extract_text() for page in PdfReader(io.BytesIO(pdf)).pages))

    session = stored(app, session_id)
    with app.app_context():
        roster = db.session.query(RosterPhoto).one().embedding
    secrets = [*session.face_reference, *roster, *ME, *unit(7)]
    text = "\n".join(bodies + [r.getMessage() for r in caplog.records])
    # Timestamps like 13:52:20.146000 hold digits that a value such as 0.1460 matches by chance.
    text = re.sub(r"\d{2}:\d{2}:\d{2}\.\d+", "<time>", text)
    for value in secrets:
        for written in (repr(value), f"{value:.6f}", f"{value:.4f}"):
            assert written not in text, written
    assert "face_reference" not in text and '"embedding"' not in text


# --------------------------------------------------------------------------- retention

def test_retention_deletes_face_data(app, client, admin_client):
    upload_roster(admin_client, "S-1001", ME)
    old, old_headers = new_candidate(client)
    liveness(client, old, old_headers)
    enroll(client, old, old_headers)
    jpeg = {**old_headers, "Content-Type": "image/jpeg"}
    client.post(url(old, "photo/checkin"), headers=jpeg, data=jpeg_bytes())
    client.post(url(old, "photo/id_card"), headers=jpeg, data=jpeg_bytes())
    recent, _ = checked_in(app, client, candidate_id="S-3003")
    with app.app_context():
        session = db.session.get(ExamSession, old)
        session.created_at -= timedelta(days=31)
        db.session.query(RosterPhoto).one().uploaded_at -= timedelta(days=31)
        db.session.commit()
        keys = [session.checkin_photo, session.id_card_photo,
                db.session.query(RosterPhoto).one().photo]
        storage = app.extensions["snapshot_storage"]
        assert all(storage.read(key) for key in keys)
        assert cleanup_snapshots(days=30, dry_run=True) == 4
        assert cleanup_snapshots(days=30) == 4
        assert not any(storage.read(key) for key in keys)
        session = db.session.get(ExamSession, old)
        assert session.face_reference is None and session.checkin_photo is None
        assert session.id_card_photo is None and session.identity_purged_at is not None
        assert db.session.query(RosterPhoto).count() == 0
        assert db.session.get(ExamSession, recent).face_reference is not None
        assert cleanup_snapshots(days=30) == 0
    identity = summary(admin_client, old)["identity"]
    assert identity["purged_at"] and identity["checkin_photo_url"] is None


def test_deleting_a_session_deletes_its_identity_photos(app, client, admin_client):
    session_id, headers = new_candidate(client)
    client.post(url(session_id, "photo/checkin"), data=jpeg_bytes(),
                headers={**headers, "Content-Type": "image/jpeg"})
    key = stored(app, session_id).checkin_photo
    deleted = admin_json(admin_client, "DELETE", f"/admin/api/sessions/{session_id}")
    assert deleted.status_code == 200
    with app.app_context():
        assert app.extensions["snapshot_storage"].read(key) is None


def test_sessions_list_shows_the_identity_state(app, client, admin_client):
    session_id, _ = checked_in(app, client)
    new_candidate(client, candidate_id="S-9")
    rows = {s["id"]: s for s in admin_client.get("/admin/api/sessions").get_json()["sessions"]}
    assert rows[session_id]["identity"] == {"state": "ok", "issues": []}
    assert {"state": "none", "issues": []} in [r["identity"] for r in rows.values()]
