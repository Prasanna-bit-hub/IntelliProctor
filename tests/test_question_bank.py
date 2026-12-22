"""The question bank in and out of spreadsheets, question images, and the candidate list."""

import csv
import io
from pathlib import Path

from conftest import admin_json, jpeg_bytes, new_candidate
from openpyxl import Workbook

from intelliproctor.exams import DEMO_CODE, find_exam
from intelliproctor.extensions import db
from intelliproctor.models import Question
from intelliproctor.question_bank import COLUMNS, normalise, template_csv
from intelliproctor.tracks import PLACEHOLDER_MARK

ROOT = Path(__file__).resolve().parents[1]
HEADER = ",".join(COLUMNS)


def new_drive(admin_client, code="CAMPUS-1"):
    resp = admin_json(admin_client, "POST", "/admin/api/exams",
                      {"name": "Campus Drive", "code": code})
    assert resp.status_code == 201, resp.get_json()
    return resp.get_json()["exam"]


def upload(admin_client, url, text=None, *, name="bank.csv", data=None, **form):
    body = {"file": (io.BytesIO(data if data is not None else text.encode()), name), **form}
    return admin_client.post(url, data=body, headers={"X-CSRFToken": admin_client.csrf},
                             content_type="multipart/form-data")


def row(track="Frontend Developer", section="Frontend Developer", kind="single", question="Q?",
        options=("a", "b", "c", "d"), correct="A", marks="1", negative="0", difficulty="",
        tags="", explanation="", partial=""):
    options = list(options) + [""] * (6 - len(options))
    out = io.StringIO()
    csv.writer(out, lineterminator="\n").writerow(
        [track, section, kind, question, *options, correct, marks, negative, difficulty,
         tags, explanation, partial])
    return out.getvalue()


def bank_file(*rows):
    return HEADER + "\n" + "".join(rows)


def test_the_template_in_docs_is_the_one_the_admin_downloads(admin_client):
    assert (ROOT / "docs" / "question-template.csv").read_text(encoding="utf-8") \
        == template_csv()
    resp = admin_client.get("/admin/exams/question-template.csv")
    assert resp.status_code == 200 and resp.mimetype == "text/csv"
    assert resp.get_data(as_text=True) == "\ufeff" + template_csv()
    # Its example rows are placeholders, so importing them as they are blocks opening.
    assert all(r["question"].startswith(PLACEHOLDER_MARK)
               for r in csv.DictReader(io.StringIO(template_csv())))


def test_import_previews_every_row_and_saves_nothing_until_confirmed(app, admin_client):
    exam = new_drive(admin_client)
    url = f"/admin/api/exams/{exam['id']}/questions/import"
    rows = [
        row(question="What does <b> do?\n```html\n<b>bold</b>\n```", correct="B",
            tags="html, basics", difficulty="Easy"),
        row(question="Pick the frameworks", kind="multi", options=("React", "Rust", "Vue"),
            correct="A,C", marks="2", partial="yes"),
        row(track="Astronaut", question="Unknown track"),
        row(question="No answer", correct=""),
        row(question="Bad letter", correct="E"),
        row(question="Gap", options=("a", "", "c")),
        row(question="Too many marks", marks="1000"),
        row(question="  what does <B> DO?\n```html\n<b>bold</b>\n```  ", correct="B"),
        row(section="Code review", question="Goes to a new section"),
    ]
    text = bank_file(*rows)
    resp = upload(admin_client, url, text)
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()
    errors = {r["row"]: r["errors"] for r in body["rows"] if r["errors"]}
    assert errors == {
        4: ["This drive has no track called “Astronaut”."],
        5: ["Give the correct answer as a letter, like A or A,C."],
        6: ["The correct answer E has no option text."],
        7: ["Option B is empty, but a later option isn’t."],
        8: ["Marks must be from 0.01 to 100."],
    }
    assert body["rows"][7]["duplicate"] == "Same question as row 2."
    assert body["summary"] == {"rows": 9, "errors": 5, "duplicates": 1, "ready": 4,
                               "new_sections": ["Frontend Developer › Code review"],
                               "format": "template", "new": 3, "updated": 0, "unchanged": 0,
                               "reactivated": 0, "deactivate": 0, "placeholders": 2}
    with app.app_context():
        assert db.session.query(Question).count() == 5 + 16  # demo + placeholders

    resp = upload(admin_client, url, text, confirm="1")
    assert resp.status_code == 409 and resp.get_json()["error"] == "rows_invalid"

    good = bank_file(rows[0], rows[1], rows[7], rows[8])
    resp = upload(admin_client, url, good, confirm="1")
    assert resp.status_code == 200, resp.get_json()
    body = resp.get_json()
    assert body["imported"] == {"imported": 3, "created": 3, "updated": 0, "reactivated": 0,
                                "unchanged": 0, "deactivated": 0, "placeholders_removed": 2,
                                "skipped": 1,
                                "created_sections": ["Frontend Developer › Code review"]}
    # Real questions replace the section's placeholders.
    frontend = next(t for t in body["exam"]["tracks"] if t["name"] == "Frontend Developer")
    assert [(s["name"], s["pool_size"]) for s in frontend["sections"]] == [
        ("Frontend Developer", 2), ("Code review", 1)]
    by_text = {q["text"]: q for q in body["exam"]["questions"]}
    multi = by_text["Pick the frameworks"]
    assert multi["kind"] == "multi" and multi["partial_marks"] and multi["marks"] == 2
    assert [o["correct"] for o in multi["options"]] == [True, False, True]
    first = by_text["What does <b> do?\n```html\n<b>bold</b>\n```"]
    assert first["tags"] == ["html", "basics"] and first["difficulty"] == "easy"
    # Importing the same file again finds every row already in the bank.
    resp = upload(admin_client, url, good)
    assert resp.get_json()["summary"]["duplicates"] == 4
    assert resp.get_json()["rows"][0]["duplicate"] == \
        "Already in the bank, in Frontend Developer › Frontend Developer."


def test_import_reads_xlsx_and_refuses_other_files(admin_client):
    exam = new_drive(admin_client)
    url = f"/admin/api/exams/{exam['id']}/questions/import"
    book = Workbook()
    sheet = book.active
    sheet.append(["Track", "Section", "Type (single|multi)", "Question", "Option A",
                  "Option B", "Correct", "Marks"])
    sheet.append(["Data Analyst", "SQL", "single", "Which clause filters groups?", "WHERE",
                  "HAVING", "B", 2])
    sheet.append([None] * 8)
    buf = io.BytesIO()
    book.save(buf)
    resp = upload(admin_client, url, data=buf.getvalue(), name="bank.xlsx", confirm="1")
    assert resp.status_code == 200, resp.get_json()
    assert resp.get_json()["imported"]["imported"] == 1
    q = next(q for q in resp.get_json()["exam"]["questions"]
             if q["text"] == "Which clause filters groups?")
    assert q["marks"] == 2 and q["options"][1]["correct"]

    resp = upload(admin_client, url, "hello", name="bank.pdf")
    assert resp.status_code == 400 and resp.get_json()["message"] == \
        "Upload a .csv or .xlsx file."
    resp = upload(admin_client, url, data=b"not a zip", name="bank.xlsx")
    assert resp.get_json()["message"] == "This file isn’t a readable .xlsx workbook."
    resp = upload(admin_client, url, "question,correct\nx,A\n")
    assert resp.get_json()["message"].startswith("The first row must name the columns")
    resp = upload(admin_client, url, data="track,section\n".encode("utf-16"), name="b.csv")
    assert resp.get_json()["message"] == "Save the file as “CSV UTF-8” and upload it again."


def test_export_round_trips_through_import(app, admin_client):
    source = new_drive(admin_client, "SOURCE-1")
    url = f"/admin/api/exams/{source['id']}/questions/import"
    text = bank_file(
        row(question="=SUM(A1:A2) in a spreadsheet does what?", options=("adds", "+1"),
            correct="A", negative="0.25", explanation="Formulas start with ="),
        row(kind="multi", question="Pick two", options=("x", "y", "z"), correct="B,C",
            partial="no", tags="logic"),
    )
    assert upload(admin_client, url, text, confirm="1").status_code == 200
    exported = admin_client.get(f"/admin/exams/{source['id']}/questions.csv")
    assert exported.status_code == 200
    content = exported.get_data(as_text=True).lstrip("\ufeff")
    rows = list(csv.DictReader(io.StringIO(content)))
    # Cells a spreadsheet would run as a formula are written with a leading apostrophe.
    formula = next(r for r in rows if "SUM" in r["question"])
    assert formula["question"].startswith("'=SUM") and formula["option_b"] == "'+1"
    assert formula["negative_marks"] == "0.25"
    assert len(rows) == 2 + 14  # and the other tracks' placeholders: these replaced Frontend's

    target = new_drive(admin_client, "TARGET-1")
    resp = upload(admin_client, f"/admin/api/exams/{target['id']}/questions/import",
                  content, confirm="1")
    assert resp.status_code == 200, resp.get_json()
    # The placeholders were already in the new drive, so they're skipped as duplicates, and
    # only Frontend's are replaced.
    done = resp.get_json()["imported"]
    assert (done["created"], done["skipped"], done["placeholders_removed"]) == (2, 14, 2)
    with app.app_context():
        texts = {normalise(q.text): q for q in find_exam("TARGET-1").questions}
        copy = texts[normalise("=SUM(A1:A2) in a spreadsheet does what?")]
        assert copy.options == ["adds", "+1"] and copy.explanation == "Formulas start with ="
        assert texts["pick two"].correct_set == {1, 2}


def test_question_images_are_cleaned_stored_privately_and_deleted(app, admin_client, client):
    exam = new_drive(admin_client)
    q = exam["questions"][0]
    url = f"/admin/api/exams/{exam['id']}/questions/{q['id']}/image"
    png = jpeg_bytes(400, 300, fmt="PNG")
    resp = admin_client.post(url, data={"image": (io.BytesIO(png), "diagram.png")},
                             headers={"X-CSRFToken": admin_client.csrf},
                             content_type="multipart/form-data")
    assert resp.status_code == 200, resp.get_json()
    token = next(x for x in resp.get_json()["exam"]["questions"] if x["id"] == q["id"])["image"]
    assert token and len(token) == 8
    with app.app_context():
        key = db.session.get(Question, q["id"]).image
        assert key.startswith("questions/") and key.endswith(".jpg")
    stored = Path(app.config["UPLOAD_DIR"]) / key
    assert stored.read_bytes().startswith(b"\xff\xd8")  # kept as a JPEG
    image = admin_client.get(f"/admin/question-images/{q['id']}.jpg")
    assert image.status_code == 200 and image.mimetype == "image/jpeg"
    assert client.get(f"/admin/question-images/{q['id']}.jpg").status_code == 401

    resp = admin_client.post(url, data={"image": (io.BytesIO(b"GIF89a..."), "x.gif")},
                             headers={"X-CSRFToken": admin_client.csrf},
                             content_type="multipart/form-data")
    assert resp.status_code == 400 and resp.get_json()["field"] == "image"

    # Deleting the question deletes its image.
    resp = admin_json(admin_client, "DELETE", f"/admin/api/exams/{exam['id']}/questions/{q['id']}")
    assert resp.status_code == 200
    assert not stored.exists()


def test_the_bank_is_fixed_once_a_candidate_checks_in(app, admin_client, client):
    with app.app_context():
        exam_id = find_exam(DEMO_CODE).id
    new_candidate(client)
    resp = upload(admin_client, f"/admin/api/exams/{exam_id}/questions/import",
                  bank_file(row(track="General", section="General")))
    assert resp.status_code == 409 and resp.get_json()["error"] == "exam_locked"


# --------------------------------------------------------------------------- candidate list

def test_the_candidate_list_is_previewed_then_added_and_updated(app, admin_client):
    exam = new_drive(admin_client)
    url = f"/admin/api/exams/{exam['id']}/candidates"
    text = ("candidate_id,name,email,track\n"
            "S-1,Asha Rao,asha@Example.COM,Frontend Developer\n"
            "S-2,Ben,not-an-email,Backend Developer\n"
            "s-1 ,Asha again,,\n"
            "S-3,Chen,,Astronaut\n"
            ",No id,,\n")
    body = upload(admin_client, url, text).get_json()
    assert {r["row"]: r["errors"] for r in body["rows"] if r["errors"]} == {
        3: ["“not-an-email” isn’t an email address."],
        4: ["Same candidate ID as row 2."],
        5: ["This drive has no track called “Astronaut”."],
        6: ["Give the candidate ID."],
    }
    assert upload(admin_client, url, text, confirm="1").status_code == 409

    resp = upload(admin_client, url, "Roll No,Full Name,E-mail,Role\n"
                  "S-1,Asha Rao,asha@Example.COM,frontend developer\nS-2,Ben,,\n", confirm="1")
    assert resp.status_code == 200, resp.get_json()
    assert resp.get_json()["saved"] == {"added": 2, "updated": 0}
    assert resp.get_json()["candidates"] == [
        {"id": resp.get_json()["candidates"][0]["id"], "candidate_id": "S-1",
         "name": "Asha Rao", "email": "asha@example.com",
         "track_id": next(t["id"] for t in exam["tracks"] if t["name"] == "Frontend Developer"),
         "track": "Frontend Developer"},
        {"id": resp.get_json()["candidates"][1]["id"], "candidate_id": "S-2", "name": "Ben",
         "email": None, "track_id": None, "track": None}]
    # A second upload updates the listed candidates and keeps the others.
    body = upload(admin_client, url, "candidate_id,email\nS-2,ben@example.org\n").get_json()
    assert body["rows"][0]["notes"] == ["Already listed: this row updates them."]
    resp = upload(admin_client, url, "candidate_id,email\nS-2,ben@example.org\n", confirm="1")
    assert resp.get_json()["saved"] == {"added": 0, "updated": 1}
    assert [c["email"] for c in resp.get_json()["candidates"]] == ["asha@example.com",
                                                                     "ben@example.org"]
    assert resp.get_json()["exam"]["listed"] == 2


def test_an_assigned_drive_needs_a_track_for_everyone_listed(app, admin_client):
    exam = new_drive(admin_client)
    url = f"/admin/api/exams/{exam['id']}"
    resp = admin_json(admin_client, "PATCH", url, {"selection_mode": "assigned"})
    problems = resp.get_json()["exam"]["problems"]
    assert problems[0] == ("Upload the candidate list. In this drive each candidate is "
                           "assigned a track, so only listed candidates can check in.")
    body = upload(admin_client, f"{url}/candidates", "candidate_id,track\nS-1,\n").get_json()
    assert body["rows"][0]["errors"] == [
        "Give the track. In this drive each candidate is assigned one."]
    upload(admin_client, f"{url}/candidates",
           "candidate_id,track\nS-1,UI/UX Designer\nS-2,Aptitude\n", confirm="1")
    aptitude = next(t for t in exam["tracks"] if t["name"] == "Aptitude")
    resp = admin_json(admin_client, "PATCH", f"{url}/tracks/{aptitude['id']}", {"enabled": False})
    assert "1 candidate on the candidate list is assigned to a track that’s turned off." in \
        resp.get_json()["exam"]["problems"]
