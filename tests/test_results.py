"""Releasing results by email: manual and bulk release, the automatic release of clean
results, corrections after a change of outcome, sending again, the drive's figures per track
and the results CSV. A candidate never sees marks or an outcome anywhere but the email."""

import csv
import io
import json
import uuid
from datetime import timedelta

import pytest
from conftest import admin_json, get_paper, new_candidate, save_answer, start_exam

from intelliproctor import email_content, mail, results
from intelliproctor.exams import DEMO_CODE, find_exam
from intelliproctor.extensions import db
from intelliproctor.models import EmailLog, Event, ExamSession, SessionLog, utcnow
from intelliproctor.services import score_session


@pytest.fixture(autouse=True)
def fresh_rate_window():
    mail.reset_rate_window()
    yield
    mail.reset_rate_window()


ADDRESS = "asha@college.ac.in"  # not a reserved test domain; the console writes it to disk


def sit(app, client, right=5, candidate_id="S-1001", name="Asha Rao", email=ADDRESS):
    """Check in to the sample exam, answer `right` questions correctly and submit."""
    session_id, headers = new_candidate(client, candidate_name=name, candidate_id=candidate_id,
                                        email=email, email_confirm=email)
    start_exam(client, session_id, headers)
    with app.app_context():
        key = {q.id: q.correct_index for q in find_exam(DEMO_CODE).questions}
    for i, q in enumerate(get_paper(client, session_id, headers)["questions"]):
        option = key[q["id"]] if i < right else (key[q["id"]] + 1) % len(q["options"])
        save_answer(client, session_id, headers, q["id"], option)
    resp = client.post(f"/api/sessions/{session_id}/finish", headers=headers, json={})
    assert resp.get_json() == {"status": "completed"}
    # As if the camera check-in had passed: the test app has no face models.
    update_session(app, session_id, identity_enrolled_at=utcnow(), liveness={"passed": True})
    return session_id, headers


def summary(admin_client, session_id):
    return admin_client.get(f"/admin/api/sessions/{session_id}").get_json()["session"]


def emails(app, session_id, kind=None):
    with app.app_context():
        query = db.session.query(EmailLog).filter_by(session_id=session_id)
        rows = query.order_by(EmailLog.id).all()
        return [(e.kind, e.status, dict(e.data or {})) for e in rows
                if kind is None or e.kind == kind]


def log_kinds(app, session_id):
    with app.app_context():
        return [a.kind for a in db.session.query(SessionLog)
                .filter_by(session_id=session_id).order_by(SessionLog.id)]


def release(admin_client, session_id):
    return admin_json(admin_client, "POST", f"/admin/api/sessions/{session_id}/release")


def set_verdict(admin_client, session_id, verdict):
    resp = admin_json(admin_client, "POST", f"/admin/api/sessions/{session_id}/verdict",
                      {"verdict": verdict, "note": "Checked the recording."})
    assert resp.status_code == 200, resp.get_json()


def set_outcome(admin_client, session_id, outcome):
    resp = admin_json(admin_client, "POST", f"/admin/api/sessions/{session_id}/outcome",
                      {"outcome": outcome, "note": "Spoke to the panel." if outcome else ""})
    assert resp.status_code == 200, resp.get_json()


def deliver(app):
    with app.app_context():
        return mail.process_queue()


def update_session(app, session_id, **fields):
    with app.app_context():
        session = db.session.get(ExamSession, session_id)
        for name, value in fields.items():
            setattr(session, name, value)
        db.session.commit()


def add_events(app, session_id, event_type, count=1, duration_ms=60_000):
    with app.app_context():
        session = db.session.get(ExamSession, session_id)
        for _ in range(count):
            db.session.add(Event(id=str(uuid.uuid4()), session_id=session_id, type=event_type,
                                 severity="high", started_at=session.started_at,
                                 duration_ms=duration_ms, ongoing=False))
        db.session.commit()


def auto_clear(app):
    with app.app_context():
        find_exam(DEMO_CODE).release_policy = "auto_clear"
        db.session.commit()


def submitted_minutes_ago(app, session_id, minutes):
    with app.app_context():
        session = db.session.get(ExamSession, session_id)
        session.ended_at = utcnow() - timedelta(minutes=minutes)
        db.session.commit()


def run_auto_release(app):
    with app.app_context():
        return results.auto_release_due()


# --------------------------------------------------------------------------- one session

def test_releasing_a_result_queues_it_and_logs_it(app, client, admin_client):
    session_id, _ = sit(app, client)
    assert summary(admin_client, session_id)["email"]["release"] == "ready"
    resp = release(admin_client, session_id)
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()
    assert body["email"]["release"] == "released" and body["email"]["result_status"] == "queued"
    assert [e["kind"] for e in body["emails"]] == ["result", "receipt"]  # newest first
    [(kind, status, data)] = emails(app, session_id, "result")
    assert (kind, status, data["shortlisted"], data["percent"]) == ("result", "queued", True, "100")
    assert "result_released" in log_kinds(app, session_id)
    assert deliver(app) == 2  # the receipt and the result
    assert [s for _, s, _ in emails(app, session_id)] == ["sent", "sent"]
    again = release(admin_client, session_id)
    assert again.status_code == 409 and again.get_json()["error"] == "released"


def test_needs_review_and_no_email_and_live_cant_be_released(app, client, admin_client):
    review_id, _ = sit(app, client)
    set_verdict(admin_client, review_id, "REVIEW")
    resp = release(admin_client, review_id)
    assert resp.status_code == 409 and resp.get_json()["error"] == "needs_review"
    assert resp.get_json()["message"] == "Needs review: decide the outcome first."

    old_id, _ = sit(app, client, candidate_id="S-1002")
    update_session(app, old_id, email=None)
    assert release(admin_client, old_id).get_json()["error"] == "no_email"

    live_id, headers = new_candidate(client, candidate_id="S-1003")
    start_exam(client, live_id, headers)
    assert release(admin_client, live_id).get_json()["error"] == "live"
    assert emails(app, review_id, "result") == [] and emails(app, live_id) == []


def test_release_needs_a_signed_in_admin_and_csrf(app, client, admin_client):
    session_id, _ = sit(app, client)
    url = f"/admin/api/sessions/{session_id}/release"
    assert admin_client.post(url).status_code == 400  # no CSRF token
    stranger = app.test_client()
    assert stranger.get(f"/admin/api/sessions/{session_id}/emails").status_code in (302, 401)
    assert stranger.get(f"/admin/sessions/{session_id}/result-preview.html").status_code in (
        302, 401)
    assert emails(app, session_id, "result") == []


def test_the_result_preview_shows_what_would_go_out(app, client, admin_client):
    passed, _ = sit(app, client)
    page = admin_client.get(f"/admin/sessions/{passed}/result-preview.html")
    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert email_content.SHORTLISTED in html and "Asha Rao" in html
    assert "default-src 'none'" in page.headers["Content-Security-Policy"]
    review, _ = sit(app, client, candidate_id="S-1002")
    set_verdict(admin_client, review, "REVIEW")
    assert admin_client.get(f"/admin/sessions/{review}/result-preview.html").status_code == 404


# --------------------------------------------------------------------------- many at once

def test_bulk_release_sends_the_ready_ones_and_lists_the_rest(app, client, admin_client):
    good, _ = sit(app, client)
    failed, _ = sit(app, client, right=1, candidate_id="S-1002", name="Ben")
    review, _ = sit(app, client, candidate_id="S-1003", name="Chen")
    set_verdict(admin_client, review, "REVIEW")
    with app.app_context():
        exam_id = find_exam(DEMO_CODE).id
    rows = admin_client.get(f"/admin/api/exams/{exam_id}/release").get_json()["rows"]
    states = {r["id"]: r["release"] for r in rows}
    assert states == {good: "ready", failed: "ready", review: "needs_review"}
    assert {r["id"]: r["outcome"] for r in rows}[failed] == "not_eligible"

    resp = admin_json(admin_client, "POST", f"/admin/api/exams/{exam_id}/release",
                      {"session_ids": [good, failed, review]})
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["released"] == 2
    assert body["skipped"] == [{"id": review, "name": "Chen",
                                "reason": "Needs review: decide the outcome first."}]
    assert emails(app, failed, "result")[0][2]["shortlisted"] is False
    assert emails(app, review, "result") == []
    bad = admin_json(admin_client, "POST", f"/admin/api/exams/{exam_id}/release",
                     {"session_ids": []})
    assert bad.status_code == 400


def test_the_release_page_loads(app, client, admin_client):
    sit(app, client)
    with app.app_context():
        exam_id = find_exam(DEMO_CODE).id
    page = admin_client.get(f"/admin/exams/{exam_id}/release")
    assert page.status_code == 200
    assert "Release results" in page.get_data(as_text=True)


# --------------------------------------------------------------------------- automatic release

def test_auto_clear_sends_clean_results_after_the_wait_and_nothing_else(app, client,
                                                                        admin_client):
    auto_clear(app)
    clean, _ = sit(app, client, name="Clean pass")
    failed, _ = sit(app, client, right=1, candidate_id="S-1002", name="Clean fail")
    flagged, _ = sit(app, client, candidate_id="S-1003", name="Phone")
    add_events(app, flagged, "phone_detected", count=4)
    auto_ended, _ = sit(app, client, right=1, candidate_id="S-1004", name="Ended")
    update_session(app, auto_ended, status="auto_ended")
    identity, _ = sit(app, client, candidate_id="S-1005", name="Identity")
    update_session(app, identity, identity_enrolled_at=utcnow(), liveness={"passed": False})
    overridden, _ = sit(app, client, candidate_id="S-1006", name="Override")
    set_outcome(admin_client, overridden, "eligible")
    review, _ = sit(app, client, candidate_id="S-1007", name="Review")
    set_verdict(admin_client, review, "REVIEW")
    locked, _ = sit(app, client, candidate_id="S-1008", name="Locked")
    update_session(app, locked, lock_count=1)
    everyone = [clean, failed, flagged, auto_ended, identity, overridden, review, locked]

    with app.app_context():
        assert score_session(db.session.get(ExamSession, flagged)).verdict == "FLAGGED"
        db.session.rollback()
        assert results.identity_state(db.session.get(ExamSession, identity))[0] == "warn"
    assert run_auto_release(app) == 0  # nobody has waited 30 minutes yet
    for session_id in everyone:
        submitted_minutes_ago(app, session_id, 29)
    assert run_auto_release(app) == 0
    for session_id in everyone:
        submitted_minutes_ago(app, session_id, 31)
    assert run_auto_release(app) == 2

    sent = {sid for sid in everyone if emails(app, sid, "result")}
    assert sent == {clean, failed}
    assert emails(app, failed, "result")[0][2]["shortlisted"] is False  # failed on marks
    assert summary(admin_client, clean)["email"]["released_by"] == "system"
    # The flag rejections wait for a person, who sees why.
    rows = {r["id"]: r for r in admin_client.get(
        f"/admin/api/exams/{find_exam_id(app)}/release").get_json()["rows"]}
    assert rows[flagged]["release"] == "ready" and rows[flagged]["flagged_rejection"]
    assert rows[auto_ended]["flagged_rejection"]
    assert run_auto_release(app) == 0  # and it doesn't send twice


def test_manual_drives_never_release_by_themselves(app, client):
    session_id, _ = sit(app, client)
    submitted_minutes_ago(app, session_id, 60)
    assert run_auto_release(app) == 0
    assert emails(app, session_id, "result") == []


def test_the_sender_runs_the_automatic_release(app, client):
    auto_clear(app)
    session_id, _ = sit(app, client)
    submitted_minutes_ago(app, session_id, 31)
    with app.app_context():
        mail._after_tick(app)
    assert emails(app, session_id, "result")[0][1] == "queued"


def find_exam_id(app):
    with app.app_context():
        return find_exam(DEMO_CODE).id


# --------------------------------------------------------------------------- after a change

def test_a_changed_outcome_after_sending_sends_a_correction(app, client, admin_client):
    session_id, _ = sit(app, client)
    release(admin_client, session_id)
    deliver(app)
    set_outcome(admin_client, session_id, "not_eligible")
    [(kind, status, data)] = emails(app, session_id, "correction")
    assert (kind, status) == ("correction", "queued")
    assert data["shortlisted"] is False and data["was_shortlisted"] is True
    assert "result_corrected" in log_kinds(app, session_id)
    deliver(app)
    # Back to the calculated outcome: shortlisted again, so another correction.
    set_outcome(admin_client, session_id, None)
    corrections = emails(app, session_id, "correction")
    assert [(d["shortlisted"], d["was_shortlisted"]) for _, _, d in corrections] == [
        (False, True), (True, False)]


def test_a_change_that_keeps_the_answer_sends_nothing(app, client, admin_client):
    session_id, _ = sit(app, client, right=1)  # not eligible on marks
    release(admin_client, session_id)
    deliver(app)
    set_verdict(admin_client, session_id, "FLAGGED")  # still not eligible
    assert emails(app, session_id, "correction") == []


def test_a_correction_undone_before_it_goes_out_is_dropped(app, client, admin_client):
    session_id, _ = sit(app, client)
    release(admin_client, session_id)
    deliver(app)
    set_outcome(admin_client, session_id, "not_eligible")
    set_outcome(admin_client, session_id, None)
    [(_, status, _)] = emails(app, session_id, "correction")
    assert status == "dropped"
    assert deliver(app) == 0


def test_a_queued_result_is_brought_up_to_date(app, client, admin_client):
    session_id, _ = sit(app, client)
    release(admin_client, session_id)
    set_outcome(admin_client, session_id, "not_eligible")
    [(_, status, data)] = emails(app, session_id, "result")
    assert status == "queued" and data["shortlisted"] is False
    assert emails(app, session_id, "correction") == []


def test_needs_review_before_sending_holds_the_result_back(app, client, admin_client):
    session_id, _ = sit(app, client)
    release(admin_client, session_id)
    set_verdict(admin_client, session_id, "REVIEW")
    [(_, status, _)] = emails(app, session_id, "result")
    assert status == "dropped"
    assert "result_held" in log_kinds(app, session_id)
    email = summary(admin_client, session_id)["email"]
    assert email["release"] == "needs_review" and email["result_status"] == "dropped"
    assert deliver(app) == 1  # the receipt only
    # Decided again: it can be released again.
    set_verdict(admin_client, session_id, "CLEAN")
    assert release(admin_client, session_id).status_code == 200
    assert [s for _, s, _ in emails(app, session_id, "result")] == ["dropped", "queued"]


# --------------------------------------------------------------------------- sending again

def test_sending_again_copies_the_email_and_logs_it(app, client, admin_client):
    session_id, _ = sit(app, client)
    release(admin_client, session_id)
    deliver(app)
    with app.app_context():
        result = db.session.query(EmailLog).filter_by(session_id=session_id, kind="result").one()
        receipt = db.session.query(EmailLog).filter_by(session_id=session_id,
                                                       kind="receipt").one()
        result_id, receipt_id = result.id, receipt.id
    resp = admin_json(admin_client, "POST", f"/admin/api/emails/{receipt_id}/resend")
    assert resp.status_code == 200
    assert [s for _, s, _ in emails(app, session_id, "receipt")] == ["sent", "queued"]
    assert "email_resent" in log_kinds(app, session_id)
    # A result replaced by a correction can't be sent again; the correction can.
    set_outcome(admin_client, session_id, "not_eligible")
    old = admin_json(admin_client, "POST", f"/admin/api/emails/{result_id}/resend")
    assert old.status_code == 409 and old.get_json()["error"] == "superseded"
    with app.app_context():
        correction = db.session.query(EmailLog).filter_by(session_id=session_id,
                                                          kind="correction").one()
        correction_id = correction.id
    waiting = admin_json(admin_client, "POST", f"/admin/api/emails/{correction_id}/resend")
    assert waiting.status_code == 409 and waiting.get_json()["error"] == "not_sendable"
    deliver(app)
    assert admin_json(admin_client, "POST",
                      f"/admin/api/emails/{correction_id}/resend").status_code == 200


# --------------------------------------------------------------------------- what's in them

def test_result_emails_hold_no_integrity_or_flags(app, client, admin_client):
    session_id, _ = sit(app, client, right=1)
    set_verdict(admin_client, session_id, "FLAGGED")
    release(admin_client, session_id)
    deliver(app)
    [(_, _, data)] = emails(app, session_id, "result")
    assert set(data) == {"name", "drive", "track", "date", "awarded", "total", "percent",
                         "sections", "shortlisted"}
    with app.app_context():
        subject, html, text = email_content.render("result", data)
    for word in ("integrity", "verdict", "flag", "proctoring", "review", "score"):
        assert word not in (subject + html + text).lower(), word


def test_the_candidate_never_sees_marks_or_the_outcome(app, client, admin_client):
    session_id, headers = sit(app, client)
    release(admin_client, session_id)
    deliver(app)
    for url in (f"/api/sessions/{session_id}/paper", f"/api/sessions/{session_id}/tracks",
                f"/api/sessions/{session_id}/emergency"):
        resp = client.get(url, headers=headers)
        text = json.dumps(resp.get_json()).lower()
        for word in ("percent", "awarded", "shortlisted", "outcome", "eligible", "passed",
                     "integrity", "verdict"):
            assert word not in text, (url, word)


# --------------------------------------------------------------------------- the admin views

def test_the_sessions_list_shows_track_and_email_state(app, client, admin_client):
    session_id, _ = sit(app, client)
    row = next(s for s in admin_client.get("/admin/api/sessions").get_json()["sessions"]
               if s["id"] == session_id)
    assert "track_name" in row
    assert row["email"]["address"] == ADDRESS and row["email"]["release"] == "ready"
    release(admin_client, session_id)
    row = next(s for s in admin_client.get("/admin/api/sessions").get_json()["sessions"]
               if s["id"] == session_id)
    assert (row["email"]["release"], row["email"]["result_status"]) == ("released", "queued")


def test_track_figures_and_the_csv_per_track(app, client, admin_client):
    good, _ = sit(app, client)
    sit(app, client, right=1, candidate_id="S-1002", name="Ben")
    with app.app_context():
        exam = find_exam(DEMO_CODE)
        exam_id, track = exam.id, exam.tracks[0]
        track_id, track_name = track.id, track.name
    stats = admin_client.get(f"/admin/api/exams/{exam_id}/track-stats").get_json()["tracks"]
    mine = next(t for t in stats if t["id"] == track_id)
    assert (mine["candidates"], mine["marked"], mine["shortlisted"]) == (2, 2, 1)
    assert mine["average_percent"] == "60" and mine["shortlisted_percent"] == "50"

    release(admin_client, good)
    resp = admin_client.get(f"/admin/exams/{exam_id}/results.csv?track={track_id}")
    assert resp.status_code == 200
    assert "-track-1-" in resp.headers["Content-Disposition"]
    rows = list(csv.DictReader(io.StringIO(resp.get_data(as_text=True).lstrip("\ufeff"))))
    assert len(rows) == 2
    first = next(r for r in rows if r["Name"] == "Asha Rao")
    assert (first["Email"], first["Track"], first["Result email"]) == (
        ADDRESS, track_name, "Waiting to send")
    assert next(r for r in rows if r["Name"] == "Ben")["Result email"] == "Not released"
    other = admin_client.get(f"/admin/exams/{exam_id}/results.csv?track=999999")
    assert other.status_code == 404


def test_session_emails_endpoint_lists_newest_first(app, client, admin_client):
    session_id, _ = sit(app, client)
    release(admin_client, session_id)
    body = admin_client.get(f"/admin/api/sessions/{session_id}/emails").get_json()
    assert [e["kind"] for e in body["emails"]] == ["result", "receipt"]
    assert body["emails"][0]["preview_url"].startswith("/admin/emails/")
    assert "data" not in body["emails"][0]


def test_score_session_doesnt_reset_the_release(app, client, admin_client):
    session_id, _ = sit(app, client)
    release(admin_client, session_id)
    with app.app_context():
        session = db.session.get(ExamSession, session_id)
        score_session(session)
        db.session.commit()
        assert session.results_released_at is not None


def test_the_csv_lists_section_marks_only_when_there_are_sections():
    from types import SimpleNamespace

    from intelliproctor.export import _section_columns

    one = SimpleNamespace(section_results=[{"name": "Aptitude"}])
    two = SimpleNamespace(section_results=[{"name": "Aptitude"}, {"name": "Frontend"}])
    other = SimpleNamespace(section_results=[{"name": "Aptitude"}, {"name": "Backend"}])
    assert _section_columns([one]) == []
    assert _section_columns([one, two, other, SimpleNamespace(section_results=None)]) == [
        "Aptitude", "Frontend", "Backend"]
