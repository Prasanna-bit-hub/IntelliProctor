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
        "correct": 1, "partial": 0, "wrong": 0, "blank": 4, "sections": []}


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


# --------------------------------------------------------------------------- version 5

@dataclass
class M(Q):
    """A multiple-answer question: right options in correct_options."""
    kind: str = "multi"
    correct_options: list = field(default_factory=list)
    partial_marks: bool = False


def multi(qid, right_options, marks=Decimal(4), negative=Decimal(1), partial=False):
    return M(qid, correct_index=right_options[0], marks=marks, negative_marks=negative,
             correct_options=list(right_options), partial_marks=partial)


def test_multi_answer_is_all_or_nothing_by_default():
    q = multi("m", [0, 2])
    marks = lambda answer: grade([q], {"m": answer}, 0).questions[0]  # noqa: E731
    assert (marks([2, 0]).awarded, marks([2, 0]).status) == (Decimal(4), "correct")
    assert (marks([0]).awarded, marks([0]).status) == (Decimal(-1), "wrong")       # some only
    assert (marks([0, 1, 2]).awarded, marks([0, 1, 2]).status) == (Decimal(-1), "wrong")
    assert (marks([]).awarded, marks([]).status) == (Decimal(0), "blank")
    assert marks([0, 0, 2]).chosen == [0, 2]  # repeats don't count twice
    assert marks(2).status == "blank"          # a single index isn't a multi answer


def test_partial_marks_give_a_share_for_right_options_only():
    q = multi("m", [0, 1, 3], marks=Decimal(3), negative=Decimal("0.5"), partial=True)
    marks = lambda answer: grade([q], {"m": answer}, 0).questions[0]  # noqa: E731
    assert (marks([0, 1, 3]).awarded, marks([0, 1, 3]).status) == (Decimal(3), "correct")
    assert (marks([0, 3]).awarded, marks([0, 3]).status) == (Decimal(2), "partial")
    assert marks([1]).awarded == Decimal(1)
    assert (marks([0, 2]).awarded, marks([0, 2]).status) == (Decimal("-0.5"), "wrong")
    # A share that doesn't divide evenly is rounded half up to two decimals.
    q2 = multi("n", [0, 1, 2], marks=Decimal(2), partial=True)
    assert grade([q2], {"n": [0]}, 0).questions[0].awarded == Decimal("0.67")


def test_section_cutoffs_must_all_be_cleared_as_well_as_the_pass_mark():
    paper = [Q("a1", 0), Q("a2", 0), Q("r1", 0), Q("r2", 0), Q("r3", 0), Q("r4", 0)]
    sections = [{"id": 1, "name": "Aptitude", "cutoff_percent": 60, "question_ids": ["a1", "a2"]},
                {"id": 2, "name": "Role", "cutoff_percent": None,
                 "question_ids": ["r1", "r2", "r3", "r4"]}]
    # 5 of 6 overall, but only half of Aptitude: above the pass mark, below the cut-off.
    result = grade(paper, {"a1": 0, "a2": 1, "r1": 0, "r2": 0, "r3": 0, "r4": 0}, 50, sections)
    assert result.percent == Decimal("83.3") and not result.passed
    assert [(s.name, s.percent, s.passed) for s in result.sections] == [
        ("Aptitude", Decimal("50.0"), False), ("Role", Decimal("100.0"), True)]
    assert [s.name for s in result.missed_cutoffs] == ["Aptitude"]
    result = grade(paper, {q.id: 0 for q in paper}, 50, sections)
    assert result.passed and not result.missed_cutoffs
    # A section's total is floored at 0 on its own.
    negative = [Q("a1", 0, negative_marks=Decimal(1)), Q("r1", 0)]
    result = grade(negative, {"a1": 1, "r1": 0}, 0, [
        {"id": 1, "name": "A", "cutoff_percent": None, "question_ids": ["a1"]},
        {"id": 2, "name": "R", "cutoff_percent": None, "question_ids": ["r1"]}])
    assert [s.awarded for s in result.sections] == [0, 1] and result.awarded == 0
