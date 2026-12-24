"""Email to candidates: a queue in the database (``email_log``) that one background thread
sends through a provider's HTTP API.

* Providers: ``mailjet``, ``brevo`` (the default in production when none is set), ``resend``,
  and ``console`` (the default in development), which writes each email to EMAIL_OUTBOX_DIR as
  .html and .txt files.
* An email is queued in the same transaction as what caused it, so it's never sent for
  something that was rolled back, and never lost if the server restarts.
* A failed attempt is retried after 1, 5, 30 and 120 minutes, then the email is marked
  failed. A rate limit (429) waits as long as the provider asks and isn't counted as an
  attempt. An address the provider refuses fails at once.
* At most EMAIL_MAX_PER_MINUTE emails go out a minute.
* Addresses at reserved test domains (example.com, *.test, *.invalid…) are never handed to a
  real provider: the demo data and the smoke test use them.
* With no API key (and secret, for Mailjet) or sender set, nothing is sent: emails wait in the
  queue and the admin pages say why.
"""

from __future__ import annotations

import logging
import re
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path

import requests
from flask import Flask, current_app
from sqlalchemy import func, or_, select, update

from . import email_content
from .extensions import db
from .models import EmailLog, utcnow
from .validation import clean_email

log = logging.getLogger(__name__)

PROVIDERS = ("mailjet", "brevo", "resend", "console")
BACKOFF_MINUTES = (1, 5, 30, 120)
POLL_SECONDS = 20
SEND_TIMEOUT = 15
STUCK_AFTER = timedelta(minutes=10)  # a "sending" row this old was cut off mid-send
RESERVED_DOMAINS = ("example.com", "example.net", "example.org")
RESERVED_SUFFIXES = (".test", ".example", ".invalid", ".localhost")


@dataclass(frozen=True)
class Message:
    to: str
    to_name: str | None
    subject: str
    html: str
    text: str
    kind: str
    ref: str  # this email's own id, so a provider can drop a repeat


class SendError(Exception):
    def __init__(self, message: str, *, permanent: bool = False,
                 retry_after: float | None = None):
        super().__init__(message)
        self.permanent = permanent
        self.retry_after = retry_after  # set for a rate limit


# --------------------------------------------------------------------------- providers

class ConsoleProvider:
    """Writes each email to a folder instead of sending it."""

    name = "console"

    def __init__(self, outbox: str | Path):
        self.outbox = Path(outbox)

    def send(self, message: Message) -> str:
        self.outbox.mkdir(parents=True, exist_ok=True)
        stamp = utcnow().strftime("%Y%m%dT%H%M%S%f")
        to = re.sub(r"[^A-Za-z0-9@._-]", "_", message.to)[:80]
        base = f"{stamp}-{message.kind}-{to}"
        (self.outbox / f"{base}.html").write_text(message.html, encoding="utf-8")
        head = f"To: {message.to}\nSubject: {message.subject}\n\n"
        (self.outbox / f"{base}.txt").write_text(head + message.text, encoding="utf-8")
        return base


def _retry_after(resp) -> float:
    for header in ("Retry-After", "x-sib-ratelimit-reset", "ratelimit-reset"):
        try:
            return min(max(float(resp.headers.get(header, "")), 1.0), 3600.0)
        except ValueError:
            continue
    return 60.0


def _detail(resp) -> str:
    try:
        body = resp.json()
        text = body.get("message") or body.get("error") or body.get("code") or ""
    except ValueError:
        text = resp.text or ""
    return str(text)


def _call(url: str, *, payload: dict, headers: dict | None = None,
          auth: tuple[str, str] | None = None):
    try:
        return requests.post(url, headers=headers, json=payload, auth=auth, timeout=SEND_TIMEOUT)
    except requests.RequestException as exc:
        raise SendError(f"Couldn’t reach the email provider ({type(exc).__name__}).") from None


def _refusal(resp, code: int, detail: str) -> SendError:
    """What an answer of 300 or above means for this email: try again later, or give up."""
    if code == 429:
        return SendError("The email provider’s rate limit was reached.",
                         retry_after=_retry_after(resp))
    detail = " ".join(detail.split())[:300] or "no details"
    if code >= 500 or code in (401, 403, 408):
        # Down, or a key problem an admin can fix: worth trying again later.
        return SendError(f"The email provider answered {code}: {detail}")
    return SendError(f"The email provider refused this email ({code}): {detail}", permanent=True)


def _post(url: str, *, headers: dict, payload: dict):
    resp = _call(url, headers=headers, payload=payload)
    if resp.status_code >= 300:
        raise _refusal(resp, resp.status_code, _detail(resp))
    return resp


class BrevoProvider:
    name = "brevo"
    URL = "https://api.brevo.com/v3/smtp/email"

    def __init__(self, api_key: str, sender: str, sender_name: str):
        self.api_key, self.sender, self.sender_name = api_key, sender, sender_name

    def send(self, message: Message) -> str:
        to = {"email": message.to, **({"name": message.to_name} if message.to_name else {})}
        resp = _post(self.URL, headers={"api-key": self.api_key, "accept": "application/json"},
                     payload={"sender": {"email": self.sender, "name": self.sender_name},
                              "to": [to], "subject": message.subject,
                              "htmlContent": message.html, "textContent": message.text,
                              "tags": [f"intelliproctor-{message.kind}"]})
        return str(resp.json().get("messageId") or "")


class MailjetProvider:
    """Send API v3.1. A call can carry many emails and each gets its own answer, so a refused one
    has its own status code, inside ``Messages``, whatever the call's is."""

    name = "mailjet"
    URL = "https://api.mailjet.com/v3.1/send"

    def __init__(self, api_key: str, api_secret: str, sender: str, sender_name: str):
        self.api_key, self.api_secret = api_key, api_secret
        self.sender, self.sender_name = sender, sender_name

    def send(self, message: Message) -> str:
        to = {"Email": message.to, **({"Name": message.to_name} if message.to_name else {})}
        resp = _call(self.URL, auth=(self.api_key, self.api_secret), payload={"Messages": [{
            "From": {"Email": self.sender, "Name": self.sender_name}, "To": [to],
            "Subject": message.subject, "HTMLPart": message.html, "TextPart": message.text,
            "CustomID": message.ref}]})
        body, result = self._answer(resp)
        errors = [e for e in result.get("Errors") or [] if isinstance(e, dict)]
        code = resp.status_code
        if code != 429 and code < 500 and result.get("Status") == "error":
            code = next((e["StatusCode"] for e in errors if isinstance(e.get("StatusCode"), int)),
                        max(code, 400))
        if code >= 300:
            told = [f"{e.get('ErrorMessage') or 'no details'} ({e.get('ErrorCode') or 'no code'})"
                    for e in errors or [body] if e]
            raise _refusal(resp, code, "; ".join(told) or resp.text or "")
        sent = (result.get("To") or [{}])[0]
        return str(sent.get("MessageID") or sent.get("MessageUUID") or "")

    @staticmethod
    def _answer(resp) -> tuple[dict, dict]:
        """(the whole answer, the part about our one email), each {} when it can't be read."""
        try:
            body = resp.json()
        except ValueError:
            return {}, {}
        if not isinstance(body, dict):
            return {}, {}
        messages = body.get("Messages")
        first = messages[0] if isinstance(messages, list) and messages else None
        return body, first if isinstance(first, dict) else {}


class ResendProvider:
    name = "resend"
    URL = "https://api.resend.com/emails"

    def __init__(self, api_key: str, sender: str, sender_name: str):
        self.api_key, self.sender, self.sender_name = api_key, sender, sender_name

    def send(self, message: Message) -> str:
        name = self.sender_name.replace('"', "'")
        resp = _post(self.URL, headers={"Authorization": f"Bearer {self.api_key}",
                                        "Idempotency-Key": message.ref},
                     payload={"from": f'"{name}" <{self.sender}>', "to": [message.to],
                              "subject": message.subject, "html": message.html,
                              "text": message.text,
                              "tags": [{"name": "kind", "value": message.kind}]})
        return str(resp.json().get("id") or "")


def setup_problem(config=None) -> str | None:
    """Why emails can't go out with these settings, in a sentence; None when they can."""
    config = config or current_app.config
    provider = config["EMAIL_PROVIDER"]
    if provider not in PROVIDERS:
        return f"EMAIL_PROVIDER is “{provider}”. Set it to mailjet, brevo, resend or console."
    if provider == "console":
        return None
    if not config["EMAIL_API_KEY"]:
        return "EMAIL_API_KEY isn’t set, so no emails are being sent."
    if provider == "mailjet" and not config["EMAIL_API_SECRET"]:
        return ("EMAIL_API_SECRET isn’t set. Mailjet needs it as well as EMAIL_API_KEY, so no "
                "emails are being sent.")
    if not clean_email(config["EMAIL_FROM"]):
        return ("EMAIL_FROM isn’t set to the sender address you verified, so no emails are "
                "being sent.")
    return None


def get_provider(config=None):
    config = config or current_app.config
    if setup_problem(config):
        return None
    provider = config["EMAIL_PROVIDER"]
    if provider == "console":
        return ConsoleProvider(config["EMAIL_OUTBOX_DIR"])
    key, sender = config["EMAIL_API_KEY"], clean_email(config["EMAIL_FROM"])
    name = config["EMAIL_FROM_NAME"] or "IntelliProctor"
    if provider == "mailjet":
        return MailjetProvider(key, config["EMAIL_API_SECRET"], sender, name)
    return (BrevoProvider if provider == "brevo" else ResendProvider)(key, sender, name)


def reserved_address(address: str) -> bool:
    domain = address.rsplit("@", 1)[-1].lower().rstrip(".")
    return domain in RESERVED_DOMAINS or domain.endswith(RESERVED_SUFFIXES) or "." not in domain


# --------------------------------------------------------------------------- the queue

_wake = threading.Event()
_sent_times: deque[float] = deque()
_rate_lock = threading.Lock()


def wake() -> None:
    """Ask the sender to look at the queue now instead of at its next poll."""
    _wake.set()


def queue_email(session, kind: str, data: dict, *, by: str = "system") -> EmailLog | None:
    """Queue one email to the session's address. Commit (with whatever caused it) to send."""
    if not session.email or kind not in email_content.KINDS:
        return None
    entry = EmailLog(session_id=session.id, to_address=session.email, kind=kind,
                     status="queued", attempts=0, created_by=by, data=data)
    db.session.add(entry)
    session.emails.append(entry)
    wake()
    return entry


def queue_receipt(session) -> EmailLog | None:
    return queue_email(session, "receipt", email_content.receipt_data(session))


def build_message(entry: EmailLog) -> Message:
    subject, html, text = email_content.render(entry.kind, entry.data or {})
    return Message(to=entry.to_address, to_name=(entry.data or {}).get("name"), subject=subject,
                   html=html, text=text, kind=entry.kind, ref=f"intelliproctor-email-{entry.id}")


def _budget(limit: int, now: float) -> int:
    with _rate_lock:
        while _sent_times and now - _sent_times[0] >= 60:
            _sent_times.popleft()
        return max(0, limit - len(_sent_times))


def _count_sent(now: float) -> None:
    with _rate_lock:
        _sent_times.append(now)


def reset_rate_window() -> None:
    with _rate_lock:
        _sent_times.clear()


def send_entry(entry: EmailLog, provider, now: datetime) -> str:
    """One attempt at one email; updates the row (the caller commits). Returns what
    happened: "sent", "retry", "rate_limited", "failed" or "skipped"."""
    try:
        message = build_message(entry)
    except Exception:
        log.exception("email %s couldn’t be built", entry.id)
        entry.status, entry.next_attempt_at = "failed", None
        entry.error = "This email couldn’t be built."
        return "failed"
    if reserved_address(entry.to_address) and provider.name != "console":
        entry.status, entry.next_attempt_at = "skipped", None
        entry.error = "A reserved test address, so it wasn’t sent."
        return "skipped"
    entry.attempts = (entry.attempts or 0) + 1
    entry.provider = provider.name
    try:
        entry.provider_message_id = provider.send(message)[:255] or None
    except SendError as exc:
        entry.error = str(exc)[:500]
        log.warning("email %s (%s) not sent, attempt %s: %s", entry.id, entry.kind,
                    entry.attempts, entry.error)
        if exc.retry_after is not None:  # a rate limit isn't the email's fault
            entry.attempts -= 1
            entry.status = "queued"
            entry.next_attempt_at = now + timedelta(seconds=exc.retry_after)
            return "rate_limited"
        if exc.permanent or entry.attempts > len(BACKOFF_MINUTES):
            entry.status, entry.next_attempt_at = "failed", None
            return "failed"
        wait = timedelta(minutes=BACKOFF_MINUTES[entry.attempts - 1])
        entry.status, entry.next_attempt_at = "queued", now + wait
        return "retry"
    entry.status, entry.sent_at, entry.error, entry.next_attempt_at = "sent", now, None, None
    log.info("email %s (%s) sent with %s", entry.id, entry.kind, provider.name)
    return "sent"


def process_queue(now: datetime | None = None) -> int:
    """Send the emails that are due, within the rate limit. Returns how many were tried."""
    now = now or utcnow()
    # Rows a crash left half-sent go back in the queue.
    db.session.execute(update(EmailLog)
                       .where(EmailLog.status == "sending",
                              EmailLog.next_attempt_at < now - STUCK_AFTER)
                       .values(status="queued"))
    db.session.commit()
    provider = get_provider()
    if provider is None:
        return 0
    budget = _budget(current_app.config["EMAIL_MAX_PER_MINUTE"], time.monotonic())
    if not budget:
        return 0
    due = db.session.scalars(
        select(EmailLog.id)
        .where(EmailLog.status == "queued",
               or_(EmailLog.next_attempt_at.is_(None), EmailLog.next_attempt_at <= now))
        .order_by(EmailLog.next_attempt_at.is_not(None), EmailLog.id)
        .limit(budget)
    ).all()
    tried = 0
    for email_id in due:
        # Claim the row, so nothing else sends it at the same time.
        claimed = db.session.execute(
            update(EmailLog).where(EmailLog.id == email_id, EmailLog.status == "queued")
            .values(status="sending", next_attempt_at=now)
        ).rowcount
        db.session.commit()
        if not claimed:
            continue
        entry = db.session.get(EmailLog, email_id)
        result = send_entry(entry, provider, now)
        db.session.commit()
        tried += 1
        if result != "skipped":
            _count_sent(time.monotonic())
        if result == "rate_limited":
            break  # leave the rest for later
    return tried


def queue_counts() -> dict:
    rows = db.session.execute(
        select(EmailLog.status, func.count()).group_by(EmailLog.status)
    ).all()
    return {status: count for status, count in rows}


def admin_notice() -> str | None:
    """A line for the top of the admin pages when emails aren't going out."""
    config = current_app.config
    problem = setup_problem()
    if problem is None and config["EMAIL_PROVIDER"] == "console" and config["PRODUCTION"]:
        problem = ("EMAIL_PROVIDER is console, so emails are written to files on the server, "
                   "not sent.")
    if problem is None:
        return None
    waiting = queue_counts().get("queued", 0)
    if waiting:
        problem += f" {waiting} {'email is' if waiting == 1 else 'emails are'} waiting."
    return problem


# --------------------------------------------------------------------------- the thread

def _after_tick(app: Flask) -> None:
    """Other jobs that run on the sender's clock and may queue emails, registered in
    ``app.extensions["email_jobs"]``."""
    for job in app.extensions.get("email_jobs", []):
        job()


def start_sender(app: Flask) -> threading.Thread:
    """The one thread that sends email. Started from start_background_jobs() only."""

    def run():
        while True:
            _wake.wait(POLL_SECONDS)
            _wake.clear()
            time.sleep(0.5)  # let the request that queued it commit
            with app.app_context():
                try:
                    _after_tick(app)
                    process_queue()
                except Exception:
                    log.exception("email queue run failed")
                finally:
                    db.session.remove()

    thread = threading.Thread(target=run, name="email-sender", daemon=True)
    thread.start()
    wake()
    return thread
