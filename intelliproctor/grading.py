"""Marking: the one and only place marks, percent and pass/fail are computed.

The admin pages, the CSV export, the PDF and the candidate's result screen all read the
output of :func:`grade`, so they can never disagree.

Per question: the right option earns ``marks``, a wrong one loses ``negative_marks``, no
answer scores 0. The total is floored at 0. Percent = total / available x 100, rounded half
up to one decimal place; the candidate passes when percent >= the exam's pass percent.
Decimal arithmetic keeps rounding identical everywhere.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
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


@dataclass
class QuestionMark:
    number: int
    id: str
    text: str
    options: list[str]
    chosen: int | None
    correct: int
    marks: Decimal
    negative_marks: Decimal
    awarded: Decimal

    @property
    def status(self) -> str:
        if self.chosen is None:
            return "blank"
        return "correct" if self.chosen == self.correct else "wrong"

    def to_dict(self) -> dict:
        return {
            "number": self.number,
            "id": self.id,
            "text": self.text,
            "options": self.options,
            "chosen": self.chosen,
            "correct": self.correct,
            "status": self.status,
            "marks": float(self.marks),
            "negative_marks": float(self.negative_marks),
            "awarded": float(self.awarded),
        }


@dataclass
class GradeResult:
    awarded: Decimal
    total: Decimal
    percent: Decimal
    passed: bool
    pass_percent: int
    questions: list[QuestionMark]

    def count(self, status: str) -> int:
        return sum(1 for q in self.questions if q.status == status)

    def to_dict(self, with_questions: bool = True) -> dict:
        data = {
            "awarded": float(self.awarded),
            "total": float(self.total),
            "percent": float(self.percent),
            "passed": self.passed,
            "pass_percent": self.pass_percent,
            "correct": self.count("correct"),
            "wrong": self.count("wrong"),
            "blank": self.count("blank"),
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


def grade(
    questions: Sequence[QuestionLike], answers: Mapping[str, object] | None, pass_percent: int
) -> GradeResult:
    """Mark ``questions`` (in the candidate's order) against ``answers`` ({id: index})."""
    answers = answers or {}
    marked: list[QuestionMark] = []
    for number, q in enumerate(questions, start=1):
        options = list(q.options or [])
        chosen = chosen_index(answers.get(q.id), len(options))
        marks, negative = dec(q.marks), dec(q.negative_marks)
        if chosen is None:
            awarded = Decimal(0)
        elif chosen == q.correct_index:
            awarded = marks
        else:
            awarded = -negative
        marked.append(QuestionMark(number, q.id, q.text, options, chosen, q.correct_index,
                                   marks, negative, awarded))

    total = sum((q.marks for q in marked), Decimal(0))
    awarded = max(sum((q.awarded for q in marked), Decimal(0)), Decimal(0))
    percent = percent_of(awarded, total)
    passed = total > 0 and percent >= Decimal(pass_percent)
    return GradeResult(awarded, total, percent, passed, int(pass_percent), marked)
