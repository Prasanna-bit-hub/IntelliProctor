"""Questions one at a time. The paper says which questions there are; a question's text is sent
only when the candidate opens it, and only while its answer can still change. Opening one is
also what starts its own time limit, if its section sets one (``question_limit_s``), and what
measures how long each question was on screen.

``session.question_log`` holds::

    {"open": <question id on screen>, "since": <when it was opened>,
     "q": {<question id>: {"opened": <first opened>, "seconds": <time on screen before "since">,
                           "visits": n, "changes": n, "took": <time on screen by the first answer>,
                           "done": <and by the last change>, "opened_at": ..., "answered_at": ...}},
     "path": [[<when>, <question id>], ...]}

Times are in exam seconds: the time since the start, without the time the exam was stopped. A
locked or stopped exam therefore stops the question clocks too. Only ``opened_at``,
``answered_at`` and ``path`` are in ordinary seconds since the start, to place on a timeline.
"""

from __future__ import annotations

from bisect import bisect_right
from datetime import datetime, timedelta

from .models import ExamSession, iso, utcnow
from .section_clock import paper_section, section_deadline, unopened
from .services import answers_open, paused_time, session_deadline

# An answer chosen in the last second still has to travel here.
QUESTION_GRACE_S = 10
PATH_MAX = 2000


def exam_seconds(session: ExamSession, at: datetime) -> float:
    if session.started_at is None:
        return 0.0
    ran = at - session.started_at - paused_time(session, at)
    return round(max(ran.total_seconds(), 0.0), 1)


def _wall_seconds(session: ExamSession, at: datetime) -> float:
    return round(max((at - session.started_at).total_seconds(), 0.0), 1)


def limit_of(session: ExamSession, item: dict) -> int | None:
    """Seconds the candidate has for this question, or None."""
    section = paper_section(session, item.get("section"))
    return (section or {}).get("question_limit_s") or None


def _log(session: ExamSession) -> dict:
    return session.question_log or {"open": None, "since": 0, "q": {}}


def entry_of(session: ExamSession, question_id: str) -> dict | None:
    return _log(session)["q"].get(question_id)


def time_left(session: ExamSession, item: dict, at: datetime) -> float | None:
    """Seconds left on a question's own limit (negative once it's over). None: it has no limit,
    or it hasn't been opened yet."""
    limit, entry = limit_of(session, item), entry_of(session, item["id"])
    if limit is None or entry is None:
        return None
    return entry["opened"] + limit - exam_seconds(session, at)


def refusal(session: ExamSession, item: dict, at: datetime) -> str | None:
    """Why this question can't be shown now: "section_not_open", "section_closed",
    "question_closed" or "time_up". None if it can."""
    if item.get("section") in unopened(session):
        return "section_not_open"
    if not answers_open(session, at) or at > session_deadline(session, at):
        return "time_up"
    section = paper_section(session, item.get("section"))
    deadline = section_deadline(session, section, at) if section else None
    if deadline is not None and at > deadline:
        return "section_closed"
    left = time_left(session, item, at)
    return "question_closed" if left is not None and left <= 0 else None


def answer_refusal(session: ExamSession, item: dict, at: datetime) -> str | None:
    """Why an answer can't change because of the question's own limit, or None."""
    if limit_of(session, item) is None:
        return None
    left = time_left(session, item, at)
    if left is None:
        return "question_not_open"
    return "question_closed" if left < -QUESTION_GRACE_S else None


def open_question(session: ExamSession, item: dict, at: datetime) -> None:
    """The candidate is looking at this question now, and not at the one before."""
    log, now, qid = _log(session), exam_seconds(session, at), item["id"]
    if log["open"] == qid:
        return
    entries = dict(log["q"])
    before = entries.get(log["open"])
    if before is not None:
        entries[log["open"]] = {**before, "seconds": _seconds(log, log["open"], now)}
    wall = _wall_seconds(session, at)
    entry = entries.get(qid) or {"opened": now, "opened_at": wall, "seconds": 0, "visits": 0}
    entries[qid] = {**entry, "visits": entry["visits"] + 1}
    session.question_log = {"open": qid, "since": now, "q": entries,
                            "path": [*log.get("path", []), [wall, qid]][-PATH_MAX:]}


def note_answer(session: ExamSession, question_id: str, at: datetime) -> None:
    """When an answer was given or changed, and how long the question had been on screen."""
    log, now = _log(session), exam_seconds(session, at)
    entry = log["q"].get(question_id)
    if entry is None:
        return
    done = _seconds(log, question_id, now)
    session.question_log = {**log, "q": {**log["q"], question_id: {
        **entry, "took": entry.get("took", done), "done": done,
        "answered_at": _wall_seconds(session, at), "changes": entry.get("changes", 0) + 1}}}


def _seconds(log: dict, question_id: str | None, now: float) -> float:
    """How long a question has been on screen altogether."""
    entry = log["q"].get(question_id) or {}
    running = max(now - log["since"], 0) if log["open"] == question_id else 0
    return round(entry.get("seconds", 0) + running, 1)


def item_view(session: ExamSession, item: dict, at: datetime) -> dict:
    """A question's own clock, as the candidate's page shows it."""
    limit, left = limit_of(session, item), time_left(session, item, at)
    ends_at = None
    if left is not None:
        ends_at = (session.started_at + paused_time(session, at)
                   + timedelta(seconds=entry_of(session, item["id"])["opened"] + limit))
    return {"limit_s": limit, "ends_at": iso(ends_at), "closed": left is not None and left <= 0}


def times(session: ExamSession) -> dict[str, dict]:
    """{question id: how the candidate spent their time on it}, for reviewers."""
    log = _log(session)
    end = exam_seconds(session, session.ended_at) if session.ended_at else None
    return {qid: {"seconds": _seconds(log, qid, end) if end is not None else entry["seconds"],
                  "visits": entry["visits"], "changes": entry.get("changes", 0),
                  "took": entry.get("took"), "done": entry.get("done")}
            for qid, entry in log["q"].items()}


def _numbers(session: ExamSession) -> dict[str, int]:
    """{question id: its number on this candidate's paper}."""
    items = (session.paper or {}).get("questions", [])
    return {item["id"]: number for number, item in enumerate(items, start=1)}


def _stops(session: ExamSession, end: datetime) -> list[tuple[float, float]]:
    """When the exam was locked, or stopped until an emergency resume: no question was shown."""
    stops = [(lock.locked_at, lock.resumed_at or end) for lock in session.locks]
    for entry in session.log:
        stopped = (entry.data or {}).get("stopped_seconds") if entry.kind == "resumed" else None
        if stopped:
            stops.append((entry.at - timedelta(seconds=stopped), entry.at))
    return sorted((_wall_seconds(session, a), _wall_seconds(session, b)) for a, b in stops)


def path(session: ExamSession) -> list[dict]:
    """Which question was on screen when, for the timeline: [{"number", "at", "until"}] in
    milliseconds since the start. A question stays until the next one opens or the exam ends or
    stops; one that was open before a stop comes back after it."""
    steps, numbers = _log(session).get("path", []), _numbers(session)
    if not steps or session.started_at is None:
        return []
    now = session.ended_at or utcnow()
    until = [at for at, _ in steps[1:]] + [max(_wall_seconds(session, now), steps[-1][0])]
    stops, out = _stops(session, now), []
    for (at, qid), end in zip(steps, until, strict=True):
        parts = []
        for begin, back in stops:
            if begin < end and back > at:
                parts.append((at, begin))
                at = back
        for a, b in [*parts, (at, end)]:
            if b > a:
                out.append({"number": numbers.get(qid), "at": int(a * 1000),
                            "until": int(b * 1000)})
    return out


def number_at(session: ExamSession, when: datetime) -> int | None:
    """The number of the question that was on screen at that moment."""
    steps = _log(session).get("path", [])
    if not steps or session.started_at is None or when < session.started_at:
        return None
    i = bisect_right(steps, _wall_seconds(session, when), key=lambda step: step[0])
    return _numbers(session).get(steps[i - 1][1]) if i else None
