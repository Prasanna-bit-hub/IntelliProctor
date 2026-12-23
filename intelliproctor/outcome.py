"""Eligibility for the next round: the one place an outcome is decided.

The sessions list, the detail page, live updates, the CSV export and the PDF all read
:func:`session_outcome`, so they can never disagree.

Rules, checked in this order (the first that applies wins):

* **Not eligible**: failed the exam (below the track's pass mark, or below a section's
  cut-off), or the integrity verdict is FLAGGED, or the exam was ended automatically for low
  integrity.
* **Needs review**: passed, but the verdict is REVIEW, integrity is below the exam's
  ``eligibility_min_integrity``, the exam was locked, or something was recorded that a person
  should look at (``session.review_reasons``).
* **Eligible**: passed, integrity at or above the minimum, the verdict is CLEAN, and nothing
  waits for a person.

The verdict is the effective one, so a reviewer's verdict override feeds through. A reviewer
can also override the outcome itself, with a note; the calculated outcome is kept alongside.
Sessions that weren't marked (still live, or no answer key) have no outcome.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal

from .grading import format_marks

ELIGIBLE, NEEDS_REVIEW, NOT_ELIGIBLE = "eligible", "needs_review", "not_eligible"
OUTCOMES = (ELIGIBLE, NEEDS_REVIEW, NOT_ELIGIBLE)
LABELS = {ELIGIBLE: "Eligible", NEEDS_REVIEW: "Needs review", NOT_ELIGIBLE: "Not eligible"}
DEFAULT_MIN_INTEGRITY = 70
AUTO_ENDED = "auto_ended"


@dataclass(frozen=True)
class Outcome:
    value: str | None  # effective: the override when set, else the calculated outcome
    computed: str | None
    override: str | None
    reason: str  # why the calculated outcome is what it is, in a sentence

    @property
    def label(self) -> str:
        return LABELS.get(self.value, "Not decided")

    def to_dict(self) -> dict:
        return {"outcome": self.value, "computed_outcome": self.computed,
                "outcome_override": self.override, "outcome_reason": self.reason}


def _pct(value) -> str:
    return f"{format_marks(Decimal(str(value)))}%"


def compute_outcome(*, passed: bool | None, percent, pass_percent: int, integrity: int,
                    verdict: str, status: str, min_integrity: int, markable: bool = True,
                    missed_cutoffs: Sequence[Mapping] = (),
                    review_reasons: Sequence[str] = ()) -> tuple[str | None, str]:
    """(outcome, reason) for one session. ``passed`` is None while it isn't marked.
    ``missed_cutoffs``: the sections below their cut-off, as ``{"name", "percent",
    "cutoff_percent"}``. ``review_reasons``: why a person should look whatever the score, as
    clauses such as "the exam was locked once"."""
    if passed is None:
        if status == "live":
            return None, "The outcome is decided when the exam ends."
        if not markable:
            return None, "This session has no answer key, so it wasn't marked."
        return None, "This session hasn't been marked yet."

    blockers = []
    if status == AUTO_ENDED:
        blockers.append("the exam was ended automatically because integrity fell too low")
    if not passed:
        if Decimal(str(percent)) < pass_percent or not missed_cutoffs:
            blockers.append(f"scored {_pct(percent)}, below the pass mark of {pass_percent}%")
        for section in missed_cutoffs:
            blockers.append(f"scored {_pct(section['percent'])} in {section['name']}, below "
                            f"its cut-off of {section['cutoff_percent']}%")
    if verdict == "FLAGGED":
        blockers.append("the integrity verdict is Flagged")
    if blockers:
        text = ", and ".join(blockers)
        return NOT_ELIGIBLE, text[0].upper() + text[1:] + "."

    if verdict == "REVIEW":
        return NEEDS_REVIEW, (f"Passed with {_pct(percent)}, but the integrity verdict is "
                              "Review, so a person should decide.")
    if integrity < min_integrity:
        return NEEDS_REVIEW, (f"Passed with {_pct(percent)}, but integrity {integrity} is below "
                              f"the {min_integrity} this exam needs.")
    if review_reasons:
        return NEEDS_REVIEW, (f"Passed with {_pct(percent)}, but {' and '.join(review_reasons)}, "
                              "so a person should decide.")
    return ELIGIBLE, f"Passed with {_pct(percent)}, integrity {integrity}, verdict Clean."


def session_outcome(session) -> Outcome:
    """The outcome of an ExamSession, from its cached marks, score and verdict."""
    policy = session.policy or {}
    computed, reason = compute_outcome(
        passed=session.passed,
        percent=session.percent or 0,
        pass_percent=int(policy.get("pass_percent", 50)),
        integrity=session.integrity_score,
        verdict=session.final_verdict,
        status=session.status,
        min_integrity=int(policy.get("eligibility_min_integrity", DEFAULT_MIN_INTEGRITY)),
        markable=bool(session.paper),
        missed_cutoffs=[s for s in session.section_results or [] if not s.get("passed", True)],
        review_reasons=session.review_reasons or [],
    )
    override = session.outcome_override if session.outcome_override in OUTCOMES else None
    return Outcome(override or computed, computed, override, reason)
