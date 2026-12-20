from dataclasses import dataclass, field
from decimal import Decimal

import pytest

from intelliproctor.grading import format_marks, grade


@dataclass
class Q:
    id: str
    correct_index: int
    marks: Decimal = Decimal(1)
    negative_marks: Decimal = Decimal(0)
    text: str = "?"
    options: list = field(default_factory=lambda: ["a", "b", "c", "d"])


FIVE = [Q(f"q{i}", correct_index=i % 4) for i in range(5)]


def right(q):
    return q.correct_index


def wrong(q):
    return (q.correct_index + 1) % len(q.options)


def test_three_of_five_right_is_sixty_percent_and_a_pass():
    answers = {q.id: right(q) for q in FIVE[:3]} | {q.id: wrong(q) for q in FIVE[3:]}
    result = grade(FIVE, answers, pass_percent=50)
    assert (result.awarded, result.total, result.percent) == (3, 5, Decimal("60.0"))
    assert result.passed
    assert [q.status for q in result.questions] == ["correct"] * 3 + ["wrong"] * 2


def test_blank_scores_zero_and_unknown_or_invalid_answers_count_as_blank():
    answers = {"q0": right(FIVE[0]), "q1": 9, "q2": "A", "q3": True, "nope": 1}
    result = grade(FIVE, answers, pass_percent=50)
    assert result.awarded == 1
    assert [q.status for q in result.questions] == ["correct"] + ["blank"] * 4
    assert result.to_dict(with_questions=False) == {
        "awarded": 1.0, "total": 5.0, "percent": 20.0, "passed": False, "pass_percent": 50,
        "correct": 1, "wrong": 0, "blank": 4}


def test_negative_marks_are_taken_off_wrong_answers_only():
    paper = [Q("a", 0, Decimal(2), Decimal("0.5")), Q("b", 1, Decimal(2), Decimal("0.5")),
             Q("c", 2, Decimal(2), Decimal("0.5"))]
    result = grade(paper, {"a": 0, "b": 0}, pass_percent=30)  # right, wrong, blank
    assert [q.awarded for q in result.questions] == [Decimal(2), Decimal("-0.5"), Decimal(0)]
    assert result.awarded == Decimal("1.5") and result.total == 6
    assert result.percent == Decimal("25.0") and not result.passed


def test_total_never_goes_below_zero():
    paper = [Q("a", 0, Decimal(1), Decimal(1)), Q("b", 0, Decimal(1), Decimal(1))]
    result = grade(paper, {"a": 3, "b": 3}, pass_percent=0)
    assert result.awarded == 0 and result.percent == 0
    assert result.passed  # 0 % passes a 0 % pass mark


@pytest.mark.parametrize(("got", "passed"), [(2, False), (3, True)])
def test_pass_mark_is_inclusive(got, passed):
    paper = [Q(str(i), 0) for i in range(6)]
    answers = {str(i): 0 for i in range(got)}
    result = grade(paper, answers, pass_percent=50)
    assert result.passed is passed


def test_percent_rounds_half_up_to_one_decimal():
    paper = [Q(str(i), 0) for i in range(3)]
    assert grade(paper, {"0": 0}, 50).percent == Decimal("33.3")
    assert grade(paper, {"0": 0, "1": 0}, 50).percent == Decimal("66.7")
    paper = [Q("x", 0, Decimal("0.75")), Q("y", 0, Decimal(7))]
    assert grade(paper, {"x": 0}, 50).percent == Decimal("9.7")  # 9.677…


def test_an_empty_paper_never_passes():
    result = grade([], {}, pass_percent=0)
    assert result.total == 0 and not result.passed


def test_format_marks():
    assert [format_marks(v) for v in (2, 2.5, Decimal("0.25"), Decimal("3.10"))] == [
        "2", "2.5", "0.25", "3.1"]
