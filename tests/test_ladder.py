"""The warning ladder and the auto-end: decided on the server, never by the browser."""

import threading
import time
from datetime import timedelta

from conftest import admin_json, event_body

from intelliproctor import api as candidate_api
from intelliproctor.extensions import db
from intelliproctor.ladder import auto_end_threshold
from intelliproctor.models import ExamSession

NO_FACE_20S = 20_000  # a high-severity event this long costs its maximum, 20 points


def send(client, candidate, event_type="no_face", duration_ms=NO_FACE_20S):
    session_id, headers = candidate
    body = event_body(event_type, duration_ms=duration_ms, age_ms=duration_ms + 1000,
                      ongoing=False)
    return client.post(f"/api/sessions/{session_id}/events", headers=headers, json=body)


def heartbeat(client, candidate):
    session_id, headers = candidate
    return client.post(f"/api/sessions/{session_id}/heartbeat", headers=headers)


def state(client, candidate, event_type="no_face", duration_ms=NO_FACE_20S):
    resp = send(client, candidate, event_type, duration_ms)
    assert resp.status_code == 201, resp.get_json()
    return resp.get_json()["proctoring"]


def stored(app, session_id) -> ExamSession:
    with app.app_context():
        session = db.session.get(ExamSession, session_id)
        db.session.expunge(session)
        return session


def update(app, session_id, **changes):
    with app.app_context():
        session = db.session.get(ExamSession, session_id)
        for key, value in changes.items():
            setattr(session, key, value)
        db.session.commit()


def log_kinds(app, session_id):
    with app.app_context():
        return [e.kind for e in db.session.get(ExamSession, session_id).log]


def final_warning_ago(app, session_id, seconds=11):
    with app.app_context():
        session = db.session.get(ExamSession, session_id)
        session.final_warning_at -= timedelta(seconds=seconds)
        db.session.commit()


def test_warnings_come_first_then_the_server_ends_the_exam(app, client, candidate):
    session_id, _ = candidate
    assert state(client, candidate)["warning"] == 0                        # 80
    assert state(client, candidate) == {"status": "live", "warning": 1,    # 60: below 70
                                        "acknowledged": False, "resuming": False,
                                        "started": True, "locked": False, "identity": "off",
                                        "lock_mode": "grace", "brief_exits_left": 1}
    assert state(client, candidate)["warning"] == 2                        # 40: below 60
    # Below the limit of 50 already, but only just warned: the exam goes on.
    assert state(client, candidate)["status"] == "live"                    # 20
    assert heartbeat(client, candidate).get_json()["status"] == "live"

    final_warning_ago(app, session_id)
    assert heartbeat(client, candidate).get_json() == {"status": "auto_ended"}
    session = stored(app, session_id)
    assert (session.status, session.end_reason, session.final_verdict) == (
        "auto_ended", "auto_end", "FLAGGED")
    assert session.ended_at is not None and session.graded_at is not None
    assert log_kinds(app, session_id) == ["warning", "final_warning", "auto_ended"]

    late = send(client, candidate)
    assert late.status_code == 409
    assert late.get_json()["status"] == "auto_ended"


def test_a_sudden_drop_brings_the_final_warning_not_the_end(app, client, candidate):
    session_id, _ = candidate
    update(app, session_id, policy={**stored(app, session_id).policy, "auto_end_below": 59})
    state(client, candidate, "gaze_away", 10_000)                           # 95
    state(client, candidate)                                                # 75
    reply = state(client, candidate)                                        # 55, below 59
    assert (reply["status"], reply["warning"]) == ("live", 2)
    assert log_kinds(app, session_id) == ["warning", "final_warning"]

    final_warning_ago(app, session_id)
    # Still 55: it hasn't fallen since the final warning, so the exam goes on.
    assert heartbeat(client, candidate).get_json()["status"] == "live"
    assert state(client, candidate)["status"] == "auto_ended"              # 35


def test_one_more_issue_after_the_warning_gap_ends_it_at_once(app, client, candidate):
    session_id, _ = candidate
    for _ in range(3):
        state(client, candidate)                                            # 40, final warning
    final_warning_ago(app, session_id)
    assert state(client, candidate)["status"] == "auto_ended"              # 20


def test_reports_arriving_together_give_one_final_warning(app, candidate, monkeypatch):
    """Two events, or an event and a heartbeat, can arrive at the same moment. Each one
    crosses the line, but the candidate is warned, and the warning logged, once."""
    session_id, _ = candidate
    with app.test_client() as client:
        state(client, candidate)
        state(client, candidate)                                              # 60: warned
    assert log_kinds(app, session_id) == ["warning"]

    real = candidate_api.apply_ladder

    def slow_ladder(*args, **kwargs):  # widen the gap between reading and writing the session
        time.sleep(0.3)
        return real(*args, **kwargs)

    monkeypatch.setattr(candidate_api, "apply_ladder", slow_ladder)
    codes = []

    def report(event_type):
        with app.test_client() as client:
            codes.append(send(client, candidate, event_type).status_code)

    threads = [threading.Thread(target=report, args=(kind,))
               for kind in ("no_face", "phone_detected")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert codes == [201, 201]
    assert log_kinds(app, session_id) == ["warning", "final_warning"]
    assert stored(app, session_id).warning_level == 2


def test_a_limit_of_zero_never_ends_an_exam(app, client, candidate):
    session_id, _ = candidate
    update(app, session_id, policy={**stored(app, session_id).policy, "auto_end_below": 0})
    for _ in range(6):
        state(client, candidate)
    final_warning_ago(app, session_id)
    assert heartbeat(client, candidate).get_json()["status"] == "live"
    assert stored(app, session_id).integrity_score == 0


def test_the_final_warning_is_acknowledged_once(app, client, candidate):
    session_id, headers = candidate
    url = f"/api/sessions/{session_id}/warning/ack"
    assert client.post(url, headers=headers).get_json()["acknowledged"] is False  # not warned
    for _ in range(3):
        state(client, candidate)
    for _ in range(2):
        assert client.post(url, headers=headers).get_json()["acknowledged"] is True
    assert log_kinds(app, session_id).count("warning_acknowledged") == 1
    assert heartbeat(client, candidate).get_json()["acknowledged"] is True


def test_the_candidate_never_learns_the_score(app, client, candidate):
    known = {"status", "warning", "acknowledged", "resuming", "started", "locked", "identity",
             "lock_mode", "brief_exits_left"}  # both are said on the page before the start
    for _ in range(3):
        assert set(send(client, candidate).get_json()["proctoring"]) == known
    assert set(heartbeat(client, candidate).get_json()) == known


def test_the_limit_drops_15_for_each_resume(app, candidate):
    session = stored(app, candidate[0])
    assert auto_end_threshold(session) == 50
    session.resume_count = 1
    assert auto_end_threshold(session) == 35
    session.resume_count = 4
    assert auto_end_threshold(session) == 0


def test_why_a_session_ended_is_recorded(app, client, admin_client, candidate):
    session_id, headers = candidate
    resp = admin_json(admin_client, "POST", f"/admin/api/sessions/{session_id}/terminate")
    assert resp.get_json()["session"]["end_reason"] == "admin"
    shown = admin_client.get(f"/admin/api/sessions/{session_id}").get_json()
    assert [(e["kind"], e["actor"]) for e in shown["log"]] == [
        ("ended_by_admin", "admin@example.com")]
    assert shown["log"][0]["title"] == "Ended by a reviewer"


def test_a_silent_page_is_closed_as_a_lost_connection(app, client, admin_client):
    from conftest import new_candidate, start_exam

    session_id, headers = new_candidate(client)
    start_exam(client, session_id, headers)
    update(app, session_id, last_seen_at=stored(app, session_id).last_seen_at
           - timedelta(hours=1))
    admin_client.get("/admin/api/sessions")  # sweeps stale sessions
    session = stored(app, session_id)
    assert (session.status, session.end_reason) == ("terminated", "connection_lost")
    assert log_kinds(app, session_id) == ["connection_lost"]


def test_reviewers_changes_are_logged(app, client, admin_client, candidate):
    session_id, headers = candidate
    client.post(f"/api/sessions/{session_id}/finish", headers=headers, json={})
    admin_json(admin_client, "POST", f"/admin/api/sessions/{session_id}/verdict",
               {"verdict": "REVIEW", "note": "Check the audio"})
    admin_json(admin_client, "POST", f"/admin/api/sessions/{session_id}/outcome",
               {"outcome": "not_eligible", "note": "Notes on the desk"})
    shown = admin_client.get(f"/admin/api/sessions/{session_id}").get_json()["log"]
    assert [(e["kind"], e["text"], e["note"]) for e in shown] == [
        ("verdict_changed", "Set to Review.", "Check the audio"),
        ("outcome_changed", "Set to Not eligible.", "Notes on the desk"),
    ]
