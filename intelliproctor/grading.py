"""Marking: the one and only place marks, percent and pass/fail are computed.

The admin pages, the CSV export, the PDF and the result emails all read the output of
:func:`grade`, so they can never disagree.

Per question:

* **single** answer: the right option earns ``marks``, a wrong one loses ``negative_marks``.
* **multi** answer: choosing exactly the right options earns ``marks``. With
  ``partial_marks`` on, choosing only right options (some of them) earns that share of the
  marks, rounded half up to two decimals. Any wrong option chosen loses ``negative_marks``.
* No answer scores 0.

Totals are floored at 0, overall and per section. Percent = total / available x 100,
rounded half up to one decimal place. The candidate passes when the overall percent reaches
the track's pass percent **and** every section with a cut-off reaches it. Decimal arithmetic
keeps rounding identical everywhere.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Protocol

TENTH = Decimal("0.1")
HUNDREDTH = Decimal("0.01")


class QuestionLike(Protocol):
    id: str
    text: str
    options: list
    correct_index: int
    marks: Decimal
    negative_marks: Decimal
    # Optional (version 5): kind ("single" | "multi"), correct_options, partial_marks.


@dataclass
class QuestionMark:
    number: int
    id: str
    text: str
    options: list[str]
    chosen: int | list[int] | None
    correct: int | list[int]
    marks: Decimal
    negative_marks: Decimal
    awarded: Decimal
    kind: str = "single"
    section: object = None

    @property
    def status(self) -> str:
        if self.chosen is None:
            return "blank"
        if self.kind == "multi":
            if self.chosen == self.correct:
                return "correct"
            return "partial" if self.awarded > 0 else "wrong"
        return "correct" if self.chosen == self.correct else "wrong"

    def to_dict(self) -> dict:
        return {
            "number": self.number,
            "id": self.id,
            "text": self.text,
            "options": self.options,
            "kind": self.kind,
            "chosen": self.chosen,
            "correct": self.correct,
            "status": self.status,
            "marks": float(self.marks),
            "negative_marks": float(self.negative_marks),
            "awarded": float(self.awarded),
            "section": self.section,
        }


@dataclass
class SectionMark:
    id: object
    name: str
    awarded: Decimal
    total: Decimal
    percent: Decimal
    cutoff_percent: int | None

    @property
    def passed(self) -> bool:
        return self.cutoff_percent is None or self.percent >= Decimal(self.cutoff_percent)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "name": self.name,
            "awarded": float(self.awarded),
            "total": float(self.total),
            "percent": float(self.percent),
            "cutoff_percent": self.cutoff_percent,
            "passed": self.passed,
        }


@dataclass
class GradeResult:
    awarded: Decimal
    total: Decimal
    percent: Decimal
    passed: bool
    pass_percent: int
    questions: list[QuestionMark]
    sections: list[SectionMark] = field(default_factory=list)

    def count(self, status: str) -> int:
        return sum(1 for q in self.questions if q.status == status)

    @property
    def missed_cutoffs(self) -> list[SectionMark]:
        return [s for s in self.sections if not s.passed]

    def to_dict(self, with_questions: bool = True) -> dict:
        data = {
            "awarded": float(self.awarded),
            "total": float(self.total),
            "percent": float(self.percent),
            "passed": self.passed,
            "pass_percent": self.pass_percent,
            "correct": self.count("correct"),
            "partial": self.count("partial"),
            "wrong": self.count("wrong"),
            "blank": self.count("blank"),
            "sections": [s.to_dict() for s in self.sections],
        }
        if with_questions:
            data["questions"] = [q.to_dict() for q in self.questions]
        return data


def dec(value) -> Decimal:
    return Decimal(str(value if value is not None else 0))


def format_marks(value: Decimal | float) -> str:
    """2 -> "2", 2.5 -> "2.5", 2.25 -> "2.25"."""
    text = f"{Decimal(str(value)).quantize(HUNDREDTH, ROUND_HALF_UP)}"
    return text.rstrip("0").rstrip(".") if "." in text else text


def percent_of(awarded: Decimal, total: Decimal) -> Decimal:
    if total <= 0:
        return Decimal(0)
    return (awarded / total * 100).quantize(TENTH, ROUND_HALF_UP)


def chosen_index(value, option_count: int) -> int | None:
    """An answer is an option index; anything else (missing, out of range) is no answer."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 0 <= value < option_count else None


def chosen_set(value, option_count: int) -> list[int] | None:
    """A multi-answer answer is a list of option indexes. Sorted, without repeats; anything
    invalid in it is dropped, and an empty choice is no answer."""
    if not isinstance(value, list):
        return None
    picked = sorted({i for i in (chosen_index(v, option_count) for v in value) if i is not None})
    return picked or None


def correct_of(q: QuestionLike) -> int | list[int]:
    if getattr(q, "kind", "single") == "multi":
        return sorted({int(i) for i in (getattr(q, "correct_options", None) or [q.correct_index])})
    return q.correct_index


def mark_question(q: QuestionLike, answer) -> tuple[int | list[int] | None, Decimal]:
    """(what was chosen, marks awarded) for one question."""
    options = list(q.options or [])
    marks, negative = dec(q.marks), dec(q.negative_marks)
    if getattr(q, "kind", "single") != "multi":
        chosen = chosen_index(answer, len(options))
        if chosen is None:
            return None, Decimal(0)
        return chosen, marks if chosen == q.correct_index else -negative
    chosen = chosen_set(answer, len(options))
    if chosen is None:
        return None, Decimal(0)
    correct = set(correct_of(q))
    if set(chosen) == correct:
        return chosen, marks
    if getattr(q, "partial_marks", False) and set(chosen) <= correct:
        share = (marks * len(chosen) / len(correct)).quantize(HUNDREDTH, ROUND_HALF_UP)
        return chosen, share
    return chosen, -negative


def grade(
    questions: Sequence[QuestionLike],
    answers: Mapping[str, object] | None,
    pass_percent: int,
    sections: Sequence[Mapping] | None = None,
) -> GradeResult:
    """Mark ``questions`` (in the candidate's order) against ``answers``.

    ``answers`` maps a question id to an option index (single) or a list of them (multi).
    ``sections``, if given, are ``{"id", "name", "cutoff_percent", "question_ids"}`` in the
    order the candidate met them; each gets its own marks and its cut-off is checked.
    """
    answers = answers or {}
    section_of = {qid: s["id"] for s in (sections or []) for qid in s.get("question_ids", [])}
    marked: list[QuestionMark] = []
    for number, q in enumerate(questions, start=1):
        chosen, awarded = mark_question(q, answers.get(q.id))
        marked.append(QuestionMark(number, q.id, q.text, list(q.options or []), chosen,
                                   correct_of(q), dec(q.marks), dec(q.negative_marks), awarded,
                                   getattr(q, "kind", "single"), section_of.get(q.id)))

    section_marks = []
    for spec in sections or []:
        own = [m for m in marked if m.section == spec["id"]]
        total = sum((m.marks for m in own), Decimal(0))
        awarded = max(sum((m.awarded for m in own), Decimal(0)), Decimal(0))
        cutoff = spec.get("cutoff_percent")
        section_marks.append(SectionMark(spec["id"], spec.get("name") or "", awarded, total,
                                         percent_of(awarded, total),
                                         None if cutoff is None else int(cutoff)))

    total = sum((q.marks for q in marked), Decimal(0))
    awarded = max(sum((q.awarded for q in marked), Decimal(0)), Decimal(0))
    percent = percent_of(awarded, total)
    passed = (total > 0 and percent >= Decimal(pass_percent)
              and all(s.passed for s in section_marks))
    return GradeResult(awarded, total, percent, passed, int(pass_percent), marked, section_marks)
