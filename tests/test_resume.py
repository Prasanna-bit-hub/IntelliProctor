"""Emergency resume: who may ask, the reviewer's decision, and what resuming restores."""

from datetime import timedelta

import pytest
from conftest import (
    admin_json,
    backdate_session,
    get_paper,
    new_candidate,
    save_answer,
    start_exam,
)
from test_ladder import final_warning_ago, heartbeat, log_kinds, state, stored, update

from intelliproctor.extensions import db
from intelliproctor.models import ExamSession, iso


def auto_end(app, client, candidate):
    for _ in range(3):
        state(client, candidate)                       # 40: final warning
    final_warning_ago(app, candidate[0])
    assert state(client, candidate)["status"] == "auto_ended"


def emergency(client, candidate):
    session_id, headers = candidate
    return client.get(f"/api/sessions/{session_id}/emergency", headers=headers)


def ask(client, candidate, reason="The power went off and the laptop restarted."):
    session_id, headers = candidate
    return client.post(f"/api/sessions/{session_id}/emergency", headers=headers,
                       json={"reason": reason})


def decide(admin_client, session_id, action, note=None):
    body = {} if note is None else {"note": note}
    return admin_json(admin_client, "POST", f"/admin/api/sessions/{session_id}/{action}", body)


@pytest.fixture
def stopped(app, client, candidate):
    auto_end(app, client, candidate)
    return candidate


def test_a_stopped_candidate_can_ask_once_at_a_time(app, client, admin_client, stopped):
    view = emergency(client, stopped).get_json()
    assert (view["status"], view["can_request"], view["request"]) == ("auto_ended", True, None)
    assert ask(client, stopped, "").status_code == 400
    assert ask(client, stopped, "x" * 301).status_code == 400

    resp = ask(client, stopped)
    assert resp.status_code == 201
    view = resp.get_json()
    assert (view["can_request"], view["request"]["status"]) == (False, "pending")
    again = ask(client, stopped)
    assert again.status_code == 409 and again.get_json()["error"] == "request_pending"

    waiting = admin_client.get("/admin/api/emergency").get_json()["requests"]
    assert len(waiting) == 1
    item = waiting[0]
    assert item["reason"] == "The power went off and the laptop restarted."
    assert item["score"] == 20 and item["session"]["id"] == stopped[0]
    assert 0 < len(item["events_before"]) <= 5
    listed = admin_client.get("/admin/api/sessions").get_json()["sessions"]
    assert [s["resume_pending"] for s in listed] == [True]
    page = admin_client.get("/admin/exams").get_data(as_text=True)
    assert 'id="emergency-count">1<' in page


def test_declining_needs_a_note_the_candidate_then_sees(app, client, admin_client, stopped):
    session_id = stopped[0]
    ask(client, stopped)
    resp = decide(admin_client, session_id, "decline")
    assert resp.status_code == 400 and resp.get_json()["error"] == "note_required"
    resp = decide(admin_client, session_id, "decline", "Please book a new slot by email.")
    assert resp.status_code == 200
    view = emergency(client, stopped).get_json()
    assert view["request"] == {"status": "declined", "requested_at": view["request"][
        "requested_at"], "note": "Please book a new slot by email."}
    assert view["status"] == "auto_ended" and view["can_request"] is True
    assert log_kinds(app, session_id)[-2:] == ["resume_requested", "resume_declined"]
    assert admin_client.get("/admin/api/emergency").get_json()["requests"] == []


def test_resuming_excludes_the_stopped_time_and_lowers_the_limit(app, client, admin_client,
                                                                stopped):
    session_id, headers = stopped
    update(app, session_id, ended_at=stored(app, session_id).ended_at - timedelta(minutes=5))
    ask(client, stopped)

    resp = decide(admin_client, session_id, "resume")
    assert resp.status_code == 200
    summary = resp.get_json()["session"]
    assert (summary["status"], summary["phase"], summary["resume_count"]) == (
        "live", "resuming", 1)
    assert summary["result"]["graded"] is False
    shown = admin_client.get(f"/admin/api/sessions/{session_id}").get_json()
    assert shown["auto_end_below"] == 35
    assert shown["resume_requests"][0]["status"] == "approved"
    assert shown["resume_requests"][0]["decided_by"] == "admin@example.com"
    assert emergency(client, stopped).get_json()["resuming"] is True

    # Paused until the candidate is checked again: no warnings, no answers.
    assert heartbeat(client, stopped).get_json()["resuming"] is True
    paper = client.get(f"/api/sessions/{session_id}/paper", headers=headers)
    assert paper.status_code == 409 and paper.get_json()["error"] == "exam_paused"
    question = {"id": stored(app, session_id).paper["questions"][0]["id"]}
    blocked = save_answer(client, session_id, headers, question["id"], 0)
    assert blocked.status_code == 409 and blocked.get_json()["error"] == "exam_paused"

    times = start_exam(client, session_id, headers)
    after = stored(app, session_id)
    assert after.paused_since is None and after.paused_seconds >= 300
    assert times["ends_at"] == iso(after.started_at + timedelta(
        minutes=after.duration_min, seconds=after.paused_seconds))
    assert log_kinds(app, session_id)[-2:] == ["resume_approved", "resumed"]
    assert save_answer(client, session_id, headers, question["id"], 0).status_code == 200

    # Integrity is still 20, below the new limit of 35. The candidate sees the final warning
    # again, and the exam ends only if integrity falls further from here.
    reply = heartbeat(client, stopped).get_json()
    assert (reply["status"], reply["warning"], reply["acknowledged"]) == ("live", 2, False)
    final_warning_ago(app, session_id)
    assert heartbeat(client, stopped).get_json()["status"] == "live"
    assert state(client, stopped)["status"] == "auto_ended"  # 0: fell further


def test_saved_answers_come_back_after_a_resume(app, client, admin_client):
    session_id, headers = new_candidate(client)
    start_exam(client, session_id, headers)
    backdate_session(app, session_id)
    first = get_paper(client, session_id, headers)["questions"][0]
    save_answer(client, session_id, headers, first["id"], 1)
    candidate = (session_id, headers)
    auto_end(app, client, candidate)
    assert stored(app, session_id).graded_at is not None  # marked when it stopped
    ask(client, candidate)
    decide(admin_client, session_id, "resume", "Go ahead")
    start_exam(client, session_id, headers)
    assert get_paper(client, session_id, headers)["answers"] == {first["id"]: 1}


def test_max_resumes_limits_the_requests(app, client, admin_client, stopped):
    session_id = stopped[0]
    ask(client, stopped)
    decide(admin_client, session_id, "resume")
    start_exam(client, session_id, stopped[1])
    with app.app_context():
        session = db.session.get(ExamSession, session_id)
        session.final_warning_at -= timedelta(seconds=30)
        db.session.commit()
    assert state(client, stopped)["status"] == "auto_ended"  # 0, below the new limit of 35
    view = emergency(client, stopped).get_json()
    assert view["can_request"] is False
    resp = ask(client, stopped)
    assert resp.status_code == 409 and resp.get_json()["error"] == "no_resumes_left"


def test_at_most_three_requests(app, client, admin_client, stopped):
    session_id = stopped[0]
    update(app, session_id, policy={**stored(app, session_id).policy, "max_resumes": 5})
    for _ in range(3):
        assert ask(client, stopped).status_code == 201
        decide(admin_client, session_id, "decline", "Not this time.")
    assert ask(client, stopped).get_json()["error"] == "no_resumes_left"


def test_only_a_stop_by_the_server_can_be_appealed(app, client, admin_client, candidate):
    session_id, headers = candidate
    admin_json(admin_client, "POST", f"/admin/api/sessions/{session_id}/terminate")
    assert stored(app, session_id).end_reason == "admin"
    resp = ask(client, candidate)
    assert resp.status_code == 409 and resp.get_json()["error"] == "not_resumable"
    assert emergency(client, candidate).get_json()["can_request"] is False

    # A reviewer can still resume it themselves, without a request.
    resp = decide(admin_client, session_id, "resume")
    assert resp.status_code == 200 and resp.get_json()["session"]["phase"] == "resuming"
    assert log_kinds(app, session_id)[-1] == "resume_approved"


def test_a_lost_connection_can_be_appealed(app, client, admin_client):
    session_id, headers = new_candidate(client)
    start_exam(client, session_id, headers)
    update(app, session_id, last_seen_at=stored(app, session_id).last_seen_at
           - timedelta(hours=1))
    admin_client.get("/admin/api/sessions")
    assert ask(client, (session_id, headers)).status_code == 201


def test_submitted_and_live_sessions_cant_be_resumed(app, client, admin_client, candidate):
    session_id, headers = candidate
    resp = decide(admin_client, session_id, "resume")
    assert resp.status_code == 409 and resp.get_json()["error"] == "not_resumable"
    assert ask(client, candidate).get_json()["error"] == "session_live"
    client.post(f"/api/sessions/{session_id}/finish", headers=headers, json={})
    assert decide(admin_client, session_id, "resume").status_code == 409
    assert decide(admin_client, session_id, "decline", "x").get_json()["error"] == "no_request"


def test_resume_needs_a_signed_in_admin_with_csrf(app, client, admin_client, stopped):
    session_id = stopped[0]
    assert client.post(f"/admin/api/sessions/{session_id}/resume").status_code in (
        302, 400, 401)  # refused by the CSRF check or the login check
    assert admin_client.post(f"/admin/api/sessions/{session_id}/resume",
                             json={}).status_code == 400  # no CSRF token


def test_the_pdf_and_csv_record_warnings_and_resumes(app, client, admin_client, stopped):
    import io

    from pypdf import PdfReader
    from test_outcome import read_csv

    session_id = stopped[0]
    assert ask(client, stopped).status_code == 201
    resumed = decide(admin_client, session_id, "resume", "Power cut confirmed by the centre.")
    assert resumed.status_code == 200

    text = "\n".join(p.extract_text() for p in PdfReader(io.BytesIO(
        admin_client.get(f"/admin/sessions/{session_id}/report.pdf").data)).pages)
    for words in ("Warnings and decisions", "Final warning shown", "Exam ended automatically",
                  "Emergency request sent", "The power went off", "Power cut confirmed",
                  "admin@example.com", "the exam ends below 35"):
        assert words in text, words

    with app.app_context():
        exam_id = db.session.get(ExamSession, session_id).exam_id
    rows = read_csv(admin_client, exam_id)
    header, row = rows[0], rows[1]  # the only session for this exam
    assert row[header.index("Resumes")] == "1"
    assert row[header.index("Status")] == "Live"


def test_status_words_say_how_a_session_ended(app, client, admin_client, candidate):
    from intelliproctor.services import status_label

    session = ExamSession(status="terminated", end_reason="connection_lost")
    assert status_label(session) == "Connection lost"
    session.end_reason = "admin"
    assert status_label(session) == "Ended by a reviewer"
    assert status_label(ExamSession(status="auto_ended")) == "Ended automatically"
    assert status_label(ExamSession(status="terminated")) == "Ended early"
    assert status_label(ExamSession(status="live"), live="Still in progress") == "Still in progress"
