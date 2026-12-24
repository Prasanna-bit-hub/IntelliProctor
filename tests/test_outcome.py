"""Outcome rules, the reviewer's override, the results CSV, the candidate's result and the PDF."""

import csv
import io

import pytest
from conftest import admin_json, get_paper, new_candidate, save_answer, start_exam
from pypdf import PdfReader

from intelliproctor.exams import DEMO_CODE, find_exam
from intelliproctor.export import safe_cell
from intelliproctor.extensions import db
from intelliproctor.models import ExamSession
from intelliproctor.outcome import ELIGIBLE, NEEDS_REVIEW, NOT_ELIGIBLE, compute_outcome

CSV_COLUMNS = ["Name", "Candidate ID", "Attempt", "Email", "Track", "Marks", "Out of",
               "Percent", "Result", "Integrity", "Verdict", "Identity", "Outcome", "Outcome set by",
               "Result email", "Status", "Resumes", "Times locked"]


def outcome(passed=True, percent=80, integrity=95, verdict="CLEAN", status="completed",
            min_integrity=70, markable=True):
    return compute_outcome(passed=passed, percent=percent, pass_percent=50, integrity=integrity,
                           verdict=verdict, status=status, min_integrity=min_integrity,
                           markable=markable)


def sit(app, client, right=5, name="Ada Lovelace", candidate_id="S-1001", finish=True):
    """Check in to the sample exam, answer `right` questions correctly and the rest wrongly."""
    session_id, headers = new_candidate(client, candidate_name=name, candidate_id=candidate_id)
    start_exam(client, session_id, headers)
    with app.app_context():
        key = {q.id: q.correct_index for q in find_exam(DEMO_CODE).questions}
    for i, q in enumerate(get_paper(client, session_id, headers)["questions"]):
        option = key[q["id"]] if i < right else (key[q["id"]] + 1) % len(q["options"])
        save_answer(client, session_id, headers, q["id"], option)
    if finish:
        resp = client.post(f"/api/sessions/{session_id}/finish", headers=headers, json={})
        assert resp.status_code == 200
        return session_id, headers, resp.get_json()
    return session_id, headers, None


def detail(admin_client, session_id):
    return admin_client.get(f"/admin/api/sessions/{session_id}").get_json()


# --------------------------------------------------------------------------- the rules

@pytest.mark.parametrize(("kwargs", "expected"), [
    ({}, ELIGIBLE),
    ({"integrity": 70}, ELIGIBLE),                          # at the minimum is enough
    ({"verdict": "REVIEW", "integrity": 85}, NEEDS_REVIEW),
    ({"integrity": 75, "min_integrity": 80}, NEEDS_REVIEW),  # clean, but this exam wants more
    ({"passed": False, "percent": 40}, NOT_ELIGIBLE),
    ({"verdict": "FLAGGED", "integrity": 40}, NOT_ELIGIBLE),
    ({"passed": False, "verdict": "REVIEW"}, NOT_ELIGIBLE),  # failing outranks review
    ({"status": "auto_ended"}, NOT_ELIGIBLE),
])
def test_outcome_rules(kwargs, expected):
    assert outcome(**kwargs)[0] == expected


def test_each_outcome_says_why():
    assert outcome()[1] == "Passed with 80%, integrity 95, verdict Clean."
    assert outcome(passed=False, percent=37.5)[1] == "Scored 37.5%, below the pass mark of 50%."
    both = outcome(passed=False, percent=40, verdict="FLAGGED")[1]
    assert both == ("Scored 40%, below the pass mark of 50%, and the integrity verdict "
                    "is Flagged.")
    assert "below the 80 this exam needs" in outcome(integrity=75, min_integrity=80)[1]


def test_unmarked_sessions_have_no_outcome_yet():
    assert outcome(passed=None, status="live") == (
        None, "The outcome is decided when the exam ends.")
    assert outcome(passed=None, markable=False)[0] is None


def test_a_reviewers_verdict_feeds_the_outcome(app, client, admin_client):
    session_id, _, _ = sit(app, client)
    assert detail(admin_client, session_id)["session"]["outcome"] == ELIGIBLE
    admin_json(admin_client, "POST", f"/admin/api/sessions/{session_id}/verdict",
               {"verdict": "FLAGGED", "note": "Second person in the room"})
    session = detail(admin_client, session_id)["session"]
    assert (session["outcome"], session["outcome_override"]) == (NOT_ELIGIBLE, None)


# --------------------------------------------------------------------------- override

def test_outcome_override_needs_csrf_a_note_and_an_ended_exam(app, client, admin_client):
    live_id, headers, _ = sit(app, client, finish=False)
    url = f"/admin/api/sessions/{live_id}/outcome"
    body = {"outcome": ELIGIBLE, "note": "Checked the clips"}
    assert admin_client.post(url, json=body).status_code == 400  # no CSRF token
    resp = admin_json(admin_client, "POST", url, body)
    assert resp.status_code == 409 and resp.get_json()["error"] == "session_live"

    client.post(f"/api/sessions/{live_id}/finish", headers=headers, json={})
    resp = admin_json(admin_client, "POST", url, {"outcome": ELIGIBLE, "note": "  "})
    assert resp.status_code == 400 and resp.get_json()["error"] == "note_required"
    resp = admin_json(admin_client, "POST", url, {"outcome": "maybe", "note": "x"})
    assert resp.status_code == 400 and resp.get_json()["error"] == "invalid_outcome"
    resp = admin_json(admin_client, "POST", url, {"outcome": ELIGIBLE, "note": "x" * 1001})
    assert resp.status_code == 400


def test_outcome_override_records_who_when_and_why(app, client, admin_client):
    session_id, _, _ = sit(app, client, right=2)  # 40%: failed
    url = f"/admin/api/sessions/{session_id}/outcome"
    resp = admin_json(admin_client, "POST", url,
                      {"outcome": NEEDS_REVIEW, "note": "Power cut in question 3"})
    assert resp.status_code == 200
    session = resp.get_json()["session"]
    assert (session["outcome"], session["computed_outcome"], session["outcome_override"]) == (
        NEEDS_REVIEW, NOT_ELIGIBLE, NEEDS_REVIEW)
    shown = detail(admin_client, session_id)
    assert shown["outcome_note"] == "Power cut in question 3"
    assert shown["outcome_overridden_by"] == "admin@example.com"
    assert shown["outcome_overridden_at"]
    listed = admin_client.get("/admin/api/sessions").get_json()["sessions"]
    assert [s["outcome"] for s in listed if s["id"] == session_id] == [NEEDS_REVIEW]

    cleared = admin_json(admin_client, "POST", url, {"outcome": None}).get_json()["session"]
    assert (cleared["outcome"], cleared["outcome_override"]) == (NOT_ELIGIBLE, None)
    shown = detail(admin_client, session_id)
    assert (shown["outcome_note"], shown["outcome_overridden_by"]) == (None, None)


def test_a_verdict_override_records_who(app, client, admin_client):
    session_id, _, _ = sit(app, client)
    admin_json(admin_client, "POST", f"/admin/api/sessions/{session_id}/verdict",
               {"verdict": "REVIEW", "note": "Unclear audio"})
    assert detail(admin_client, session_id)["overridden_by"] == "admin@example.com"


# --------------------------------------------------------------------------- detail and PDF

def test_the_detail_api_breaks_the_marks_down_per_question(app, client, admin_client):
    session_id, _, _ = sit(app, client, right=3)
    shown = detail(admin_client, session_id)
    breakdown = shown["breakdown"]
    assert (breakdown["awarded"], breakdown["total"], breakdown["percent"]) == (3, 5, 60)
    assert [q["status"] for q in breakdown["questions"]] == ["correct"] * 3 + ["wrong"] * 2
    for q in breakdown["questions"]:
        assert sorted(q["order"]) == list(range(len(q["options"])))
        assert q["chosen"] in q["order"] and q["correct"] in q["order"]
    live_id, _, _ = sit(app, client, finish=False, candidate_id="S-2")
    assert detail(admin_client, live_id)["breakdown"] is None


def test_the_pdf_shows_outcome_marks_and_answers(app, client, admin_client):
    session_id, _, _ = sit(app, client, right=4)
    admin_json(admin_client, "POST", f"/admin/api/sessions/{session_id}/outcome",
               {"outcome": NOT_ELIGIBLE, "note": "Used notes <b>on paper</b>"})
    resp = admin_client.get(f"/admin/sessions/{session_id}/report.pdf")
    assert resp.status_code == 200
    text = "\n".join(p.extract_text() for p in PdfReader(io.BytesIO(resp.data)).pages)
    for words in ("Outcome", "Not eligible", "admin@example.com", "Used notes <b>on paper</b>",
                  "4 / 5 marks", "Answers", "A train leaves"):
        assert words in text, words


# --------------------------------------------------------------------------- CSV

def read_csv(admin_client, exam_id, tz=""):
    resp = admin_client.get(f"/admin/exams/{exam_id}/results.csv{tz}")
    assert resp.status_code == 200
    assert resp.data.startswith(b"\xef\xbb\xbf")  # so Excel reads it as UTF-8
    assert resp.headers["Cache-Control"] == "no-store"
    assert 'filename="results-DEMO-101-' in resp.headers["Content-Disposition"]
    return list(csv.reader(io.StringIO(resp.data.decode("utf-8-sig"))))


def test_results_csv(app, client, admin_client):
    passed, _, _ = sit(app, client, right=4, name="Grace Hopper", candidate_id="S-1")
    sit(app, client, right=1, name="=HYPERLINK(\"http://x\")", candidate_id="+S-2")
    admin_json(admin_client, "POST", f"/admin/api/sessions/{passed}/outcome",
               {"outcome": NEEDS_REVIEW, "note": "Spot check"})
    sit(app, client, finish=False, name="Still Going", candidate_id="S-3")
    with app.app_context():
        exam_id = find_exam(DEMO_CODE).id
    rows = read_csv(admin_client, exam_id, "?tz=Asia/Kolkata")
    assert rows[0][:18] == CSV_COLUMNS
    assert rows[0][18:] == ["Started (Asia/Kolkata)", "Ended (Asia/Kolkata)"]
    by_name = {row[0]: dict(zip(rows[0], row, strict=True)) for row in rows[1:]}
    grace = by_name["Grace Hopper"]
    assert (grace["Marks"], grace["Out of"], grace["Percent"], grace["Result"]) == (
        "4", "5", "80", "Pass")
    assert (grace["Outcome"], grace["Outcome set by"]) == ("Needs review", "admin@example.com")
    assert (grace["Email"], grace["Result email"]) == ("ada@example.com", "Not released")
    risky = by_name["'=HYPERLINK(\"http://x\")"]
    assert risky["Candidate ID"] == "'+S-2"
    assert (risky["Result"], risky["Outcome"], risky["Outcome set by"]) == (
        "Fail", "Not eligible", "Calculated")
    live = by_name["Still Going"]
    assert (live["Result"], live["Outcome"], live["Status"]) == (
        "Not marked", "Not decided", "Live")


def test_results_csv_needs_a_signed_in_admin(app, client):
    with app.app_context():
        exam_id = find_exam(DEMO_CODE).id
    assert client.get(f"/admin/exams/{exam_id}/results.csv").status_code in (302, 401)


@pytest.mark.parametrize(("value", "expected"), [
    ("=1+1", "'=1+1"), ("+1", "'+1"), ("-1", "'-1"), ("@SUM(A1)", "'@SUM(A1)"),
    ("\tx", "'\tx"), ("Ada", "Ada"), ("", ""),
])
def test_cells_that_spreadsheets_would_run_are_neutralised(value, expected):
    assert safe_cell(value) == expected


# --------------------------------------------------------------------------- the candidate

def test_candidates_never_see_their_marks(app, client, admin_client):
    """Results go by email after review. The old setting that showed marks is ignored."""
    _, _, body = sit(app, client, right=4)
    assert body == {"status": "completed"}
    with app.app_context():
        exam_id = find_exam(DEMO_CODE).id
    resp = admin_json(admin_client, "PATCH", f"/admin/api/exams/{exam_id}",
                      {"show_result_to_candidate": True})
    assert "show_result_to_candidate" not in resp.get_json()["exam"]
    _, _, body = sit(app, client, right=4, candidate_id="S-2")
    assert body == {"status": "completed"}
    with app.app_context():
        assert db.session.query(ExamSession).count() == 2
