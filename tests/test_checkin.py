"""Version 5 check-in and exam: the email results go to, the candidate list, choosing a
track, timed sections, several-answer questions and question images."""

import json
from datetime import timedelta
from decimal import Decimal

from conftest import get_paper, jpeg_bytes, open_question, start_exam

from intelliproctor.extensions import db
from intelliproctor.models import (
    Exam,
    ExamSession,
    Question,
    RosterEntry,
    Section,
    Track,
    utcnow,
)
from intelliproctor.storage import question_image_key

EMAIL = {"email": "asha@example.com", "email_confirm": "asha@example.com"}


def make_drive(app, code="ROLE-1", mode="candidate_picks", timed=None, multi=False):
    """An open drive with Aptitude (3 questions) and Frontend (2) tracks. ``timed`` gives
    Frontend's section a time limit in minutes."""
    with app.app_context():
        exam = Exam(code=code, name="Campus Drive", duration_min=30, active=True,
                    selection_mode=mode, id_check=False)
        for position, (name, count) in enumerate([("Aptitude", 3), ("Frontend", 2)]):
            track = Track(name=name, position=position, pass_percent=50)
            section = Section(name=name, position=0,
                              time_limit_min=timed if name == "Frontend" else None)
            track.sections.append(section)
            exam.tracks.append(track)
            for n in range(count):
                kind = "multi" if multi and n == 0 else "single"
                db.session.add(Question(
                    exam=exam, section=section, position=n, text=f"{name} {n}",
                    options=["a", "b", "c", "d"], correct_index=0, kind=kind,
                    correct_options=[0, 2] if kind == "multi" else None,
                    marks=Decimal(1), negative_marks=Decimal(0)))
        db.session.add(exam)
        db.session.commit()
        return exam.id, {t.name: t.id for t in exam.tracks}


def check_in(client, code="ROLE-1", candidate_id="S-1", **fields):
    body = {"candidate_name": "Asha Rao", "candidate_id": candidate_id, "exam_code": code,
            "consent": True, **EMAIL, **fields}
    return client.post("/api/sessions", json=body)


def auth(resp):
    data = resp.get_json()
    return data["session_id"], {"Authorization": f"Bearer {data['token']}"}


def list_candidate(app, exam_id, candidate_id, email=None, track_id=None):
    with app.app_context():
        db.session.add(RosterEntry(exam_id=exam_id, candidate_id=candidate_id,
                                   candidate_key=candidate_id.upper(), email=email,
                                   track_id=track_id))
        db.session.commit()


# --------------------------------------------------------------------------- email

def test_a_listed_email_wins_and_the_page_only_sees_it_masked(app, client):
    exam_id, _ = make_drive(app)
    list_candidate(app, exam_id, "S-1", email="asha.rao@college.edu")
    lookup = client.post("/api/checkin/lookup", json={"exam_code": "role-1", "candidate_id": "s-1"})
    assert lookup.get_json() == {"listed": True, "email": "a•••••@college.edu", "track": None,
                                 "assigned": False, "roster_only": False,
                                 "on_roster": True}
    assert client.post("/api/checkin/lookup", json={"exam_code": "ROLE-1", "candidate_id": "X"}
                       ).get_json()["listed"] is False
    # The typed address is ignored (even a bad one): the list's is used.
    resp = check_in(client, email="typo@", email_confirm="")
    assert resp.status_code == 201, resp.get_json()
    assert resp.get_json()["email"] == "a•••••@college.edu"
    with app.app_context():
        assert db.session.get(ExamSession, resp.get_json()["session_id"]).email == \
            "asha.rao@college.edu"


# --------------------------------------------------------------------------- tracks

def test_candidates_choose_a_track_and_keep_it(app, client):
    exam_id, tracks = make_drive(app)
    resp = check_in(client)
    assert resp.get_json()["choose_track"] is True and resp.get_json()["track"] is None
    session_id, headers = auth(resp)
    url = f"/api/sessions/{session_id}"
    assert client.post(f"{url}/heartbeat", headers=headers).get_json()["choose_track"] is True
    resp = client.post(f"{url}/start", headers=headers, json={})
    assert resp.status_code == 409 and resp.get_json()["error"] == "choose_track"

    cards = client.get(f"{url}/tracks", headers=headers).get_json()
    assert [(t["name"], t["questions"]) for t in cards["tracks"]] == [("Aptitude", 3),
                                                                       ("Frontend", 2)]
    assert cards["current"] is None and not cards["locked"]
    resp = client.put(f"{url}/track", headers=headers, json={"track_id": 999})
    assert resp.status_code == 400
    for name in ("Aptitude", "Frontend"):  # a change of mind before starting is fine
        resp = client.put(f"{url}/track", headers=headers, json={"track_id": tracks[name]})
        assert resp.status_code == 200, resp.get_json()
    assert resp.get_json() == {"track": {"id": tracks["Frontend"], "name": "Frontend"},
                               "question_count": 2}
    start_exam(client, session_id, headers)
    resp = client.put(f"{url}/track", headers=headers, json={"track_id": tracks["Aptitude"]})
    assert resp.status_code == 409 and resp.get_json()["error"] == "track_locked"

    # A second attempt at the same drive keeps the track; it can't be swapped.
    with app.app_context():
        db.session.get(Exam, exam_id).attempts_allowed = 2
        db.session.commit()
    assert client.post(f"{url}/finish", headers=headers, json={}).status_code == 200
    resp = check_in(client)
    assert resp.get_json()["track"]["name"] == "Frontend"
    assert resp.get_json()["choose_track"] is False
    second, headers2 = auth(resp)
    resp = client.put(f"/api/sessions/{second}/track", headers=headers2,
                      json={"track_id": tracks["Aptitude"]})
    assert resp.status_code == 409 and resp.get_json()["error"] == "track_fixed"


def test_in_an_assigned_drive_the_list_decides(app, client):
    exam_id, tracks = make_drive(app, mode="assigned")
    list_candidate(app, exam_id, "S-1", track_id=tracks["Frontend"])
    list_candidate(app, exam_id, "S-2", track_id=None)
    lookup = client.post("/api/checkin/lookup", json={"exam_code": "ROLE-1", "candidate_id": "S-1"})
    assert lookup.get_json() == {"listed": True, "email": None, "track": "Frontend",
                                 "assigned": True, "roster_only": True,
                                 "on_roster": True}
    resp = check_in(client, candidate_id="S-9")
    assert resp.status_code == 403 and resp.get_json()["error"] == "not_listed"
    assert resp.get_json()["field"] == "candidate_id"
    resp = check_in(client, candidate_id="S-2")
    assert resp.status_code == 409 and resp.get_json()["error"] == "no_track"
    resp = check_in(client, candidate_id="s-1")
    assert resp.status_code == 201 and resp.get_json()["track"]["name"] == "Frontend"
    session_id, headers = auth(resp)
    resp = client.put(f"/api/sessions/{session_id}/track", headers=headers,
                      json={"track_id": tracks["Aptitude"]})
    assert resp.status_code == 409 and resp.get_json()["error"] == "track_assigned"


# --------------------------------------------------------------------------- timed sections

def started_on(app, client, track, **drive):
    _, tracks = make_drive(app, **drive)
    session_id, headers = auth(check_in(client))
    client.put(f"/api/sessions/{session_id}/track", headers=headers,
               json={"track_id": tracks[track]})
    start_exam(client, session_id, headers)
    return session_id, headers


def test_a_timed_section_opens_on_request_and_closes_on_its_own_clock(app, client):
    session_id, headers = started_on(app, client, "Frontend", timed=10)
    url = f"/api/sessions/{session_id}"
    paper = get_paper(client, session_id, headers)
    assert paper["questions"] == [] and paper["answers"] == {}
    [section] = paper["sections"]
    assert section["opened"] is False and section["ends_at"] is None
    assert (section["name"], section["questions"], section["time_limit_min"]) == ("Frontend", 2, 10)
    with app.app_context():
        qid = db.session.get(ExamSession, session_id).paper["questions"][0]["id"]
    resp = client.put(f"{url}/answers/{qid}", headers=headers, json={"option": 0})
    assert resp.status_code == 409 and resp.get_json()["error"] == "section_not_open"

    resp = client.post(f"{url}/sections/{section['id']}/open", headers=headers)
    assert resp.status_code == 200
    opened = resp.get_json()
    assert len(opened["questions"]) == 2 and opened["sections"][0]["opened"]
    assert opened["sections"][0]["ends_at"] and not opened["sections"][0]["closed"]
    resp = client.put(f"{url}/answers/{qid}", headers=headers, json={"option": 1})
    assert resp.status_code == 200
    # Opening it again doesn't restart the clock.
    again = client.post(f"{url}/sections/{section['id']}/open", headers=headers).get_json()
    assert again["sections"][0]["ends_at"] == opened["sections"][0]["ends_at"]

    # Eleven minutes later the section is over (the exam isn't).
    with app.app_context():
        session = db.session.get(ExamSession, session_id)
        clock = dict(session.section_clock)
        entry = clock[str(section["id"])]
        clock[str(section["id"])] = {**entry, "opened_at": (utcnow() - timedelta(minutes=13))
                                     .isoformat() + "Z"}
        session.section_clock = clock
        session.started_at = utcnow() - timedelta(minutes=14)
        db.session.commit()
    resp = client.put(f"{url}/answers/{qid}", headers=headers, json={"option": 2})
    assert resp.status_code == 409 and resp.get_json()["error"] == "section_closed"
    assert get_paper(client, session_id, headers)["sections"][0]["closed"] is True
    # Whatever the page sends at the end doesn't change a closed section.
    resp = client.post(f"{url}/finish", headers=headers, json={"answers": {qid: 3}})
    assert resp.get_json() == {"status": "completed"}
    with app.app_context():
        assert db.session.get(ExamSession, session_id).answers == {qid: 1}


def test_time_the_exam_was_stopped_is_added_to_an_open_section(app, client):
    from intelliproctor.section_clock import section_deadline

    session_id, headers = started_on(app, client, "Frontend", timed=10)
    section = get_paper(client, session_id, headers)["sections"][0]
    client.post(f"/api/sessions/{session_id}/sections/{section['id']}/open", headers=headers)
    with app.app_context():
        session = db.session.get(ExamSession, session_id)
        paper_section = session.paper["sections"][0]
        before = section_deadline(session, paper_section)
        session.paused_seconds = (session.paused_seconds or 0) + 120
        assert section_deadline(session, paper_section) - before == timedelta(seconds=120)


# --------------------------------------------------------------------------- answers, images

def test_several_answer_questions_take_a_list(app, client):
    session_id, headers = started_on(app, client, "Aptitude", multi=True)
    url = f"/api/sessions/{session_id}"
    paper = get_paper(client, session_id, headers)
    multi = next(q for q in paper["questions"] if q["multi"])
    single = next(q for q in paper["questions"] if not q["multi"])
    put = lambda qid, option: client.put(f"{url}/answers/{qid}", headers=headers,  # noqa: E731
                                         json={"option": option})
    assert put(multi["id"], [2, 0, 2]).get_json()["option"] == [0, 2]
    for bad in ([0, 9], [True], 1, ["a"]):
        assert put(multi["id"], bad).status_code == 400, bad
    assert put(single["id"], [0]).status_code == 400
    assert put(multi["id"], []).get_json()["option"] is None
    assert put(multi["id"], [0, 2]).status_code == 200
    assert get_paper(client, session_id, headers)["answers"][multi["id"]] == [0, 2]
    resp = client.post(f"{url}/finish", headers=headers, json={"answers": {}})
    assert resp.get_json() == {"status": "completed"}  # never the marks
    with app.app_context():
        session = db.session.get(ExamSession, session_id)
        assert session.marks_awarded == Decimal(1)  # the multi question, all or nothing
        assert [s["name"] for s in session.section_results] == ["Aptitude"]


def test_candidates_get_images_only_for_questions_they_can_see(app, client):
    session_id, headers = started_on(app, client, "Frontend", timed=10)
    url = f"/api/sessions/{session_id}"
    with app.app_context():
        session = db.session.get(ExamSession, session_id)
        qid = session.paper["questions"][0]["id"]
        other = db.session.query(Question).filter(Question.text == "Aptitude 0").one()
        key = question_image_key("0b1f4c3e-5d6a-4b7c-8d9e-0f1a2b3c4d5e")
        app.extensions["snapshot_storage"].save(key, jpeg_bytes())
        db.session.get(Question, qid).image = key
        other.image = key
        db.session.commit()
        other_id = other.id
    assert client.get(f"{url}/questions/{qid}/image", headers=headers).status_code == 404
    section = get_paper(client, session_id, headers)["sections"][0]
    client.post(f"{url}/sections/{section['id']}/open", headers=headers)
    assert client.get(f"{url}/questions/{qid}/image", headers=headers).status_code == 404
    assert open_question(client, session_id, headers, qid).get_json()["question"]["image"] is True
    resp = client.get(f"{url}/questions/{qid}/image", headers=headers)
    assert resp.status_code == 200 and resp.mimetype == "image/jpeg"
    assert resp.headers["Cache-Control"] == "no-store"
    # Not on this paper, or without the token: nothing.
    assert client.get(f"{url}/questions/{other_id}/image", headers=headers).status_code == 404
    assert client.get(f"{url}/questions/{qid}/image").status_code == 401


def test_nothing_the_candidate_receives_carries_marks(app, client):
    session_id, headers = started_on(app, client, "Aptitude")
    url = f"/api/sessions/{session_id}"
    bodies = [get_paper(client, session_id, headers),
              client.post(f"{url}/heartbeat", headers=headers).get_json(),
              client.get(f"{url}/tracks", headers=headers).get_json(),
              client.post(f"{url}/finish", headers=headers, json={"answers": {}}).get_json()]
    text = json.dumps(bodies)
    for word in ("percent", "awarded", "passed", "pass_percent", "cutoff", "integrity",
                 "verdict", "outcome", "correct"):
        assert word not in text, word
