"""Questions one at a time: what's sent and when, each question's own time limit, how the time
on each is measured, and the text version an admin can give a candidate."""

import json
from datetime import timedelta

import pytest
from conftest import (
    admin_json,
    get_paper,
    new_candidate,
    open_question,
    save_answer,
    start_exam,
)
from test_checkin import auth, check_in, make_drive
from test_lock import lock

from intelliproctor import question_clock
from intelliproctor.extensions import db
from intelliproctor.models import CandidateAccess, Exam, ExamSession, Section, utcnow

LIMIT = 60


def begin(app, client, limit=None, **drive):
    """A started exam on the two-question Frontend track, its section limiting each question."""
    exam_id, tracks = make_drive(app, **drive)
    if limit:
        with app.app_context():
            section = db.session.query(Section).filter(Section.name == "Frontend").one()
            section.question_limit_s = limit
            db.session.commit()
    session_id, headers = auth(check_in(client))
    client.put(f"/api/sessions/{session_id}/track", headers=headers,
               json={"track_id": tracks["Frontend"]})
    start_exam(client, session_id, headers)
    return exam_id, session_id, headers


def open_section(client, session_id, headers):
    section = get_paper(client, session_id, headers)["sections"][0]
    resp = client.post(f"/api/sessions/{session_id}/sections/{section['id']}/open",
                       headers=headers)
    assert resp.status_code == 200, resp.get_json()
    return [q["id"] for q in resp.get_json()["questions"]]


def pass_time(app, session_id, seconds):
    """Let time pass, by moving everything that has happened so far into the past."""
    with app.app_context():
        session = db.session.get(ExamSession, session_id)
        dated = [(session, ("started_at", "paused_since")),
                 *((event, ("started_at",)) for event in session.events),
                 *((entry, ("at",)) for entry in session.log),
                 *((row, ("locked_at", "decided_at", "resumed_at", "grace_until"))
                   for row in session.locks)]
        for row, fields in dated:
            for field in fields:
                if (at := getattr(row, field)) is not None:
                    setattr(row, field, at - timedelta(seconds=seconds))
        db.session.commit()


def log_of(app, session_id):
    with app.app_context():
        return db.session.get(ExamSession, session_id).question_log


# --------------------------------------------------------------------------- one at a time

def test_the_paper_is_an_outline_and_each_question_is_sent_when_opened(app, client):
    _, session_id, headers = begin(app, client)
    paper = get_paper(client, session_id, headers)
    assert "Frontend 0" not in json.dumps(paper) and "text" not in paper["questions"][0]
    assert paper["watermark"] == ["S-1", session_id]
    qid = paper["questions"][0]["id"]
    resp = open_question(client, session_id, headers, qid)
    assert resp.status_code == 200 and resp.headers["Cache-Control"] == "no-store"
    body = resp.get_json()
    assert body["question"] == {"id": qid, "text": "Frontend 0", "image": False, "options": [
        {"id": i, "text": t} for i, t in enumerate("abcd")]}
    assert body["as_text"] is False and body["limit_s"] is None and body["ends_at"] is None
    assert "Frontend 1" not in json.dumps(body)


def test_only_questions_on_their_own_paper_open_and_only_during_the_exam(app, client):
    _, session_id, headers = begin(app, client)
    qid = get_paper(client, session_id, headers)["questions"][0]["id"]
    with app.app_context():
        other = next(q.id for q in db.session.query(Exam).filter(Exam.code == "ROLE-1").one()
                     .questions if q.text == "Aptitude 0")
    assert open_question(client, session_id, headers, other).status_code == 404
    assert open_question(client, session_id, {}, qid).status_code == 401
    assert lock(client, (session_id, headers)).status_code == 201
    resp = open_question(client, session_id, headers, qid)
    assert resp.status_code == 409 and resp.get_json()["error"] == "exam_locked"


def test_a_question_does_not_open_before_the_exam_or_after_its_time(app, client):
    session_id, headers = new_candidate(client)
    with app.app_context():
        qid = db.session.get(ExamSession, session_id).paper["questions"][0]["id"]
    resp = open_question(client, session_id, headers, qid)
    assert resp.status_code == 409 and resp.get_json()["error"] == "exam_not_started"
    start_exam(client, session_id, headers)
    assert open_question(client, session_id, headers, qid).status_code == 200
    pass_time(app, session_id, 20 * 60 + 5)
    resp = open_question(client, session_id, headers, qid)
    assert resp.status_code == 409 and resp.get_json()["error"] == "time_up"


def test_a_closed_sections_questions_are_not_sent_again(app, client):
    _, session_id, headers = begin(app, client, timed=5)
    with app.app_context():
        qid = db.session.get(ExamSession, session_id).paper["questions"][0]["id"]
    resp = open_question(client, session_id, headers, qid)
    assert resp.status_code == 409 and resp.get_json()["error"] == "section_not_open"
    open_section(client, session_id, headers)
    assert open_question(client, session_id, headers, qid).status_code == 200
    with app.app_context():
        session = db.session.get(ExamSession, session_id)
        session.section_clock = {key: {**entry, "opened_at": (
            utcnow() - timedelta(minutes=5, seconds=5)).isoformat() + "Z"}
            for key, entry in session.section_clock.items()}
        db.session.commit()
    resp = open_question(client, session_id, headers, qid)
    assert resp.status_code == 409 and resp.get_json()["error"] == "section_closed"


# --------------------------------------------------------------------------- time per question

def test_each_question_has_its_own_clock_from_when_it_is_opened(app, client):
    _, session_id, headers = begin(app, client, limit=LIMIT)
    paper = get_paper(client, session_id, headers)
    assert paper["questions"] == [] and paper["sections"][0]["question_limit_s"] == LIMIT
    assert paper["sections"][0]["opened"] is False and paper["sections"][0]["ends_at"] is None
    first, second = open_section(client, session_id, headers)

    resp = save_answer(client, session_id, headers, first, 1)
    assert resp.status_code == 409 and resp.get_json()["error"] == "question_not_open"
    opened = open_question(client, session_id, headers, first).get_json()
    assert opened["limit_s"] == LIMIT and opened["ends_at"] and opened["closed"] is False
    assert save_answer(client, session_id, headers, first, 1).status_code == 200

    # Going to another question and back doesn't give it more time.
    pass_time(app, session_id, 30)
    assert open_question(client, session_id, headers, second).status_code == 200
    again = open_question(client, session_id, headers, first).get_json()
    with app.app_context():
        session = db.session.get(ExamSession, session_id)
        item = next(q for q in session.paper["questions"] if q["id"] == first)
        assert question_clock.time_left(session, item, utcnow()) == pytest.approx(30, abs=5)
    assert again["closed"] is False

    # A few seconds late still counts, though the question itself isn't sent any more. After
    # that nothing about either question changes, whatever the page sends.
    pass_time(app, session_id, 33)
    assert open_question(client, session_id, headers, first).get_json()["error"] \
        == "question_closed"
    assert save_answer(client, session_id, headers, first, 2).status_code == 200
    pass_time(app, session_id, 45)
    resp = save_answer(client, session_id, headers, first, 3)
    assert resp.status_code == 409 and resp.get_json()["error"] == "question_closed"
    shown = {q["id"]: q for q in get_paper(client, session_id, headers)["questions"]}
    assert shown[first]["closed"] is True
    client.post(f"/api/sessions/{session_id}/finish", headers=headers,
                json={"answers": {first: 3, second: 0}})
    with app.app_context():
        assert db.session.get(ExamSession, session_id).answers == {first: 2}


def test_the_last_answers_of_an_open_question_are_taken_when_the_exam_ends(app, client):
    _, session_id, headers = begin(app, client, limit=LIMIT)
    first, second = open_section(client, session_id, headers)
    open_question(client, session_id, headers, first)
    client.post(f"/api/sessions/{session_id}/finish", headers=headers,
                json={"answers": {first: 3, second: 1}})  # second was never opened
    with app.app_context():
        assert db.session.get(ExamSession, session_id).answers == {first: 3}


def test_a_lock_stops_the_question_clock(app, client, admin_client):
    _, session_id, headers = begin(app, client, limit=LIMIT)
    first, _ = open_section(client, session_id, headers)
    before = open_question(client, session_id, headers, first).get_json()["ends_at"]
    assert lock(client, (session_id, headers)).status_code == 201
    with app.app_context():  # locked for ten minutes
        session = db.session.get(ExamSession, session_id)
        session.started_at -= timedelta(minutes=10)
        session.paused_since -= timedelta(minutes=10)
        session.section_clock = {key: {**entry, "opened_at": (
            utcnow() - timedelta(minutes=10)).isoformat() + "Z"}
            for key, entry in session.section_clock.items()}
        db.session.commit()
    resp = admin_json(admin_client, "POST", f"/admin/api/sessions/{session_id}/unlock",
                      {"note": "Called them."})
    assert resp.status_code == 200, resp.get_json()
    start_exam(client, session_id, headers)
    resp = open_question(client, session_id, headers, first)
    assert resp.status_code == 200, resp.get_json()
    assert resp.get_json()["closed"] is False and resp.get_json()["ends_at"] >= before


def test_time_on_each_question_is_measured_across_visits(app, client):
    _, session_id, headers = begin(app, client)
    first, second = (q["id"] for q in get_paper(client, session_id, headers)["questions"])
    open_question(client, session_id, headers, first)
    pass_time(app, session_id, 20)
    save_answer(client, session_id, headers, first, 1)
    open_question(client, session_id, headers, second)
    pass_time(app, session_id, 40)
    open_question(client, session_id, headers, first)
    pass_time(app, session_id, 5)
    save_answer(client, session_id, headers, first, 2)
    client.post(f"/api/sessions/{session_id}/finish", headers=headers, json={"answers": {}})
    with app.app_context():
        times = question_clock.times(db.session.get(ExamSession, session_id))
    assert times[first]["took"] == pytest.approx(20, abs=4)
    assert times[first]["seconds"] == pytest.approx(25, abs=5)
    assert times[second]["seconds"] == pytest.approx(40, abs=4)
    assert (times[first]["visits"], times[first]["changes"]) == (2, 2)
    assert times[second]["took"] is None and times[second]["changes"] == 0


def test_the_time_per_question_is_an_admin_setting_that_copies_with_the_drive(app, admin_client):
    exam_id, _ = make_drive(app)
    with app.app_context():
        section_id = db.session.query(Section).filter(Section.name == "Frontend").one().id
    url = f"/admin/api/exams/{exam_id}/sections/{section_id}"
    for bad in (5, 4000, "soon", True):
        resp = admin_json(admin_client, "PATCH", url, {"question_limit_s": bad})
        assert resp.status_code == 400 and resp.get_json()["field"] == "question_limit_s", bad
    assert admin_json(admin_client, "PATCH", url, {"question_limit_s": 90}).status_code == 200
    copy = admin_json(admin_client, "POST", f"/admin/api/exams/{exam_id}/duplicate", {})
    assert copy.status_code == 201, copy.get_json()
    sections = {s["name"]: s for t in copy.get_json()["exam"]["tracks"] for s in t["sections"]}
    assert sections["Frontend"]["question_limit_s"] == 90
    assert sections["Aptitude"]["question_limit_s"] is None


# --------------------------------------------------------------------------- the text version

def test_only_an_admin_gives_a_candidate_the_text_version(app, client, admin_client):
    exam_id, session_id, headers = begin(app, client)
    qid = get_paper(client, session_id, headers)["questions"][0]["id"]
    url = f"/admin/api/exams/{exam_id}/text-version"
    assert client.post(url, json={"candidate_id": "S-1", "on": True}).status_code in (400, 401)
    assert open_question(client, session_id, headers, qid).get_json()["as_text"] is False

    # The candidate's ID is matched however it's typed, and the change applies at once.
    resp = admin_json(admin_client, "POST", url, {"candidate_id": " s-1 ", "on": True})
    assert resp.status_code == 200, resp.get_json()
    [listed] = resp.get_json()["candidates"]
    assert listed["by"] == "admin@example.com" and listed["at"]
    assert open_question(client, session_id, headers, qid).get_json()["as_text"] is True
    detail = admin_client.get(f"/admin/api/sessions/{session_id}").get_json()
    assert detail["text_version"]["by"] == "admin@example.com"
    assert "text_version_on" in [entry["kind"] for entry in detail["log"]]

    resp = admin_json(admin_client, "POST", f"/admin/api/sessions/{session_id}/text-version",
                      {"on": False})
    assert resp.status_code == 200, resp.get_json()
    assert open_question(client, session_id, headers, qid).get_json()["as_text"] is False
    assert admin_client.get(url).get_json() == {"candidates": []}


def test_the_text_version_can_be_set_before_check_in_and_blocks_nobody(app, client, admin_client):
    exam_id, _ = make_drive(app)
    url = f"/admin/api/exams/{exam_id}/text-version"
    for bad in ({"candidate_id": "", "on": True}, {"candidate_id": "S-1", "on": "yes"}):
        assert admin_json(admin_client, "POST", url, bad).status_code == 400
    admin_json(admin_client, "POST", url, {"candidate_id": "S-1", "on": True})
    assert admin_client.get("/admin/api/access/blocked").get_json() == {"blocked": []}

    session_id, headers = auth(check_in(client))
    with app.app_context():
        session = db.session.get(ExamSession, session_id)
        track = session.exam.tracks[0].id
        assert db.session.query(CandidateAccess).count() == 1
    client.put(f"/api/sessions/{session_id}/track", headers=headers, json={"track_id": track})
    start_exam(client, session_id, headers)
    qid = get_paper(client, session_id, headers)["questions"][0]["id"]
    assert open_question(client, session_id, headers, qid).get_json()["as_text"] is True
    with app.app_context():
        entry = next(e for e in db.session.get(ExamSession, session_id).log
                     if e.kind == "text_version_on")
        assert entry.actor == "admin@example.com"

    # Someone else in the same drive still sees pictures.
    other, other_headers = auth(check_in(client, candidate_id="S-2"))
    client.put(f"/api/sessions/{other}/track", headers=other_headers, json={"track_id": track})
    start_exam(client, other, other_headers)
    qid = get_paper(client, other, other_headers)["questions"][0]["id"]
    assert open_question(client, other, other_headers, qid).get_json()["as_text"] is False
