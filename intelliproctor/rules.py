"""The single rule set shared by the browser engine and the server.

``rules.json`` is the only place thresholds, persistence windows, cooldowns and
scoring weights are defined. The server serves it at ``/api/rules`` and uses it to
derive severities and score sessions; the browser engine uses it to raise events.
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

RULES_PATH = Path(__file__).resolve().parent / "rules.json"
SEVERITIES = ("low", "medium", "high")
RULE_FIELDS = {
    "label": str,
    "severity": str,
    "persist_ms": int,
    "cooldown_ms": int,
    "min_seconds": (int, float),
    "max_points": (int, float),
    "snapshot": bool,
    "toast": str,
}
# Optional. server_only: the browser may never send it. flags_session: one of them makes the
# computed verdict FLAGGED. needs_review: one of them makes a pass Needs review, whatever the
# score. locks_exam: it locks the exam (exam_lock.py). forgivable: in a drive with grace, a brief
# exit for this reason can be forgiven.
OPTIONAL_FLAGS = ("server_only", "flags_session", "needs_review", "locks_exam", "forgivable")
# When the exam locks, how soon a page that has gone quiet is flagged, which looks away from the
# screen repeat, and which answers are worth a look: (default, lowest, highest) for each setting.
# The tolerances are shares of the width (0.05 = 5% narrower).
LOCK_SETTINGS = {
    "recheck_ms": (500, 0, 5000),           # blur and resize are checked again after this
    "screen_tolerance": (0.05, 0.01, 0.5),  # before the start: window against screen
    "shrink_tolerance": (0.05, 0.01, 0.5),  # during the exam: window against its start
    "poll_ms": (3000, 2000, 60000),         # how often a locked page asks for the decision
    "overlay_share": (0.1, 0.02, 1),        # how much of the page something added may cover
    "phone_score": (0.65, 0.3, 0.99),       # how sure the detector must be of a phone, and in
    "phone_frames": (4, 2, 60),             # how many frames in a row (two a second)
}
HEARTBEAT_SETTINGS = {"interval_ms": (15000, 3000, 60000), "flag_after_ms": (60000, 5000, 600000)}
GRACE_SETTINGS = {
    "grace_away_seconds": (8, 1, 120),  # back within this, on the server's clock
    "grace_per_session": (1, 0, 10),    # so many brief exits are forgiven
    "grace_penalty": (3, 0, 50),        # points one costs, instead of what the reason costs
}
OUTAGE_SETTINGS = {
    "outage_min_sessions": (5, 2, 1000),      # so many exams of one drive locked by a lost
    "outage_window_seconds": (60, 5, 3600),   # connection or a reload within this time
}
LOOK_SETTINGS = {
    "min_ms": (3000, 500, 30000),           # a look this long counts
    "repeats": (3, 2, 20),                  # so many at one spot
    "window_ms": (180000, 10000, 3600000),  # within this time
    "gaze_deg": (35, 10, 60),               # how far the eyes turn when the gaze reads 1
    "spot_deg": (15, 3, 45),                # looks closer together than this are at one spot
}
ANSWER_SETTINGS = {
    "fast_base_s": (5, 0, 120),       # a hard question takes the time to read it and this long
    "read_wpm": (300, 100, 1000),     # reading speed, in words a minute
    "fast_min": (2, 1, 50),           # so many hard questions answered faster are recorded
    "rhythm_min": (8, 4, 200),        # so many answers make a rhythm
    "rhythm_spread": (0.2, 0, 1),     # steady: standard deviation over average, at most
}
# For the server only: sending them would tell a candidate how to stay under them.
NOT_PUBLIC = ("answers", "ai_browsers", "grace", "outage")
IDENTITY_DEFAULTS = {
    "check_interval_ms": 45000,
    "grace_ms": 15000,
    "max_yaw_deg": 25,
    "min_face_width": 0.12,
    "enroll_frames": 3,
    "liveness": {"blinks": 2, "turn_deg": 20, "timeout_ms": 30000, "max_attempts": 3,
                 "blink_closed": 0.5, "blink_open": 0.25},
    # The ID document check's capture limits, which the browser applies before it sends a
    # photo. Measure them with scripts/identity_eval.py --id. The match bands aren't here:
    # they're server settings (ID_MATCH_THRESHOLD, ID_WEAK_THRESHOLD).
    "id_card": {"max_tries": 3, "guide_width": 0.6, "metric_width": 480, "min_sharpness": 100,
                "glare_level": 250, "max_glare": 0.015, "min_face_height": 0.18,
                "face_score": 0.7},
}
# (lowest, highest) for each id_card limit.
ID_CARD_RANGES = {"max_tries": (1, 10), "guide_width": (0.3, 0.95),
                  "metric_width": (160, 1280), "min_sharpness": (0, 10_000),
                  "glare_level": (128, 255), "max_glare": (0, 1), "min_face_height": (0, 1),
                  "face_score": (0.3, 0.99)}


class RulesError(ValueError):
    pass


def validate_rules(data: dict) -> dict:
    """Raise RulesError if the rule set is malformed; return it unchanged otherwise."""
    for key in ("version", "scoring", "calibration", "detection", "rules"):
        if key not in data:
            raise RulesError(f"missing top-level key: {key}")
    pps = data["scoring"].get("points_per_second", {})
    if set(pps) != set(SEVERITIES):
        raise RulesError("scoring.points_per_second must define low, medium and high")
    verdict = data["scoring"].get("verdict", {})
    if not 0 <= verdict.get("review_min", -1) <= verdict.get("clean_min", -1) <= 100:
        raise RulesError("scoring.verdict needs 0 <= review_min <= clean_min <= 100")
    if not data["rules"]:
        raise RulesError("no rules defined")
    for name, rule in data["rules"].items():
        for field, kind in RULE_FIELDS.items():
            if field not in rule:
                raise RulesError(f"rule {name}: missing {field}")
            if not isinstance(rule[field], kind) or (
                kind is not bool and isinstance(rule[field], bool)
            ):
                raise RulesError(f"rule {name}: {field} has the wrong type")
        if rule["severity"] not in SEVERITIES:
            raise RulesError(f"rule {name}: unknown severity {rule['severity']}")
        if rule["persist_ms"] < 0 or rule["cooldown_ms"] < 0:
            raise RulesError(f"rule {name}: windows must be >= 0")
        if rule["min_seconds"] < 0 or rule["max_points"] < 0:
            raise RulesError(f"rule {name}: min_seconds/max_points must be >= 0")
        for flag in OPTIONAL_FLAGS:
            if not isinstance(rule.get(flag, False), bool):
                raise RulesError(f"rule {name}: {flag} must be true or false")
        if rule.get("forgivable") and not rule.get("locks_exam"):
            raise RulesError(f"rule {name}: only a reason to lock can be forgivable")
    for name, known in (("lock", LOCK_SETTINGS), ("heartbeat", HEARTBEAT_SETTINGS),
                        ("looks", LOOK_SETTINGS), ("answers", ANSWER_SETTINGS),
                        ("grace", GRACE_SETTINGS), ("outage", OUTAGE_SETTINGS)):
        _check_settings(name, data.get(name, {}), known)
    browsers = data.get("ai_browsers", {})
    if not isinstance(browsers, dict) or not all(
            isinstance(words, list) and words
            and all(isinstance(w, str) and w and w == w.lower() for w in words)
            for words in browsers.values()):
        raise RulesError("ai_browsers must list lower-case words for each browser")
    beat = _with_defaults(data.get("heartbeat", {}), HEARTBEAT_SETTINGS)
    if beat["flag_after_ms"] < 2 * beat["interval_ms"]:
        raise RulesError("heartbeat.flag_after_ms must be at least two intervals")
    identity = data.get("identity", {})
    if not isinstance(identity, dict) or not isinstance(identity.get("liveness", {}), dict):
        raise RulesError("identity must be an object with a liveness object")
    id_card = identity.get("id_card", {})
    if not isinstance(id_card, dict):
        raise RulesError("identity.id_card must be an object")
    for key, value in id_card.items():
        if key not in ID_CARD_RANGES:
            raise RulesError(f"identity.id_card: unknown setting {key}")
        lo, hi = ID_CARD_RANGES[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not lo <= value <= hi:
            raise RulesError(f"identity.id_card.{key} must be a number from {lo} to {hi}")
    return data


def _check_settings(name: str, given, known: dict) -> None:
    if not isinstance(given, dict):
        raise RulesError(f"{name} must be an object")
    for key, value in given.items():
        if key not in known:
            raise RulesError(f"{name}: unknown setting {key}")
        _, lo, hi = known[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not lo <= value <= hi:
            raise RulesError(f"{name}.{key} must be a number from {lo} to {hi}")


def _with_defaults(given: dict, known: dict) -> dict:
    return {**{key: default for key, (default, _, _) in known.items()}, **given}


def heartbeat_settings(rules: dict | None = None) -> dict:
    return _with_defaults((rules or load_rules()).get("heartbeat", {}), HEARTBEAT_SETTINGS)


def answer_settings(rules: dict | None = None) -> dict:
    return _with_defaults((rules or load_rules()).get("answers", {}), ANSWER_SETTINGS)


def lock_settings(rules: dict | None = None) -> dict:
    return _with_defaults((rules or load_rules()).get("lock", {}), LOCK_SETTINGS)


def grace_settings(rules: dict | None = None) -> dict:
    return _with_defaults((rules or load_rules()).get("grace", {}), GRACE_SETTINGS)


def outage_settings(rules: dict | None = None) -> dict:
    return _with_defaults((rules or load_rules()).get("outage", {}), OUTAGE_SETTINGS)


def public_rules() -> dict:
    """The rule set as the candidate's page gets it."""
    return {key: value for key, value in load_rules().items() if key not in NOT_PUBLIC}


def lock_reasons(rules: dict | None = None) -> frozenset[str]:
    """The events that lock the exam."""
    return frozenset(name for name, rule in (rules or load_rules())["rules"].items()
                     if rule.get("locks_exam"))


@lru_cache(maxsize=1)
def load_rules() -> dict:
    with RULES_PATH.open(encoding="utf-8") as fh:
        return validate_rules(json.load(fh))


def rule_for(event_type: str, rules: dict | None = None) -> dict | None:
    return (rules or load_rules())["rules"].get(event_type)


def identity_settings(rules: dict | None = None) -> dict:
    """The identity check's timings and limits, with defaults for anything rules.json omits.
    The match threshold isn't here: it's a server setting the browser never sees."""
    given = (rules or load_rules()).get("identity", {})
    return {**IDENTITY_DEFAULTS, **given,
            "liveness": {**IDENTITY_DEFAULTS["liveness"], **given.get("liveness", {})},
            "id_card": {**IDENTITY_DEFAULTS["id_card"], **given.get("id_card", {})}}
