import io
from datetime import datetime

import pytest
from conftest import event_body, jpeg_bytes
from pypdf import PdfReader

from intelliproctor import report
from intelliproctor.extensions import db
from intelliproctor.models import ExamSession
from intelliproctor.storage import StorageError


def pdf_of(admin_client, session_id, tz=""):
    resp = admin_client.get(f"/admin/sessions/{session_id}/report.pdf{tz}")
    assert resp.status_code == 200
    assert resp.mimetype == "application/pdf"
    return PdfReader(io.BytesIO(resp.data)), resp


def text_of(reader):
    return "\n".join(page.extract_text() for page in reader.pages)


def send(client, candidate, event_type, duration_ms, with_snapshot=False, age_ms=60_000):
    session_id, headers = candidate
    body = event_body(event_type, duration_ms=duration_ms, age_ms=age_ms, ongoing=False)
    url = f"/api/sessions/{session_id}/events"
    assert client.post(url, headers=headers, json=body).status_code == 201
    if with_snapshot:
        resp = client.post(f"{url}/{body['id']}/snapshot", headers=headers, data=jpeg_bytes(),
                           content_type="image/jpeg")
        assert resp.status_code == 201


def test_report_matches_the_dashboard_exactly(admin_client, client, candidate):
    send(client, candidate, "no_face", 8000, with_snapshot=True)
    send(client, candidate, "gaze_away", 5416)
    send(client, candidate, "gaze_away", 2500)
    send(client, candidate, "copy_paste", 0)
    shown = admin_client.get(f"/admin/api/sessions/{candidate[0]}").get_json()
    reader, _ = pdf_of(admin_client, candidate[0])
    text = text_of(reader)
    assert str(shown["score"]["score"]) in text.split()
    assert shown["session"]["verdict"].capitalize() in text
    for item in shown["score"]["breakdown"]:
        assert item["explanation"] in text
    assert "−12: No face visible, 8 s total" in text
    assert "−2: Copy / paste attempt, once" in text
    assert sum(len(page.images) for page in reader.pages) == 1


def test_report_prints_the_override_and_its_note_as_plain_text(admin_client, client, candidate):
    send(client, candidate, "phone_detected", 20_000)
    resp = admin_client.post(f"/admin/api/sessions/{candidate[0]}/verdict",
                             headers={"X-CSRFToken": admin_client.csrf},
                             json={"verdict": "CLEAN", "note": "Fire drill <b>& alarm</b>"})
    assert resp.status_code == 200
    text = text_of(pdf_of(admin_client, candidate[0])[0])
    assert "The calculation says review" in text
    assert "Fire drill <b>& alarm</b>" in text


def test_report_uses_the_reviewers_time_zone(admin_client, app, candidate):
    with app.app_context():
        session = db.session.get(ExamSession, candidate[0])
        session.started_at = session.created_at = datetime(2026, 1, 15, 20, 0)
        db.session.commit()
    assert "16 Jan" in text_of(pdf_of(admin_client, candidate[0], "?tz=Asia/Kolkata")[0])
    unknown = text_of(pdf_of(admin_client, candidate[0], "?tz=../../etc/passwd")[0])
    assert "15 Jan" in unknown
    assert "Times are UTC" in unknown


def test_report_survives_missing_snapshots_and_unprintable_names(
        admin_client, client, app, candidate, monkeypatch):
    send(client, candidate, "no_face", 4000, with_snapshot=True)
    with app.app_context():
        db.session.get(ExamSession, candidate[0]).candidate_name = "प्रिया Raman"
        db.session.commit()

    def unavailable(key):
        raise StorageError("bucket offline")

    monkeypatch.setattr(app.extensions["snapshot_storage"], "read", unavailable)
    text = text_of(pdf_of(admin_client, candidate[0])[0])
    assert "Snapshot couldn’t be loaded" in text
    assert "Match it by candidate ID" in text


def test_report_for_an_empty_session_and_access(admin_client, app, client, candidate):
    _, resp = pdf_of(admin_client, candidate[0])
    assert "attachment" in resp.headers["Content-Disposition"]
    assert app.test_client().get(f"/admin/sessions/{candidate[0]}/report.pdf").status_code == 302
    assert admin_client.get("/admin/sessions/nope/report.pdf").status_code == 404


@pytest.mark.parametrize(("ms", "expected"),
                         [(0, "0:00"), (95_000, "1:35"), (3_723_000, "1:02:03")])
def test_clock(ms, expected):
    assert report.clock(ms) == expected
