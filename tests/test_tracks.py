"""Drives with role tracks: the standard tracks and their placeholders, sections drawing from
pools, each candidate's paper, cut-offs in the outcome, and exams from version 3."""

from decimal import Decimal

import pytest
from conftest import admin_json

from intelliproctor.exams import (
    DEMO_CODE,
    ExamError,
    assign_track,
    build_paper,
    find_exam,
    grade_session,
    new_drive,
    previous_track,
)
from intelliproctor.extensions import db
from intelliproctor.models import Exam, ExamSession, Question, Section, Track, utcnow
from intelliproctor.outcome import NOT_ELIGIBLE, session_outcome
from intelliproctor.tracks import (
    DEFAULT_TRACKS,
    PLACEHOLDER_MARK,
    ensure_structure,
    placeholder_count,
    readiness,
)


def add_questions(exam, section, count, prefix="Q"):
    for n in range(count):
        db.session.add(Question(exam=exam, section=section, position=n, text=f"{prefix}{n}",
                                options=["a", "b", "c", "d"], correct_index=n % 4,
                                marks=Decimal(1), negative_marks=Decimal(0)))


def drive_with(code="ROLE-1", **sections):
    """A drive with one track per keyword: name -> list of (section name, pool size, draw)."""
    exam = Exam(code=code, name="Campus Drive", duration_min=30, active=False,
                id_check=False)
    for position, (track_name, parts) in enumerate(sections.items()):
        track = Track(name=track_name, position=position, pass_percent=50)
        exam.tracks.append(track)
        for i, (name, size, draw) in enumerate(parts):
            section = Section(name=name, position=i, draw_count=draw)
            track.sections.append(section)
            add_questions(exam, section, size, prefix=f"{track_name}/{name}/")
    db.session.add(exam)
    db.session.flush()
    return exam


def session_for(exam, candidate_id="S-1", **fields):
    session = ExamSession(candidate_name="Ada", candidate_id=candidate_id,
                          candidate_key=candidate_id.upper(), exam_id=exam.id,
                          exam_code=exam.code, exam_name=exam.name, **fields)
    db.session.add(session)
    db.session.flush()
    return session


# --------------------------------------------------------------------------- new drives

def test_a_new_drive_has_the_standard_tracks_with_placeholders(app):
    with app.app_context():
        exam = new_drive()
        exam.code, exam.name = "CAMPUS-1", "Campus Drive Dec 2026"
        db.session.add(exam)
        db.session.commit()
        assert [t.name for t in exam.tracks] == list(DEFAULT_TRACKS)
        assert all(t.enabled and len(t.sections) == 1 for t in exam.tracks)
        assert all(len(t.sections[0].questions) == 2 for t in exam.tracks)
        assert all(q.text.startswith(PLACEHOLDER_MARK) for q in exam.questions)
        assert placeholder_count(exam) == 16


def test_placeholders_block_opening_the_drive(app, admin_client):
    resp = admin_json(admin_client, "POST", "/admin/api/exams",
                      {"name": "Campus Drive", "code": "CAMPUS-2"})
    exam = resp.get_json()["exam"]
    assert exam["placeholders"] == 16 and not exam["active"]
    url = f"/admin/api/exams/{exam['id']}"
    resp = admin_json(admin_client, "PATCH", url, {"active": True})
    body = resp.get_json()
    assert resp.status_code == 409 and body["error"] == "not_ready"
    assert body["message"] == ("16 placeholders left. Replace or delete them before opening "
                               "the drive.")
    # Turn off all but Frontend, and replace one of its two placeholders: one left.
    for track in exam["tracks"]:
        if track["name"] != "Frontend Developer":
            admin_json(admin_client, "PATCH", f"{url}/tracks/{track['id']}", {"enabled": False})
    frontend = next(t for t in exam["tracks"] if t["name"] == "Frontend Developer")
    section_id = frontend["sections"][0]["id"]
    placeholder = next(q for q in exam["questions"] if q["section_id"] == section_id)
    resp = admin_json(admin_client, "PUT", f"{url}/questions/{placeholder['id']}", {
        "text": "Which tag makes a link?", "marks": 1,
        "options": [{"text": "<a>", "correct": True}, {"text": "<p>"}]})
    assert resp.get_json()["exam"]["placeholders"] == 1
    resp = admin_json(admin_client, "PATCH", url, {"active": True})
    assert resp.get_json()["message"].startswith("1 placeholder left. Replace or delete it")
    other = next(q for q in resp.get_json().get("exam", {}).get("questions", [])
                 or admin_client.get(url).get_json()["exam"]["questions"]
                 if q["section_id"] == section_id and q["placeholder"])
    admin_json(admin_client, "DELETE", f"{url}/questions/{other['id']}")
    resp = admin_json(admin_client, "PATCH", url, {"active": True})
    assert resp.status_code == 200 and resp.get_json()["exam"]["active"]
    # A track with only placeholders can't be offered again: it has no questions yet.
    aptitude = exam["tracks"][0]
    resp = admin_json(admin_client, "PATCH", f"{url}/tracks/{aptitude['id']}", {"enabled": True})
    assert resp.status_code == 409 and resp.get_json()["error"] == "no_questions"
    assert resp.get_json()["message"] == ("Aptitude has no questions yet. Import a file for "
                                          "it, then offer it.")


def test_readiness_checks_every_offered_section(app):
    with app.app_context():
        exam = drive_with(Frontend=[("Aptitude", 5, 3), ("Frontend", 0, None)])
        assert readiness(exam) == ["Frontend › Frontend has no questions."]
        exam.tracks[0].sections[0].draw_count = 9
        add_questions(exam, exam.tracks[0].sections[1], 2)
        db.session.flush()
        assert readiness(exam) == ["Frontend › Aptitude draws 9 questions, but its pool has "
                                   "only 5."]
        # Two sections of one track drawing from one pool must say how many each takes.
        aptitude = exam.tracks[0].sections[0]
        aptitude.draw_count = 3
        extra = Section(name="More aptitude", position=2, shares=aptitude)
        exam.tracks[0].sections.append(extra)
        db.session.flush()
        assert readiness(exam)[0].startswith("Frontend › More aptitude shares its questions")
        extra.draw_count = 3
        assert readiness(exam) == ["Frontend › More aptitude draws 3 questions, but its pool "
                                   "has only 5 left."]
        extra.draw_count = 2
        assert readiness(exam) == []
        exam.tracks[0].enabled = False
        assert readiness(exam) == ["Turn on at least one track."]


# --------------------------------------------------------------------------- papers

def test_each_candidate_draws_their_own_paper_and_keeps_it(app):
    with app.app_context():
        exam = drive_with(Frontend=[("Aptitude", 12, 4), ("Frontend", 10, 5)])
        track = exam.tracks[0]
        papers = [build_paper(exam, f"session-{n}", track) for n in range(6)]
        for paper in papers:
            assert [s["questions"] for s in paper["sections"]] == [4, 5]
            ids = [q["id"] for q in paper["questions"]]
            assert len(ids) == len(set(ids)) == 9
        # The same session always gets the same paper; neighbours get different ones.
        assert build_paper(exam, "session-0", track) == papers[0]
        assert len({tuple(q["id"] for q in p["questions"]) for p in papers}) > 1
        # Unshuffled, the drawn questions keep the written order within their section.
        texts = {q.id: q.text for q in exam.questions}
        first = [texts[q["id"]] for q in papers[0]["questions"][:4]]
        assert first == sorted(first, key=lambda t: int(t.rsplit("/", 1)[1]))


def test_sections_sharing_a_pool_never_draw_the_same_question(app):
    with app.app_context():
        exam = drive_with(Frontend=[("Aptitude", 6, 3)])
        aptitude = exam.tracks[0].sections[0]
        exam.tracks[0].sections.append(Section(name="Aptitude 2", position=1, draw_count=3,
                                               shares=aptitude))
        db.session.flush()
        for n in range(10):
            ids = [q["id"] for q in build_paper(exam, f"s-{n}", exam.tracks[0])["questions"]]
            assert len(ids) == len(set(ids)) == 6


def test_a_shared_bank_serves_several_tracks(app, admin_client):
    with app.app_context():
        exam = drive_with(Aptitude=[("Aptitude", 8, None)],
                          Frontend=[("Frontend", 4, None)])
        aptitude = exam.tracks[0].sections[0]
        frontend = exam.tracks[1]
        frontend.sections.insert(0, Section(name="Aptitude", draw_count=5, shares=aptitude))
        for position, section in enumerate(frontend.sections):
            section.position = position
        db.session.commit()
        paper = build_paper(exam, "s-1", frontend)
        assert [(s["name"], s["questions"]) for s in paper["sections"]] == [
            ("Aptitude", 5), ("Frontend", 4)]
        pool = {q.id for q in aptitude.questions}
        assert all(q["id"] in pool for q in paper["questions"][:5])


def test_the_track_is_fixed_once_the_exam_starts(app):
    with app.app_context():
        exam = drive_with(Frontend=[("Frontend", 3, None)], Backend=[("Backend", 3, None)])
        session = session_for(exam)
        assign_track(session, exam, exam.tracks[0])
        assign_track(session, exam, exam.tracks[1])  # a change of mind before starting
        assert session.track_name == "Backend" and session.policy["pass_percent"] == 50
        session.started_at = utcnow()
        with pytest.raises(ExamError) as caught:
            assign_track(session, exam, exam.tracks[0])
        assert caught.value.code == "track_locked"
        db.session.flush()
        # One track per candidate per drive: a second check-in finds the first one's.
        assert previous_track(exam, "S-1") is exam.tracks[1]
        assert previous_track(exam, "S-2") is None


# --------------------------------------------------------------------------- outcome

def test_a_missed_cutoff_makes_the_candidate_not_eligible_and_says_why(app):
    with app.app_context():
        exam = drive_with(Frontend=[("Aptitude", 2, None), ("Frontend", 4, None)])
        exam.tracks[0].sections[0].cutoff_percent = 60
        session = session_for(exam)
        assign_track(session, exam, exam.tracks[0])
        session.status, session.started_at, session.ended_at = "completed", utcnow(), utcnow()
        key = {q.id: q.correct_index for q in exam.questions}
        answers = {qid: key[qid] for qid in key}
        aptitude_ids = [q["id"] for q in session.paper["questions"][:2]]
        answers[aptitude_ids[0]] = (key[aptitude_ids[0]] + 1) % 4  # half of Aptitude wrong
        session.answers = answers
        grade_session(session)
        assert session.percent == Decimal("83.3") and session.passed is False
        outcome = session_outcome(session)
        assert outcome.value == NOT_ELIGIBLE
        assert outcome.reason == "Scored 50% in Aptitude, below its cut-off of 60%."


# --------------------------------------------------------------------------- version 3

def test_exams_from_version_3_get_one_track_and_keep_their_marks(app):
    with app.app_context():
        demo = find_exam(DEMO_CODE)
        # Make it look like version 3 left it: no tracks, questions without a section.
        before = [q.id for q in demo.questions]
        old = session_for(demo, status="completed", started_at=utcnow(), ended_at=utcnow(),
                          paper={"questions": [{"id": qid, "options": [0, 1, 2, 3]}
                                               for qid in before]},
                          policy={"pass_percent": 50},
                          answers={before[0]: 1, before[1]: 2, before[2]: 0})
        grade_session(old)
        marks = (old.marks_awarded, old.percent, old.passed)
        for q in demo.questions:
            q.section = None
        for track in list(demo.tracks):
            demo.tracks.remove(track)
        db.session.commit()
        assert demo.tracks == [] and old.track_id is None

        assert ensure_structure() > 0
        assert ensure_structure() == 0  # nothing left to do on the next start
        db.session.refresh(demo)
        assert [t.name for t in demo.tracks] == ["General"]
        assert [q.id for q in demo.tracks[0].sections[0].questions] == before
        db.session.refresh(old)
        assert old.track_name == "General"
        grade_session(old)  # papers from version 3 are marked as one block, as before
        assert (old.marks_awarded, old.percent, old.passed) == marks
        assert old.section_results is None
