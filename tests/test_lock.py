"""The exam lock: what sets it, what it refuses, who can lift it, and the heartbeat watch."""

import uuid
from datetime import timedelta

import pytest
from conftest import (
    admin_json,
    backdate_session,
    get_paper,
    jpeg_bytes,
    new_candidate,
    now_ms,
    save_answer,
    start_exam,
)
from sqlalchemy import select
from test_ladder import heartbeat, log_kinds, send, stored, update

from intelliproctor import heartbeats
from intelliproctor.extensions import db
from intelliproctor.models import Exam, ExamSession, iso, utcnow
from intelliproctor.outcome import session_outcome
from intelliproctor.services import sweep_stale_sessions


@pytest.fixture(autouse=True)
def strict(app):
    """Every lock waits for a reviewer. The other modes are in test_lock_modes.py."""
    set_mode(app, "strict")


def set_mode(app, mode):
    with app.app_context():
        for exam in db.session.scalars(select(Exam)):
            exam.lock_mode = mode
        db.session.commit()


BEFORE = {"width": 1920, "height": 1080, "screen_width": 1920, "screen_height": 1080,
          "zoom": 1, "fullscreen": True}


def url(candidate, path=""):
    return f"/api/sessions/{candidate[0]}{path}"


def lock(client, candidate, reason="tab_hidden", age_ms=0, lock_id=None, **extra):
    now = now_ms()
    body = {"id": lock_id or str(uuid.uuid4()), "reason": reason, "started_at": now - age_ms,
            "client_now": now, **extra}
    return client.post(url(candidate, "/lock"), headers=candidate[1], json=body)


def unlock(admin_client, session_id, note=None):
    return admin_json(admin_client, "POST", f"/admin/api/sessions/{session_id}/unlock",
                      {} if note is None else {"note": note})


def go_back(client, candidate, page_id=None):
    return client.post(url(candidate, "/start"), headers=candidate[1],
                       json={"calibration": {}, "page_id": page_id})


def refused_as(resp):
    return resp.status_code, resp.get_json()["error"]


@pytest.fixture
def locked(client, candidate):
    assert lock(client, candidate).status_code == 201
    return candidate


# --------------------------------------------------------------------------- what it refuses

def test_a_locked_session_cannot_fetch_or_submit(app, client, candidate):
    session_id, headers = candidate
    paper = get_paper(client, session_id, headers)
    first, second = paper["questions"][:2]
    assert save_answer(client, session_id, headers, first["id"], 1).status_code == 200
    resp = lock(client, candidate)
    assert resp.status_code == 201
    assert resp.get_json() == {"status": "live", "locked": True, "resuming": False,
                               "reason": "tab_hidden"}

    locked_out = (409, "exam_locked")
    assert refused_as(client.get(url(candidate, "/paper"), headers=headers)) == locked_out
    assert refused_as(client.get(url(candidate, f"/questions/{first['id']}/image"),
                                 headers=headers)) == locked_out
    assert refused_as(save_answer(client, session_id, headers, second["id"], 0)) == locked_out
    section = stored(app, session_id).paper["questions"][0]["section"]
    assert refused_as(client.post(url(candidate, f"/sections/{section}/open"),
                                  headers=headers)) == locked_out
    assert refused_as(client.post(url(candidate, "/finish"), headers=headers,
                                  json={"answers": {second["id"]: 0}})) == locked_out
    after = stored(app, session_id)
    assert after.status == "live"
    assert after.answers == {first["id"]: 1}  # what was saved stays saved


def test_starting_again_or_checking_in_again_does_not_get_past_it(client, locked):
    session_id, headers = locked
    for page_id in (None, str(uuid.uuid4())):
        assert refused_as(go_back(client, locked, page_id)) == (409, "exam_locked")

    details = {"candidate_name": "Ada Lovelace", "candidate_id": "S-1001",
               "exam_code": "DEMO-101", "consent": True, "email": "ada@example.com",
               "email_confirm": "ada@example.com"}
    # Another browser, without the token: turned away while the exam is live.
    assert refused_as(client.post("/api/sessions", json=details)) == (409, "already_live")
    # The same browser gets the same session back, still locked.
    again = client.post("/api/sessions", json=details, headers=headers)
    assert again.get_json()["session_id"] == session_id
    new_token = {"Authorization": f"Bearer {again.get_json()['token']}"}
    assert refused_as(client.get(f"/api/sessions/{session_id}/paper", headers=new_token)) == (
        409, "exam_locked")
    assert heartbeat(client, locked).get_json()["locked"] is True


# --------------------------------------------------------------------------- who unlocks

def test_a_candidate_cannot_unlock(app, client, locked):
    session_id, headers = locked
    admin_url = f"/admin/api/sessions/{session_id}/unlock"
    assert client.post(admin_url, headers=headers, json={}).status_code in (400, 401)
    assert client.post(url(locked, "/unlock"), headers=headers, json={}).status_code == 404
    assert client.delete(url(locked, "/lock"), headers=headers).status_code == 405
    for body in ({"locked": False}, {"decision": "unlocked", "lock_id": None}):
        client.post(url(locked, "/lock"), headers=headers, json=body)
        client.post(url(locked, "/heartbeat"), headers=headers, json=body)
    after = stored(app, session_id)
    assert after.lock_id is not None and after.lock_count == 1


def test_unlocking_needs_a_signed_in_admin_and_a_csrf_token(app, client, admin_client, locked):
    admin_url = f"/admin/api/sessions/{locked[0]}/unlock"
    app.test_client().post(admin_url, json={})
    assert stored(app, locked[0]).lock_id is not None
    assert admin_client.post(admin_url, json={}).status_code == 400  # signed in, no token
    assert stored(app, locked[0]).lock_id is not None


def test_an_admin_can_unlock_and_the_stopped_time_is_given_back(app, client, admin_client,
                                                                candidate):
    session_id, headers = candidate
    question = get_paper(client, session_id, headers)["questions"][0]
    lock(client, candidate, "viewport_shrunk", viewport_before=BEFORE,
         viewport_after={**BEFORE, "width": 1500, "made_up": "x"})
    update(app, session_id, paused_since=stored(app, session_id).paused_since
           - timedelta(minutes=5))

    resp = unlock(admin_client, session_id, "Notification pop-up")
    assert resp.status_code == 200
    summary = resp.get_json()["session"]
    assert (summary["phase"], summary["locked"], summary["lock_count"]) == ("resuming", None, 1)
    state = client.get(url(candidate, "/lock"), headers=headers).get_json()
    assert state == {"status": "live", "locked": False, "resuming": True, "reason": None}

    # Unlocked, but not back in the exam: no questions until the page has passed its check.
    assert refused_as(client.get(url(candidate, "/paper"), headers=headers)) == (
        409, "exam_paused")
    page = str(uuid.uuid4())
    times = go_back(client, candidate, page)
    assert times.status_code == 200
    after = stored(app, session_id)
    assert after.paused_since is None and after.paused_seconds >= 300
    assert times.get_json()["ends_at"] == iso(after.started_at + timedelta(
        minutes=after.duration_min, seconds=after.paused_seconds))
    assert save_answer(client, session_id, headers, question["id"], 0).status_code == 200
    assert log_kinds(app, session_id)[-3:] == ["locked", "unlocked", "resumed"]

    shown = admin_client.get(f"/admin/api/sessions/{session_id}").get_json()
    [entry] = shown["locks"]
    assert (entry["reason"], entry["decision"], entry["decided_by"], entry["note"]) == (
        "viewport_shrunk", "unlocked", "admin@example.com", "Notification pop-up")
    assert entry["viewport_before"]["width"] == 1920
    assert entry["viewport_after"] == {**BEFORE, "width": 1500}
    assert entry["decided_at"] and entry["resumed_at"]
    assert refused_as(unlock(admin_client, session_id)) == (409, "not_locked")


def test_an_admin_can_end_a_locked_exam(app, client, admin_client, locked):
    session_id, headers = locked
    resp = admin_json(admin_client, "POST", f"/admin/api/sessions/{session_id}/terminate",
                      {"note": "Side panel open twice"})
    assert resp.status_code == 200
    after = stored(app, session_id)
    assert (after.status, after.end_reason, after.lock_id) == ("terminated", "admin", None)
    [entry] = admin_client.get(f"/admin/api/sessions/{session_id}").get_json()["locks"]
    assert (entry["decision"], entry["decided_by"], entry["note"]) == (
        "ended", "admin@example.com", "Side panel open twice")
    state = client.get(url(locked, "/lock"), headers=headers).get_json()
    assert state == {"status": "terminated", "locked": False, "resuming": False, "reason": None}
    assert refused_as(client.get(url(locked, "/paper"), headers=headers)) == (
        409, "session_closed")
    assert refused_as(unlock(admin_client, session_id)) == (409, "not_locked")


def test_reviewers_see_what_is_locked(app, client, admin_client, candidate):
    session_id, headers = candidate
    assert admin_client.get("/admin/api/locks").get_json() == {"locked": []}
    assert app.test_client().get("/admin/api/locks").status_code == 401
    lock_id = str(uuid.uuid4())
    lock(client, candidate, "fullscreen_exit", lock_id=lock_id)
    photo = client.post(url(candidate, f"/events/{lock_id}/snapshot"), data=jpeg_bytes(),
                        headers={**headers, "Content-Type": "image/jpeg"})
    assert photo.status_code == 201  # evidence is still accepted

    [item] = admin_client.get("/admin/api/locks").get_json()["locked"]
    assert item["session"]["id"] == session_id and item["earlier"] == []
    assert item["lock"]["label"] == "Exited fullscreen"
    assert admin_client.get(item["lock"]["snapshot_url"]).data[:2] == b"\xff\xd8"
    listed = admin_client.get("/admin/api/sessions").get_json()["sessions"][0]
    assert (listed["phase"], listed["locked"]["reason"]) == ("locked", "fullscreen_exit")

    unlock(admin_client, session_id)
    go_back(client, candidate)
    lock(client, candidate, "window_blur")
    [item] = admin_client.get("/admin/api/locks").get_json()["locked"]
    assert item["lock"]["reason"] == "window_blur"
    assert [x["reason"] for x in item["earlier"]] == ["fullscreen_exit"]


def test_the_pages_count_locks_and_the_log_says_how_the_page_changed(client, admin_client,
                                                                     candidate):
    session_id, _ = candidate
    lock(client, candidate, "viewport_shrunk",
         viewport_before={"width": 1920, "height": 1080},
         viewport_after={"width": 1536, "height": 1080})
    page = admin_client.get("/admin/exams").get_data(as_text=True)
    assert 'data-locked="1"' in page and 'id="emergency-count">1<' in page

    detail = admin_client.get(f"/admin/api/sessions/{session_id}").get_json()
    [entry] = [e for e in detail["log"] if e["kind"] == "locked"]
    assert "The page went from 1920 × 1080 to 1536 × 1080." in entry["text"]
    assert detail["locks"][0]["viewport_after"]["width"] == 1536


def test_a_lock_without_a_change_of_size_does_not_mention_one(client, admin_client, candidate):
    session_id, _ = candidate
    same = {"width": 1920, "height": 1080}
    lock(client, candidate, "tab_hidden", viewport_before=same, viewport_after=same)
    detail = admin_client.get(f"/admin/api/sessions/{session_id}").get_json()
    assert detail["locks"][0]["viewport_after"]["width"] == 1920
    [entry] = [e for e in detail["log"] if e["kind"] == "locked"]
    assert "The page went" not in entry["text"]


# --------------------------------------------------------------------------- setting it

def test_a_reload_locks_the_exam(app, client):
    candidate = new_candidate(client)
    page = str(uuid.uuid4())
    assert go_back(client, candidate, page).status_code == 200  # the start
    assert go_back(client, candidate, page).status_code == 200  # a retry of the same request
    assert refused_as(go_back(client, candidate, str(uuid.uuid4()))) == (409, "exam_locked")
    after = stored(app, candidate[0])
    assert after.lock_count == 1 and log_kinds(app, candidate[0]) == ["locked"]
    # And the old page is locked out with it.
    assert refused_as(client.get(url(candidate, "/paper"), headers=candidate[1])) == (
        409, "exam_locked")


def test_sending_a_lock_twice_or_another_while_locked_makes_one(app, client, candidate):
    lock_id = str(uuid.uuid4())
    assert lock(client, candidate, lock_id=lock_id).status_code == 201
    assert lock(client, candidate, lock_id=lock_id).status_code == 200
    assert lock(client, candidate, "window_blur").status_code == 200
    after = stored(app, candidate[0])
    assert (after.lock_id, after.lock_count) == (lock_id, 1)


def test_an_old_lock_sent_late_does_not_lock_again(app, client, admin_client, candidate):
    lock_id = str(uuid.uuid4())
    lock(client, candidate, lock_id=lock_id)
    unlock(admin_client, candidate[0])
    go_back(client, candidate)
    assert lock(client, candidate, lock_id=lock_id).get_json()["locked"] is False
    assert stored(app, candidate[0]).lock_count == 1


def test_only_known_reasons_lock_and_only_a_running_exam(client, candidate):
    for reason in ("gaze_away", "heartbeat_gap", "made_up", None, 5):
        assert refused_as(lock(client, candidate, reason)) == (400, "unknown_lock_reason")
    waiting = new_candidate(client, candidate_id="S-2002")
    assert refused_as(lock(client, waiting)) == (409, "exam_not_running")
    assert send(client, candidate, "tab_hidden").get_json()["error"] == "locks_exam"


def test_a_lock_reported_late_counts_from_the_last_heartbeat_at_most(app, client, candidate):
    session_id = candidate[0]
    heard = utcnow() - timedelta(minutes=2)
    update(app, session_id, last_heartbeat_at=heard)
    lock(client, candidate, age_ms=3_600_000)  # "it happened an hour ago"
    assert abs(stored(app, session_id).paused_since - heard) < timedelta(seconds=1)


def test_what_was_seen_before_the_lock_still_counts_and_nothing_after(app, client, candidate):
    session_id, headers = candidate
    update(app, session_id, last_heartbeat_at=utcnow() - timedelta(minutes=2))
    lock(client, candidate, age_ms=60_000)
    # Seen 90 s ago and sent now: it's kept, but ends where the lock began.
    seen = send(client, candidate, "no_face", 90_000)
    assert seen.status_code == 201
    with app.app_context():
        session = db.session.get(ExamSession, session_id)
        event = next(e for e in session.events if e.type == "no_face")
        assert 29_000 <= event.duration_ms <= 33_000
    assert refused_as(send(client, candidate, "no_face", 1000)) == (409, "exam_locked")


# --------------------------------------------------------------------------- what follows

def test_the_sweep_leaves_locked_sessions_for_a_reviewer(app, client, locked):
    update(app, locked[0], last_seen_at=utcnow() - timedelta(hours=3))
    with app.app_context():
        assert sweep_stale_sessions() == []
    assert stored(app, locked[0]).status == "live"


def test_a_locked_exam_needs_a_person_even_when_it_is_passed(app, client, admin_client,
                                                             candidate):
    session_id, headers = candidate
    lock(client, candidate)
    unlock(admin_client, session_id)
    go_back(client, candidate)
    update(app, session_id, policy={**stored(app, session_id).policy, "pass_percent": 0})
    assert client.post(url(candidate, "/finish"), headers=headers, json={}).status_code == 200
    with app.app_context():
        outcome = session_outcome(db.session.get(ExamSession, session_id))
    assert outcome.value == "needs_review"
    assert "but the exam was locked once, so a person should decide" in outcome.reason
    log = admin_client.get(f"/admin/api/sessions/{session_id}").get_json()["log"]
    assert "Exam locked" in [entry["title"] for entry in log]


# --------------------------------------------------------------------------- heartbeats

@pytest.fixture
def watched(app):
    """As if the server had been listening for an hour."""
    app.extensions[heartbeats.WATCHING_SINCE] = utcnow() - timedelta(hours=1)
    return app


def gaps(app, session_id):
    with app.app_context():
        events = db.session.get(ExamSession, session_id).events
        return [(e.ongoing, round(e.duration_ms / 1000)) for e in events
                if e.type == heartbeats.GAP]


def check(app):
    with app.app_context():
        return heartbeats.lock_quiet_sessions()


def test_a_page_that_goes_quiet_is_locked(watched, client, candidate):
    session_id = candidate[0]
    assert check(watched) == 0
    update(watched, session_id, last_heartbeat_at=utcnow() - timedelta(seconds=90))
    assert check(watched) == 1
    assert check(watched) == 0  # one lock for one gap
    assert gaps(watched, session_id) == [(False, 90)]
    assert heartbeat(client, candidate).get_json()["locked"] is True
    after = stored(watched, session_id)
    assert after.integrity_score == 100  # a dropped connection isn't misconduct
    # The clock ran until the lock, so cutting the connection gains no time.
    assert utcnow() - after.paused_since < timedelta(seconds=30)
    assert after.review_reasons == ["the exam was locked once",
                                    "“Lost contact with the exam page” was recorded"]


def test_a_gap_the_watcher_missed_locks_when_the_page_is_back(watched, client, candidate):
    update(watched, candidate[0], last_heartbeat_at=utcnow() - timedelta(seconds=75))
    assert heartbeat(client, candidate).get_json()["locked"] is True
    assert gaps(watched, candidate[0]) == [(False, 75)]


def test_silence_is_not_a_gap_when_locked_or_when_the_server_was_away(watched, client,
                                                                      candidate):
    quiet = utcnow() - timedelta(minutes=5)
    lock(client, candidate)
    update(watched, candidate[0], last_heartbeat_at=quiet)
    assert check(watched) == 0

    other = new_candidate(client, candidate_id="S-3003")
    start_exam(client, *other)
    backdate_session(watched, other[0])
    update(watched, other[0], last_heartbeat_at=quiet)
    watched.extensions[heartbeats.WATCHING_SINCE] = utcnow()
    assert check(watched) == 0


def test_going_back_after_a_long_lock_is_not_a_gap(watched, client, admin_client, candidate):
    lock(client, candidate)
    update(watched, candidate[0], last_heartbeat_at=utcnow() - timedelta(minutes=20))
    unlock(admin_client, candidate[0])
    go_back(client, candidate)
    heartbeat(client, candidate)
    assert gaps(watched, candidate[0]) == []


def test_candidates_cannot_send_a_gap_themselves(client, candidate):
    assert send(client, candidate, "heartbeat_gap").status_code == 400
