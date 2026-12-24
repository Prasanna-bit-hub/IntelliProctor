"""Email to candidates: the receipt on submit, the queue (retries, backoff, rate limits,
failures), the providers' HTTP calls, the setup checks and the admin preview."""

from datetime import timedelta

import pytest
import requests
from conftest import (
    ADMIN_EMAIL,
    admin_json,
    csrf_from,
    get_paper,
    login,
    make_app,
    new_candidate,
    start_exam,
)

from intelliproctor import email_content, mail
from intelliproctor.extensions import db
from intelliproctor.mail import (
    BrevoProvider,
    MailjetProvider,
    Message,
    ResendProvider,
    SendError,
)
from intelliproctor.models import EmailLog, ExamSession, utcnow


@pytest.fixture(autouse=True)
def fresh_rate_window():
    mail.reset_rate_window()
    yield
    mail.reset_rate_window()


# Not a reserved test domain, so the queue hands it to the (fake) provider. Nothing in these
# tests reaches the network.
ADDRESS = "asha@college.ac.in"


def submitted(client, **fields):
    fields.setdefault("email", ADDRESS)
    fields.setdefault("email_confirm", fields["email"])
    session_id, headers = new_candidate(client, **fields)
    start_exam(client, session_id, headers)
    paper = get_paper(client, session_id, headers)
    first = paper["questions"][0]
    client.put(f"/api/sessions/{session_id}/answers/{first['id']}", headers=headers,
               json={"option": first["options"][0]["id"]})
    resp = client.post(f"/api/sessions/{session_id}/finish", headers=headers, json={"answers": {}})
    assert resp.get_json() == {"status": "completed"}
    return session_id


def outbox(app):
    from pathlib import Path

    folder = Path(app.config["EMAIL_OUTBOX_DIR"])
    return sorted(folder.glob("*")) if folder.exists() else []


class FakeProvider:
    name = "fake"

    def __init__(self, *errors):
        self.errors = list(errors)
        self.sent = []

    def send(self, message):
        if self.errors:
            raise self.errors.pop(0)
        self.sent.append(message)
        return f"id-{len(self.sent)}"


def use(monkeypatch, provider):
    monkeypatch.setattr(mail, "get_provider", lambda config=None: provider)
    return provider


# --------------------------------------------------------------------------- the receipt

def test_submitting_queues_a_receipt_that_the_console_writes_out(app, client):
    session_id = submitted(client, candidate_name="Ada <b>Lovelace</b>")
    with app.app_context():
        [entry] = db.session.query(EmailLog).all()
        assert (entry.kind, entry.status, entry.to_address) == ("receipt", "queued", ADDRESS)
        assert entry.session_id == session_id and entry.created_by == "system"
        assert entry.data["answered"] == 1 and entry.data["questions"] == 5
        assert mail.process_queue() == 1
        db.session.refresh(entry)
        assert entry.status == "sent" and entry.provider == "console" and entry.attempts == 1
    html_file, txt_file = outbox(app)
    assert html_file.name.endswith(f"-receipt-{ADDRESS}.html")
    html, text = html_file.read_text(encoding="utf-8"), txt_file.read_text(encoding="utf-8")
    assert text.startswith(f"To: {ADDRESS}\nSubject: We received your answers: Sample Exam")
    assert "You answered 1 of 5 questions." in text
    assert "Your result will be emailed to you after review." in text
    assert "You received this because you took Sample Exam on" in text
    # The name is escaped in the HTML, and nothing about marks or proctoring is in either.
    assert "Ada &lt;b&gt;Lovelace&lt;/b&gt;" in html and "<b>Lovelace" not in html
    for word in ("marks", "%", "integrity", "flag", "verdict", "score", "snapshot", "identity"):
        assert word not in text.lower(), word


def test_a_session_without_an_email_gets_no_receipt(app, client):
    session_id = submitted(client)
    with app.app_context():
        session = db.session.get(ExamSession, session_id)
        db.session.query(EmailLog).delete()
        session.email = None
        assert mail.queue_receipt(session) is None


# --------------------------------------------------------------------------- the queue

def test_a_failing_email_backs_off_then_fails(app, client, monkeypatch):
    submitted(client)
    provider = use(monkeypatch, FakeProvider(*[SendError("Down")] * 5))
    with app.app_context():
        entry = db.session.query(EmailLog).one()
        now = utcnow()
        for attempt, wait in enumerate((1, 5, 30, 120), start=1):
            assert mail.process_queue(now) == 1
            db.session.refresh(entry)
            assert (entry.status, entry.attempts, entry.error) == ("queued", attempt, "Down")
            assert entry.next_attempt_at == now + timedelta(minutes=wait)
            assert mail.process_queue(now + timedelta(minutes=wait) - timedelta(seconds=1)) == 0
            now += timedelta(minutes=wait)
        assert mail.process_queue(now) == 1
        db.session.refresh(entry)
        assert (entry.status, entry.attempts, entry.next_attempt_at) == ("failed", 5, None)
        assert mail.process_queue(now + timedelta(days=1)) == 0
    assert provider.sent == []


def test_a_refused_address_fails_at_once_and_a_retry_can_succeed(app, client, monkeypatch):
    submitted(client)
    submitted(client, candidate_id="S-2", email="bo@college.ac.in")
    use(monkeypatch, FakeProvider(SendError("Bad address", permanent=True), SendError("Down")))
    with app.app_context():
        first, second = db.session.query(EmailLog).order_by(EmailLog.id).all()
        now = utcnow()
        assert mail.process_queue(now) == 2
        db.session.refresh(first)
        db.session.refresh(second)
        assert first.status == "failed" and first.error == "Bad address"
        assert second.status == "queued"
        assert mail.process_queue(now + timedelta(minutes=1)) == 1
        db.session.refresh(second)
        assert (second.status, second.attempts, second.error) == ("sent", 2, None)
        assert second.provider_message_id == "id-1" and second.sent_at


def test_a_rate_limit_waits_without_using_up_an_attempt(app, client, monkeypatch):
    for n in range(3):
        submitted(client, candidate_id=f"S-{n}")
    provider = use(monkeypatch, FakeProvider(SendError("Slow down", retry_after=42)))
    with app.app_context():
        now = utcnow()
        assert mail.process_queue(now) == 1  # stops at the 429
        first = db.session.query(EmailLog).order_by(EmailLog.id).first()
        assert (first.status, first.attempts) == ("queued", 0)
        assert first.next_attempt_at == now + timedelta(seconds=42)
        assert mail.process_queue(now) == 2  # the others still go
        assert mail.process_queue(now + timedelta(seconds=42)) == 1
    assert len(provider.sent) == 3


def test_no_more_than_the_limit_go_out_a_minute(tmp_path, monkeypatch):
    app = make_app(tmp_path, EMAIL_MAX_PER_MINUTE=2)
    client = app.test_client()
    for n in range(3):
        submitted(client, candidate_id=f"S-{n}")
    provider = use(monkeypatch, FakeProvider())
    with app.app_context():
        assert mail.process_queue() == 2
        assert mail.process_queue() == 0
        mail.reset_rate_window()  # a minute later
        assert mail.process_queue() == 1
    assert len(provider.sent) == 3


def test_an_email_cut_off_mid_send_goes_back_in_the_queue(app, client, monkeypatch):
    submitted(client)
    use(monkeypatch, FakeProvider())
    with app.app_context():
        entry = db.session.query(EmailLog).one()
        entry.status, entry.next_attempt_at = "sending", utcnow() - timedelta(minutes=11)
        db.session.commit()
        assert mail.process_queue() == 1
        db.session.refresh(entry)
        assert entry.status == "sent"


def test_test_addresses_never_reach_a_real_provider(app, client, monkeypatch):
    submitted(client, email="smoke@example.invalid")
    provider = use(monkeypatch, FakeProvider())
    with app.app_context():
        assert mail.process_queue() == 1
        entry = db.session.query(EmailLog).one()
        assert entry.status == "skipped" and entry.attempts == 0
    assert provider.sent == []
    for address in ("a@example.com", "a@x.test", "a@mail.invalid", "a@localhost"):
        assert mail.reserved_address(address), address
    assert not mail.reserved_address("a@gmail.com")


# --------------------------------------------------------------------------- settings

def test_without_a_key_nothing_is_sent_and_admins_are_told(tmp_path):
    app = make_app(tmp_path, EMAIL_PROVIDER="brevo", EMAIL_API_KEY="", EMAIL_FROM="")
    client = app.test_client()
    submitted(client)
    with app.app_context():
        assert mail.setup_problem() == "EMAIL_API_KEY isn’t set, so no emails are being sent."
        assert mail.process_queue() == 0
        assert db.session.query(EmailLog).one().status == "queued"
    login(client)
    page = client.get("/admin/sessions").get_data(as_text=True)
    assert "Emails aren’t going out." in page and "1 email is waiting." in page

    app.config.update(EMAIL_API_KEY="xkeysib-test", EMAIL_FROM="not an address")
    with app.app_context():
        assert "EMAIL_FROM" in mail.setup_problem()
    app.config.update(EMAIL_FROM="results@college.example.org")
    with app.app_context():
        assert mail.setup_problem() is None
        assert isinstance(mail.get_provider(), BrevoProvider)
    app.config.update(EMAIL_PROVIDER="carrier-pigeon")
    with app.app_context():
        assert "brevo, resend or console" in mail.setup_problem()


def test_mailjet_needs_its_secret_too(tmp_path):
    app = make_app(tmp_path, EMAIL_PROVIDER="mailjet", EMAIL_API_KEY="mj-key",
                   EMAIL_API_SECRET="", EMAIL_FROM="results@college.example.org")
    submitted(app.test_client())
    with app.app_context():
        assert mail.setup_problem().startswith("EMAIL_API_SECRET isn’t set.")
        assert mail.get_provider() is None and mail.process_queue() == 0
        assert db.session.query(EmailLog).one().status == "queued"
        app.config["EMAIL_API_SECRET"] = "mj-secret"
        assert mail.setup_problem() is None
        provider = mail.get_provider()
        assert isinstance(provider, MailjetProvider) and provider.api_secret == "mj-secret"
        app.config.update(EMAIL_PROVIDER="brevo", EMAIL_API_SECRET="")  # the others don't
        assert mail.setup_problem() is None


def test_production_defaults_to_brevo_and_development_to_the_console(monkeypatch):
    from intelliproctor.config import build_config

    assert build_config({"APP_ENV": "production"})["EMAIL_PROVIDER"] == "brevo"
    assert build_config({})["EMAIL_PROVIDER"] == "console"
    assert build_config({"EMAIL_PROVIDER": " Resend "})["EMAIL_PROVIDER"] == "resend"
    assert build_config({"EMAIL_API_SECRET": " s "})["EMAIL_API_SECRET"] == "s"


# --------------------------------------------------------------------------- providers

class Response:
    def __init__(self, status, body=None, headers=None):
        self.status_code, self._body, self.headers = status, body or {}, headers or {}
        self.text = str(body)

    def json(self):
        return self._body


def capture(monkeypatch, response):
    calls = []

    def post(url, headers=None, json=None, auth=None, timeout=None):
        calls.append({"url": url, "headers": headers, "json": json, "auth": auth,
                      "timeout": timeout})
        answer = response.pop(0) if isinstance(response, list) else response
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(mail.requests, "post", post)
    return calls


MESSAGE = Message(to="asha@gmail.com", to_name="Asha Rao", subject="Your result: Drive",
                  html="<p>Hi</p>", text="Hi", kind="result", ref="intelliproctor-email-7")


def test_brevo_gets_the_email_as_json(monkeypatch):
    calls = capture(monkeypatch, Response(201, {"messageId": "<abc@smtp-relay>"}))
    provider = BrevoProvider("xkeysib-secret", "results@college.example.org", "Campus Hiring")
    assert provider.send(MESSAGE) == "<abc@smtp-relay>"
    [call] = calls
    assert call["url"] == "https://api.brevo.com/v3/smtp/email"
    assert call["headers"]["api-key"] == "xkeysib-secret" and call["timeout"] == 15
    assert call["json"] == {
        "sender": {"email": "results@college.example.org", "name": "Campus Hiring"},
        "to": [{"email": "asha@gmail.com", "name": "Asha Rao"}],
        "subject": "Your result: Drive", "htmlContent": "<p>Hi</p>", "textContent": "Hi",
        "tags": ["intelliproctor-result"]}


def test_resend_gets_the_email_as_json(monkeypatch):
    calls = capture(monkeypatch, Response(200, {"id": "re_123"}))
    provider = ResendProvider("re_secret", "results@college.example.org", 'Campus "Hiring"')
    assert provider.send(MESSAGE) == "re_123"
    [call] = calls
    assert call["url"] == "https://api.resend.com/emails"
    assert call["headers"] == {"Authorization": "Bearer re_secret",
                               "Idempotency-Key": "intelliproctor-email-7"}
    assert call["json"]["from"] == "\"Campus 'Hiring'\" <results@college.example.org>"
    assert call["json"]["to"] == ["asha@gmail.com"] and call["json"]["text"] == "Hi"


@pytest.mark.parametrize(("response", "permanent", "retry_after"), [
    (Response(429, {"message": "Too many"}, {"Retry-After": "7"}), False, 7.0),
    (Response(429, {}, {"x-sib-ratelimit-reset": "90"}), False, 90.0),
    (Response(503, {"message": "Maintenance"}), False, None),
    (Response(401, {"message": "Key not found"}), False, None),
    (Response(400, {"message": "Invalid email address"}), True, None),
    (requests.ConnectionError("no route"), False, None),
])
def test_provider_errors_say_whether_to_try_again(monkeypatch, response, permanent, retry_after):
    capture(monkeypatch, response)
    with pytest.raises(SendError) as caught:
        BrevoProvider("xkeysib-secret", "a@college.example.org", "X").send(MESSAGE)
    assert caught.value.permanent is permanent and caught.value.retry_after == retry_after
    assert "xkeysib-secret" not in str(caught.value)


# --------------------------------------------------------------------------- Mailjet

def mailjet():
    return MailjetProvider("mj-key", "mj-secret", "results@college.example.org", "Campus Hiring")


def mailjet_sent(message_id=1234567890987654400):
    return Response(200, {"Messages": [{"Status": "success", "CustomID": "x", "To": [
        {"Email": "asha@gmail.com", "MessageUUID": "5f3c", "MessageID": message_id,
         "MessageHref": f"https://api.mailjet.com/v3/message/{message_id}"}]}]})


def mailjet_refused(status, inner, message="Not allowed.", code="send-0008"):
    return Response(status, {"Messages": [{"Status": "error", "Errors": [
        {"ErrorIdentifier": "f987", "ErrorCode": code, "StatusCode": inner,
         "ErrorMessage": message, "ErrorRelatedTo": ["From"]}]}]})


def test_mailjet_gets_the_email_as_json(monkeypatch):
    calls = capture(monkeypatch, mailjet_sent())
    assert mailjet().send(MESSAGE) == "1234567890987654400"
    [call] = calls
    assert call["url"] == "https://api.mailjet.com/v3.1/send" and call["timeout"] == 15
    assert call["auth"] == ("mj-key", "mj-secret")  # basic auth: never in the body or the URL
    assert call["json"] == {"Messages": [{
        "From": {"Email": "results@college.example.org", "Name": "Campus Hiring"},
        "To": [{"Email": "asha@gmail.com", "Name": "Asha Rao"}],
        "Subject": "Your result: Drive", "HTMLPart": "<p>Hi</p>", "TextPart": "Hi",
        "CustomID": "intelliproctor-email-7"}]}


@pytest.mark.parametrize(("response", "permanent", "retry_after", "said"), [
    # The email itself is wrong: trying again can't help.
    (mailjet_refused(400, 400, "Invalid email.", "mj-0013"), True, None,
     "(400): Invalid email. (mj-0013)"),
    (mailjet_refused(200, 400, "Invalid email.", "mj-0013"), True, None, "(400)"),
    (Response(400, {"ErrorCode": "mj-0002", "ErrorMessage": "Malformed JSON.",
                    "StatusCode": 400}), True, None, "Malformed JSON. (mj-0002)"),
    (Response(400, {"Messages": [{"Status": "error"}]}), True, None, "(400)"),
    # An admin can fix the key or the sender, whichever code the call as a whole has.
    (mailjet_refused(400, 403), False, None, "403: Not allowed. (send-0008)"),
    (Response(401, {"ErrorCode": "mj-0015", "ErrorMessage": "Wrong credentials.",
                    "StatusCode": 401}), False, None, "401: Wrong credentials. (mj-0015)"),
    # Mailjet is down or busy.
    (Response(500, {"ErrorMessage": "Internal error", "ErrorIdentifier": "06df"}), False, None,
     "500: Internal error"),
    (mailjet_refused(503, 400), False, None, "503"),
    (Response(429, {}), False, 60.0, "rate limit"),
    (requests.Timeout("slow"), False, None, "Timeout"),
])
def test_mailjet_errors_say_whether_to_try_again(monkeypatch, response, permanent, retry_after,
                                                 said):
    capture(monkeypatch, response)
    with pytest.raises(SendError) as caught:
        mailjet().send(MESSAGE)
    assert caught.value.permanent is permanent and caught.value.retry_after == retry_after
    assert said in str(caught.value)
    assert "mj-key" not in str(caught.value) and "mj-secret" not in str(caught.value)


def test_an_accepted_email_is_not_sent_twice_because_the_answer_is_odd(monkeypatch):
    class Unreadable(Response):
        def json(self):
            raise ValueError("not JSON")

    for response in (Unreadable(200), Response(200, {"Messages": []}), Response(200, [])):
        capture(monkeypatch, response)
        assert mailjet().send(MESSAGE) == ""


@pytest.fixture
def mailjet_app(tmp_path):
    return make_app(tmp_path, EMAIL_PROVIDER="mailjet", EMAIL_API_KEY="mj-key",
                    EMAIL_API_SECRET="mj-secret", EMAIL_FROM="results@college.example.org")


def test_mailjet_goes_through_the_same_queue_and_retries(mailjet_app, monkeypatch):
    calls = capture(monkeypatch, [Response(503, {"ErrorMessage": "Down"}), mailjet_sent(42)])
    submitted(mailjet_app.test_client())
    with mailjet_app.app_context():
        entry, now = db.session.query(EmailLog).one(), utcnow()
        assert mail.process_queue(now) == 1
        db.session.refresh(entry)
        assert (entry.status, entry.attempts, entry.provider) == ("queued", 1, "mailjet")
        assert entry.next_attempt_at == now + timedelta(minutes=1) and "503" in entry.error
        assert mail.process_queue(now) == 0  # not before its time
        assert mail.process_queue(now + timedelta(minutes=1)) == 1
        db.session.refresh(entry)
        assert (entry.status, entry.attempts, entry.error) == ("sent", 2, None)
        assert entry.provider_message_id == "42"
    refs = [c["json"]["Messages"][0]["CustomID"] for c in calls]
    assert len(refs) == 2 and refs[0] == refs[1]  # the same email, tried again


def test_an_email_mailjet_refused_can_be_sent_again_by_an_admin(mailjet_app, monkeypatch):
    capture(monkeypatch, [mailjet_refused(400, 400, "Invalid email.", "mj-0013"),
                          mailjet_sent(43)])
    client = mailjet_app.test_client()
    submitted(client)
    with mailjet_app.app_context():
        assert mail.process_queue() == 1
        entry = db.session.query(EmailLog).one()
        assert (entry.status, entry.attempts) == ("failed", 1) and "mj-0013" in entry.error
        first = entry.id
    login(client)
    client.csrf = csrf_from(client.get("/admin/sessions").get_data(as_text=True))
    resp = admin_json(client, "POST", f"/admin/api/emails/{first}/resend")
    assert resp.status_code == 200, resp.get_json()
    with mailjet_app.app_context():
        assert mail.process_queue() == 1
        again = db.session.query(EmailLog).order_by(EmailLog.id.desc()).first()
        assert (again.id != first, again.status, again.provider) == (True, "sent", "mailjet")
        assert again.created_by == ADMIN_EMAIL and again.provider_message_id == "43"


# --------------------------------------------------------------------------- the preview

def test_admins_can_preview_every_email(app, client):
    assert client.get("/admin/emails").status_code == 302
    assert client.get("/admin/emails/samples/receipt.html").status_code == 302
    login(client)
    page = client.get("/admin/emails?sample=correction").get_data(as_text=True)
    assert "Correction to your result: Campus Drive, December" in page
    assert "An earlier email about Campus Drive, December said you were not shortlisted." in page
    for sample in ("receipt", "result-shortlisted", "result-not-shortlisted", "correction"):
        resp = client.get(f"/admin/emails/samples/{sample}.html")
        assert resp.status_code == 200
        csp = resp.headers["Content-Security-Policy"]
        assert "style-src 'unsafe-inline'" in csp and "script-src" not in csp
        assert "default-src 'none'" in csp and resp.headers["X-Frame-Options"] == "SAMEORIGIN"
    dark = client.get("/admin/emails/samples/receipt.html?dark=1").get_data(as_text=True)
    assert "@media all" in dark and "prefers-color-scheme: dark" not in dark
    light = client.get("/admin/emails/samples/receipt.html").get_data(as_text=True)
    assert "@media not all" in light and "prefers-color-scheme: dark" not in light
    assert client.get("/admin/emails/samples/nope.html").status_code == 404
    # The admin pages themselves keep their strict policy.
    assert "unsafe-inline" not in client.get("/admin/emails").headers["Content-Security-Policy"]
    assert ADMIN_EMAIL in page


def test_result_emails_say_only_marks_and_shortlisting(app):
    with app.test_request_context():
        for sample, (kind, data) in email_content.SAMPLES.items():
            subject, html, text = email_content.render(kind, data)
            for part in (html, text):
                low = part.lower()
                for word in ("integrity", "flag", "verdict", "snapshot", "identity", "score",
                             "proctor"):
                    assert word not in low.replace("intelliproctor", ""), (sample, word)
        _, html, text = email_content.render(*email_content.SAMPLES["result-shortlisted"])
        assert "Shortlisted for the next round" in text and "31 of 40 marks (77.5%)" in text
        assert "- Frontend: 17 of 20 (85%)" in text
        _, html, text = email_content.render(*email_content.SAMPLES["result-not-shortlisted"])
        assert "Not shortlisted this time" in html and "Thank you for taking part." in text
