"""Answer patterns worth a reviewer's look, worked out when the exam ends from the time each
question was on screen (question_clock.py):

* a hard question answered in less time than it takes to read it, plus a few seconds;
* answers at a steady pace, as if copied from somewhere: people normally spend very different
  times on different questions.

Neither costs points. Both hold a pass for review, because a quick guess or a well-prepared
candidate looks the same from here. The limits are in rules.json (``answers``) and aren't sent to
the candidate's page.
"""

from __future__ import annotations

from datetime import timedelta
from statistics import fmean, pstdev

from . import question_clock
from .grading import GradeResult
from .models import Event, ExamSession, Question, new_uuid
from .rules import answer_settings, rule_for

FAST, STEADY = "fast_hard_answer", "steady_rhythm"
HARD = ("hard", "expert")


def reading_seconds(question: Question, wpm: float) -> float:
    words = len(" ".join([question.text or "", *(question.options or [])]).split())
    return words * 60 / wpm


def steady_pace(times: list[float], settings: dict) -> dict | None:
    """{"answers", "average_s", "spread"} when enough answers took nearly the same time."""
    if len(times) < settings["rhythm_min"]:
        return None
    average = fmean(times)
    spread = pstdev(times) / average if average else 0
    if spread > settings["rhythm_spread"]:
        return None
    return {"answers": len(times), "average_s": round(average), "spread": round(spread, 2)}


def note(session: ExamSession, questions: list[Question], result: GradeResult | None) -> None:
    """Record the patterns as events. Safe to call again when a resumed exam ends once more."""
    if result is None or not session.question_log or session.started_at is None:
        return
    settings = answer_settings()
    marks = {q.id: q for q in result.questions}
    answered = []  # (question, its times), for the questions with an answer
    for question in questions:
        entry = question_clock.entry_of(session, question.id)
        if entry and entry.get("done") is not None and marks[question.id].status != "blank":
            answered.append((question, entry))

    fast = []
    for question, entry in answered:
        reading = reading_seconds(question, settings["read_wpm"])
        if question.difficulty in HARD and entry["done"] < settings["fast_base_s"] + reading:
            mark = marks[question.id]
            fast.append((entry, {"question": mark.number, "difficulty": question.difficulty,
                                 "seconds": round(entry["done"], 1), "reading_s": round(reading),
                                 "result": mark.status}))
    if len(fast) >= settings["fast_min"]:
        known = {e.meta.get("question") for e in session.events if e.type == FAST and e.meta}
        for entry, meta in fast:
            if meta["question"] not in known:
                _add(session, FAST, entry["opened_at"], entry["answered_at"], meta)

    pace = steady_pace([entry["done"] for _, entry in answered], settings)
    if pace and not any(e.type == STEADY for e in session.events):
        _add(session, STEADY, min(e["opened_at"] for _, e in answered),
             max(e["answered_at"] for _, e in answered), pace)


def _add(session: ExamSession, kind: str, begin: float, end: float, meta: dict) -> None:
    session.events.append(Event(
        id=new_uuid(), type=kind, severity=rule_for(kind)["severity"],
        started_at=session.started_at + timedelta(seconds=begin),
        duration_ms=int(max(end - begin, 0) * 1000), ongoing=False, meta=meta))
