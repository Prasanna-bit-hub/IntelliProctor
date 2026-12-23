"""Exams and questions: seeding, the admin API, each candidate's paper, autosave, marking."""

import json
from datetime import timedelta

import pytest
from conftest import (
    admin_json,
    backdate_session,
    get_paper,
    make_single_track,
    new_candidate,
    open_question,
    read_questions,
    save_answer,
    start_exam,
)
from sqlalchemy import select

from intelliproctor.exams import (
    DEMO_CODE,
    attach_legacy_sessions,
    find_exam,
    seed_exams,
)
from intelliproctor.extensions import db
from intelliproctor.models import Exam, ExamSession, utcnow
from intelliproctor.tracks import DEFAULT_TRACKS, PLACEHOLDER_MARK

DEMO_ANSWERS = ["1 hour 35 minutes", "Wind", "50", "Translates source code",
                "None of these must be true"]
KEY_NAMES = {"correct", "correct_index", "correct_option", "answer_key"}


def question(text="What is 2 + 2?", options=("3", "4", "5"), correct=1, marks=1, negative=0):
    return {"text": text, "options": [{"text": t, "correct": i == correct}
                                      for i, t in enumerate(options)],
            "marks": marks, "negative_marks": negative}


def create_exam(admin_client, code="MATH-101", questions=(), active=True, **settings):
    """A one-track drive, in the order written and without the ID check, unless asked."""
    resp = admin_json(admin_client, "POST", "/admin/api/exams",
                      {"name": "Algebra", "code": code, "duration_min": 30, "id_check": False,
                       "shuffle_questions": False, "shuffle_options": False,
                       **settings})
    assert resp.status_code == 201, resp.get_json()
    exam_id = resp.get_json()["exam"]["id"]
    make_single_track(admin_client, exam_id)
    for q in questions:
        resp = admin_json(admin_client, "POST", f"/admin/api/exams/{exam_id}/questions", q)
        assert resp.status_code == 201, resp.get_json()
    if active:
        resp = admin_json(admin_client, "PATCH", f"/admin/api/exams/{exam_id}", {"active": True})
        assert resp.status_code == 200, resp.get_json()
    return exam_id


def keys_in(value) -> set:
    if isinstance(value, dict):
        return set(value) | set().union(*(keys_in(v) for v in value.values()))
    if isinstance(value, list):
        return set().union(set(), *(keys_in(v) for v in value))
    return set()


def started(client, app, code=DEMO_CODE, candidate_id="S-1001"):
    session_id, headers = new_candidate(client, exam_code=code, candidate_id=candidate_id)
    start_exam(client, session_id, headers)
    return session_id, headers


# --------------------------------------------------------------------------- seeding

def test_first_start_seeds_the_sample_exam_with_its_answer_key(app):
    with app.app_context():
        exam = find_exam(DEMO_CODE)
        assert exam.active and exam.name == "Sample Exam" and exam.duration_min == 20
        assert [q.options[q.correct_index] for q in exam.questions][:3] == DEMO_ANSWERS[:3]
        assert exam.questions[3].options[exam.questions[3].correct_index].startswith(
            DEMO_ANSWERS[3])
        assert exam.questions[4].options[exam.questions[4].correct_index] == DEMO_ANSWERS[4]
        assert (exam.pass_percent, exam.eligibility_min_integrity, exam.auto_end_below,
                exam.max_resumes) == (50, 70, 50, 1)


def test_exam_codes_are_only_read_while_there_are_no_exams(app):
    with app.app_context():
        assert seed_exams({"LATE-1": {"code": "LATE-1", "name": "Late", "duration_min": 5}}) == 0
        assert find_exam("LATE-1") is None
        for exam in db.session.scalars(select(Exam)).all():
            db.session.delete(exam)  # through the ORM, so tracks go too (SQLite)
        db.session.commit()
        assert seed_exams({"LATE-1": {"code": "LATE-1", "name": "Late", "duration_min": 5}}) == 2
        late = find_exam("LATE-1")
        assert not late.active and late.duration_min == 5
        # A new drive: the standard tracks, each with two placeholders to replace.
        assert [t.name for t in late.tracks] == list(DEFAULT_TRACKS)
        assert len(late.questions) == 2 * len(DEFAULT_TRACKS)
        assert all(PLACEHOLDER_MARK in q.text for q in late.questions)
        demo = find_exam(DEMO_CODE)
        assert demo.active and [t.name for t in demo.tracks] == ["General"]
        assert len(demo.tracks[0].sections[0].questions) == 5


# --------------------------------------------------------------------------- check-in

def test_check_in_needs_an_open_exam(admin_client, client):
    create_exam(admin_client, "DRAFT-1", active=False)
    resp = client.post("/api/sessions", json={"candidate_name": "A", "candidate_id": "1",
                                              "exam_code": "DRAFT-1", "consent": True,
                                              "email": "a@example.com",
                                              "email_confirm": "a@example.com"})
    assert resp.status_code == 409 and resp.get_json()["error"] == "exam_closed"
    resp = client.post("/api/sessions", json={"candidate_name": "A", "candidate_id": "1",
                                              "exam_code": "NOPE-1", "consent": True})
    assert resp.status_code == 404 and resp.get_json()["field"] == "exam_code"


def test_a_session_keeps_the_settings_it_checked_in_with(app, admin_client, client):
    exam_id = create_exam(admin_client, questions=[question()], pass_percent=40)
    session_id, _ = new_candidate(client, exam_code="MATH-101")
    admin_json(admin_client, "PATCH", f"/admin/api/exams/{exam_id}", {"pass_percent": 90})
    with app.app_context():
        session = db.session.get(ExamSession, session_id)
        assert session.policy["pass_percent"] == 40 and session.duration_min == 30


# --------------------------------------------------------------------------- the paper

def test_questions_open_only_when_the_exam_starts(client):
    session_id, headers = new_candidate(client)
    resp = client.get(f"/api/sessions/{session_id}/paper", headers=headers)
    assert resp.status_code == 409 and resp.get_json()["error"] == "exam_not_started"
    start_exam(client, session_id, headers)
    paper = get_paper(client, session_id, headers)
    assert [q["number"] for q in paper["questions"]] == [1, 2, 3, 4, 5]
    first = open_question(client, session_id, headers, paper["questions"][0]["id"])
    assert first.get_json()["question"]["text"]
    assert paper["answers"] == {}


def test_the_answer_key_never_reaches_the_candidate(client, admin_client):
    create_exam(admin_client, "KEY-1", questions=[question(), question("Pick B", ("A", "B"), 1)],
                shuffle_questions=True, shuffle_options=True)
    resp = client.post("/api/sessions", json={"candidate_name": "Eve", "candidate_id": "E-1",
                                              "exam_code": "KEY-1", "consent": True,
                                              "email": "eve@example.com",
                                              "email_confirm": "eve@example.com"})
    bodies = [resp.get_json()]
    session_id, headers = bodies[0]["session_id"], {
        "Authorization": f"Bearer {bodies[0]['token']}"}
    bodies.append(start_exam(client, session_id, headers))
    paper = get_paper(client, session_id, headers)
    bodies.append(paper)
    questions = read_questions(client, session_id, headers)
    bodies.append(open_question(client, session_id, headers, questions[0]["id"]).get_json())
    bodies.extend(questions)
    q = paper["questions"][0]
    bodies.append(save_answer(client, session_id, headers, q["id"], q["options"][0]["id"])
                  .get_json())
    bodies.append(client.post(f"/api/sessions/{session_id}/heartbeat", headers=headers)
                  .get_json())
    bodies.append(client.post(f"/api/sessions/{session_id}/finish", headers=headers,
                              json={"answers": {}}).get_json())
    for body in bodies:
        assert not keys_in(body) & KEY_NAMES, body
        assert "correct" not in json.dumps(body)
    # Options are identified by their place in the exam as written, never flagged.
    assert all(set(o) == {"id"} for q in paper["questions"] for o in q["options"])
    assert all(set(o) == {"id", "text"} for q in questions for o in q["options"])


def test_shuffled_papers_differ_between_candidates_but_not_between_reloads(admin_client, client):
    create_exam(admin_client, "SHUF-1", shuffle_questions=True, shuffle_options=True,
                questions=[question(f"Question {i}", ("A", "B", "C", "D"), i % 4)
                           for i in range(6)])
    orders = set()
    for i in range(4):
        session_id, headers = started(client, None, "SHUF-1", f"S-{i}")
        first = get_paper(client, session_id, headers)
        again = get_paper(client, session_id, headers)
        assert first.pop("server_now") and again.pop("server_now")
        assert first == again
        orders.add(tuple((q["text"], tuple(o["id"] for o in q["options"]))
                         for q in read_questions(client, session_id, headers)))
    assert len(orders) > 1


def test_unshuffled_papers_keep_the_written_order(admin_client, client):
    create_exam(admin_client, "PLAIN-1", questions=[question(f"Q{i}") for i in range(3)])
    session_id, headers = started(client, None, "PLAIN-1")
    questions = read_questions(client, session_id, headers)
    assert [q["text"] for q in questions] == ["Q0", "Q1", "Q2"]
    assert [o["id"] for o in questions[0]["options"]] == [0, 1, 2]


def test_new_drives_shuffle_questions_and_options(admin_client):
    resp = admin_json(admin_client, "POST", "/admin/api/exams",
                      {"name": "Algebra", "code": "NEW-1", "duration_min": 30})
    exam = resp.get_json()["exam"]
    assert exam["shuffle_questions"] is True and exam["shuffle_options"] is True


# --------------------------------------------------------------------------- autosave

def test_answers_are_saved_one_at_a_time_and_restored(app, client):
    session_id, headers = started(client, app)
    paper = get_paper(client, session_id, headers)
    q1, q2 = paper["questions"][:2]
    assert save_answer(client, session_id, headers, q1["id"], 1).status_code == 200
    assert save_answer(client, session_id, headers, q2["id"], 3).status_code == 200
    assert save_answer(client, session_id, headers, q1["id"], 2).status_code == 200  # changed
    assert get_paper(client, session_id, headers)["answers"] == {q1["id"]: 2, q2["id"]: 3}
    assert save_answer(client, session_id, headers, q2["id"], None).status_code == 200  # cleared
    assert get_paper(client, session_id, headers)["answers"] == {q1["id"]: 2, q2["id"]: None}


def test_answer_validation(app, client):
    session_id, headers = new_candidate(client)
    before = save_answer(client, session_id, headers, "anything", 0)
    assert before.status_code == 409 and before.get_json()["error"] == "exam_not_started"
    start_exam(client, session_id, headers)
    q = get_paper(client, session_id, headers)["questions"][0]
    for bad in (4, -1, "1", True, 1.5):
        resp = save_answer(client, session_id, headers, q["id"], bad)
        assert resp.status_code == 400, bad
    assert save_answer(client, session_id, headers, "not-a-question", 0).status_code == 404
    missing = client.put(f"/api/sessions/{session_id}/answers/{q['id']}", headers=headers,
                         json={})
    assert missing.status_code == 400
    other_id, other_headers = new_candidate(client, candidate_id="S-2")
    wrong = save_answer(client, session_id, other_headers, q["id"], 0)
    assert wrong.status_code == 403


def test_answers_close_after_the_deadline(app, client):
    session_id, headers = started(client, app)
    q = get_paper(client, session_id, headers)["questions"][0]
    backdate_session(app, session_id, minutes=20)  # the whole 20 minutes ago, plus grace
    with app.app_context():
        session = db.session.get(ExamSession, session_id)
        session.started_at -= timedelta(minutes=3)
        db.session.commit()
    resp = save_answer(client, session_id, headers, q["id"], 0)
    assert resp.status_code == 409 and resp.get_json()["error"] == "time_up"


def test_submit_marks_saved_and_submitted_answers(app, client):
    session_id, headers = started(client, app)
    paper = get_paper(client, session_id, headers)
    with app.app_context():
        exam = find_exam(DEMO_CODE)
        key = {q.id: q.correct_index for q in exam.questions}
    qs = paper["questions"]
    save_answer(client, session_id, headers, qs[0]["id"], key[qs[0]["id"]])
    save_answer(client, session_id, headers, qs[1]["id"], key[qs[1]["id"]])
    # The last choice reached the server only with the submit.
    submitted = {qs[2]["id"]: key[qs[2]["id"]], qs[3]["id"]: (key[qs[3]["id"]] + 1) % 4,
                 "not-a-question": 1}
    resp = client.post(f"/api/sessions/{session_id}/finish", headers=headers,
                       json={"answers": submitted})
    assert resp.get_json() == {"status": "completed"}
    with app.app_context():
        session = db.session.get(ExamSession, session_id)
        assert "not-a-question" not in session.answers
        assert (session.marks_awarded, session.marks_total, float(session.percent),
                session.passed) == (3, 5, 60.0, True)
    late = save_answer(client, session_id, headers, qs[4]["id"], 0)
    assert late.status_code == 409 and late.get_json()["error"] == "session_closed"


def test_an_ended_session_is_marked_with_the_answers_saved_so_far(app, client, admin_client):
    session_id, headers = started(client, app)
    paper = get_paper(client, session_id, headers)
    with app.app_context():
        key = {q.id: q.correct_index for q in find_exam(DEMO_CODE).questions}
    for q in paper["questions"][:2]:
        save_answer(client, session_id, headers, q["id"], key[q["id"]])
    resp = admin_json(admin_client, "POST", f"/admin/api/sessions/{session_id}/terminate")
    assert resp.status_code == 200
    result = resp.get_json()["session"]["result"]
    sections = result.pop("sections")
    assert result == {"graded": True, "questions": 5, "awarded": 2.0, "total": 5.0,
                      "percent": 40.0, "passed": False, "pass_percent": 50}
    assert [(s["name"], s["awarded"], s["total"]) for s in sections] == [("General", 2, 5)]


def test_negative_marking_end_to_end(app, admin_client, client):
    create_exam(admin_client, "NEG-1", pass_percent=50, questions=[
        question("One", correct=0, marks=2, negative=0.5),
        question("Two", correct=1, marks=2, negative=0.5)])
    session_id, headers = started(client, app, "NEG-1")
    one, two = get_paper(client, session_id, headers)["questions"]
    save_answer(client, session_id, headers, one["id"], 0)  # right: +2
    save_answer(client, session_id, headers, two["id"], 2)  # wrong: -0.5
    client.post(f"/api/sessions/{session_id}/finish", headers=headers, json={})
    with app.app_context():
        session = db.session.get(ExamSession, session_id)
        assert (float(session.marks_awarded), float(session.percent), session.passed) == (
            1.5, 37.5, False)


# --------------------------------------------------------------------------- version 2 data

def test_version_2_sessions_are_attached_and_marked(app):
    with app.app_context():
        done = ExamSession(candidate_name="Old", candidate_id="V2-1", exam_code=DEMO_CODE,
                           exam_name="Sample Exam", duration_min=20, status="completed",
                           started_at=utcnow(), ended_at=utcnow(),
                           answers={"q1": "B", "q2": "c", "q3": "A", "q5": "D", "q9": "A"})
        live = ExamSession(candidate_name="Mid", candidate_id="V2-2", exam_code=DEMO_CODE,
                           exam_name="Sample Exam", duration_min=20, started_at=utcnow())
        other = ExamSession(candidate_name="Gone", candidate_id="V2-3", exam_code="OLD-9",
                            exam_name="Old", duration_min=20, status="completed")
        db.session.add_all([done, live, other])
        db.session.commit()
        assert attach_legacy_sessions() == 2
        assert attach_legacy_sessions() == 0  # nothing left to do on the next start
        assert done.paper["legacy"] and done.policy["pass_percent"] == 50
        assert (done.marks_awarded, done.passed) == (3, True)  # q1, q2, q5 right; q3 wrong
        assert live.graded_at is None and other.exam_id is None
        # They started before the face check existed: "not checked", never "skipped it".
        from intelliproctor.identity import identity_state
        assert done.policy["identity_check"] is False
        assert identity_state(done) == ("none", [])
        done.policy = {**done.policy, "identity_check": True}  # as attached before this fix
        assert identity_state(done) == ("none", [])
        done.paper = {**done.paper, "legacy": False}
        assert identity_state(done) == ("warn", ["not_checked"])
        db.session.rollback()
        live_id = live.id
    # A candidate whose version 2 page was open during the upgrade submits letters.
    with app.test_request_context():
        from intelliproctor.services import make_session_token
        token = make_session_token(live_id)
    client = app.test_client()
    resp = client.post(f"/api/sessions/{live_id}/finish", headers={
        "Authorization": f"Bearer {token}"}, json={"answers": {"q1": "B", "q2": "C"}})
    assert resp.get_json() == {"status": "completed"}
    with app.app_context():
        assert db.session.get(ExamSession, live_id).marks_awarded == 2


# --------------------------------------------------------------------------- admin API

def test_exam_admin_needs_a_signed_in_admin_and_csrf(client, admin_client):
    assert client.get("/admin/api/exams").status_code == 401
    assert client.get("/admin/exams").status_code == 302
    resp = admin_client.post("/admin/api/exams", json={"name": "X", "code": "X-1"})
    assert resp.status_code == 400  # no CSRF token
    assert admin_client.get("/admin/exams").status_code == 200
    exams = admin_client.get("/admin/api/exams").get_json()["exams"]
    assert [e["code"] for e in exams] == [DEMO_CODE]
    assert exams[0]["link"].endswith("/?code=DEMO-101") and exams[0]["question_count"] == 5


@pytest.mark.parametrize(("body", "field"), [
    ({"name": "", "code": "OK-1"}, "name"),
    ({"name": "A", "code": "lower case"}, "code"),
    ({"name": "A", "code": "X"}, "code"),
    ({"name": "A", "code": "DEMO-101"}, "code"),
    ({"name": "A", "code": "OK-1", "duration_min": 0}, "duration_min"),
    ({"name": "A", "code": "OK-1", "pass_percent": 101}, "pass_percent"),
    ({"name": "A", "code": "OK-1", "auto_end_below": 60}, "auto_end_below"),
    ({"name": "A", "code": "OK-1", "max_resumes": 9}, "max_resumes"),
    ({"name": "A", "code": "OK-1", "shuffle_options": "yes"}, "shuffle_options"),
    ({"name": "A", "code": "OK-1", "active": True}, "active"),
])
def test_exam_validation(admin_client, body, field):
    resp = admin_json(admin_client, "POST", "/admin/api/exams", body)
    assert resp.status_code in (400, 409) and resp.get_json()["field"] == field, resp.get_json()


@pytest.mark.parametrize(("body", "field"), [
    (question(text=" "), "text"),
    (question(options=("only",), correct=0), "options"),
    (question(options=tuple("ABCDEFG"), correct=0), "options"),
    (question(options=("Yes", "yes")), "options"),
    (question(options=("A", "")), "options"),
    (question(correct=None), "correct"),
    ({**question(), "options": [{"text": "A", "correct": True}, {"text": "B", "correct": True}]},
     "correct"),
    (question(marks=0), "marks"),
    (question(marks="abc"), "marks"),
    (question(marks=1.555), "marks"),
    (question(marks=1, negative=2), "negative_marks"),
])
def test_every_question_needs_exactly_one_correct_option_and_sane_marks(admin_client, body, field):
    exam_id = create_exam(admin_client, active=False)
    resp = admin_json(admin_client, "POST", f"/admin/api/exams/{exam_id}/questions", body)
    assert resp.status_code == 400 and resp.get_json()["field"] == field, resp.get_json()


def test_editing_reordering_and_deleting_questions(admin_client):
    exam_id = create_exam(admin_client, active=False,
                          questions=[question("First"), question("Second"), question("Third")])
    url = f"/admin/api/exams/{exam_id}"
    exam = admin_client.get(url).get_json()["exam"]
    ids = [q["id"] for q in exam["questions"]]
    assert exam["questions"][0]["options"][1] == {"text": "4", "correct": True}

    resp = admin_json(admin_client, "PUT", f"{url}/questions/{ids[1]}",
                      question("Second, edited", ("x", "y"), 0, marks=2.5, negative=0.25))
    edited = resp.get_json()["exam"]["questions"][1]
    assert edited["text"] == "Second, edited" and edited["marks"] == 2.5
    assert resp.get_json()["exam"]["total_marks"] == 4.5

    resp = admin_json(admin_client, "PUT", f"{url}/questions/order", {"ids": ids[::-1]})
    assert [q["text"] for q in resp.get_json()["exam"]["questions"]] == [
        "Third", "Second, edited", "First"]
    bad = admin_json(admin_client, "PUT", f"{url}/questions/order", {"ids": ids[:2]})
    assert bad.status_code == 400

    resp = admin_json(admin_client, "DELETE", f"{url}/questions/{ids[2]}")
    remaining = resp.get_json()["exam"]["questions"]
    assert [q["position"] for q in remaining] == [0, 1]


def test_check_in_opens_only_with_questions_and_closes_with_the_last_one(admin_client):
    exam_id = create_exam(admin_client, active=False)
    url = f"/admin/api/exams/{exam_id}"
    resp = admin_json(admin_client, "PATCH", url, {"active": True})
    assert resp.status_code == 409 and resp.get_json()["error"] == "not_ready"
    assert resp.get_json()["problems"] == ["Aptitude › Aptitude has no questions."]
    admin_json(admin_client, "POST", f"{url}/questions", question())
    assert admin_json(admin_client, "PATCH", url, {"active": True}).get_json()["exam"]["active"]
    qid = admin_client.get(url).get_json()["exam"]["questions"][0]["id"]
    assert not admin_json(admin_client, "DELETE", f"{url}/questions/{qid}").get_json()[
        "exam"]["active"]


def test_questions_lock_once_a_candidate_checks_in(admin_client, client):
    exam_id = create_exam(admin_client, questions=[question()])
    new_candidate(client, exam_code="MATH-101")
    url = f"/admin/api/exams/{exam_id}"
    exam = admin_client.get(url).get_json()["exam"]
    assert exam["locked"] and exam["session_count"] == 1
    qid = exam["questions"][0]["id"]
    for method, path, body in [
        ("POST", f"{url}/questions", question()),
        ("PUT", f"{url}/questions/{qid}", question()),
        ("DELETE", f"{url}/questions/{qid}", None),
        ("PUT", f"{url}/questions/order", {"ids": [qid]}),
        ("DELETE", url, None),
        ("PATCH", url, {"code": "MATH-102"}),
    ]:
        resp = admin_json(admin_client, method, path, body)
        assert resp.status_code == 409 and resp.get_json()["error"] == "exam_locked", path
    # Settings and check-in stay editable.
    resp = admin_json(admin_client, "PATCH", url, {"name": "Algebra II", "pass_percent": 60,
                                                   "active": False})
    assert resp.status_code == 200 and resp.get_json()["exam"]["name"] == "Algebra II"


def test_duplicate_makes_an_editable_closed_copy(admin_client, client):
    exam_id = create_exam(admin_client, questions=[question("A?"), question("B?")],
                          pass_percent=70, shuffle_options=True)
    new_candidate(client, exam_code="MATH-101")
    resp = admin_json(admin_client, "POST", f"/admin/api/exams/{exam_id}/duplicate", {})
    copy = resp.get_json()["exam"]
    assert resp.status_code == 201 and copy["code"] == "MATH-101-2"
    assert copy["name"] == "Copy of Algebra" and not copy["active"] and not copy["locked"]
    assert copy["pass_percent"] == 70 and copy["shuffle_options"]
    assert [q["text"] for q in copy["questions"]] == ["A?", "B?"]
    resp = admin_json(admin_client, "POST", f"/admin/api/exams/{exam_id}/duplicate",
                      {"code": "MATH-101"})
    assert resp.status_code == 409 and resp.get_json()["field"] == "code"


def test_an_unused_exam_can_be_deleted(admin_client):
    exam_id = create_exam(admin_client, questions=[question()])
    assert admin_json(admin_client, "DELETE", f"/admin/api/exams/{exam_id}").status_code == 200
    assert admin_client.get(f"/admin/api/exams/{exam_id}").status_code == 404
    assert admin_client.get(f"/admin/exams/{exam_id}").status_code == 404
