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
# Optional, for events only the server raises (the identity check): the browser never sends
# them, and one of them in a session makes its computed verdict FLAGGED.
OPTIONAL_FLAGS = ("server_only", "flags_session")
IDENTITY_DEFAULTS = {
    "check_interval_ms": 45000,
    "grace_ms": 15000,
    "max_yaw_deg": 25,
    "min_face_width": 0.12,
    "enroll_frames": 3,
    "liveness": {"blinks": 2, "turn_deg": 20, "timeout_ms": 30000, "max_attempts": 3,
                 "blink_closed": 0.5, "blink_open": 0.25},
}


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
    identity = data.get("identity", {})
    if not isinstance(identity, dict) or not isinstance(identity.get("liveness", {}), dict):
        raise RulesError("identity must be an object with a liveness object")
    return data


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
            "liveness": {**IDENTITY_DEFAULTS["liveness"], **given.get("liveness", {})}}
