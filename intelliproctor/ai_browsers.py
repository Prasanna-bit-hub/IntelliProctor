"""Does the candidate's browser say it's an AI browser? The names to look for are in rules.json
(``ai_browsers``). It's looked up once, at check-in, before the exam starts.

This is a signal for reviewers and never turns a candidate away. Most AI browsers are built on
Chrome and many say they are Chrome, so finding nothing here proves nothing.
"""

from __future__ import annotations

import re

from .models import Event, ExamSession, new_uuid, utcnow
from .rules import load_rules, rule_for

AI_BROWSER = "ai_browser"
HEADERS = ("User-Agent", "Sec-CH-UA", "Sec-CH-UA-Full-Version-List")


def named_in(*texts: str) -> str | None:
    """The first AI browser named in any of these, as a whole word."""
    text = " | ".join(t for t in texts if t).lower()
    for name, words in load_rules().get("ai_browsers", {}).items():
        if any(re.search(rf"(?<![a-z0-9]){re.escape(word)}(?![a-z0-9])", text) for word in words):
            return name
    return None


def note(session: ExamSession, headers) -> Event | None:
    """Record it on a session that has just checked in: what the browser's requests say, and
    what the page itself was told (``client_info``)."""
    info = session.client_info or {}
    brands = info.get("brands") if isinstance(info.get("brands"), list) else []
    name = named_in(*(headers.get(h, "") for h in HEADERS), str(info.get("user_agent") or ""),
                    *(str(b) for b in brands))
    if name is None:
        return None
    event = Event(id=new_uuid(), type=AI_BROWSER, severity=rule_for(AI_BROWSER)["severity"],
                  started_at=utcnow(), duration_ms=0, ongoing=False, meta={"browser": name})
    session.events.append(event)
    return event
