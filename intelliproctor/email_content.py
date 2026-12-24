"""What the emails to candidates say.

Each email's facts are taken from the session when it's queued and kept in
``email_log.data``, so the preview, the email that goes out and a later correction all read
the same facts. An email never carries integrity, flags, snapshots or identity results: only
the candidate's name, the drive and track, their marks, and whether they're shortlisted.
"""

from __future__ import annotations

from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flask import current_app

from .grading import format_marks
from .outcome import ELIGIBLE, NOT_ELIGIBLE, session_outcome

KINDS = ("receipt", "result", "correction")
# Inline on every text element: Outlook and Gmail drop inherited fonts in places. Email
# clients don't load the site's fonts, so each face falls back to one every client has:
# the condensed display face to Arial Narrow (then Arial, bold), the mono labels to Courier.
FONT = "font-family:Arial,Helvetica,sans-serif;"
DISPLAY = ("font-family:'Arial Narrow','Helvetica Neue',Arial,sans-serif;font-weight:700;"
           "text-transform:uppercase;letter-spacing:0.01em;")
MONO = ("font-family:'Courier New',Courier,monospace;text-transform:uppercase;"
        "letter-spacing:0.12em;")
SHORTLISTED = "Shortlisted for the next round"
NOT_SHORTLISTED = "Not shortlisted this time"


class NotReady(Exception):
    """The session can't have this email yet (not marked, or no decision)."""


def _zone(session) -> ZoneInfo:
    """The candidate's own time zone, as their browser reported it at check-in."""
    name = (session.client_info or {}).get("timezone")
    try:
        return ZoneInfo(name) if isinstance(name, str) and name else ZoneInfo("UTC")
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo("UTC")


def _local(dt: datetime | None, zone: ZoneInfo) -> datetime | None:
    return dt.replace(tzinfo=UTC).astimezone(zone) if dt else None


def format_date(dt: datetime) -> str:
    return f"{dt.day} {dt:%B %Y}"


def format_time(dt: datetime) -> str:
    return f"{dt.hour % 12 or 12}:{dt:%M} {'am' if dt.hour < 12 else 'pm'} {dt.tzname()}"


def _common(session) -> dict:
    zone = _zone(session)
    taken = _local(session.started_at or session.created_at, zone)
    return {
        "name": session.candidate_name,
        "drive": session.exam_name,
        "track": session.track_name,
        "date": format_date(taken) if taken else "",
    }


def receipt_data(session) -> dict:
    """Confirms the submit. No marks: those come with the result, after review."""
    submitted = _local(session.ended_at, _zone(session))
    questions = len((session.paper or {}).get("questions", []))
    answered = sum(1 for v in (session.answers or {}).values() if v not in (None, []))
    return {**_common(session),
            "submitted": f"{format_date(submitted)}, {format_time(submitted)}" if submitted else "",
            "answered": min(answered, questions), "questions": questions}


def result_data(session) -> dict:
    """The result: marks, marks per section, and shortlisted or not. Raises NotReady while
    the session isn't marked or a person still has to decide (Needs review)."""
    outcome = session_outcome(session).value
    if session.marks_awarded is None or outcome not in (ELIGIBLE, NOT_ELIGIBLE):
        raise NotReady(outcome or "not_marked")
    sections = [{"name": s["name"], "awarded": format_marks(s["awarded"]),
                 "total": format_marks(s["total"]), "percent": format_marks(s["percent"])}
                for s in session.section_results or []]
    return {**_common(session),
            "awarded": format_marks(session.marks_awarded),
            "total": format_marks(session.marks_total or 0),
            "percent": format_marks(session.percent or 0),
            # One section is the whole paper: listing it again says nothing new.
            "sections": sections if len(sections) > 1 else [],
            "shortlisted": outcome == ELIGIBLE}


def correction_data(session, previous: dict) -> dict:
    """A result that replaces one already sent, saying what changed."""
    return {**result_data(session), "was_shortlisted": bool(previous.get("shortlisted"))}


def subject(kind: str, data: dict) -> str:
    drive = " ".join(str(data.get("drive") or "your exam").split())  # no line breaks
    return {"receipt": f"We received your answers: {drive}",
            "result": f"Your result: {drive}",
            "correction": f"Correction to your result: {drive}"}[kind]


def privacy_url() -> str | None:
    """The privacy page's public address, for the footer. The sender runs outside a request, so
    it comes from APP_ORIGIN. None without one (locally): a wrong link is worse than none."""
    origin = current_app.config["APP_ORIGIN"]
    return f"{origin}/privacy" if origin else None


def render(kind: str, data: dict) -> tuple[str, str, str]:
    """(subject, html, text) for one email. Needs an app context."""
    if kind not in KINDS:
        raise ValueError(kind)
    context = {"kind": kind, "d": data, "subject": subject(kind, data), "font": FONT,
               "display": DISPLAY, "mono": MONO, "privacy_url": privacy_url(),
               "sender_name": current_app.config["EMAIL_FROM_NAME"] or "IntelliProctor",
               "SHORTLISTED": SHORTLISTED, "NOT_SHORTLISTED": NOT_SHORTLISTED}
    # Straight from the template environment: no page context processors (they need a
    # request, and the sender runs outside one).
    env = current_app.jinja_env
    html = env.get_template(f"email/{kind}.html").render(**context)
    text = env.get_template(f"email/{kind}.txt").render(**context).strip() + "\n"
    return context["subject"], html, text


# Shown on the admin preview page: made-up people, never a real session.
SAMPLES = {
    "receipt": ("receipt", {"name": "Asha Rao", "drive": "Campus Drive, December", "track":
                            "Frontend Developer", "date": "21 December 2026",
                            "submitted": "21 December 2026, 3:05 pm IST",
                            "answered": 38, "questions": 40}),
    "result-shortlisted": ("result", {
        "name": "Asha Rao", "drive": "Campus Drive, December", "track": "Frontend Developer",
        "date": "21 December 2026", "awarded": "31", "total": "40", "percent": "77.5",
        "sections": [{"name": "Aptitude", "awarded": "14", "total": "20", "percent": "70"},
                     {"name": "Frontend", "awarded": "17", "total": "20", "percent": "85"}],
        "shortlisted": True}),
    "result-not-shortlisted": ("result", {
        "name": "Asha Rao", "drive": "Campus Drive, December", "track": "Frontend Developer",
        "date": "21 December 2026", "awarded": "17", "total": "40", "percent": "42.5",
        "sections": [{"name": "Aptitude", "awarded": "9", "total": "20", "percent": "45"},
                     {"name": "Frontend", "awarded": "8", "total": "20", "percent": "40"}],
        "shortlisted": False}),
    "correction": ("correction", {
        "name": "Asha Rao", "drive": "Campus Drive, December", "track": "Frontend Developer",
        "date": "21 December 2026", "awarded": "31", "total": "40", "percent": "77.5",
        "sections": [], "shortlisted": True, "was_shortlisted": False}),
}
