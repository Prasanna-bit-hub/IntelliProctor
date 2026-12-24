"""Question bank files: their columns mapped onto the drive, the Correct Option / Correct
Answer check, updates by ID, questions marked inactive, paged pools, the import command, and
Explanation and Source never reaching a candidate."""

import csv
import io
import json

from conftest import admin_json, get_paper, new_candidate, save_answer, start_exam
from test_question_bank import new_drive, upload

from intelliproctor import exams, mail
from intelliproctor.exams import build_paper, find_exam, grade_session, paper_questions
from intelliproctor.extensions import db
from intelliproctor.models import ExamSession, Question
from intelliproctor.tracks import find_track

HEADER = ["ID", "Track", "Topic", "Difficulty", "Question", "Option A", "Option B", "Option C",
          "Option D", "Correct Option", "Correct Answer", "Explanation", "Source"]
SECRET_EXPLANATION = "EXPLAINED-ONLY-FOR-ADMINS"
SECRET_SOURCE = "SOURCE-ONLY-FOR-ADMINS"


def bank_row(qid, track="Frontend Developer", topic="React", difficulty="Medium", question=None,
             options=("alpha", "beta", "gamma", "delta"), letter="A", answer=None,
             explanation="Because it is.", source="Hand-written"):
    answer = options["ABCD".index(letter)] if answer is None else answer
    return [qid, track, topic, difficulty, question or f"Question {qid}?", *options, letter,
            answer, explanation, source]


def bank_csv(*rows) -> bytes:
    """As the question bank's own files are saved: UTF-8 with a BOM."""
    out = io.StringIO()
    csv.writer(out, lineterminator="\r\n").writerows([HEADER, *rows])
    return ("\ufeff" + out.getvalue()).encode("utf-8")


def import_url(exam) -> str:
    return f"/admin/api/exams/{exam['id']}/questions/import"


def send(admin_client, exam, *rows, confirm=False, name="04_MCQ_Frontend_Developer.csv"):
    form = {"confirm": "1"} if confirm else {}
    resp = upload(admin_client, import_url(exam), data=bank_csv(*rows), name=name, **form)
    assert resp.status_code == 200, resp.get_json()
    return resp.get_json()


def by_id(app, code, external_id) -> Question:
    exam = find_exam(code)
    return next(q for q in exam.questions if q.external_id == external_id)


# --------------------------------------------------------------------------- the format

def test_a_bank_file_maps_onto_the_tracks_and_keeps_its_fields(app, admin_client):
    exam = new_drive(admin_client, "BANK-1")
    code = "What does this JavaScript print (in order)?\nconsole.log('A');\n" \
           "setTimeout(() => console.log('B'), 0);\n  // indented <b>not markup</b>"
    rows = [
        bank_row("TECH-0001", track="Technical Test", topic="Python Output", difficulty="Hard"),
        bank_row("APT-0001", track="Aptitude Test", topic="Time & Work"),
        bank_row("FS-0001", track="Full Stack Developer", topic="Event Loop", question=code,
                 options=("A B", "B A", "A", "B"), letter="B"),
        bank_row("FE-0001", topic="React", difficulty="Expert", letter="D"),
    ]
    body = send(admin_client, exam, *rows)
    assert body["summary"] == {"rows": 4, "errors": 0, "duplicates": 0, "ready": 4,
                               "new_sections": [], "format": "bank", "new": 4, "updated": 0,
                               "unchanged": 0, "reactivated": 0, "deactivate": 0,
                               "placeholders": 8}
    assert [(r["track"], r["section"], r["external_id"], r["action"]) for r in body["rows"]] == [
        ("Technical (General)", "Technical (General)", "TECH-0001", "new"),
        ("Aptitude", "Aptitude", "APT-0001", "new"),
        ("Full-Stack Developer", "Full-Stack Developer", "FS-0001", "new"),
        ("Frontend Developer", "Frontend Developer", "FE-0001", "new"),
    ]
    done = send(admin_client, exam, *rows, confirm=True)["imported"]
    assert (done["created"], done["placeholders_removed"]) == (4, 8)

    with app.app_context():
        fs = by_id(app, "BANK-1", "FS-0001")
        assert fs.section.track.name == "Full-Stack Developer"
        # Line breaks and indentation are kept as written; nothing is turned into markup.
        assert fs.text == code
        assert (fs.kind, fs.correct_index, fs.marks, fs.negative_marks) == ("single", 1, 1, 0)
        assert (fs.topic, fs.difficulty, fs.source, fs.explanation, fs.active) == (
            "Event Loop", "medium", "Hand-written", "Because it is.", True)
        fe = by_id(app, "BANK-1", "FE-0001")
        assert (fe.difficulty, fe.correct_index, fe.options) == (
            "expert", 3, ["alpha", "beta", "gamma", "delta"])
        tech = by_id(app, "BANK-1", "TECH-0001")
        assert (tech.section.track.name, tech.difficulty) == ("Technical (General)", "hard")
    # Admins see the bank's fields.
    detail = admin_client.get(f"/admin/api/exams/{exam['id']}").get_json()["exam"]
    q = next(q for q in detail["questions"] if q["external_id"] == "FE-0001")
    assert (q["topic"], q["difficulty"], q["source"], q["active"]) == (
        "React", "expert", "Hand-written", True)


def test_the_correct_option_must_hold_the_correct_answer(app, admin_client):
    exam = new_drive(admin_client, "BANK-2")
    body = send(admin_client, exam,
                bank_row("FE-0001"),
                bank_row("FE-0002", letter="B", answer="alpha"),
                bank_row("FE-0003", letter="C", answer="  GAMMA "),  # case and spaces don't count
                bank_row("FE-0004", answer=""),
                bank_row("FE-0005", letter="E", answer="epsilon"),
                bank_row("FE-0001", question="Another question"),
                bank_row("FE 6"))
    errors = {r["row"]: r["errors"] for r in body["rows"] if r["errors"]}
    assert errors == {
        3: ["Correct Option B is “beta”, but Correct Answer is “alpha”."],
        5: ["Give the Correct Answer: the text of the right option."],
        6: ["The correct answer E has no option text."],
        7: ["ID FE-0001 is also on row 2."],
        8: ["An ID is 1 to 32 letters, digits, dots, dashes or underscores, like TECH-0001."],
    }
    resp = upload(admin_client, import_url(exam), data=bank_csv(bank_row("FE-0002", letter="B",
                                                                         answer="alpha")),
                  name="bank.csv", confirm="1")
    assert resp.status_code == 409 and resp.get_json()["error"] == "rows_invalid"
    with app.app_context():
        assert not [q for q in find_exam("BANK-2").questions if q.external_id]
    # A bank file needs its own columns, Correct Answer among them.
    no_answer = "ID,Track,Question,Option A,Option B,Correct Option\nX-1,Aptitude,Q?,a,b,A\n"
    resp = upload(admin_client, import_url(exam), no_answer)
    assert resp.status_code == 400 and resp.get_json()["message"] == (
        "The first row must name the columns, as in a question bank file. "
        "Missing: correct_answer.")


# --------------------------------------------------------------------------- updates by ID

def test_importing_a_file_again_updates_its_questions_by_id(app, admin_client):
    exam = new_drive(admin_client, "BANK-3")
    rows = [bank_row(f"FE-000{n}") for n in (1, 2, 3)]
    send(admin_client, exam, *rows, confirm=True)
    with app.app_context():
        ids = {q.external_id: q.id for q in find_exam("BANK-3").questions if q.external_id}
        by_id(app, "BANK-3", "FE-0002").tags = ["kept"]  # a bank file has no tags column
        db.session.commit()

    again = send(admin_client, exam, *rows)
    assert (again["summary"]["unchanged"], again["summary"]["new"]) == (3, 0)
    assert {r["action"] for r in again["rows"]} == {"unchanged"}
    assert send(admin_client, exam, *rows, confirm=True)["imported"]["unchanged"] == 3

    rows[0] = bank_row("FE-0001", question="Question FE-0001, reworded?", letter="C",
                       topic="CSS", difficulty="Hard", explanation="Now explained.")
    body = send(admin_client, exam, *rows)
    assert [r["action"] for r in body["rows"]] == ["update", "unchanged", "unchanged"]
    done = send(admin_client, exam, *rows, confirm=True)["imported"]
    assert (done["created"], done["updated"], done["unchanged"]) == (0, 1, 2)
    with app.app_context():
        drive = find_exam("BANK-3")
        assert len([q for q in drive.questions if q.external_id]) == 3  # nothing duplicated
        first = by_id(app, "BANK-3", "FE-0001")
        assert first.id == ids["FE-0001"]  # the same question, so papers that used it still do
        assert (first.text, first.correct_index, first.topic, first.difficulty,
                first.explanation) == ("Question FE-0001, reworded?", 2, "CSS", "hard",
                                       "Now explained.")
        assert by_id(app, "BANK-3", "FE-0002").tags == ["kept"]


def test_questions_missing_from_the_file_are_marked_inactive_not_deleted(app, admin_client):
    exam = new_drive(admin_client, "BANK-4")
    frontend = [bank_row(f"FE-000{n}") for n in (1, 2, 3, 4)]
    send(admin_client, exam, *frontend, confirm=True)
    send(admin_client, exam, bank_row("BE-0001", track="Backend Developer"), confirm=True,
         name="05_MCQ_Backend_Developer.csv")
    detail = admin_client.get(f"/admin/api/exams/{exam['id']}").get_json()["exam"]
    section_id = next(t for t in detail["tracks"]
                      if t["name"] == "Frontend Developer")["sections"][0]["id"]
    resp = admin_json(admin_client, "POST", f"/admin/api/exams/{exam['id']}/questions", {
        "section_id": section_id, "text": "Written in the admin page",
        "options": [{"text": "x", "correct": True}, {"text": "y"}], "marks": 1})
    assert resp.status_code == 201

    without_third = [r for r in frontend if r[0] != "FE-0003"]
    body = send(admin_client, exam, *without_third)
    assert body["summary"]["deactivate"] == 1
    done = send(admin_client, exam, *without_third, confirm=True)
    assert done["imported"]["deactivated"] == 1
    track = next(t for t in done["exam"]["tracks"] if t["name"] == "Frontend Developer")
    assert (track["sections"][0]["pool_size"], track["sections"][0]["inactive"]) == (4, 1)
    with app.app_context():
        drive = find_exam("BANK-4")
        gone = by_id(app, "BANK-4", "FE-0003")
        assert gone.active is False  # kept, with its ID, for the papers that used it
        # Another track's file, and questions without an ID, are left alone.
        assert by_id(app, "BANK-4", "BE-0001").active
        assert next(q for q in drive.questions if q.text == "Written in the admin page").active
        # It is never drawn again...
        for n in range(20):
            paper = build_paper(drive, f"s-{n}", find_track(drive, "Frontend Developer"))
            assert gone.id not in {item["id"] for item in paper["questions"]}
            assert len(paper["questions"]) == 4
        # ...but a paper that already has it still shows it and marks it.
        session = ExamSession(candidate_name="Ada", candidate_id="S-1", exam_id=drive.id,
                              exam_code=drive.code, exam_name=drive.name,
                              paper={"questions": [{"id": gone.id, "options": [0, 1, 2, 3]}]},
                              answers={gone.id: 0}, policy={"pass_percent": 50})
        db.session.add(session)
        db.session.flush()
        assert paper_questions(session) == [gone]
        assert grade_session(session).awarded == 1
        db.session.rollback()

    back = send(admin_client, exam, *frontend, confirm=True)["imported"]
    assert (back["reactivated"], back["deactivated"]) == (1, 0)
    with app.app_context():
        assert by_id(app, "BANK-4", "FE-0003").active


def test_an_export_carries_the_ids_and_imports_back_unchanged(app, admin_client):
    exam = new_drive(admin_client, "BANK-5")
    send(admin_client, exam, bank_row("FE-0001", topic="CSS", source="Book, p. 12"),
         bank_row("FE-0002"), confirm=True)
    exported = admin_client.get(f"/admin/exams/{exam['id']}/questions.csv")
    rows = list(csv.DictReader(io.StringIO(exported.get_data(as_text=True).lstrip("\ufeff"))))
    first = next(r for r in rows if r["external_id"] == "FE-0001")
    assert (first["topic"], first["source"], first["correct"]) == ("CSS", "Book, p. 12", "A")
    resp = upload(admin_client, import_url(exam), exported.get_data(as_text=True))
    summary = resp.get_json()["summary"]
    assert (summary["format"], summary["unchanged"], summary["new"]) == ("template", 2, 0)


# --------------------------------------------------------------------------- the admin page

def test_a_large_bank_is_listed_a_page_of_one_pool_at_a_time(app, admin_client, monkeypatch):
    monkeypatch.setattr(exams, "INLINE_QUESTIONS", 3)
    exam = new_drive(admin_client, "BANK-6")
    rows = [bank_row(f"FE-000{n}", topic="React" if n % 2 else "CSS") for n in range(1, 8)]
    done = send(admin_client, exam, *rows, confirm=True)
    send(admin_client, exam, *rows[:-1], confirm=True)  # FE-0007 becomes inactive
    detail = admin_client.get(f"/admin/api/exams/{exam['id']}").get_json()["exam"]
    assert detail["questions_inline"] is False and "questions" not in detail
    section = next(t for t in detail["tracks"] if t["name"] == "Frontend Developer")["sections"][0]
    assert {t["topic"]: t["count"] for t in section["topics"]} == {"React": 3, "CSS": 3}
    url = f"/admin/api/exams/{exam['id']}/sections/{section['id']}/questions"

    def page(**args):
        resp = admin_client.get(url, query_string=args)
        assert resp.status_code == 200, resp.get_json()
        body = resp.get_json()
        return body["total"], [q["external_id"] for q in body["questions"]]

    assert page(limit=2) == (7, ["FE-0001", "FE-0002"])
    assert page(offset=6) == (7, ["FE-0007"])
    assert page(topic="CSS") == (3, ["FE-0002", "FE-0004", "FE-0006"])
    assert page(status="inactive") == (1, ["FE-0007"])
    assert page(status="active")[0] == 6
    assert page(q="fe-0005") == (1, ["FE-0005"])
    assert page(q="question fe-0003") == (1, ["FE-0003"])
    assert done["exam"]["questions_inline"] is False


def test_a_track_with_no_questions_cant_be_offered(admin_client):
    exam = new_drive(admin_client, "BANK-7")
    url = f"/admin/api/exams/{exam['id']}"
    tracks = {t["name"]: t for t in exam["tracks"]}
    assert tracks["UI/UX Designer"]["question_count"] == 0  # placeholders don't count
    for track in exam["tracks"]:
        resp = admin_json(admin_client, "PATCH", f"{url}/tracks/{track['id']}", {"enabled": False})
        assert resp.status_code == 200, resp.get_json()
    resp = admin_json(admin_client, "PATCH", f"{url}/tracks/{tracks['UI/UX Designer']['id']}",
                      {"enabled": True})
    assert resp.status_code == 409 and resp.get_json()["error"] == "no_questions"
    assert resp.get_json()["message"] == ("UI/UX Designer has no questions yet. Import a file "
                                          "for it, then offer it.")
    # With questions it can be offered, and then the drive opens.
    send(admin_client, exam, bank_row("FE-0001"), bank_row("FE-0002"), confirm=True)
    frontend = tracks["Frontend Developer"]
    resp = admin_json(admin_client, "PATCH", f"{url}/tracks/{frontend['id']}", {"enabled": True})
    assert resp.status_code == 200 and resp.get_json()["exam"]["tracks"][4]["question_count"] == 2
    assert admin_json(admin_client, "PATCH", url, {"active": True}).status_code == 200
    # An open drive still can't offer a track whose placeholders are left.
    aptitude = tracks["Aptitude"]
    resp = admin_json(admin_client, "POST", f"{url}/questions", {
        "section_id": aptitude["sections"][0]["id"], "text": "Real, beside the placeholders",
        "options": [{"text": "x", "correct": True}, {"text": "y"}], "marks": 1})
    assert resp.status_code == 201
    resp = admin_json(admin_client, "PATCH", f"{url}/tracks/{aptitude['id']}", {"enabled": True})
    assert resp.status_code == 409 and resp.get_json()["error"] == "not_ready"


# --------------------------------------------------------------------------- the command

def test_the_import_command_reports_each_file_and_saves_the_good_ones(app, tmp_path):
    frontend = tmp_path / "04_MCQ_Frontend_Developer.csv"
    frontend.write_bytes(bank_csv(bank_row("FE-0001"), bank_row("FE-0002", topic="CSS",
                                                                difficulty="Hard")))
    broken = tmp_path / "05_MCQ_Backend_Developer.csv"
    broken.write_bytes(bank_csv(bank_row("BE-0001", track="Backend Developer", letter="B",
                                         answer="alpha")))
    runner = app.test_cli_runner()
    dry = runner.invoke(args=["import-questions", "BANK-8", str(frontend), "--create", "Bank",
                              "--dry-run"])
    assert dry.exit_code == 0, dry.output
    assert "Dry run: nothing was saved." in dry.output
    with app.app_context():
        assert find_exam("BANK-8") is None

    result = runner.invoke(args=["import-questions", "BANK-8", str(frontend), str(broken),
                                 "--create", "Bank", "--stop-offering-empty"])
    assert result.exit_code == 0, result.output
    out = result.output
    assert "== 04_MCQ_Frontend_Developer.csv (question bank file): 2 rows" in out
    assert "Saved: 2 new, 0 updated" in out
    assert "row 2 (BE-0001): Correct Option B is “beta”, but Correct Answer is “alpha”." in out
    assert "Left out: fix the rejected rows" in out
    assert "difficulty: hard 1, medium 1" in out and "topics: CSS 1, React 1" in out
    assert "Stopped offering Backend Developer: it has no questions." in out
    assert "UI/UX Designer (not offered): 0 questions: import a file to enable" in out
    with app.app_context():
        drive = find_exam("BANK-8")
        assert sorted(q.external_id for q in drive.questions if q.external_id) == [
            "FE-0001", "FE-0002"]
        assert [t.name for t in drive.tracks if t.enabled] == ["Frontend Developer"]

    unknown = app.test_cli_runner().invoke(args=["import-questions", "NOPE", str(frontend)])
    assert unknown.exit_code != 0 and "No drive has the code NOPE" in unknown.output


# --------------------------------------------------------------------------- privacy

def keys_in(value) -> set:
    if isinstance(value, dict):
        return set(value) | set().union(*(keys_in(v) for v in value.values()))
    if isinstance(value, list):
        return set().union(set(), *(keys_in(v) for v in value))
    return set()


def test_explanation_and_source_never_reach_the_candidate(app, admin_client, client):
    exam = new_drive(admin_client, "BANK-9")
    url = f"/admin/api/exams/{exam['id']}"
    rows = [bank_row(f"FE-000{n}", explanation=f"{SECRET_EXPLANATION} {n}",
                     source=f"{SECRET_SOURCE} {n}", difficulty="Expert") for n in (1, 2, 3)]
    send(admin_client, exam, *rows, confirm=True)
    for track in exam["tracks"]:
        if track["name"] != "Frontend Developer":
            admin_json(admin_client, "PATCH", f"{url}/tracks/{track['id']}", {"enabled": False})
    resp = admin_json(admin_client, "PATCH", url, {"active": True, "id_check": False})
    assert resp.status_code == 200, resp.get_json()

    session_id, headers = new_candidate(client, exam_code="BANK-9", candidate_id="S-9")
    bodies = []
    resp = client.get(f"/api/sessions/{session_id}/tracks", headers=headers)
    bodies.append(resp.get_json())
    track_id = bodies[-1]["tracks"][0]["id"]
    bodies.append(client.put(f"/api/sessions/{session_id}/track", headers=headers,
                             json={"track_id": track_id}).get_json())
    bodies.append(start_exam(client, session_id, headers))
    paper = get_paper(client, session_id, headers)
    bodies.append(paper)
    assert len(paper["questions"]) == 3
    q = paper["questions"][0]
    bodies.append(save_answer(client, session_id, headers, q["id"], q["options"][0]["id"])
                  .get_json())
    bodies.append(client.post(f"/api/sessions/{session_id}/heartbeat", headers=headers)
                  .get_json())
    bodies.append(client.post(f"/api/sessions/{session_id}/finish", headers=headers,
                              json={"answers": {}}).get_json())
    for body in bodies:
        text = json.dumps(body)
        assert SECRET_EXPLANATION not in text and SECRET_SOURCE not in text, body
        assert not keys_in(body) & {"explanation", "source", "topic", "external_id",
                                    "difficulty"}, body
    # Nor in the receipt email.
    with app.app_context():
        assert mail.process_queue() == 1
    from pathlib import Path
    sent = [p.read_text(encoding="utf-8")
            for p in Path(app.config["EMAIL_OUTBOX_DIR"]).glob("*")]
    assert sent and not any(SECRET_EXPLANATION in s or SECRET_SOURCE in s for s in sent)
    # Admins do see them.
    detail = admin_client.get(url).get_json()["exam"]
    assert any(SECRET_SOURCE in (q["source"] or "") for q in detail["questions"])
