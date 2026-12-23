"""What an event's details say, in one plain sentence for reviewers. The session page, the live
updates and the PDF all use :func:`detail`, so they can't word it differently.

Most details were measured by the candidate's page, which can be tampered with: anything of the
wrong type is left out, and text is cut short.
"""

from __future__ import annotations

from .models import Event
from .rules import rule_for

SPOTS = {"left": "to their left", "right": "to their right", "up": "above the screen",
         "down": "below the screen", "down_left": "down and to their left",
         "down_right": "down and to their right", "up_left": "up and to their left",
         "up_right": "up and to their right"}
RESULTS = {"correct": "right", "partial": "partly right", "wrong": "wrong"}
CLIPBOARD = {"copy": "Copy", "cut": "Cut", "paste": "Paste", "print": "Print"}


def _number(meta: dict, key: str) -> float | None:
    value = meta.get(key)
    return value if isinstance(value, int | float) and not isinstance(value, bool) else None


def _word(value, limit: int = 80) -> str:
    return " ".join(value.split())[:limit] if isinstance(value, str) else ""


def _percent(meta: dict, key: str) -> str | None:
    value = _number(meta, key)
    return None if value is None else f"{round(min(max(value, 0), 1) * 100)}%"


def _count(n: float, one: str, many: str) -> str:
    return f"{round(n)} {one if round(n) == 1 else many}"


def detail(event: Event) -> str:
    """One or two sentences, or "" when the label says it all."""
    meta = event.meta if isinstance(event.meta, dict) else {}
    match event.type:
        case "duplicate_checkin":
            name, tries = _word(meta.get("typed_name"), 120), _number(meta, "tries") or 1
            return (f"As “{name}”{f', {round(tries)} times' if tries > 1 else ''}." if name else "")
        case "phone_detected":
            sure = _percent(meta, "score")
            return f"The detector was {sure} sure." if sure else ""
        case "phone_confirmed":
            frames, sure = _number(meta, "frames"), _percent(meta, "score")
            if frames is None or sure is None:
                return ""
            return (f"In {_count(frames, 'frame', 'frames')} in a row; the detector was {sure} "
                    "sure in the last one, which is the photo.")
        case "page_overlay":
            share, what = _percent(meta, "share"), _word(meta.get("what"))
            covered = f"Something added to the page covered {share} of it" if share else ""
            return f"{covered}: {what}." if covered and what else f"{covered}." if covered else ""
        case "page_injection":
            added = meta.get("added") if isinstance(meta.get("added"), list) else []
            names = [w for w in (_word(x) for x in added[:6]) if w]
            more = (_number(meta, "count") or 0) - len(names)
            return (f"{', '.join(names)}{f' and {round(more)} more' if more > 0 else ''}. Usually "
                    "a browser extension. It was small or hidden." if names else "")
        case "repeated_looks":
            looks, within = _number(meta, "looks"), _number(meta, "within_s")
            spot = SPOTS.get(meta.get("spot") if isinstance(meta.get("spot"), str) else "")
            if looks is None or within is None or spot is None:
                return ""
            return f"{_count(looks, 'long look', 'long looks')} {spot} within {round(within)} s."
        case "brief_exit":
            reason = meta.get("reason") if isinstance(meta.get("reason"), str) else ""
            label, away = (rule_for(reason) or {}).get("label"), _number(meta, "away_s")
            if label is None or away is None:
                return ""
            return f"{label}. Back in fullscreen after {round(away)} s."
        case "focus_blip":
            return "Back before the exam had to lock."
        case "copy_paste":
            action = CLIPBOARD.get(meta.get("action") if isinstance(meta.get("action"), str)
                                   else "")
            return f"{action}." if action else ""
        case "ai_browser":
            name = _word(meta.get("browser"))
            return f"The browser says it’s {name}." if name else ""
        case "fast_hard_answer":
            return (f"Question {meta.get('question')} ({meta.get('difficulty')}): answered "
                    f"{RESULTS.get(meta.get('result'), 'wrong')} after "
                    f"{round(_number(meta, 'seconds') or 0)} s on screen. Reading it takes about "
                    f"{round(_number(meta, 'reading_s') or 0)} s.")
        case "steady_rhythm":
            return (f"{meta.get('answers')} answers, about {meta.get('average_s')} s each, "
                    f"usually within {_percent(meta, 'spread')} of that.")
    return ""
