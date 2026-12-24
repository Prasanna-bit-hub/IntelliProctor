"""Integrity scoring: the one and only place a score or verdict is computed.

The admin dashboard, live Socket.IO updates, the session detail page and the PDF all
call :func:`compute_score`, so they can never disagree.

Penalty per event = points_per_second[severity] x max(duration_s, rule.min_seconds),
capped at rule.max_points. A forgiven brief exit costs grace.grace_penalty instead.
Score = base - sum(penalties), floored at 0, rounded half-up.
Decimal arithmetic keeps rounding identical everywhere. An event whose rule has
``flags_session`` (a confirmed identity mismatch) makes the computed verdict FLAGGED
whatever the score; a reviewer's override still wins.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal
from typing import Protocol

from .rules import grace_settings, load_rules

TENTH = Decimal("0.1")
BRIEF_EXIT = "brief_exit"  # what an exit that was forgiven becomes (exam_lock.py)


class EventLike(Protocol):
    type: str
    duration_ms: int


@dataclass
class TypeBreakdown:
    type: str
    label: str
    severity: str
    count: int = 0
    total_ms: int = 0
    penalty: Decimal = field(default_factory=Decimal)

    @property
    def explanation(self) -> str:
        # Some events cost nothing (a stranger trying the candidate's ID), so no minus sign.
        minus = "−" if self.penalty else ""
        lead = f"{minus}{format_points(self.penalty)}: {self.label}, "
        if not self.total_ms:  # instant events, such as a paste attempt
            return lead + ("once" if self.count == 1 else f"{self.count} times")
        times = "" if self.count == 1 else f" ({self.count} times)"
        return f"{lead}{format_seconds(self.total_ms)} total{times}"

    def to_dict(self) -> dict:
        return {
            "type": self.type,
            "label": self.label,
            "severity": self.severity,
            "count": self.count,
            "total_ms": self.total_ms,
            "penalty": float(self.penalty),
            "explanation": self.explanation,
        }


@dataclass
class ScoreResult:
    score: int
    computed_verdict: str
    verdict: str
    total_penalty: Decimal
    breakdown: list[TypeBreakdown]
    # Labels of the events that a person should look at whatever the score (needs_review).
    to_review: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "score": self.score,
            "verdict": self.verdict,
            "computed_verdict": self.computed_verdict,
            "total_penalty": float(self.total_penalty),
            "breakdown": [b.to_dict() for b in self.breakdown],
        }


def format_points(points: Decimal) -> str:
    text = f"{points.quantize(TENTH, ROUND_HALF_UP)}"
    return text[:-2] if text.endswith(".0") else text


def format_seconds(ms: int) -> str:
    return f"{format_points(Decimal(ms) / 1000)} s"


def event_penalty(event_type: str, duration_ms: int, rules: dict | None = None) -> Decimal:
    rules = rules or load_rules()
    rule = rules["rules"].get(event_type)
    if rule is None:
        return Decimal(0)
    if event_type == BRIEF_EXIT:  # one setting, whatever its length: rules.json, "grace"
        return Decimal(str(grace_settings(rules)["grace_penalty"])).quantize(TENTH, ROUND_HALF_UP)
    rate = Decimal(str(rules["scoring"]["points_per_second"][rule["severity"]]))
    seconds = max(Decimal(max(int(duration_ms or 0), 0)) / 1000, Decimal(str(rule["min_seconds"])))
    penalty = min(rate * seconds, Decimal(str(rule["max_points"])))
    return penalty.quantize(TENTH, ROUND_HALF_UP)


def verdict_for(score: int, rules: dict | None = None) -> str:
    thresholds = (rules or load_rules())["scoring"]["verdict"]
    if score >= thresholds["clean_min"]:
        return "CLEAN"
    if score >= thresholds["review_min"]:
        return "REVIEW"
    return "FLAGGED"


def compute_score(
    events: Iterable[EventLike], rules: dict | None = None, override: str | None = None
) -> ScoreResult:
    rules = rules or load_rules()
    by_type: dict[str, TypeBreakdown] = {}
    flagged = False
    to_review: list[str] = []
    for event in events:
        rule = rules["rules"].get(event.type)
        if rule is None:
            continue
        item = by_type.setdefault(
            event.type, TypeBreakdown(event.type, rule["label"], rule["severity"])
        )
        item.count += 1
        item.total_ms += max(int(event.duration_ms or 0), 0)
        item.penalty += event_penalty(event.type, event.duration_ms, rules)
        flagged = flagged or rule.get("flags_session", False)
        if rule.get("needs_review") and rule["label"] not in to_review:
            to_review.append(rule["label"])

    total = sum((b.penalty for b in by_type.values()), Decimal(0))
    base = Decimal(str(rules["scoring"]["base"]))
    score = int(max(base - total, Decimal(0)).quantize(Decimal(1), ROUND_HALF_UP))
    computed = "FLAGGED" if flagged else verdict_for(score, rules)
    breakdown = sorted(by_type.values(), key=lambda b: (-b.penalty, b.type))
    return ScoreResult(score, computed, override or computed, total, breakdown, to_review)
