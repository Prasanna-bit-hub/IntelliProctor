"""Who may check in: attempts, blocks, unflagging and retakes (access.py)."""

from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
from conftest import admin_json, new_candidate, start_exam

from intelliproctor import access
from intelliproctor.exams import DEMO_CODE, find_exam
from intelliproctor.extensions import db, socketio
from intelliproctor.models import (
    CandidateAccess,
    Event,
    ExamSession,
    RosterEntry,
    RosterPhoto,
    utcnow,
)
from intelliproctor.services import end_session, score_session

ID = "DEMO-2041"
REASON = "Phone in hand, looked at twice"  # a reviewer's words a candidate must never read


def check_in(client, candidate_id=ID, headers=None, **fields):
    body = {"candidate_name": "Priya Raman", "candidate_id": candidate_id,
            "exam_code": DEMO_CODE, "consent": True, "email": "priya@example.com",
            "email_confirm": "priya@example.com", **fields}
    return client.post("/api/sessions", json=body, headers=headers or {})


def sit(client, candidate_id=ID, submit=True):
    session_id, headers = new_candidate(client, candidate_name="Priya Raman",
                                        candidate_id=candidate_id)
    start_exam(client, session_id, headers)
    if submit:
        resp = client.post(f"/api/sessions/{session_id}/finish", headers=headers, json={})
        assert resp.status_code == 200
    return session_id, headers


def flag(app, session_id):
    """Enough phone sightings to be Flagged, whatever else happened."""
    with app.app_context():
        session = db.session.get(ExamSession, session_id)
        for i in range(4):
            session.events.append(Event(id=f"{session_id[:30]}-{i}", type="phone_detected",
                                        severity="high", duration_ms=30_000,
                                        started_at=utcnow() - timedelta(seconds=90)))
        assert score_session(session).verdict == "FLAGGED"
        db.session.commit()


def end(app, session_id, status="auto_ended", reason="auto_end"):
    with app.app_context():
        end_session(db.session.get(ExamSession, session_id), status, reason=reason)
        db.session.commit()


def flagged(app, client, how="submitted", candidate_id=ID):
    """A Flagged attempt that was submitted, ended by the server or ended by a reviewer."""
    session_id, _ = sit(client, candidate_id, submit=how == "submitted")
    flag(app, session_id)
    if how != "submitted":
        end(app, session_id, *{"auto_ended": ("auto_ended", "auto_end"),
                               "admin": ("terminated", "admin")}[how])
    return session_id


def set_exam(app, **settings):
    with app.app_context():
        exam = find_exam(DEMO_CODE)
        for key, value in settings.items():
            setattr(exam, key, value)
        db.session.commit()
        return exam.id


def act(admin_client, session_id, action, **body):
    return admin_json(admin_client, "POST", f"/admin/api/sessions/{session_id}/access/{action}",
                      {"note": REASON, **body})


def detail(admin_client, session_id):
    return admin_client.get(f"/admin/api/sessions/{session_id}").get_json()


def refused(resp, code, status=403):
    assert resp.status_code == status, resp.get_json()
    assert resp.get_json()["error"] == code, resp.get_json()
    return resp.get_json()


# --------------------------------------------------------------------------- the rules alone

def attempt(status="completed", verdict="CLEAN", reason=None, started=True):
    return SimpleNamespace(status=status, final_verdict=verdict, end_reason=reason,
                           started_at=utcnow() if started else None)


LIVE = attempt("live")
AUTO = attempt("auto_ended", "FLAGGED", "auto_end")
AUTO_CLEARED = attempt("auto_ended", "CLEAN", "auto_end")
DROPPED = attempt("terminated", reason="connection_lost")
NEVER_BEGAN = attempt("terminated", reason="connection_lost", started=False)


@pytest.mark.parametrize(("sessions", "options", "state", "uses_grant"), [
    ([], {}, "open", False),
    ([LIVE], {}, "live", False),
    ([LIVE], {"blocked": True, "extra": 1}, "live", False),    # the live rule comes first
    ([], {"blocked": True}, "blocked", False),
    ([attempt()], {"blocked": True, "extra": 1}, "blocked", False),  # a grant doesn't unblock
    ([attempt()], {}, "used", False),
    ([attempt()], {"allowed": 2}, "open", False),
    ([attempt(), attempt()], {"allowed": 2}, "used", False),
    ([attempt()], {"extra": 1}, "open", True),
    ([attempt()], {"allowed": 2, "extra": 1}, "open", False),  # not needed, so not used up
    ([attempt(verdict="FLAGGED")], {}, "review", False),
    ([attempt(verdict="FLAGGED")], {"allowed": 3}, "review", False),
    ([attempt(verdict="FLAGGED")], {"allowed": 3, "extra": 1}, "open", True),
    ([AUTO], {}, "review", False),
    ([AUTO_CLEARED], {"allowed": 2}, "review", False),
    ([AUTO_CLEARED], {"extra": 1}, "open", True),
    ([attempt("terminated", reason="admin")], {"allowed": 2}, "review", False),
    ([DROPPED], {}, "review", False),       # they didn't complete it, so it isn't "used"
    ([DROPPED], {"allowed": 2}, "open", False),
    ([NEVER_BEGAN], {}, "open", False),     # closed the page in the setup check
    ([attempt(), NEVER_BEGAN], {}, "used", False),
    ([attempt("terminated", "FLAGGED", "connection_lost", started=False)], {}, "review", False),
    ([attempt(verdict="FLAGGED"), attempt()], {"allowed": 3}, "open", False),  # only the last
])
def test_the_rule_table(sessions, options, state, uses_grant):
    decision = access.decide(sessions, **{"allowed": 1, **options})
    assert (decision.state, decision.uses_grant) == (state, uses_grant)


# --------------------------------------------------------------------------- at check-in

def test_an_id_that_is_in_the_exam_is_refused_and_the_admins_are_alerted(app, client,
                                                                          admin_client):
    session_id, _ = sit(client, submit=False)
    before = detail(admin_client, session_id)["session"]
    sock = socketio.test_client(app, namespace="/admin", flask_test_client=admin_client)
    sock.get_received("/admin")

    body = refused(check_in(client, " demo-2041 ", candidate_name="Someone Else"),
                   "already_live", 409)
    assert body["message"] == "This candidate ID is already in an exam."
    after = detail(admin_client, session_id)
    events = [e for e in after["events"] if e["type"] == "duplicate_checkin"]
    assert len(events) == 1 and events[0]["severity"] == "high"
    assert events[0]["label"] == "Duplicate check-in attempt"
    assert events[0]["meta"] == {"typed_name": "Someone Else", "tries": 1}
    received = sock.get_received("/admin")
    alerts = [m["args"][0] for m in received if m["name"] == "access"]
    assert alerts == [{"kind": "duplicate", "session_id": session_id,
                       "candidate_name": "Priya Raman", "candidate_id": ID}]
    # A stranger typing the ID costs the candidate nothing, and their exam goes on.
    assert after["score"]["breakdown"][0]["explanation"] == "0: Duplicate check-in attempt, once"
    assert after["session"]["integrity_score"] == before["integrity_score"]
    assert (after["session"]["verdict"], after["session"]["status"]) == ("CLEAN", "live")

    # Trying again at once adds to the same event, without another alert.
    refused(check_in(client), "already_live", 409)
    events = [e for e in detail(admin_client, session_id)["events"]
              if e["type"] == "duplicate_checkin"]
    assert len(events) == 1 and events[0]["meta"]["tries"] == 2
    assert not [m for m in sock.get_received("/admin") if m["name"] == "access"]


def test_the_browser_that_holds_the_session_comes_back_to_it(app, client):
    session_id, headers = sit(client, submit=False)
    resp = check_in(client, headers=headers)
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["resumed"] is True and body["session_id"] == session_id
    again = {"Authorization": f"Bearer {body['token']}"}
    assert client.post(f"/api/sessions/{session_id}/heartbeat", headers=again).status_code == 200
    with app.app_context():
        assert db.session.query(ExamSession).count() == 1
        assert db.session.query(Event).count() == 0
    # Another candidate's token, or a made-up one, is no use.
    _, other = sit(client, "S-2", submit=False)
    refused(check_in(client, headers=other), "already_live", 409)
    refused(check_in(client, headers={"Authorization": "Bearer nonsense"}), "already_live", 409)


def test_a_page_that_went_away_long_ago_does_not_hold_the_id(app, client):
    session_id, _ = new_candidate(client, candidate_id=ID)  # still in the setup check
    refused(check_in(client), "already_live", 409)
    with app.app_context():
        db.session.get(ExamSession, session_id).last_seen_at = utcnow() - timedelta(hours=1)
        db.session.commit()
    resp = check_in(client)
    assert resp.status_code == 201
    with app.app_context():  # it never began, so this is still the first attempt
        assert db.session.get(ExamSession, resp.get_json()["session_id"]).attempt_no == 1


@pytest.mark.parametrize("how", ["submitted", "auto_ended", "admin"])
def test_a_flagged_or_stopped_candidate_waits_for_a_reviewer(app, client, admin_client, how):
    session_id = flagged(app, client, how)
    body = refused(check_in(client), "attempt_blocked")
    assert body["message"] == ("You can’t take this exam right now. Your previous attempt is "
                               "being reviewed.")
    shown = detail(admin_client, session_id)
    assert body["reference"] == shown["access"]["reference"]
    assert body["reference"].startswith("IP-") and len(body["reference"]) == 7
    assert shown["access"]["state"] == "review" and shown["access"]["refused_at"]
    refused_log = [e for e in shown["access"]["history"] if e["kind"] == "checkin_refused"]
    assert len(refused_log) == 1 and refused_log[0]["title"] == "Tried to check in again"
    refused(check_in(client), "attempt_blocked")  # straight away: still one line in the log
    history = detail(admin_client, session_id)["access"]["history"]
    assert [e["kind"] for e in history].count("checkin_refused") == 1


def test_a_refusal_never_says_why(app, client, admin_client):
    """Blocked, flagged and auto-ended look exactly the same, with no score and no reason."""
    flagged(app, client, "auto_ended", "S-AUTO")
    flagged(app, client, "submitted", "S-FLAG")
    blocked, _ = sit(client, "S-BLOCK")
    assert act(admin_client, blocked, "block").status_code == 200
    bodies = []
    for candidate_id in ("S-AUTO", "S-FLAG", "S-BLOCK"):
        body = refused(check_in(client, candidate_id), "attempt_blocked")
        assert set(body) == {"error", "message", "reference"}
        text = str(body).lower()
        for word in ("flag", "score", "integrity", "phone", "verdict", "block" + "ed by",
                     REASON.lower(), "auto"):
            assert word not in text
        body.pop("reference")
        bodies.append(body)
    assert bodies[0] == bodies[1] == bodies[2]


def test_a_finished_exam_cannot_be_taken_again(app, client, admin_client):
    session_id, _ = sit(client)
    body = refused(check_in(client), "attempts_used", 409)
    assert body["message"] == "You’ve already completed this exam."
    assert "reference" not in body
    assert detail(admin_client, session_id)["access"]["state"] == "used"
    assert check_in(client, "S-OTHER").status_code == 201


@pytest.mark.parametrize("typed", [" demo-2041 ", "Demo-2041", "DEMO-2041\t"])
def test_ids_match_whatever_their_case_and_spaces(client, typed):
    sit(client, ID)
    refused(check_in(client, typed), "attempts_used", 409)


def test_attempts_allowed_numbers_and_links_the_attempts(app, client, admin_client):
    set_exam(app, attempts_allowed=2)
    first, _ = sit(client)
    second, _ = sit(client)
    refused(check_in(client), "attempts_used", 409)
    with app.app_context():
        rows = [db.session.get(ExamSession, sid) for sid in (first, second)]
        assert [r.attempt_no for r in rows] == [1, 2]
        assert [r.previous_session_id for r in rows] == [None, first]
    shown = detail(admin_client, second)["access"]
    assert (shown["attempt"], shown["attempts"]) == (2, 2)
    assert [(c["id"], c["attempt"], c["current"]) for c in shown["chain"]] == [
        (first, 1, False), (second, 2, True)]
    listed = {s["id"]: s["access"] for s in
              admin_client.get("/admin/api/sessions").get_json()["sessions"]}
    assert listed[first]["state"] == "past" and not listed[first]["latest"]
    assert listed[second]["state"] == "used" and listed[second]["latest"]
    # Deleting the first leaves the second in place, linked to nothing.
    assert admin_json(admin_client, "DELETE", f"/admin/api/sessions/{first}").status_code == 200
    with app.app_context():
        assert db.session.get(ExamSession, second).previous_session_id is None


def test_a_different_name_is_let_in_and_noted(app, client, admin_client):
    set_exam(app, attempts_allowed=3)
    sit(client)
    same = check_in(client, candidate_name="  priya   RAMAN ").get_json()["session_id"]
    assert not detail(admin_client, same)["log"]
    end(app, same)
    act(admin_client, same, "retake")
    other = check_in(client, candidate_name="Rahul Verma")
    assert other.status_code == 201
    log = detail(admin_client, other.get_json()["session_id"])["log"]
    assert [(e["kind"], e["title"]) for e in log] == [
        ("name_differs", "Name differs from previous attempt")]


# --------------------------------------------------------------------------- reviewers

@pytest.mark.parametrize("action", ["unflag", "retake", "block", "unblock"])
def test_every_decision_needs_a_note_and_an_admin(app, client, admin_client, action):
    session_id = flagged(app, client)
    if action == "unblock":
        act(admin_client, session_id, "block")
    url = f"/admin/api/sessions/{session_id}/access/{action}"
    for note in (None, "", "   ", 7):
        resp = admin_json(admin_client, "POST", url, {"note": note})
        assert resp.status_code == 400 and resp.get_json()["error"] == "note_required"
    assert client.post(url, json={"note": "x"}).status_code in (302, 400, 401)


@pytest.mark.parametrize("how", ["auto_ended", "admin"])
def test_unflagging_an_attempt_that_ended_early_gives_a_fresh_one(app, client, admin_client, how):
    first = flagged(app, client, how)
    refused(check_in(client), "attempt_blocked")
    assert detail(admin_client, first)["access"]["refused_at"]
    assert detail(admin_client, first)["access"]["actions"] == {
        "unflag": True, "unflag_grants": True, "retake": True, "block": True, "unblock": False}
    resp = act(admin_client, first, "unflag", verdict="REVIEW")
    assert resp.status_code == 200 and resp.get_json()["granted"] is True
    assert resp.get_json()["session"]["verdict"] == "REVIEW"
    assert resp.get_json()["session"]["access"]["attempts"] == 2

    second = check_in(client)
    assert second.status_code == 201
    second = second.get_json()["session_id"]
    shown = detail(admin_client, second)["access"]
    assert (shown["attempt"], shown["attempts"], shown["extra"]) == (2, 2, 0)
    assert [e["kind"] for e in shown["history"]] == ["checkin_refused", "unflagged",
                                                     "retake_started"]
    assert shown["refused_at"] is None
    assert shown["history"][1]["note"] == REASON
    # Used once: after this attempt they're done.
    with app.app_context():
        end_session(db.session.get(ExamSession, second), "completed")
        db.session.get(ExamSession, second).started_at = utcnow()
        db.session.commit()
    refused(check_in(client), "attempts_used", 409)


def test_unflagging_a_submitted_attempt_only_changes_the_verdict(app, client, admin_client):
    session_id = flagged(app, client, "submitted")
    shown = detail(admin_client, session_id)
    assert shown["session"]["outcome"] == "not_eligible"
    assert shown["access"]["actions"]["unflag_grants"] is False
    resp = act(admin_client, session_id, "unflag", verdict="REVIEW")
    assert resp.get_json()["granted"] is False
    assert detail(admin_client, session_id)["access"]["extra"] == 0
    refused(check_in(client), "attempts_used", 409)  # a retake is its own decision
    again = act(admin_client, session_id, "unflag")
    assert again.status_code == 409 and again.get_json()["error"] == "not_flagged"

    assert act(admin_client, session_id, "retake").status_code == 200
    assert check_in(client).status_code == 201


def test_unflag_recalculates_the_outcome(app, client, admin_client):
    session_id = flagged(app, client, "submitted")
    act(admin_client, session_id, "unflag", verdict="CLEAN")
    shown = detail(admin_client, session_id)["session"]
    assert shown["verdict"] == "CLEAN" and "Flagged" not in shown["outcome_reason"]


def test_change_verdict_is_the_same_decision_as_unflag(app, client, admin_client):
    """And flagging it again takes the unused attempt back."""
    session_id = flagged(app, client, "auto_ended")
    url = f"/admin/api/sessions/{session_id}/verdict"
    resp = admin_json(admin_client, "POST", url, {"verdict": "CLEAN", "note": "A mug"})
    assert resp.get_json()["granted"] is True
    resp = admin_json(admin_client, "POST", url, {"verdict": None})
    assert resp.get_json()["session"]["verdict"] == "FLAGGED"
    assert detail(admin_client, session_id)["access"]["extra"] == 0
    refused(check_in(client), "attempt_blocked")
    # Unflagged once more, they get it back: one attempt, not two.
    admin_json(admin_client, "POST", url, {"verdict": "CLEAN", "note": "A mug after all"})
    assert detail(admin_client, session_id)["access"]["extra"] == 1


def test_resuming_an_unflagged_attempt_replaces_the_fresh_one(app, client, admin_client):
    session_id = flagged(app, client, "auto_ended")
    act(admin_client, session_id, "unflag")
    resp = admin_json(admin_client, "POST", f"/admin/api/sessions/{session_id}/resume", {})
    assert resp.status_code == 200
    shown = detail(admin_client, session_id)["access"]
    assert shown["extra"] == 0 and shown["state"] == "live"
    assert [e["kind"] for e in shown["history"]] == ["unflagged", "retake_withdrawn"]


def test_the_history_keeps_its_order_on_a_whole_second(app, client, admin_client):
    """A time with no fraction used to be written shorter, and sorted after later ones."""
    session_id = flagged(app, client, "auto_ended")
    act(admin_client, session_id, "unflag")
    admin_json(admin_client, "POST", f"/admin/api/sessions/{session_id}/resume", {})
    second = datetime(2026, 12, 23, 7, 17)
    with app.app_context():
        log = {e.kind: e for e in db.session.get(ExamSession, session_id).log}
        log["unflagged"].at = second
        log["retake_withdrawn"].at = second + timedelta(milliseconds=5)
        db.session.commit()
    shown = detail(admin_client, session_id)["access"]["history"]
    assert [e["kind"] for e in shown] == ["unflagged", "retake_withdrawn"]
    assert [e["at"] for e in shown] == ["2026-12-23T07:17:00.000Z", "2026-12-23T07:17:00.005Z"]


def test_an_older_attempt_cannot_be_resumed_or_emailed(app, client, admin_client):
    first = flagged(app, client, "auto_ended")
    act(admin_client, first, "retake")
    assert check_in(client).status_code == 201
    resp = admin_json(admin_client, "POST", f"/admin/api/sessions/{first}/resume", {})
    assert resp.status_code == 409 and resp.get_json()["error"] == "superseded"
    shown = detail(admin_client, first)
    assert shown["can_resume"] is False
    assert shown["session"]["email"]["release"] == "newer_attempt"


def test_allow_retake_is_one_attempt_at_a_time(app, client, admin_client):
    session_id, headers = sit(client, submit=False)
    resp = act(admin_client, session_id, "retake")
    assert resp.status_code == 409 and resp.get_json()["error"] == "session_live"
    client.post(f"/api/sessions/{session_id}/finish", headers=headers, json={})
    assert act(admin_client, session_id, "retake").status_code == 200
    resp = act(admin_client, session_id, "retake")  # pressed twice
    assert resp.status_code == 409 and resp.get_json()["error"] == "already_allowed"
    sit(client)
    refused(check_in(client), "attempts_used", 409)


def test_block_and_unblock_for_one_exam(app, client, admin_client):
    set_exam(app, attempts_allowed=2)
    session_id, _ = sit(client)
    resp = act(admin_client, session_id, "block")
    assert resp.status_code == 200
    summary = resp.get_json()["session"]["access"]
    assert summary["state"] == "blocked" and summary["all_exams"] is False
    block = detail(admin_client, session_id)["access"]["block"]
    assert (block["reason"], block["by"]) == (REASON, "admin@example.com")
    refused(check_in(client), "attempt_blocked")
    assert act(admin_client, session_id, "block").get_json()["error"] == "already_blocked"
    resp = act(admin_client, session_id, "retake")
    assert resp.status_code == 409 and resp.get_json()["error"] == "id_blocked"
    assert act(admin_client, session_id, "unblock").status_code == 200
    assert act(admin_client, session_id, "unblock").get_json()["error"] == "not_blocked"
    assert check_in(client).status_code == 201


def test_blocking_a_running_exam_does_not_stop_it(app, client, admin_client):
    session_id, headers = sit(client, submit=False)
    act(admin_client, session_id, "block")
    beat = client.post(f"/api/sessions/{session_id}/heartbeat", headers=headers)
    assert beat.get_json()["status"] == "live"
    shown = detail(admin_client, session_id)["session"]["access"]
    assert shown["state"] == "live" and shown["blocked"] is True


def test_a_block_for_all_exams(app, client, admin_client):
    resp = admin_json(admin_client, "POST", f"/admin/api/exams/{set_exam(app)}/duplicate",
                      {"name": "Second drive", "code": "DEMO-102"})
    other = resp.get_json()["exam"]
    opened = admin_json(admin_client, "PATCH", f"/admin/api/exams/{other['id']}",
                        {"active": True})
    assert opened.status_code == 200, opened.get_json()
    session_id, _ = sit(client)
    act(admin_client, session_id, "block")
    assert check_in(client, exam_code="DEMO-102", candidate_id="S-9").status_code == 201
    act(admin_client, session_id, "block", all_exams=True)
    body = refused(check_in(client, exam_code="DEMO-102"), "attempt_blocked")
    assert body["reference"].startswith("IP-")

    rows = admin_client.get("/admin/api/access/blocked").get_json()["blocked"]
    assert {(r["candidate_id"], r["all_exams"], r["exam_code"]) for r in rows} == {
        (ID, True, None), (ID, False, DEMO_CODE)}
    # Lifting it from the list works without a session in that exam, and needs a note too.
    row = next(r for r in rows if r["all_exams"])
    url = f"/admin/api/access/blocked/{row['id']}/unblock"
    assert admin_json(admin_client, "POST", url, {}).status_code == 400
    left = admin_json(admin_client, "POST", url, {"note": "Mixed up"}).get_json()["blocked"]
    assert [r["all_exams"] for r in left] == [False]
    assert check_in(client, exam_code="DEMO-102").status_code == 201
    refused(check_in(client), "attempt_blocked")  # the first drive's own block stays


def test_blocks_go_with_their_drive(app, client, admin_client):
    session_id, _ = sit(client)
    act(admin_client, session_id, "block")
    with app.app_context():
        exam = find_exam(DEMO_CODE)
        db.session.delete(db.session.get(ExamSession, session_id))
        db.session.commit()
        db.session.delete(exam)
        db.session.commit()
        assert db.session.query(CandidateAccess).count() == 0


# --------------------------------------------------------------------------- roster only

def test_roster_only_lets_in_listed_ids_and_roster_photos(app, client, admin_client):
    exam_id = set_exam(app, roster_only=True)
    body = refused(check_in(client), "not_listed")
    assert body["field"] == "candidate_id"
    problems = admin_client.get(f"/admin/api/exams/{exam_id}").get_json()["exam"]["problems"]
    assert any("Roster only" in p for p in problems)
    with app.app_context():
        db.session.add(RosterEntry(exam_id=exam_id, candidate_id=ID, candidate_key=ID))
        db.session.add(RosterPhoto(exam_id=exam_id, candidate_id="S-7", candidate_key="S-7",
                                   photo="roster/x.jpg", embedding=[0.1] * 128))
        db.session.commit()
    assert not admin_client.get(f"/admin/api/exams/{exam_id}").get_json()["exam"]["problems"]
    lookup = client.post("/api/checkin/lookup",
                         json={"exam_code": DEMO_CODE, "candidate_id": "S-7"}).get_json()
    assert lookup["roster_only"] is True and lookup["on_roster"] is True
    assert check_in(client, "demo-2041").status_code == 201
    assert check_in(client, "s-7").status_code == 201
    refused(check_in(client, "S-8"), "not_listed")


def test_the_settings_are_checked(app, admin_client):
    url = f"/admin/api/exams/{set_exam(app)}"
    exam = admin_client.get(url).get_json()["exam"]
    assert (exam["attempts_allowed"], exam["roster_only"]) == (1, False)
    # An open drive can't be made roster only while nobody is on its roster.
    resp = admin_json(admin_client, "PATCH", url, {"roster_only": True})
    assert resp.status_code == 409 and "Roster only" in resp.get_json()["message"]
    with app.app_context():
        db.session.add(RosterEntry(exam_id=exam["id"], candidate_id=ID, candidate_key=ID))
        db.session.commit()
    saved = admin_json(admin_client, "PATCH", url, {"attempts_allowed": 3, "roster_only": True})
    assert (saved.get_json()["exam"]["attempts_allowed"],
            saved.get_json()["exam"]["roster_only"]) == (3, True)
    for bad in (0, 6, "two", True):
        assert admin_json(admin_client, "PATCH", url, {"attempts_allowed": bad}).status_code == 400


# --------------------------------------------------------------------------- everywhere else

def test_a_rejected_id_card_can_be_unblocked(app, client, admin_client):
    from intelliproctor.id_verification import reject
    from intelliproctor.models import IdVerification

    session_id, _ = sit(client, submit=False)
    with app.app_context():
        session = db.session.get(ExamSession, session_id)
        session.id_verification = IdVerification(state="held", tries=1, document="passport",
                                                 band="no_match", submitted_at=utcnow())
        reject(session, "admin@example.com", "Not the person on the card")
        db.session.commit()
    refused(check_in(client), "attempt_blocked")
    shown = detail(admin_client, session_id)["access"]
    assert shown["state"] == "blocked" and shown["block"]["source"] == "id_check"
    act(admin_client, session_id, "unblock")
    refused(check_in(client), "attempt_blocked")  # unblocked, but it was ended by a reviewer
    act(admin_client, session_id, "retake")
    assert check_in(client).status_code == 201


def test_old_sessions_are_numbered_and_linked(app, client):
    with app.app_context():
        for i, sid in enumerate(("old-1", "old-2", "old-3")):
            db.session.add(ExamSession(
                id=sid, candidate_name="Priya", candidate_id=" demo-2041", exam_code=DEMO_CODE,
                exam_name="Sample Exam", status="completed",
                created_at=utcnow() - timedelta(days=3 - i),
                started_at=None if sid == "old-2" else utcnow() - timedelta(days=3 - i)))
        db.session.commit()
        assert access.number_old_sessions() == 3
        assert access.number_old_sessions() == 0
        rows = [db.session.get(ExamSession, s) for s in ("old-1", "old-2", "old-3")]
        assert [(r.attempt_no, r.previous_session_id, r.candidate_key) for r in rows] == [
            (1, None, ID), (2, "old-1", ID), (2, "old-1", ID)]


def test_the_figures_count_a_candidate_once(app, client, admin_client):
    from intelliproctor.results import track_stats

    exam_id = set_exam(app, attempts_allowed=2)
    sit(client)
    sit(client)
    sit(client, "S-2")
    with app.app_context():
        stats = track_stats(find_exam(DEMO_CODE))
    assert stats[0]["candidates"] == 2 and stats[0]["marked"] == 2
    csv = admin_client.get(f"/admin/exams/{exam_id}/results.csv").get_data(as_text=True)
    assert csv.count("DEMO-2041") == 2 and "1 of 2" in csv and "2 of 2" in csv


def test_the_report_shows_the_attempts(app, client, admin_client):
    import io

    from pypdf import PdfReader

    first = flagged(app, client, "auto_ended")
    act(admin_client, first, "unflag")
    second = check_in(client).get_json()["session_id"]
    pdf = admin_client.get(f"/admin/sessions/{second}/report.pdf")
    reader = PdfReader(io.BytesIO(pdf.data))
    text = "\n".join(page.extract_text() for page in reader.pages)
    assert "Attempt 2 of 2" in text and "Unflagged" in text and REASON in text
    links = [a.get_object()["/A"]["/URI"] for page in reader.pages
             for a in page.get("/Annots", []) if "/URI" in a.get_object().get("/A", {})]
    assert any(link.endswith(f"/admin/sessions/{first}") for link in links)
