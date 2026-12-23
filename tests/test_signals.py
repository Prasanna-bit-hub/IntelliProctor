"""The extra signals: overlays and phones that lock, looks, AI browsers, answer patterns, and how
they all show on the one timeline."""

import copy
import io
from datetime import timedelta

import pytest
from conftest import event_body, new_candidate, open_question, save_answer, start_exam
from pypdf import PdfReader
from test_exams import create_exam, question
from test_ladder import send, stored
from test_lock import go_back, lock, unlock
from test_questions import pass_time

from intelliproctor import ai_browsers, answer_patterns, event_text
from intelliproctor.extensions import db
from intelliproctor.models import Event, ExamSession, Question
from intelliproctor.rules import RulesError, load_rules, public_rules, validate_rules

CHROME = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
          "Chrome/143.0.0.0 Safari/537.36")


def detail_of(admin_client, session_id):
    return admin_client.get(f"/admin/api/sessions/{session_id}").get_json()


def report(client, candidate, kind, meta):
    session_id, headers = candidate
    body = event_body(kind, duration_ms=0, ongoing=False, meta=meta)
    return client.post(f"/api/sessions/{session_id}/events", headers=headers, json=body)


# --------------------------------------------------------------------------- what locks

@pytest.mark.parametrize(("reason", "meta", "said"), [
    ("page_overlay", {"share": 0.324, "what": "side-helper"},
     "Something added to the page covered 32% of it: side-helper."),
    ("phone_confirmed", {"score": 0.83, "frames": 4},
     "In 4 frames in a row; the detector was 83% sure in the last one, which is the photo."),
])
def test_an_overlay_or_a_phone_locks_with_its_evidence(client, admin_client, candidate, reason,
                                                       meta, said):
    assert report(client, candidate, reason, meta).status_code == 400  # only as a lock
    assert lock(client, candidate, reason=reason, meta=meta).status_code == 201
    shown = detail_of(admin_client, candidate[0])
    assert shown["session"]["locked"]["reason"] == reason
    assert [e["detail"] for e in shown["events"]] == [said]
    assert shown["locks"][0]["detail"] == said


def test_small_additions_brief_blurs_and_looks_do_not_lock(app, client, admin_client, candidate):
    score = detail_of(admin_client, candidate[0])["score"]["score"]
    assert report(client, candidate, "page_injection",
                  {"added": ["grammar-helper", "iframe from chrome-extension://abc"],
                   "count": 3}).status_code == 201
    assert report(client, candidate, "focus_blip", None).status_code == 201
    assert detail_of(admin_client, candidate[0])["score"]["score"] == score  # neither costs points
    assert report(client, candidate, "repeated_looks",
                  {"spot": "down_left", "looks": 3, "within_s": 95}).status_code == 201
    shown = detail_of(admin_client, candidate[0])
    assert shown["score"]["score"] == score - 5
    assert shown["session"]["locked"] is None and stored(app, candidate[0]).lock_id is None
    said = {e["type"]: e["detail"] for e in shown["events"]}
    assert said["repeated_looks"] == "3 long looks down and to their left within 95 s."
    assert said["page_injection"].startswith(
        "grammar-helper, iframe from chrome-extension://abc and 1 more.")


@pytest.mark.parametrize("meta", [
    None, {}, {"share": "x", "what": 5}, {"added": "x", "count": []}, {"spot": ["down"]},
    {"score": True, "frames": None}, {"action": {}}, {"looks": 3, "within_s": "soon"},
    {"typed_name": None}, {"browser": 1},
])
def test_odd_details_from_a_page_are_left_out_not_shown_or_fatal(meta):
    for kind in load_rules()["rules"]:
        if kind in (answer_patterns.FAST, answer_patterns.STEADY):
            continue  # the server's own
        text = event_text.detail(Event(type=kind, meta=meta))
        assert isinstance(text, str) and "None" not in text and "[" not in text


# --------------------------------------------------------------------------- AI browsers

@pytest.mark.parametrize(("texts", "name"), [
    ((CHROME,), None),
    ((CHROME + " Edg/143.0.0.0",), None),
    (("", '"Chromium";v="143", "Comet";v="143", "Not A(Brand";v="24"'), "Comet"),
    ((CHROME + " Perplexity/1.2",), "Comet"),
    (("Atlassian Companion/1", "media", "Cometary/2"), None),  # whole words only
])
def test_ai_browsers_are_named_from_what_the_browser_says(texts, name):
    assert ai_browsers.named_in(*texts) == name


def test_an_ai_browser_is_recorded_and_not_refused(client, admin_client):
    session_id, headers = new_candidate(
        client, client_info={"user_agent": CHROME, "brands": ["Chromium", "Comet"]})
    start_exam(client, session_id, headers)
    shown = detail_of(admin_client, session_id)
    assert [(e["type"], e["detail"]) for e in shown["events"]] == [
        ("ai_browser", "The browser says it’s Comet.")]
    assert (shown["score"]["score"], shown["session"]["verdict"]) == (100, "CLEAN")
    assert send(client, (session_id, headers), "ai_browser").status_code == 400


def test_an_ordinary_browser_records_nothing(client, admin_client):
    session_id, _ = new_candidate(client, client_info={"user_agent": CHROME, "brands": "Comet"})
    assert detail_of(admin_client, session_id)["events"] == []


# --------------------------------------------------------------------------- answer patterns

def sit(app, client, admin_client, seconds, difficulty="hard", correct=0, code="PACE-1"):
    """Take an exam, spending ``seconds[i]`` on question i before choosing the first option."""
    words = " ".join(["word"] * 40)  # with the options, about 9 s to read
    create_exam(admin_client, code, questions=[
        question(f"Q{i} {words}", correct=correct) for i in range(len(seconds))])
    with app.app_context():
        for q in db.session.query(Question).filter(Question.text.like("Q%word%")):
            q.difficulty = difficulty
        db.session.commit()
    session_id, headers = new_candidate(client, exam_code=code)
    start_exam(client, session_id, headers)
    for item, spent in zip(stored(app, session_id).paper["questions"], seconds, strict=True):
        assert open_question(client, session_id, headers, item["id"]).status_code == 200
        pass_time(app, session_id, spent)
        assert save_answer(client, session_id, headers, item["id"], 0).status_code == 200
    resp = client.post(f"/api/sessions/{session_id}/finish", headers=headers, json={})
    assert resp.status_code == 200
    return session_id, resp


def test_hard_questions_answered_fast_are_flagged_for_review(app, client, admin_client):
    session_id, resp = sit(app, client, admin_client, [6, 90, 8, 200])
    assert "fast" not in resp.get_data(as_text=True)
    shown = detail_of(admin_client, session_id)
    flagged = [e for e in shown["events"] if e["type"] == "fast_hard_answer"]
    assert [(e["meta"]["question"], e["question"]) for e in flagged] == [(1, 1), (3, 3)]
    assert flagged[0]["detail"].startswith("Question 1 (hard): answered right after 6 s on screen.")
    assert shown["score"]["score"] == 100  # it costs nothing
    assert shown["session"]["outcome"] == "needs_review"
    assert not any(e["type"] == "steady_rhythm" for e in shown["events"])


@pytest.mark.parametrize(("seconds", "difficulty"), [
    ([6, 90, 80], "hard"),        # one quick answer is nothing
    ([6, 7, 80], "easy"),         # easy questions are quick
    ([6, 7, 80], None),
    ([40, 95, 60], "expert"),
])
def test_ordinary_answers_are_not_flagged(app, client, admin_client, seconds, difficulty):
    session_id, _ = sit(app, client, admin_client, seconds, difficulty)
    shown = detail_of(admin_client, session_id)
    assert shown["events"] == [] and shown["session"]["outcome"] == "eligible"


def test_a_steady_rhythm_is_flagged(app, client, admin_client):
    session_id, _ = sit(app, client, admin_client, [30, 31, 29, 32, 30, 28, 31, 30], "easy")
    shown = detail_of(admin_client, session_id)
    [event] = shown["events"]
    assert event["type"] == "steady_rhythm" and event["duration_ms"] >= 235_000
    assert event["detail"].startswith("8 answers, about 30 s each, usually within ")


def test_the_pace_limits():
    settings = {"rhythm_min": 4, "rhythm_spread": 0.2}
    assert answer_patterns.steady_pace([10, 10, 10], settings) is None  # too few
    assert answer_patterns.steady_pace([10, 30, 5, 60], settings) is None
    assert answer_patterns.steady_pace([10, 11, 9, 10], settings)["answers"] == 4
    assert answer_patterns.steady_pace([0, 0, 0, 0], settings)["average_s"] == 0


def test_a_changed_answer_counts_from_its_last_change(app, client, admin_client):
    create_exam(admin_client, "EDIT-1", questions=[question("One"), question("Two")])
    session_id, headers = new_candidate(client, exam_code="EDIT-1")
    start_exam(client, session_id, headers)
    qid = stored(app, session_id).paper["questions"][0]["id"]
    open_question(client, session_id, headers, qid)
    for spent, option in ((3, 1), (50, 0)):
        pass_time(app, session_id, spent)
        save_answer(client, session_id, headers, qid, option)
    times = detail_of(admin_client, session_id)["questions"]["times"][qid]
    assert times["changes"] == 2
    assert times["took"] == pytest.approx(3, abs=2) and times["done"] == pytest.approx(53, abs=2)


# --------------------------------------------------------------------------- one timeline

def test_the_timeline_says_which_question_was_on_screen(app, client, admin_client):
    create_exam(admin_client, "LANE-1", questions=[question("One"), question("Two")])
    session_id, headers = new_candidate(client, exam_code="LANE-1")
    start_exam(client, session_id, headers)
    one, two = (q["id"] for q in stored(app, session_id).paper["questions"])
    for qid in (one, two, one):
        open_question(client, session_id, headers, qid)
        pass_time(app, session_id, 20)
        send(client, (session_id, headers), "gaze_away", 2000)
    shown = detail_of(admin_client, session_id)
    path = shown["questions"]["path"]
    assert [p["number"] for p in path] == [1, 2, 1]
    assert all(a["until"] == b["at"] for a, b in zip(path, path[1:], strict=False))
    assert path[1]["until"] - path[1]["at"] == pytest.approx(20_000, abs=2000)
    assert shown["events"][-1]["question"] == 1
    assert shown["questions"]["times"][one]["visits"] == 2


def test_nothing_is_on_screen_while_the_exam_is_locked(app, client, admin_client):
    create_exam(admin_client, "LANE-2", questions=[question("One"), question("Two")])
    candidate = new_candidate(client, exam_code="LANE-2")
    start_exam(client, *candidate)
    one, two = (q["id"] for q in stored(app, candidate[0]).paper["questions"])
    open_question(client, *candidate, one)
    pass_time(app, candidate[0], 30)
    lock(client, candidate)
    unlock(admin_client, candidate[0])
    with app.app_context():  # it took a reviewer 40 s
        session = db.session.get(ExamSession, candidate[0])
        for thing, field in ((session, "started_at"), (session, "paused_since"),
                             (session.locks[0], "locked_at")):
            setattr(thing, field, getattr(thing, field) - timedelta(seconds=40))
        db.session.commit()
    assert go_back(client, candidate).status_code == 200
    open_question(client, *candidate, one)
    pass_time(app, candidate[0], 10)
    open_question(client, *candidate, two)
    path = detail_of(admin_client, candidate[0])["questions"]["path"]
    assert [p["number"] for p in path[:2]] == [1, 1]
    assert path[1]["at"] - path[0]["until"] == pytest.approx(40_000, abs=12_000)


def test_the_report_words_each_signal_the_same_way(client, admin_client, candidate):
    said = "3 long looks above the screen within 60 s."
    report(client, candidate, "repeated_looks", {"spot": "up", "looks": 3, "within_s": 60})
    assert detail_of(admin_client, candidate[0])["events"][0]["detail"] == said
    pdf = admin_client.get(f"/admin/sessions/{candidate[0]}/report.pdf")
    text = "\n".join(p.extract_text() for p in PdfReader(io.BytesIO(pdf.data)).pages)
    assert "Repeated long looks" in text and said in text


# --------------------------------------------------------------------------- settings

def test_the_page_is_not_told_the_limits_it_could_play_to(client):
    sent = client.get("/api/rules").get_json()
    assert sent == public_rules()
    assert not {"answers", "ai_browsers"} & set(sent)
    assert {"looks", "lock", "rules"} <= set(sent)


@pytest.mark.parametrize("mutate", [
    lambda r: r["lock"].update(overlay_share=0),
    lambda r: r["lock"].update(phone_frames=1),
    lambda r: r["looks"].update(min_ms="long"),
    lambda r: r["answers"].update(guess=1),
    lambda r: r["ai_browsers"].update(Comet=[]),
    lambda r: r["ai_browsers"].update(Comet=["Comet"]),
    lambda r: r.update(ai_browsers=["comet"]),
])
def test_bad_signal_settings_are_refused(mutate):
    rules = copy.deepcopy(load_rules())
    mutate(rules)
    with pytest.raises(RulesError):
        validate_rules(rules)


def test_an_event_before_the_first_question_names_none(app, client, admin_client, candidate):
    assert send(client, candidate, "gaze_away", 2000).status_code == 201
    assert detail_of(admin_client, candidate[0])["events"][0]["question"] is None
