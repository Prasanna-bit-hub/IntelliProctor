import copy
from dataclasses import dataclass
from decimal import Decimal

import pytest

from intelliproctor.rules import RulesError, load_rules, validate_rules
from intelliproctor.scoring import compute_score, event_penalty, verdict_for


@dataclass
class E:
    type: str
    duration_ms: int


def test_no_events_is_a_clean_100():
    result = compute_score([])
    assert result.score == 100
    assert result.verdict == "CLEAN"
    assert result.breakdown == []


def test_penalty_is_weight_times_duration():
    # high = 1.5 points/s -> 8 s without a face costs 12
    result = compute_score([E("no_face", 8000)])
    assert result.score == 88
    assert result.breakdown[0].penalty == Decimal("12.0")
    assert result.breakdown[0].explanation == "−12: No face visible, 8 s total"


def test_min_seconds_floor_applies_to_short_events():
    # tab_hidden has min_seconds=3 -> a 0.5 s blip still costs 3 x 1.5
    assert event_penalty("tab_hidden", 500) == Decimal("4.5")


def test_penalty_is_capped_per_event():
    assert event_penalty("no_face", 600_000) == Decimal("20")
    assert event_penalty("context_menu", 60_000) == Decimal("1")


def test_events_of_one_type_are_aggregated():
    result = compute_score([E("gaze_away", 3000), E("gaze_away", 5000)])
    item = result.breakdown[0]
    assert (item.count, item.total_ms, item.penalty) == (2, 8000, Decimal("4.0"))
    assert item.explanation == "−4: Looking away from screen, 8 s total (2 times)"


def test_unknown_types_are_ignored():
    assert compute_score([E("made_up", 99_000)]).score == 100


def test_score_never_goes_below_zero():
    result = compute_score([E("no_face", 60_000)] * 10)
    assert result.score == 0
    assert result.verdict == "FLAGGED"


def test_rounding_is_half_up():
    # 98.5 is the telling case: banker's rounding (Python's round) would give 98.
    assert compute_score([E("head_turned", 10_000), E("gaze_away", 11_000)]).score == 90
    assert compute_score([E("talking", 2000)]).score == 100  # 0.5 -> 99.5 -> 100
    assert compute_score([E("talking", 6000)]).score == 99  # 1.5 -> 98.5 -> 99


def test_breakdown_sorted_by_penalty():
    result = compute_score([E("talking", 2000), E("no_face", 4000), E("gaze_away", 4000)])
    assert [b.type for b in result.breakdown] == ["no_face", "gaze_away", "talking"]


@pytest.mark.parametrize("score,verdict", [(100, "CLEAN"), (90, "CLEAN"), (89, "REVIEW"),
                                           (70, "REVIEW"), (69, "FLAGGED"), (0, "FLAGGED")])
def test_verdict_thresholds(score, verdict):
    assert verdict_for(score) == verdict


def test_override_changes_verdict_not_score():
    result = compute_score([E("no_face", 8000)], override="FLAGGED")
    assert (result.score, result.computed_verdict, result.verdict) == (88, "REVIEW", "FLAGGED")


def test_to_dict_is_json_friendly():
    data = compute_score([E("no_face", 8000)]).to_dict()
    assert data["score"] == 88
    assert data["breakdown"][0]["penalty"] == 12.0


def test_shipped_rules_are_valid():
    rules = load_rules()
    assert validate_rules(rules) is rules
    assert {"no_face", "gaze_away", "head_turned", "talking", "speech_audio",
            "phone_detected", "tab_hidden"} <= set(rules["rules"])


@pytest.mark.parametrize("mutate", [
    lambda r: r.pop("rules"),
    lambda r: r["rules"]["no_face"].update(severity="critical"),
    lambda r: r["rules"]["no_face"].pop("persist_ms"),
    lambda r: r["rules"]["no_face"].update(cooldown_ms=-1),
    lambda r: r["rules"]["no_face"].update(snapshot="yes"),
    lambda r: r["scoring"]["verdict"].update(review_min=95),
    lambda r: r["identity"]["id_card"].update(max_glare=2),
    lambda r: r["identity"]["id_card"].update(face_score="high"),
    lambda r: r["identity"]["id_card"].update(max_tries=True),
    lambda r: r["identity"]["id_card"].update(ocr=True),
    lambda r: r["identity"].update(id_card=[]),
])
def test_invalid_rules_are_rejected(mutate):
    rules = copy.deepcopy(load_rules())
    mutate(rules)
    with pytest.raises(RulesError):
        validate_rules(rules)
