"""How a section draws its questions for one candidate's paper.

Question banks are skewed: a purely random draw from a pool with 379 JavaScript output
puzzles and 25 React questions gives some candidates a paper of nothing but puzzles. So a
section that draws part of its pool spreads the draw across the pool's topics:

* Topics the admin gave a count (``topic_quotas``) give exactly that many.
* The rest goes round-robin over the other topics, one question each per round, in an order
  shuffled for each candidate, so it is as even as their sizes allow. ``topic_cap`` is the
  most any one of them gives.
* Inside a topic the questions are picked at random. With a ``difficulty_mix``
  ({difficulty: percent}) each pick takes the difficulty the paper most needs that the topic
  still has, so the mix is met as closely as the topic counts allow: they come first.

The caller's seeded ``random.Random`` makes every choice, so a session always gets the same
paper. :func:`topic_plan` gives the same spread as ranges, without a seed, for the admin's
builder, and :func:`max_draw` how many questions the settings can give at most.
"""

from __future__ import annotations

import random
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence

from .models import DIFFICULTIES

NO_TOPIC = ""  # questions without a topic count as one topic of their own


def topic_of(question) -> str:
    return (question.topic or "").strip()


def difficulty_of(question) -> str:
    return question.difficulty or ""


def topic_sizes(questions: Iterable) -> dict[str, int]:
    return dict(Counter(topic_of(q) for q in questions))


def mix_counts(count: int, mix: Mapping[str, int] | None) -> dict[str, int]:
    """``count`` questions split by percent, rounded so they add up to ``count``: the
    largest remainders get the leftovers, ties in DIFFICULTIES order."""
    shares = {d: int(p) for d, p in (mix or {}).items() if int(p) > 0}
    total = sum(shares.values())
    if not total:
        return {}
    exact = {d: count * p / total for d, p in shares.items()}
    out = {d: int(v) for d, v in exact.items()}
    order = sorted(shares, key=lambda d: (-(exact[d] - out[d]), _rank(d)))
    for d in order[: count - sum(out.values())]:
        out[d] += 1
    return out


def _rank(difficulty: str) -> int:
    return DIFFICULTIES.index(difficulty) if difficulty in DIFFICULTIES else len(DIFFICULTIES)


def _fixed(sizes: Mapping[str, int], quotas: Mapping[str, int] | None) -> dict[str, int]:
    return {t: min(max(int(n), 0), sizes[t]) for t, n in (quotas or {}).items() if t in sizes}


def _even(limits: Mapping[str, int], wanted: int) -> tuple[dict[str, int], list[str], int]:
    """Round-robin over ``limits`` ({topic: most it can give}) until ``wanted`` are taken.
    Returns what every full round gives, the topics that can give one more, and how many of
    them get it in the last, partial round (fewer than all of them)."""
    if wanted >= sum(limits.values()):
        return dict(limits), [], 0
    low, high = 0, max(limits.values(), default=0)
    while low < high:  # the most full rounds that fit
        mid = (low + high + 1) // 2
        if sum(min(v, mid) for v in limits.values()) <= wanted:
            low = mid
        else:
            high = mid - 1
    base = {t: min(v, low) for t, v in limits.items()}
    room = sorted(t for t, v in limits.items() if v > low)
    return base, room, wanted - sum(base.values())


def max_draw(sizes: Mapping[str, int], quotas: Mapping[str, int] | None = None,
             cap: int | None = None) -> int:
    """The most questions the topic counts and cap let a section draw from its pool."""
    fixed = _fixed(sizes, quotas)
    return sum(fixed.values()) + sum(
        v if cap is None else min(v, cap) for t, v in sizes.items() if t not in fixed)


def topic_targets(sizes: Mapping[str, int], count: int, quotas: Mapping[str, int] | None,
                  cap: int | None, rng: random.Random) -> dict[str, int]:
    """How many questions each topic gives to this paper.

    When the settings can't give ``count`` (readiness stops a drive from opening like that,
    but an earlier section of the track may have used part of a shared pool) the cap is
    dropped first and then the counts, so a candidate never gets a short paper."""
    fixed = _fixed(sizes, quotas)
    if sum(fixed.values()) > count:  # counts for more than the draw: share it among them
        base, room, extra = _even(fixed, count)
        rng.shuffle(room)
        return {t: n + (1 if t in room[:extra] else 0) for t, n in base.items()
                if n or t in room[:extra]}
    out = dict(fixed)
    stages = [
        {t: (v if cap is None else min(v, cap)) for t, v in sizes.items() if t not in fixed},
        {t: v for t, v in sizes.items() if t not in fixed},
        dict(sizes),
    ]
    for limits in stages:
        wanted = count - sum(out.values())
        if wanted <= 0:
            break
        room_left = {t: v - out.get(t, 0) for t, v in limits.items() if v > out.get(t, 0)}
        base, room, extra = _even(room_left, wanted)
        rng.shuffle(room)
        for t in room[:extra]:
            base[t] += 1
        for t, n in base.items():
            out[t] = out.get(t, 0) + n
    return {t: n for t, n in out.items() if n}


def topic_plan(sizes: Mapping[str, int], count: int, quotas: Mapping[str, int] | None = None,
               cap: int | None = None) -> list[dict]:
    """The spread a candidate gets, for the builder: per topic the fewest and most questions
    (they differ by one when the last round of the round-robin doesn't reach every topic)."""
    fixed = _fixed(sizes, quotas)
    limits = {t: (v if cap is None else min(v, cap)) for t, v in sizes.items() if t not in fixed}
    base, room, extra = _even(limits, max(count - sum(fixed.values()), 0))
    plan = []
    for topic in sorted(sizes, key=lambda t: (-sizes[t], t)):
        if topic in fixed:
            low = high = fixed[topic]
        else:
            low = base[topic]
            high = low + (1 if extra and topic in room else 0)
        plan.append({"topic": topic, "available": sizes[topic], "low": low, "high": high,
                     "fixed": topic in fixed})
    return plan


def draw(questions: Sequence, count: int | None, rng: random.Random, *,
         quotas: Mapping[str, int] | None = None, cap: int | None = None,
         mix: Mapping[str, int] | None = None) -> list:
    """``count`` questions from ``questions`` (all of them when None or more than there are),
    spread across topics and difficulties as the module docstring says."""
    pool = list(questions)
    if count is None or count >= len(pool):
        return pool
    groups: dict[str, list] = {}
    for q in pool:
        groups.setdefault(topic_of(q), []).append(q)
    targets = topic_targets({t: len(g) for t, g in groups.items()}, count, quotas, cap, rng)
    if not mix_counts(count, mix):
        picked = []
        for topic in sorted(targets):
            picked += rng.sample(groups[topic], targets[topic])
        return picked
    return _pick_with_mix(groups, targets, mix_counts(count, mix), rng)


def _pick_with_mix(groups: Mapping[str, list], targets: dict[str, int],
                   wanted: dict[str, int], rng: random.Random) -> list:
    """Fill each topic's count one question at a time, round-robin over the topics. Each
    pick takes, of the difficulties the topic still has, the one most short of its share
    relative to how many of it are left where picks remain, so a difficulty that only a few
    topics have isn't crowded out by the common ones."""
    cells: dict[str, dict[str, list]] = {}
    for topic in sorted(targets):
        by_level: dict[str, list] = {}
        for q in groups[topic]:
            by_level.setdefault(difficulty_of(q), []).append(q)
        for level in sorted(by_level, key=_rank):
            rng.shuffle(by_level[level])
        cells[topic] = by_level
    need = dict(targets)
    wanted = dict(wanted)
    order = sorted(need)
    rng.shuffle(order)
    picked = []
    while any(need.values()):
        for topic in order:
            if not need[topic]:
                continue
            supply: Counter = Counter()
            for t, n in need.items():
                if n:
                    for level, qs in cells[t].items():
                        supply[level] += min(n, len(qs))
            levels = [lv for lv in sorted(cells[topic], key=_rank) if cells[topic][lv]]
            level = max(levels, key=lambda lv: (wanted.get(lv, 0) / max(supply[lv], 1),
                                                wanted.get(lv, 0)))
            picked.append(cells[topic][level].pop())
            wanted[level] = wanted.get(level, 0) - 1
            need[topic] -= 1
    return picked
