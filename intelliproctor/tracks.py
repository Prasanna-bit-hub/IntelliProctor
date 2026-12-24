"""A drive's structure: tracks (roles), their sections, and the question pools they draw from.

* A new drive starts with the eight standard tracks, each with one section holding two
  placeholder questions, so it's clear what to fill in. A drive can't open while any track
  it offers still has a placeholder.
* A section draws from its own questions, or shares another section's pool (one Aptitude
  bank for every role). Pools never chain: a section can only share one that owns its pool.
  Only active questions are drawn (draws.py spreads a draw across topics); an inactive one
  stays for the papers that used it.
* A track with no questions of its own yet (placeholders don't count) can't be offered.
* Exams from version 3 had no tracks. :func:`ensure_structure` gives each one track and one
  section holding its questions, on every start, so nothing depends on a migration moving
  data and anything an older server writes during a deploy is picked up too.
"""

from __future__ import annotations

import logging
from collections import Counter
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from .draws import max_draw, topic_plan, topic_sizes
from .extensions import db
from .models import DIFFICULTIES, Exam, ExamSession, Question, RosterPhoto, Section, Track
from .validation import ExamError, bool_field, int_field, optional_int, text_field

log = logging.getLogger(__name__)

DEFAULT_TRACKS = (
    "Aptitude",
    "Technical (General)",
    "Full-Stack Developer",
    "UI/UX Designer",
    "Frontend Developer",
    "Backend Developer",
    "Data Analyst",
    "Software Tester (QA)",
)
PLACEHOLDER_MARK = "[PLACEHOLDER — replace me]"
PLACEHOLDERS_PER_TRACK = 2
LEGACY_TRACK = "General"
MAX_TRACKS, MAX_SECTIONS = 30, 12


def is_placeholder(question: Question) -> bool:
    return PLACEHOLDER_MARK in (question.text or "")


def is_active(question: Question) -> bool:
    return question.active is not False  # None until the row is first saved


def placeholder_questions(exam: Exam, section: Section, track_name: str) -> list[Question]:
    """Two obviously fake questions, for the admin to replace with real ones."""
    return [
        Question(exam=exam, section=section, position=n,
                 text=f"{PLACEHOLDER_MARK} {track_name}, sample question {n + 1}",
                 options=["Option A", "Option B", "Option C", "Option D"], correct_index=0,
                 marks=Decimal(1), negative_marks=Decimal(0))
        for n in range(PLACEHOLDERS_PER_TRACK)
    ]


def add_default_tracks(exam: Exam) -> None:
    """Give a new drive the eight standard tracks, one section each, with placeholders."""
    for position, name in enumerate(DEFAULT_TRACKS):
        track = Track(name=name, position=position, enabled=True,
                      pass_percent=exam.pass_percent or 50)
        section = Section(name=name, position=0)
        track.sections.append(section)
        exam.tracks.append(track)
        placeholder_questions(exam, section, name)


def add_single_track(exam: Exam, name: str = LEGACY_TRACK) -> Section:
    """One track with one section, for a drive that is a plain exam (such as DEMO-101)."""
    track = Track(name=name, position=0, enabled=True, pass_percent=exam.pass_percent or 50)
    section = Section(name=name, position=0)
    track.sections.append(section)
    exam.tracks.append(track)
    return section


# --------------------------------------------------------------------------- pools

def pool_of(section: Section) -> Section:
    """The section whose questions this one draws from."""
    return section.shares if section.shares_section_id and section.shares else section


def active_questions(section: Section) -> list[Question]:
    """What a section can draw: the active questions of its pool, in their order."""
    return [q for q in pool_of(section).questions if is_active(q)]


def real_questions(section: Section) -> list[Question]:
    return [q for q in active_questions(section) if not is_placeholder(q)]


def track_question_count(track: Track) -> int:
    """Active questions, placeholders left out, in the pools the track draws from."""
    pools = {id(pool_of(s)): s for s in track.sections}
    return sum(len(real_questions(s)) for s in pools.values())


def pool_sections(exam: Exam, enabled_only: bool = False) -> list[Section]:
    """Every section that owns a pool used by the drive's (enabled) tracks, once each."""
    seen: dict[int, Section] = {}
    for track in exam.tracks:
        if enabled_only and not track.enabled:
            continue
        for section in track.sections:
            pool = pool_of(section)
            seen.setdefault(pool.id if pool.id is not None else id(pool), pool)
    return list(seen.values())


def all_sections(exam: Exam) -> list[Section]:
    return [s for t in exam.tracks for s in t.sections]


def placeholder_count(exam: Exam, enabled_only: bool = True) -> int:
    return sum(1 for pool in pool_sections(exam, enabled_only)
               for q in active_questions(pool) if is_placeholder(q))


def offered_tracks(exam: Exam) -> list[Track]:
    """The tracks candidates can be given: enabled ones, in the admin's order."""
    return [t for t in exam.tracks if t.enabled]


def readiness(exam: Exam) -> list[str]:
    """Why the drive can't open to candidates yet; empty when it can."""
    tracks = offered_tracks(exam)
    if not tracks:
        return ["Turn on at least one track."]
    problems = []
    if exam.selection_mode == "assigned":
        problems += list_problems(exam, {t.id for t in tracks})
    elif exam.roster_only and not exam.roster_entries and not _has_roster_photos(exam):
        problems.append("Roster only is on, so upload the candidate list, or add roster photos. "
                        "Nobody can check in without one.")
    left = placeholder_count(exam)
    if left:
        problems.append(f"{left} placeholder{'s' if left != 1 else ''} left. Replace or delete "
                        f"{'them' if left != 1 else 'it'} before opening the drive.")
    for track in tracks:
        if not track.sections:
            problems.append(f"{track.name} has no sections.")
            continue
        uses = Counter(pool_of(s).id for s in track.sections)
        drawn: Counter = Counter()
        for section in track.sections:
            pool = pool_of(section)
            questions = active_questions(section)
            size = len(questions)
            where = f"{track.name} › {section.name}"
            if size == 0:
                problems.append(f"{where} has no questions.")
                continue
            if uses[pool.id] > 1 and section.draw_count is None:
                problems.append(f"{where} shares its questions with another section of this "
                                "track, so set how many it draws.")
                continue
            drawn[pool.id] += section.draw_count or size
            if drawn[pool.id] > size:
                problems.append(f"{where} draws {section.draw_count} questions, but its pool "
                                f"has only {size}" + (" left" if uses[pool.id] > 1 else "") + ".")
                continue
            problems += spread_problems(section, questions, where)
    return problems


def _has_roster_photos(exam: Exam) -> bool:
    return exam.id is not None and db.session.scalar(
        select(RosterPhoto.id).where(RosterPhoto.exam_id == exam.id).limit(1)) is not None


def spread_problems(section: Section, questions: list[Question], where: str) -> list[str]:
    """Topic counts the pool can't meet, or counts and a cap that can't fill the draw."""
    if section.draw_count is None or section.draw_count >= len(questions):
        return []
    sizes = topic_sizes(questions)
    problems = []
    fixed = sum((section.topic_quotas or {}).values())
    if fixed > section.draw_count:
        problems.append(f"{where} draws {section.draw_count} questions, but its topic counts "
                        f"add up to {fixed}.")
    for topic, wanted in sorted((section.topic_quotas or {}).items()):
        have = sizes.get(topic, 0)
        if wanted > have:
            problems.append(f"{where} asks for {wanted} {topic_label(topic)} questions, but its "
                            f"pool has {have}.")
    most = max_draw(sizes, section.topic_quotas, section.topic_cap)
    if not problems and most < section.draw_count:
        problems.append(f"{where} draws {section.draw_count} questions, but its topic counts "
                        f"and cap allow only {most}.")
    return problems


def topic_label(topic: str) -> str:
    return f"“{topic}”" if topic else "untopicked"


def list_problems(exam: Exam, offered_ids: set[int]) -> list[str]:
    """Why an ``assigned`` drive's candidate list can't be checked in against yet."""
    entries = exam.roster_entries
    if not entries:
        return ["Upload the candidate list. In this drive each candidate is assigned a track, "
                "so only listed candidates can check in."]
    problems = []
    missing = sum(1 for e in entries if e.track_id is None)
    off = sum(1 for e in entries if e.track_id is not None and e.track_id not in offered_ids)
    if missing:
        problems.append(f"{_people(missing)} on the candidate list "
                        f"{'has' if missing == 1 else 'have'} no track.")
    if off:
        problems.append(f"{_people(off)} on the candidate list {'is' if off == 1 else 'are'} "
                        "assigned to a track that’s turned off.")
    return problems


def _people(n: int) -> str:
    return f"{n} candidate{'s' if n != 1 else ''}"


def ensure_ready(exam: Exam) -> None:
    problems = readiness(exam)
    if problems:
        raise ExamError(problems[0], "active", 409, "not_ready", problems=problems)


# --------------------------------------------------------------------------- version 3 exams

def ensure_structure() -> int:
    """Give every exam without tracks one track and one section holding its questions; put
    any question without a section in its drive's first pool; and give sessions of a
    single-track drive that track. Idempotent: safe on every start, by several servers."""
    changed = 0
    bare = db.session.scalars(select(Exam).where(~Exam.tracks.any())).all()
    for exam in bare:
        section = add_single_track(exam)
        for position, q in enumerate(exam.questions):
            q.section = section
            q.position = position
        changed += 1

    orphans = db.session.scalars(select(Question).where(Question.section_id.is_(None))).all()
    for q in orphans:
        if q.section is not None:  # just given one above
            continue
        pools = [s for s in all_sections(q.exam) if s.shares_section_id is None]
        if pools:
            q.section = pools[0]
            q.position = len(pools[0].questions)
            changed += 1
        else:
            log.warning("drives: question %s has no section to go to", q.id)
    if bare or orphans:
        db.session.flush()

    single = db.session.execute(
        select(Track.exam_id, func.min(Track.id), func.min(Track.name))
        .group_by(Track.exam_id).having(func.count(Track.id) == 1)
    ).all()
    for exam_id, track_id, name in single:
        sessions = db.session.scalars(
            select(ExamSession).where(ExamSession.exam_id == exam_id,
                                      ExamSession.track_id.is_(None),
                                      ExamSession.paper.is_not(None))
        ).all()
        for session in sessions:
            session.track_id, session.track_name = track_id, name
            changed += 1
    if not changed:
        db.session.rollback()
        return 0
    try:
        db.session.commit()
    except IntegrityError:  # another server did the same at the same moment
        db.session.rollback()
        return 0
    if bare:
        log.info("drives: gave %d exam(s) from version 3 a track", len(bare))
    return changed


# --------------------------------------------------------------------------- admin edits

def find_track(exam: Exam, name: str) -> Track | None:
    key = (name or "").strip().casefold()
    return next((t for t in exam.tracks if t.name.casefold() == key), None)


def find_section(track: Track, name: str) -> Section | None:
    key = (name or "").strip().casefold()
    return next((s for s in track.sections if s.name.casefold() == key), None)


def apply_track_fields(exam: Exam, track: Track, data: dict, partial: bool = False) -> None:
    if not partial or "name" in data:
        name = text_field(data, "name", 80, "Track name")
        other = find_track(exam, name)
        if other is not None and other is not track:
            raise ExamError("Another track already has this name.", "name", 409)
        track.name = name
    if "enabled" in data:
        enabled = bool_field(data, "enabled")
        if enabled and not track.enabled and not track_question_count(track):
            raise ExamError(f"{track.name or 'This track'} has no questions yet. Import a file "
                            "for it, then offer it.", "enabled", 409, "no_questions")
        track.enabled = enabled
    if "pass_percent" in data:
        track.pass_percent = int_field(data, "pass_percent", 0, 100)


def apply_section_fields(exam: Exam, section: Section, data: dict,
                         partial: bool = False) -> None:
    if not partial or "name" in data:
        name = text_field(data, "name", 80, "Section name")
        other = find_section(section.track, name) if section.track else None
        if other is not None and other is not section:
            raise ExamError("This track already has a section with this name.", "name", 409)
        section.name = name
    if "draw_count" in data:
        section.draw_count = optional_int(data, "draw_count", 1, 500)
    if "time_limit_min" in data:
        section.time_limit_min = optional_int(data, "time_limit_min", 1, 600)
    if "question_limit_s" in data:
        section.question_limit_s = optional_int(data, "question_limit_s", 10, 3600)
    if "cutoff_percent" in data:
        section.cutoff_percent = optional_int(data, "cutoff_percent", 0, 100)
    if "topic_cap" in data:
        section.topic_cap = optional_int(data, "topic_cap", 1, 500)
    if "difficulty_mix" in data:
        section.difficulty_mix = _difficulty_mix(data["difficulty_mix"])
    if "topic_quotas" in data:
        section.topic_quotas = _topic_quotas(section, data["topic_quotas"])
    if "shares_section_id" in data:
        target_id = data["shares_section_id"]
        if target_id in (None, ""):
            section.shares = None
            section.shares_section_id = None
            return
        target = next((s for s in all_sections(exam) if s.id == target_id), None)
        if target is None or isinstance(target_id, bool):
            raise ExamError("Choose a section of this drive to share.", "shares_section_id")
        if target is section or target.shares_section_id is not None:
            raise ExamError("Share a section that has its own questions.", "shares_section_id")
        if section.questions:
            raise ExamError("This section has its own questions. Move or delete them before "
                            "it shares another section's.", "shares_section_id", 409)
        if any(s.shares_section_id == section.id for s in all_sections(exam)):
            raise ExamError("Other sections share this one's questions, so it can't share "
                            "another's.", "shares_section_id", 409)
        section.shares = target
        section.shares_section_id = target.id


def _difficulty_mix(value) -> dict | None:
    """{difficulty: percent}, adding up to 100. Empty: any mix."""
    if value in (None, "", {}):
        return None
    if not isinstance(value, dict):
        raise ExamError("Give the difficulty mix as percentages.", "difficulty_mix")
    mix = {}
    for level, percent in value.items():
        if level not in DIFFICULTIES:
            raise ExamError("Difficulty is easy, medium, hard or expert.", "difficulty_mix")
        if percent in (None, ""):
            continue
        if isinstance(percent, bool) or not isinstance(percent, int) or not 0 <= percent <= 100:
            raise ExamError("Each share is a whole number from 0 to 100.", "difficulty_mix")
        if percent:
            mix[level] = percent
    if not mix:
        return None
    if sum(mix.values()) != 100:
        raise ExamError(f"The difficulty mix adds up to {sum(mix.values())}%. Make it 100%.",
                        "difficulty_mix")
    return {level: mix[level] for level in DIFFICULTIES if level in mix}


def _topic_quotas(section: Section, value) -> dict | None:
    """{topic: count} for the topics the admin fixed; the rest share what's left evenly."""
    if value in (None, "", {}):
        return None
    if not isinstance(value, dict) or len(value) > 200:
        raise ExamError("Give a count for each topic you fix.", "topic_quotas")
    sizes = topic_sizes(active_questions(section))
    quotas = {}
    for raw_topic, count in value.items():
        topic = raw_topic.strip() if isinstance(raw_topic, str) else None
        if topic is None or len(topic) > 80:
            raise ExamError("Choose topics from the section’s questions.", "topic_quotas")
        if count in (None, ""):
            continue
        if isinstance(count, bool) or not isinstance(count, int) or not 0 <= count <= 500:
            raise ExamError("Each topic count is a whole number from 0 to 500.", "topic_quotas")
        if topic not in sizes:
            raise ExamError(f"The section’s questions have no topic {topic_label(topic)}.",
                            "topic_quotas")
        if count > sizes[topic]:
            raise ExamError(f"The pool has only {sizes[topic]} {topic_label(topic)} "
                            "questions.", "topic_quotas")
        quotas[topic] = count
    if section.draw_count is not None and sum(quotas.values()) > section.draw_count:
        raise ExamError(f"The topic counts add up to {sum(quotas.values())}, more than the "
                        f"{section.draw_count} questions the section draws.", "topic_quotas")
    return quotas or None


def renumber_tracks(exam: Exam) -> None:
    for position, track in enumerate(exam.tracks):
        track.position = position


def renumber_sections(track: Track) -> None:
    for position, section in enumerate(track.sections):
        section.position = position


def renumber_questions(section: Section) -> None:
    for position, q in enumerate(section.questions):
        q.position = position


def copy_structure(source: Exam, target: Exam) -> None:
    """Copy tracks, sections and questions into a new drive (Duplicate)."""
    sections: dict[int, Section] = {}
    for track in source.tracks:
        new_track = Track(name=track.name, position=track.position, enabled=track.enabled,
                          pass_percent=track.pass_percent)
        target.tracks.append(new_track)
        for section in track.sections:
            new_section = Section(name=section.name, position=section.position,
                                  draw_count=section.draw_count,
                                  time_limit_min=section.time_limit_min,
                                  question_limit_s=section.question_limit_s,
                                  cutoff_percent=section.cutoff_percent,
                                  topic_quotas=dict(section.topic_quotas or {}) or None,
                                  topic_cap=section.topic_cap,
                                  difficulty_mix=dict(section.difficulty_mix or {}) or None)
            new_track.sections.append(new_section)
            sections[section.id] = new_section
            for q in section.questions:
                Question(exam=target, section=new_section, position=q.position, text=q.text,
                         options=list(q.options), correct_index=q.correct_index,
                         marks=q.marks, negative_marks=q.negative_marks, kind=q.kind,
                         correct_options=list(q.correct_options or []) or None,
                         partial_marks=q.partial_marks, difficulty=q.difficulty,
                         tags=list(q.tags or []) or None, explanation=q.explanation,
                         external_id=q.external_id, topic=q.topic, source=q.source,
                         active=is_active(q),
                         image=q.image)  # the caller copies the file to a key of its own
    for track in source.tracks:
        for section in track.sections:
            if section.shares_section_id in sections:
                sections[section.id].shares = sections[section.shares_section_id]


# --------------------------------------------------------------------------- serialisers

def section_dict(section: Section) -> dict:
    pool = pool_of(section)
    questions = active_questions(section)
    real = [q for q in questions if not is_placeholder(q)]
    sizes = topic_sizes(real)
    levels: dict[str, dict[str, int]] = {}
    for q in real:
        counts = levels.setdefault((q.topic or "").strip(), {})
        counts[q.difficulty or ""] = counts.get(q.difficulty or "", 0) + 1
    draws_part = section.draw_count is not None and section.draw_count < len(questions)
    return {
        "id": section.id,
        "name": section.name,
        "position": section.position,
        "draw_count": section.draw_count,
        "time_limit_min": section.time_limit_min,
        "question_limit_s": section.question_limit_s,
        "cutoff_percent": section.cutoff_percent,
        "shares_section_id": section.shares_section_id,
        "topic_quotas": dict(section.topic_quotas or {}),
        "topic_cap": section.topic_cap,
        "difficulty_mix": dict(section.difficulty_mix or {}),
        "pool_size": len(questions),
        "placeholders": len(questions) - len(real),
        "inactive": sum(1 for q in pool.questions if not is_active(q)),
        # The pool's topics, largest first, with how many of each difficulty they hold.
        "topics": [{"topic": t, "count": n, "difficulties": levels[t]}
                   for t, n in sorted(sizes.items(), key=lambda kv: (-kv[1], kv[0]))],
        "difficulties": dict(Counter(q.difficulty or "" for q in real)),
        "plan": topic_plan(sizes, section.draw_count, section.topic_quotas, section.topic_cap)
        if draws_part and len(sizes) > 1 else None,
        "max_draw": max_draw(sizes, section.topic_quotas, section.topic_cap),
    }


def track_dict(track: Track) -> dict:
    return {
        "id": track.id,
        "name": track.name,
        "position": track.position,
        "enabled": track.enabled,
        "pass_percent": track.pass_percent,
        "question_count": track_question_count(track),
        "sections": [section_dict(s) for s in track.sections],
    }
