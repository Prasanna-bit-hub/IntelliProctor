"""What leaving the exam does in each lock mode: strict, grace and flag only. Also what looks like
a network outage, and unlocking those together. The lock itself is in test_lock.py."""

import copy
import io
import re
import uuid
from datetime import timedelta

import pytest
from conftest import (
    admin_json,
    backdate_session,
    get_paper,
    jpeg_bytes,
    new_candidate,
    open_question,
    save_answer,
    start_exam,
)
from pypdf import PdfReader
from sqlalchemy import select
from test_exams import create_exam, question
from test_ladder import heartbeat, log_kinds, stored, update
from test_lock import BEFORE, go_back, lock, refused_as, set_mode, unlock, url
from test_questions import pass_time

from intelliproctor import exam_lock, heartbeats
from intelliproctor.extensions import db
from intelliproctor.models import Exam, ExamSession, utcnow
from intelliproctor.outcome import session_outcome
from intelliproctor.rules import RulesError, load_rules, public_rules, validate_rules

VIEW = {**BEFORE}
PANEL = {**VIEW, "width": 1536}
QUALIFY = ("tab_hidden", "window_blur", "fullscreen_exit", "page_reloaded")
NEVER = ("viewport_shrunk", "page_overlay", "phone_confirmed")


def come_back(client, candidate, view=VIEW, overlay=0, **extra):
    return client.post(url(candidate, "/lock/return"), headers=candidate[1],
                       json={"view": view, "overlay": overlay, **extra})


def begin(app, client, number=1, code="DEMO-101", page_id=None, view=VIEW):
    """A candidate ten minutes into the exam."""
    candidate = new_candidate(client, candidate_id=f"M-{number}", exam_code=code)
    resp = client.post(url(candidate, "/start"), headers=candidate[1],
                       json={"calibration": {}, "page_id": page_id, "view": view})
    assert resp.status_code == 200, resp.get_json()
    backdate_session(app, candidate[0])
    update(app, candidate[0], last_heartbeat_at=utcnow())
    return candidate


def queue(admin_client):
    return admin_client.get("/admin/api/locks").get_json()


def detail(admin_client, candidate):
    return admin_client.get(f"/admin/api/sessions/{candidate[0]}").get_json()


def outcome_when_passed(app, client, candidate):
    update(app, candidate[0], policy={**stored(app, candidate[0]).policy, "pass_percent": 0})
    assert client.post(url(candidate, "/finish"), headers=candidate[1], json={}).status_code == 200
    with app.app_context():
        return session_outcome(db.session.get(ExamSession, candidate[0]))


# --------------------------------------------------------------------------- the setting

def test_drives_forgive_one_brief_exit_unless_changed(app, admin_client):
    with app.app_context():
        exam = db.session.scalar(select(Exam))
        assert exam.lock_mode == "grace"
        assert Exam.__table__.c.lock_mode.server_default.arg == "grace"  # drives from before
        exam_id = exam.id
    api = f"/admin/api/exams/{exam_id}"
    assert admin_json(admin_client, "PATCH", api, {"lock_mode": "lenient"}).status_code == 400
    resp = admin_json(admin_client, "PATCH", api, {"lock_mode": "strict"})
    assert resp.get_json()["exam"]["lock_mode"] == "strict"
    copy_ = admin_json(admin_client, "POST", f"{api}/duplicate", {}).get_json()["exam"]
    assert copy_["lock_mode"] == "strict"


def test_a_switch_asks_first_and_applies_to_new_locks_only(app, client, admin_client):
    first, second = begin(app, client, 1), begin(app, client, 2)
    lock(client, first)  # may still be forgiven
    with app.app_context():
        api = f"/admin/api/exams/{db.session.scalar(select(Exam.id))}"
    resp = admin_json(admin_client, "PATCH", api, {"lock_mode": "strict"})
    assert refused_as(resp) == (409, "live_sessions") and resp.get_json()["live"] == 2
    assert admin_json(admin_client, "PATCH", api, {"name": "Renamed"}).status_code == 200
    resp = admin_json(admin_client, "PATCH", api, {"lock_mode": "strict", "confirm_live": True})
    assert resp.status_code == 200

    assert "brief" not in lock(client, second).get_json()
    assert come_back(client, second).get_json()["locked"] is True
    assert come_back(client, first).get_json()["resuming"] is True
    assert [detail(admin_client, c)["locks"][0]["mode"] for c in (first, second)] == [
        "grace", "strict"]


def test_the_limits_stay_on_the_server_and_are_checked():
    assert not {"grace", "outage"} & set(public_rules())
    for block, key, value in (("grace", "grace_away_seconds", 0), ("grace", "made_up", 1),
                              ("grace", "grace_per_session", -1), ("outage",
                              "outage_min_sessions", 1), ("outage", "outage_window_seconds", "x")):
        rules = copy.deepcopy(load_rules())
        rules[block][key] = value
        with pytest.raises(RulesError):
            validate_rules(rules)
    rules = copy.deepcopy(load_rules())
    rules["rules"]["gaze_away"]["forgivable"] = True
    with pytest.raises(RulesError):
        validate_rules(rules)


# --------------------------------------------------------------------------- strict

def test_strict_never_forgives(app, client, admin_client):
    set_mode(app, "strict")
    candidate = begin(app, client)
    for reason in QUALIFY:
        assert "brief" not in lock(client, candidate, reason).get_json()
        assert come_back(client, candidate).get_json() == {
            "status": "live", "locked": True, "resuming": False, "reason": reason}
        assert len(queue(admin_client)["locked"]) == 1
        unlock(admin_client, candidate[0])
        go_back(client, candidate)
    assert stored(app, candidate[0]).lock_count == len(QUALIFY)


# --------------------------------------------------------------------------- grace

def test_one_brief_exit_is_forgiven(app, client, admin_client):
    candidate = begin(app, client)
    session_id, headers = candidate
    item = get_paper(client, session_id, headers)["questions"][0]
    open_question(client, session_id, headers, item["id"])
    lock_id = str(uuid.uuid4())
    assert lock(client, candidate, "tab_hidden", lock_id=lock_id).get_json() == {
        "status": "live", "locked": True, "resuming": False, "reason": "tab_hidden",
        "brief": True}
    client.post(url(candidate, f"/events/{lock_id}/snapshot"), data=jpeg_bytes(),
                headers={**headers, "Content-Type": "image/jpeg"})
    # Everything is hidden meanwhile, and no reviewer is asked.
    assert refused_as(open_question(client, session_id, headers, item["id"])) == (
        409, "exam_locked")
    assert refused_as(save_answer(client, session_id, headers, item["id"], 0)) == (
        409, "exam_locked")
    assert queue(admin_client) == {"locked": []}
    assert 'data-locked="0"' in admin_client.get("/admin/exams").get_data(as_text=True)
    assert detail(admin_client, candidate)["session"]["phase"] == "away"

    pass_time(app, session_id, 3)
    assert come_back(client, candidate).get_json() == {
        "status": "live", "locked": False, "resuming": True, "reason": None}
    # The clock stays stopped until the page is really back in the exam.
    assert refused_as(client.get(url(candidate, "/paper"), headers=headers)) == (
        409, "exam_paused")
    assert go_back(client, candidate).status_code == 200
    after = stored(app, session_id)
    assert after.paused_seconds >= 3 and after.paused_since is None
    assert (after.lock_count, after.brief_exits, after.integrity_score) == (0, 1, 97)
    assert save_answer(client, session_id, headers, item["id"], 0).status_code == 200

    shown = detail(admin_client, candidate)
    [event] = shown["events"]
    assert (event["type"], event["severity"], event["has_snapshot"]) == (
        "brief_exit", "medium", True)
    assert re.fullmatch(r"Left the exam tab\. Back in fullscreen after [3-8] s\.", event["detail"])
    [entry] = shown["locks"]
    assert (entry["mode"], entry["decision"], entry["decided_by"]) == ("grace", "forgiven", None)
    assert entry["reason"] == "tab_hidden" and 3 <= entry["away_seconds"] <= 8
    assert entry["settled"] == "Forgiven automatically as a brief exit"
    assert log_kinds(app, session_id)[-3:] == ["locked", "brief_exit", "resumed"]
    [listed] = admin_client.get("/admin/api/sessions").get_json()["sessions"]
    assert (listed["brief_exits"], listed["lock_count"], listed["locked"]) == (1, 0, None)

    outcome = outcome_when_passed(app, client, candidate)
    assert outcome.value == "needs_review"
    assert "the candidate left the exam briefly once" in outcome.reason


@pytest.mark.parametrize("reason", QUALIFY + NEVER)
def test_only_some_reasons_qualify(app, client, admin_client, reason):
    candidate = begin(app, client)
    view = lock(client, candidate, reason).get_json()
    back = come_back(client, candidate).get_json()
    if reason in QUALIFY:
        assert view["brief"] is True and back["resuming"] is True
    else:
        assert "brief" not in view and back["locked"] is True
        assert len(queue(admin_client)["locked"]) == 1


def test_too_slow_or_a_second_time_waits_for_a_reviewer(app, client, admin_client):
    slow, again = begin(app, client, 1), begin(app, client, 2)
    lock(client, slow, "fullscreen_exit")
    pass_time(app, slow[0], 9)
    assert come_back(client, slow).get_json() == {
        "status": "live", "locked": True, "resuming": False, "reason": "fullscreen_exit"}

    lock(client, again)
    come_back(client, again)
    go_back(client, again)
    assert "brief" not in lock(client, again, "window_blur").get_json()
    assert come_back(client, again).get_json()["locked"] is True
    waiting = queue(admin_client)["locked"]
    assert {x["session"]["id"] for x in waiting} == {slow[0], again[0]}
    after = stored(app, again[0])
    assert (after.lock_count, after.brief_exits) == (1, 1)


def test_the_page_has_to_look_as_it_did(app, client, admin_client):
    candidate = begin(app, client)
    lock(client, candidate, "page_reloaded")  # what a page could call a side panel
    for view, overlay in ((PANEL, 0), ({**VIEW, "fullscreen": False}, 0), (VIEW, 0.3), ({}, 0),
                          ({"fullscreen": True}, 0), (None, 0)):
        assert refused_as(come_back(client, candidate, view, overlay)) == (
            409, "check_not_passed")
    assert come_back(client, candidate, VIEW, None).status_code == 400
    assert stored(app, candidate[0]).lock_id is not None
    # The size at the start is the server's: saying the screen is narrower doesn't help.
    smaller = {**PANEL, "screen_width": 1536}
    assert refused_as(come_back(client, candidate, smaller)) == (409, "check_not_passed")
    zoomed = {**VIEW, "width": 1280, "height": 720, "zoom": 1.5}
    assert come_back(client, candidate, zoomed).get_json()["resuming"] is True


def test_the_page_cannot_say_how_long_it_was_away(app, client):
    candidate = begin(app, client)
    lock(client, candidate)
    pass_time(app, candidate[0], 20)
    claims = {"away_seconds": 1, "duration_ms": 1000, "started_at": 1, "client_now": 2}
    assert come_back(client, candidate, **claims).get_json()["locked"] is True
    # What it can say makes it longer: a lock sent late counts from when the page left.
    offline = begin(app, client, 2)
    update(app, offline[0], last_heartbeat_at=utcnow() - timedelta(seconds=40))
    assert "brief" not in lock(client, offline, age_ms=30_000).get_json()


def test_a_reload_told_by_the_new_page_counts_from_when_the_old_one_went_quiet(app, client):
    page = str(uuid.uuid4())
    quick, long_gone = begin(app, client, 1, page_id=page), begin(app, client, 2, page_id=page)
    update(app, long_gone[0], last_heartbeat_at=utcnow() - timedelta(seconds=50))
    for candidate, brief in ((quick, True), (long_gone, False)):
        assert refused_as(go_back(client, candidate, str(uuid.uuid4()))) == (409, "exam_locked")
        view = client.get(url(candidate, "/lock"), headers=candidate[1]).get_json()
        assert view["reason"] == "page_reloaded" and view.get("brief", False) is brief


def test_an_exit_that_lasts_too_long_is_put_to_a_reviewer(app, client, admin_client,
                                                          monkeypatch):
    told = []
    monkeypatch.setattr(exam_lock, "announce", lambda kind, session, reason=None: told.append(
        (kind, session.id)))
    here, closed = begin(app, client, 1), begin(app, client, 2)
    for candidate in (here, closed):
        lock(client, candidate)
    assert told == []  # not an alert yet
    for candidate in (here, closed):
        pass_time(app, candidate[0], 9)
    # A page that's still open finds out by asking; the watcher finds one that was closed.
    for _ in range(2):
        client.get(url(here, "/lock"), headers=here[1])
    with app.app_context():
        assert heartbeats.ask_about_long_exits() == 1
        assert heartbeats.ask_about_long_exits() == 0
    assert told == [("locked", here[0]), ("locked", closed[0])]
    assert len(queue(admin_client)["locked"]) == 2


def test_losing_contact_for_a_minute_can_be_a_brief_exit(app, client):
    app.extensions[heartbeats.WATCHING_SINCE] = utcnow() - timedelta(hours=1)
    candidate = begin(app, client)
    update(app, candidate[0], last_heartbeat_at=utcnow() - timedelta(seconds=65))
    with app.app_context():
        assert heartbeats.lock_quiet_sessions() == 1
    view = client.get(url(candidate, "/lock"), headers=candidate[1]).get_json()
    assert (view["reason"], view["brief"]) == ("heartbeat_gap", True)
    assert come_back(client, candidate).get_json()["resuming"] is True


# --------------------------------------------------------------------------- flag only

def test_flag_only_records_and_never_blocks(app, client, admin_client):
    set_mode(app, "flag_only")
    page = str(uuid.uuid4())
    candidate = begin(app, client, page_id=page)
    session_id, headers = candidate
    items = [q["id"] for q in get_paper(client, session_id, headers)["questions"]]
    for n, reason in enumerate(("tab_hidden", "viewport_shrunk", "phone_confirmed")):
        lock_id = str(uuid.uuid4())
        assert lock(client, candidate, reason, lock_id=lock_id).get_json() == {
            "status": "live", "locked": False, "resuming": False, "reason": None,
            "flagged": True}
        assert lock(client, candidate, reason, lock_id=lock_id).status_code == 200  # sent again
        photo = client.post(url(candidate, f"/events/{lock_id}/snapshot"), data=jpeg_bytes(),
                            headers={**headers, "Content-Type": "image/jpeg"})
        assert photo.status_code == 201
        assert open_question(client, session_id, headers, items[n]).status_code == 200
        assert save_answer(client, session_id, headers, items[n], 0).status_code == 200
    # A reload: the page that left says so, and the new one just starts again.
    lock(client, candidate, "page_reloaded")
    assert go_back(client, candidate, str(uuid.uuid4())).status_code == 200
    # Or it couldn't, and the new page shows it.
    assert go_back(client, candidate, str(uuid.uuid4())).status_code == 200

    after = stored(app, session_id)
    assert (after.lock_id, after.lock_count, after.flagged_exits, after.paused_seconds) == (
        None, 0, 5, 0)
    shown = detail(admin_client, candidate)
    assert {e["severity"] for e in shown["events"]} == {"high"} and len(shown["events"]) == 5
    assert {(x["mode"], x["decision"]) for x in shown["locks"]} == {("flag_only", "flagged")}
    assert queue(admin_client) == {"locked": []}
    outcome = outcome_when_passed(app, client, candidate)
    assert outcome.value == "needs_review", outcome.reason


def test_flag_only_marks_lost_contact_until_the_page_is_back(app, client, admin_client):
    set_mode(app, "flag_only")
    app.extensions[heartbeats.WATCHING_SINCE] = utcnow() - timedelta(hours=1)
    candidate = begin(app, client)
    update(app, candidate[0], last_heartbeat_at=utcnow() - timedelta(seconds=90))
    with app.app_context():
        assert heartbeats.lock_quiet_sessions() == 1
        assert heartbeats.lock_quiet_sessions() == 0
    [event] = detail(admin_client, candidate)["events"]
    assert (event["type"], event["ongoing"], event["severity"]) == ("heartbeat_gap", True, "high")
    assert heartbeat(client, candidate).get_json()["locked"] is False
    assert detail(admin_client, candidate)["events"][0]["ongoing"] is False


# --------------------------------------------------------------------------- a network outage

@pytest.fixture
def outage(app, client):
    """Six exams of one drive that lost contact together, and a seventh with a side panel."""
    app.extensions[heartbeats.WATCHING_SINCE] = utcnow() - timedelta(hours=1)
    candidates = [begin(app, client, n) for n in range(7)]
    for n, candidate in enumerate(candidates[:6]):
        update(app, candidate[0], last_heartbeat_at=utcnow() - timedelta(seconds=65 + n))
    with app.app_context():
        assert heartbeats.lock_quiet_sessions() == 6
    lock(client, candidates[6], "viewport_shrunk")
    for candidate in candidates:
        pass_time(app, candidate[0], 30)
    return candidates


def lift(admin_client, locks, note="The Wi-Fi went down"):
    return admin_json(admin_client, "POST", "/admin/api/locks/unlock-outage",
                      {"locks": locks, "note": note})


def test_many_losing_contact_at_once_looks_like_an_outage(app, client, admin_client, outage):
    shown = queue(admin_client)
    assert len(shown["locked"]) == 7
    [group] = shown["outages"]
    assert (group["sessions"], len(group["locks"]), group["within_window"]) == (6, 6, True)
    panel = next(x for x in shown["locked"] if x["lock"]["reason"] == "viewport_shrunk")
    assert panel["lock"]["id"] not in group["locks"]
    # Settling some of them by hand doesn't make the rest look like less of an outage.
    for candidate in outage[:3]:
        unlock(admin_client, candidate[0])
    [group] = queue(admin_client)["outages"]
    assert (group["sessions"], len(group["locks"])) == (6, 3)


def test_a_few_or_spread_out_or_in_other_drives_is_not_an_outage(app, client, admin_client):
    set_mode(app, "strict")
    create_exam(admin_client, "OTHER-1", questions=[question("One")])
    for n in range(4):
        lock(client, begin(app, client, n), "page_reloaded")
    lock(client, begin(app, client, 10), "tab_hidden")
    lock(client, begin(app, client, 11, code="OTHER-1"), "page_reloaded")
    old = begin(app, client, 12)
    lock(client, old, "page_reloaded")
    pass_time(app, old[0], 90)
    shown = queue(admin_client)
    assert "outages" not in shown
    waits = [x["waited_s"] for x in shown["locked"]]
    assert waits == sorted(waits, reverse=True) and shown["locked"][0]["session"]["id"] == old[0]
    lock(client, begin(app, client, 13), "page_reloaded")  # the fifth
    assert queue(admin_client)["outages"][0]["sessions"] == 5


def test_unlocking_an_outage(app, client, admin_client, outage):
    [group] = queue(admin_client)["outages"]
    everyone = [x["lock"]["id"] for x in queue(admin_client)["locked"]]
    api = "/admin/api/locks/unlock-outage"
    assert app.test_client().post(api, json={"locks": everyone, "note": "x"}).status_code in (
        400, 401)
    assert client.post(api, json={"locks": everyone, "note": "x"},
                       headers=outage[0][1]).status_code in (400, 401)  # a candidate's token
    assert admin_client.post(api, json={"locks": everyone, "note": "x"}).status_code == 400
    for note in (None, "", "   "):
        assert refused_as(lift(admin_client, group["locks"], note)) == (400, "note_required")
    assert len(queue(admin_client)["locked"]) == 7  # none of that did anything

    resp = lift(admin_client, everyone)  # asks for the side panel too
    assert resp.get_json() == {"unlocked": 6, "skipped": 1}
    [left] = queue(admin_client)["locked"]
    assert left["session"]["id"] == outage[6][0] and "outages" not in queue(admin_client)
    for candidate in outage[:6]:
        shown = detail(admin_client, candidate)
        [entry] = shown["locks"]
        assert (entry["decision"], entry["decided_by"], entry["note"], entry["outage"]) == (
            "unlocked", "admin@example.com", "The Wi-Fi went down", True)
        [logged] = [e for e in shown["log"] if e["kind"] == "unlocked"]
        assert (logged["actor"], logged["note"]) == ("admin@example.com", "The Wi-Fi went down")
        assert logged["text"].startswith("Unlocked after a possible network outage.")
        # And each one still has to pass the check before the questions come back.
        assert refused_as(client.get(url(candidate, "/paper"), headers=candidate[1])) == (
            409, "exam_paused")
    assert go_back(client, outage[0]).status_code == 200


def test_a_side_panel_seen_while_offline_still_counts(app, client, admin_client, outage):
    before, after = outage[0], outage[1]
    # Back online while still locked: the panel becomes the reason, so it isn't part of the outage.
    sent = lock(client, before, "viewport_shrunk", age_ms=20_000, viewport_before=VIEW,
                viewport_after=PANEL)
    assert sent.get_json()["reason"] == "viewport_shrunk"
    [group] = queue(admin_client)["outages"]
    locks = {x["session"]["id"]: x["lock"]["id"] for x in queue(admin_client)["locked"]}
    assert locks[before[0]] not in group["locks"] and len(group["locks"]) == 5
    assert lift(admin_client, list(locks.values())).get_json()["unlocked"] == 5
    assert stored(app, before[0]).lock_id is not None

    # Unlocked with the others before the page could tell: it's locked again.
    lock_id = str(uuid.uuid4())
    for _ in range(2):  # and sending it twice changes nothing
        assert lock(client, after, "viewport_shrunk", lock_id=lock_id).get_json()["locked"] is True
    assert stored(app, after[0]).lock_count == 2
    assert [x["reason"] for x in detail(admin_client, after)["locks"]] == [
        "heartbeat_gap", "viewport_shrunk"]
    # Something that can be forgiven is recorded, and the reason stays.
    assert lock(client, outage[2], "tab_hidden").get_json() == {
        "status": "live", "locked": False, "resuming": True, "reason": None}
    assert "tab_hidden" in [e["type"] for e in detail(admin_client, outage[2])["events"]]


def test_the_report_lists_every_lock_and_how_it_was_settled(app, client, admin_client):
    candidate = begin(app, client)
    lock(client, candidate)
    pass_time(app, candidate[0], 4)
    come_back(client, candidate)
    go_back(client, candidate)
    lock(client, candidate, "viewport_shrunk", viewport_before=VIEW, viewport_after=PANEL)
    unlock(admin_client, candidate[0], "Closed the panel")
    pdf = admin_client.get(f"/admin/sessions/{candidate[0]}/report.pdf")
    text = " ".join("\n".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf.data)).pages)
                    .split())
    for words in ("Forgiven automatically as a brief exit", "Unlocked by admin@example.com",
                  "Closed the panel", "Grace", "“Away” is how long"):
        assert words in text, words


def test_starting_does_not_need_the_new_fields(app, client):
    """A page from before a deploy doesn't send its size, and can still be forgiven."""
    candidate = new_candidate(client)
    start_exam(client, *candidate)
    lock(client, candidate, viewport_before=VIEW)
    assert come_back(client, candidate).get_json()["resuming"] is True
