"""Topic-balanced draws (draws.py): the even spread, the admin's topic counts and cap, the
difficulty mix, the builder's plan, readiness, and that each session keeps its paper."""

import random
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal

import pytest

from intelliproctor.draws import draw, max_draw, mix_counts, topic_plan, topic_targets
from intelliproctor.exams import build_paper
from intelliproctor.extensions import db
from intelliproctor.models import Exam, Question, Section, Track
from intelliproctor.tracks import apply_section_fields, readiness, section_dict
from intelliproctor.validation import ExamError


def rng(seed) -> random.Random:
    return random.Random(seed)  # noqa: S311  (a seeded draw, as in build_paper; not a secret)


@dataclass(frozen=True)
class Q:
    id: str
    topic: str | None
    difficulty: str | None = "medium"


def pool(**topics) -> list[Q]:
    """pool(JS=(30, "hard"), React=5): that many questions of each topic (and difficulty)."""
    out = []
    for topic, spec in topics.items():
        count, level = spec if isinstance(spec, tuple) else (spec, "medium")
        out += [Q(f"{topic}-{n}", topic.replace("_", " "), level) for n in range(count)]
    return out


def by_topic(questions) -> Counter:
    return Counter(q.topic for q in questions)


# Shaped like the Frontend bank: a few huge topics and many small ones.
FRONTEND = dict(JavaScript_Output=379, Event_Loop=140, React=25, JavaScript_Concepts=16,
                Browser=14, CSS=10, TypeScript=7, Accessibility=5, Testing=4)


def test_a_draw_spreads_evenly_across_topics():
    questions = pool(**FRONTEND)
    for seed in range(30):
        picked = draw(questions, 30, rng(seed))
        counts = by_topic(picked)
        assert len(picked) == len(set(picked)) == 30
        # Nine topics share 30: every topic gives 3 or 4, never the 379 puzzles' share.
        assert set(counts.values()) <= {3, 4} and len(counts) == 9


def test_small_topics_give_what_they_have_and_the_rest_is_shared():
    questions = pool(Big=100, Mid=50, Small=3, Tiny=2)
    counts = by_topic(draw(questions, 20, rng(1)))
    assert counts["Small"] == 3 and counts["Tiny"] == 2
    assert sorted((counts["Big"], counts["Mid"])) == [7, 8]


def test_the_extra_question_of_an_uneven_split_moves_between_candidates():
    questions = pool(A=50, B=50, C=50)
    winners = Counter()
    for seed in range(60):
        counts = by_topic(draw(questions, 10, rng(seed)))
        assert sorted(counts.values()) == [3, 3, 4]
        winners[max(counts, key=counts.get)] += 1
    assert set(winners) == {"A", "B", "C"}  # round-robin order is shuffled per paper


def test_the_same_seed_gives_the_same_draw_and_others_differ():
    questions = pool(**FRONTEND)
    first = draw(questions, 30, rng("paper:s-1:5"))
    assert draw(questions, 30, rng("paper:s-1:5")) == first
    others = {tuple(draw(questions, 30, rng(f"paper:s-{n}:5"))) for n in range(2, 12)}
    assert tuple(first) not in others and len(others) > 1


def test_topic_counts_are_exact_and_the_cap_limits_the_others():
    questions = pool(**FRONTEND)
    quotas = {"JavaScript Output": 8, "Event Loop": 6, "React": 4}
    for seed in range(20):
        counts = by_topic(draw(questions, 30, rng(seed), quotas=quotas, cap=2))
        assert counts["JavaScript Output"] == 8 and counts["Event Loop"] == 6
        assert counts["React"] == 4
        assert all(counts[t] == 2 for t in ("JavaScript Concepts", "Browser", "CSS",
                                            "TypeScript", "Accessibility", "Testing"))
        # 0 leaves a topic out.
        assert "Testing" not in by_topic(draw(questions, 16, rng(seed),
                                              quotas={"Testing": 0}))
    assert max_draw({"A": 10, "B": 10}, {"A": 3}, cap=2) == 5


def test_a_draw_is_never_short_even_when_the_settings_cant_fill_it():
    # The cap allows only 4 of 10; readiness reports that, but a paper is never cut short.
    questions = pool(A=20, B=20)
    assert max_draw({"A": 20, "B": 20}, None, cap=2) == 4
    picked = draw(questions, 10, rng(3), cap=2)
    assert len(picked) == 10 and sorted(by_topic(picked).values()) == [5, 5]
    # Topic counts adding up to more than the draw share it among those topics.
    picked = draw(questions, 4, rng(3), quotas={"A": 5, "B": 5})
    assert len(picked) == 4 and sorted(by_topic(picked).values()) == [2, 2]


def test_the_difficulty_mix_is_met_alongside_the_topic_spread():
    assert mix_counts(30, {"medium": 50, "hard": 40, "expert": 10}) == {
        "medium": 15, "hard": 12, "expert": 3}
    assert sum(mix_counts(7, {"medium": 50, "hard": 50}).values()) == 7
    assert mix_counts(10, {}) == {}
    # Expert questions exist in one topic only, and still get their share.
    questions = (pool(SQL=(60, "medium"), Stats=(60, "hard"), Business=(40, "medium"))
                 + [Q(f"Business-h{n}", "Business", "hard") for n in range(20)]
                 + [Q(f"AB-{n}", "AB Testing", "expert") for n in range(10)]
                 + [Q(f"AB-m{n}", "AB Testing", "medium") for n in range(10)])
    mix = {"medium": 50, "hard": 40, "expert": 10}
    for seed in range(20):
        picked = draw(questions, 30, rng(seed), mix=mix)
        levels = Counter(q.difficulty for q in picked)
        assert levels == {"medium": 15, "hard": 12, "expert": 3}, levels
        counts = by_topic(picked)
        assert max(counts.values()) - min(counts.values()) <= 1  # the spread still holds


def test_a_pool_without_topics_or_with_room_for_everything():
    questions = [Q(f"n-{n}", None) for n in range(12)]
    picked = draw(questions, 5, rng(1))
    assert len(set(picked)) == 5 and set(picked) <= set(questions)
    assert draw(questions, None, rng(1)) == questions  # no count: all, in order
    assert draw(questions, 50, rng(1)) == questions


def test_the_builder_plan_brackets_every_paper():
    sizes = {"Big": 100, "Mid": 50, "Small": 3, "Tiny": 2, "Fixed": 9}
    plan = {p["topic"]: p for p in topic_plan(sizes, 20, {"Fixed": 4})}
    assert (plan["Fixed"]["low"], plan["Fixed"]["high"], plan["Fixed"]["fixed"]) == (4, 4, True)
    assert (plan["Small"]["low"], plan["Small"]["high"]) == (3, 3)
    assert [p["topic"] for p in topic_plan(sizes, 20)][:2] == ["Big", "Mid"]  # largest first
    for seed in range(40):
        got = topic_targets(sizes, 20, {"Fixed": 4}, None, rng(seed))
        assert sum(got.values()) == 20
        assert all(plan[t]["low"] <= got.get(t, 0) <= plan[t]["high"] for t in sizes)


# --------------------------------------------------------------------------- in a drive

def frontend_drive(code="DRAW-1"):
    exam = Exam(code=code, name="Draws", duration_min=30, active=False, id_check=False,
                shuffle_questions=False, shuffle_options=False)
    track = Track(name="Frontend Developer", position=0, pass_percent=50)
    section = Section(name="Frontend Developer", position=0, draw_count=30)
    track.sections.append(section)
    exam.tracks.append(track)
    position = 0
    for topic, size in FRONTEND.items():
        for n in range(size):
            level = "hard" if n % 3 else "medium"
            db.session.add(Question(exam=exam, section=section, position=position,
                                    text=f"{topic} {n}", options=["a", "b"], correct_index=0,
                                    marks=Decimal(1), negative_marks=Decimal(0),
                                    topic=topic.replace("_", " "), difficulty=level,
                                    external_id=f"FE-{position:04d}"))
            position += 1
    db.session.add(exam)
    db.session.flush()
    return exam, track, section


def test_each_session_keeps_its_topic_balanced_paper(app):
    with app.app_context():
        exam, track, section = frontend_drive()
        texts = {q.id: q for q in exam.questions}
        papers = [build_paper(exam, f"session-{n}", track) for n in range(5)]
        for paper in papers:
            drawn = [texts[item["id"]] for item in paper["questions"]]
            counts = by_topic(drawn)
            assert len(drawn) == 30 and set(counts.values()) <= {3, 4}
            # Unshuffled, they keep the bank's order.
            assert [q.position for q in drawn] == sorted(q.position for q in drawn)
        assert build_paper(exam, "session-0", track) == papers[0]
        assert len({tuple(i["id"] for i in p["questions"]) for p in papers}) == 5

        section.topic_quotas = {"JavaScript Output": 8, "Event Loop": 6, "React": 4}
        section.topic_cap = 2
        section.difficulty_mix = {"medium": 40, "hard": 60}
        db.session.flush()
        drawn = [texts[i["id"]] for i in build_paper(exam, "session-0", track)["questions"]]
        assert by_topic(drawn)["JavaScript Output"] == 8
        assert Counter(q.difficulty for q in drawn) == {"hard": 18, "medium": 12}
        # Inactive questions are never drawn.
        for q in exam.questions:
            if q.topic == "React":
                q.active = False
        db.session.flush()
        for n in range(5):
            drawn = [texts[i["id"]] for i in build_paper(exam, f"s-{n}", track)["questions"]]
            assert len(drawn) == 30 and "React" not in by_topic(drawn)


def test_section_settings_are_checked_against_the_pool(app):
    with app.app_context():
        exam, track, section = frontend_drive("DRAW-2")

        def problem(data):
            with pytest.raises(ExamError) as caught:
                apply_section_fields(exam, section, data, partial=True)
            return caught.value.field, caught.value.message

        assert problem({"difficulty_mix": {"medium": 50, "hard": 40}}) == (
            "difficulty_mix", "The difficulty mix adds up to 90%. Make it 100%.")
        assert problem({"difficulty_mix": {"impossible": 100}})[0] == "difficulty_mix"
        assert problem({"topic_quotas": {"Rust": 2}}) == (
            "topic_quotas", "The section’s questions have no topic “Rust”.")
        assert problem({"topic_quotas": {"Testing": 5}}) == (
            "topic_quotas", "The pool has only 4 “Testing” questions.")
        assert problem({"topic_quotas": {"JavaScript Output": 20, "Event Loop": 20}}) == (
            "topic_quotas", "The topic counts add up to 40, more than the 30 questions the "
                            "section draws.")
        assert problem({"topic_cap": 0})[0] == "topic_cap"

        apply_section_fields(exam, section, {
            "topic_quotas": {"React": 5, "CSS": None}, "topic_cap": 4,
            "difficulty_mix": {"medium": 40, "hard": 60, "expert": None}}, partial=True)
        assert section.topic_quotas == {"React": 5}
        assert section.difficulty_mix == {"medium": 40, "hard": 60}
        data = section_dict(section)
        assert data["max_draw"] == 5 + 8 * 4 and data["plan"][0]["topic"] == "JavaScript Output"
        assert {p["topic"]: (p["low"], p["high"]) for p in data["plan"]}["React"] == (5, 5)
        exam.tracks[0].enabled = True
        assert readiness(exam) == []
        # Settings that can't fill the draw keep the drive from opening.
        section.topic_cap = 2
        assert readiness(exam) == ["Frontend Developer › Frontend Developer draws 30 questions, "
                                   "but its topic counts and cap allow only 21."]
        section.topic_cap = None
        section.draw_count = 4
        assert readiness(exam) == ["Frontend Developer › Frontend Developer draws 4 questions, "
                                   "but its topic counts add up to 5."]
