"""Drives (the ``exams`` table) and questions: seeding, validation, each candidate's paper,
and marking sessions. The drive's tracks and sections are in tracks.py.

The answer key (``Question.correct_index`` and ``correct_options``) is only ever read here
and in the admin area. Nothing in this module that builds candidate responses includes it.
"""

from __future__ import annotations

import logging
import random
import re
from collections.abc import Mapping
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from .draws import draw
from .extensions import db
from .grading import GradeResult, chosen_index, chosen_set, grade
from .models import (
    DIFFICULTIES,
    ID_DOCUMENTS,
    ID_POLICIES,
    LOCK_MODES,
    QUESTION_KINDS,
    RELEASE_POLICIES,
    SELECTION_MODES,
    Exam,
    ExamSession,
    Question,
    Track,
    iso,
    new_uuid,
    utcnow,
)
from .tracks import (
    active_questions,
    add_default_tracks,
    add_single_track,
    copy_structure,
    ensure_ready,
    is_active,
    is_placeholder,
    placeholder_count,
    pool_sections,
    readiness,
    track_dict,
)
from .validation import ExamError, int_field, marks_field, text_field

log = logging.getLogger(__name__)

CODE_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9-]{1,31}$")
LEGACY_KEY = re.compile(r"^q(\d{1,3})$")
LETTERS = "ABCDEF"
MIN_OPTIONS, MAX_OPTIONS = 2, 6

# Settings an admin can change, with their limits. A session copies them at check-in.
SETTING_LIMITS = {
    "duration_min": (1, 600),
    "pass_percent": (0, 100),
    "eligibility_min_integrity": (0, 100),
    # Below the final warning at 60, so a candidate is always warned first. 0 = never.
    "auto_end_below": (0, 59),
    "max_resumes": (0, 5),
    # How long a candidate waits for a reviewer to approve their ID before carrying on.
    "id_approval_timeout_min": (1, 60),
    # How often each candidate ID may take the exam (access.py). A reviewer can grant more.
    "attempts_allowed": (1, 5),
}
FLAGS = ("shuffle_questions", "shuffle_options", "active", "id_check", "roster_only")
CHOICES = {"selection_mode": SELECTION_MODES, "release_policy": RELEASE_POLICIES,
           "id_policy": ID_POLICIES, "lock_mode": LOCK_MODES}
# A new drive starts closed, with these settings, until the admin changes them.
EXAM_DEFAULTS = {"duration_min": 20, "pass_percent": 50, "eligibility_min_integrity": 70,
                 "auto_end_below": 50, "max_resumes": 1, "shuffle_questions": True,
                 "shuffle_options": True, "show_result_to_candidate": False, "active": False,
                 "selection_mode": "candidate_picks", "release_policy": "manual",
                 "id_check": True, "id_policy": "hold_for_approval",
                 "id_approval_timeout_min": 10, "attempts_allowed": 1, "roster_only": False,
                 "lock_mode": "grace"}
POLICY_KEYS = ("pass_percent", "eligibility_min_integrity", "auto_end_below", "max_resumes",
               "id_check", "id_policy", "id_approval_timeout_min")
MAX_TAGS, MAX_TAG_LEN = 10, 40
MAX_TOPIC_LEN, MAX_SOURCE_LEN = 80, 255
# A drive with a larger bank sends its questions a page of one pool at a time (exam_admin).
INLINE_QUESTIONS = 500

DEMO_CODE = "DEMO-101"
# The sample exam that version 2 had in the browser, now with its answers on the server.
DEMO_QUESTIONS = [
    ("A train leaves at 09:40 and arrives at 11:15. How long is the journey?",
     ["1 hour 25 minutes", "1 hour 35 minutes", "1 hour 45 minutes", "2 hours 35 minutes"], 1),
    ("Which of these is a renewable source of energy?",
     ["Natural gas", "Coal", "Wind", "Uranium"], 2),
    ("A shirt costs 40 after a 20% discount. What was the original price?",
     ["44", "48", "50", "60"], 2),
    ("In computing, what does a compiler do?",
     ["Translates source code into another form, such as machine code",
      "Stores files so several people can edit them",
      "Speeds up a network connection",
      "Checks a computer for viruses"], 0),
    ("If all roses are flowers and some flowers fade quickly, which statement must be true?",
     ["All roses fade quickly", "Some roses fade quickly", "No roses fade quickly",
      "None of these must be true"], 3),
]


__all__ = ["ExamError"]  # re-exported: callers catch it from here


# --------------------------------------------------------------------------- seeding

def seed_exams(configured: Mapping[str, dict]) -> int:
    """On the first start (no drives yet), create the sample exam and any ``EXAM_CODES``.

    After that the database is the only source of drives and ``EXAM_CODES`` is ignored.
    The sample exam is one track with its five questions, and open; other codes start
    closed, with the standard tracks and their placeholders, for an admin to fill in.
    """
    if db.session.scalar(select(func.count()).select_from(Exam)):
        return 0
    demo = configured.get(DEMO_CODE, {})
    # The sample exam is for trying the candidate page, so it asks for no ID.
    exams = [Exam(**{**EXAM_DEFAULTS, "code": DEMO_CODE, "name": demo.get("name") or "Sample Exam",
                     "duration_min": demo.get("duration_min") or 20, "active": True,
                     "id_check": False})]
    section = add_single_track(exams[0])
    for position, (text, options, correct) in enumerate(DEMO_QUESTIONS):
        Question(exam=exams[0], section=section, position=position, text=text,
                 options=options, correct_index=correct, marks=Decimal(1),
                 negative_marks=Decimal(0))
    for code, exam in configured.items():
        if code != DEMO_CODE:
            drive = Exam(**{**EXAM_DEFAULTS, "code": code, "name": exam["name"],
                            "duration_min": exam["duration_min"]})
            add_default_tracks(drive)
            exams.append(drive)
    db.session.add_all(exams)
    try:
        db.session.commit()
    except IntegrityError:  # another server seeded at the same moment
        db.session.rollback()
        return 0
    log.info("exams: seeded %s", ", ".join(e.code for e in exams))
    return len(exams)


def attach_legacy_sessions() -> int:
    """Give version 2 sessions a paper so their answers can be marked.

    Version 2 kept the sample questions in the browser and stored answers as letters
    keyed q1..q5, in a fixed order. Those map one to one onto the seeded DEMO-101 exam.
    Only DEMO-101: an exam created later with an old version 2 code has other questions.
    Sessions created since version 3 always have a paper, so this only ever finds old ones.
    """
    exam = find_exam(DEMO_CODE)
    if exam is None or not exam.questions:
        return 0
    sessions = db.session.scalars(
        select(ExamSession).where(ExamSession.exam_id.is_(None), ExamSession.paper.is_(None),
                                  ExamSession.exam_code == DEMO_CODE)
    ).all()
    for session in sessions:
        session.exam_id = exam.id
        # They started before the face check existed, so they never skipped it.
        session.policy = {**policy_of(exam), "identity_check": False}
        session.paper = {"legacy": True, "questions": [
            {"id": q.id, "options": list(range(len(q.options)))} for q in exam.questions
        ]}
        session.answers = normalize_answers(session, session.answers)
        if session.status != "live":
            grade_session(session)
    if sessions:
        db.session.commit()
        log.info("exams: attached %d version 2 session(s) to their exam", len(sessions))
    return len(sessions)


# --------------------------------------------------------------------------- papers

def policy_of(exam: Exam, track: Track | None = None) -> dict:
    # identity_check: sessions from version 3 on check a face in before the exam, so one that
    # started without it skipped it (an old page, or on purpose) and the reviewers are told.
    policy = {**{key: getattr(exam, key) for key in POLICY_KEYS}, "identity_check": True,
              "id_documents": id_documents(exam)}
    if track is not None:
        policy["pass_percent"] = track.pass_percent
    return policy


def build_paper(exam: Exam, session_id: str, track: Track) -> dict:
    """This candidate's paper for ``track``: each section draws its questions from the active
    ones in its pool, spread across topics and difficulties (draws.py), seeded by the session
    id, so neighbours get different papers and a reload gets the same one. Question order
    follows the drive's shuffle setting; option order too."""
    # Not a secret: the draw only has to be fair and repeatable, and an option's place says
    # nothing about whether it is right.
    seed = f"intelliproctor-paper:{session_id}"
    used: set[str] = set()
    sections, items = [], []
    for section in track.sections:
        rng = random.Random(f"{seed}:{section.id}")  # noqa: S311
        pool = [q for q in active_questions(section) if q.id not in used]
        drawn = draw(pool, section.draw_count, rng, quotas=section.topic_quotas,
                     cap=section.topic_cap, mix=section.difficulty_mix)
        if exam.shuffle_questions:
            drawn = list(drawn)
            rng.shuffle(drawn)
        else:
            drawn = sorted(drawn, key=lambda q: q.position)
        for q in drawn:
            used.add(q.id)
            order = list(range(len(q.options)))
            if exam.shuffle_options:
                rng.shuffle(order)
            item = {"id": q.id, "options": order, "section": section.id}
            if q.kind == "multi":
                item["multi"] = True
            items.append(item)
        sections.append({"id": section.id, "name": section.name,
                         "time_limit_min": section.time_limit_min,
                         "question_limit_s": section.question_limit_s,
                         "cutoff_percent": section.cutoff_percent, "questions": len(drawn)})
    return {"track": track.id, "sections": sections, "questions": items}


def previous_track(exam: Exam, key: str, exclude: str | None = None) -> Track | None:
    """The track this candidate ID already has in the drive (in a session other than
    ``exclude``): one track per candidate."""
    query = select(ExamSession.track_id).where(ExamSession.exam_id == exam.id,
                                               ExamSession.candidate_key == key,
                                               ExamSession.track_id.is_not(None))
    if exclude is not None:
        query = query.where(ExamSession.id != exclude)
    track_id = db.session.scalar(query.order_by(ExamSession.created_at).limit(1))
    return db.session.get(Track, track_id) if track_id is not None else None


def assign_track(session: ExamSession, exam: Exam, track: Track) -> None:
    """Give the session its track, and with it its paper and pass rules. Only before the
    exam starts: from then on the track is locked."""
    if session.started_at is not None:
        raise ExamError("Your track is fixed once the exam has started.", "track_id", 409,
                        "track_locked")
    session.track = track
    session.track_id, session.track_name = track.id, track.name
    session.paper = build_paper(exam, session.id, track)
    session.policy = policy_of(exam, track)
    session.answers = {}


def paper_sections(session: ExamSession) -> list[dict]:
    """The paper's sections with their question ids, as grading.grade() takes them. Papers
    from before version 5 have none, and are marked as one block."""
    paper = session.paper or {}
    out = []
    for section in paper.get("sections") or []:
        ids = [q["id"] for q in paper.get("questions", []) if q.get("section") == section["id"]]
        out.append({**section, "question_ids": ids})
    return out


def paper_questions(session: ExamSession) -> list[Question]:
    """The session's questions in the order the candidate saw them."""
    if not session.paper:
        return []
    ids = [item["id"] for item in session.paper.get("questions", [])]
    found = {q.id: q for q in db.session.scalars(select(Question).where(Question.id.in_(ids)))}
    return [found[qid] for qid in ids if qid in found]


def candidate_paper(session: ExamSession, hidden_sections: frozenset = frozenset()) -> dict:
    """The outline of this candidate's paper, with the answers saved so far: which questions,
    in which order, never what they say (see :func:`question_content`). Questions of
    ``hidden_sections`` (sections not opened yet) are left out."""
    questions = {q.id: q for q in paper_questions(session)}
    out = []
    for item in session.paper.get("questions", []):
        q = questions.get(item["id"])
        if q is None or item.get("section") in hidden_sections:
            continue
        out.append({
            "id": q.id,
            "number": len(out) + 1,
            "section": item.get("section"),
            "multi": bool(item.get("multi")),
            "marks": float(q.marks),
            "negative_marks": float(q.negative_marks),
            # An option's id is its place in the exam as written, which says nothing
            # about whether it is right.
            "options": [{"id": i} for i in item["options"] if 0 <= i < len(q.options)],
        })
    visible = {q["id"] for q in out}
    answers = {k: v for k, v in (session.answers or {}).items() if k in visible}
    return {"questions": out, "answers": answers}


def question_content(question: Question, item: dict) -> dict:
    """One question as the candidate reads it. Never includes the answer key."""
    return {"id": question.id, "text": question.text, "image": bool(question.image),
            "options": [{"id": i, "text": question.options[i]} for i in item["options"]
                        if 0 <= i < len(question.options)]}


def paper_item(session: ExamSession, question_id: str) -> dict | None:
    for item in (session.paper or {}).get("questions", []):
        if item["id"] == question_id:
            return item
    return None


def option_count(session: ExamSession, question_id: str) -> int | None:
    item = paper_item(session, question_id)
    return None if item is None else len(item["options"])


def normalize_answers(session: ExamSession, raw) -> dict:
    """Keep only valid answers: {question id: option index}. Also reads version 2's
    {"q1": "B"} format, for a candidate whose page was loaded before an upgrade."""
    if not isinstance(raw, dict) or not session.paper:
        return {}
    items = session.paper.get("questions", [])
    by_id = {item["id"]: item for item in items}
    out = {}
    for key, value in raw.items():
        legacy = LEGACY_KEY.match(str(key)) if session.paper.get("legacy") else None
        if legacy:
            number = int(legacy.group(1))
            if not 1 <= number <= len(items) or not isinstance(value, str):
                continue
            key = items[number - 1]["id"]
            letter = value.strip().upper()
            value = LETTERS.index(letter) if len(letter) == 1 and letter in LETTERS else None
        item = by_id.get(key)
        if item is None:
            continue
        if value is None:
            out[key] = None
        elif item.get("multi"):
            picked = chosen_set(value, max(item["options"], default=-1) + 1)
            if isinstance(value, list) and (picked is None or set(picked) <= set(item["options"])):
                out[key] = picked
        elif chosen_index(value, max(item["options"], default=-1) + 1) is not None:
            out[key] = value
    return out


# --------------------------------------------------------------------------- marking

def grade_session(session: ExamSession) -> GradeResult | None:
    """Mark the session and cache the totals on it. None for sessions without a paper."""
    questions = paper_questions(session)
    if not questions:
        return None
    pass_percent = (session.policy or {}).get("pass_percent", 50)
    result = grade(questions, session.answers, pass_percent, paper_sections(session))
    session.marks_awarded = result.awarded
    session.marks_total = result.total
    session.percent = result.percent
    session.passed = result.passed
    session.section_results = [s.to_dict() for s in result.sections] or None
    session.graded_at = utcnow()
    return result


def session_result(session: ExamSession) -> GradeResult | None:
    """The marked result of an ended session, recomputed for display (no caching)."""
    if session.graded_at is None:
        return None
    questions = paper_questions(session)
    if not questions:
        return None
    return grade(questions, session.answers, (session.policy or {}).get("pass_percent", 50),
                 paper_sections(session))


def result_summary(session: ExamSession) -> dict:
    """The cached totals, for lists and live updates. Before marking: how far along it is."""
    questions = len((session.paper or {}).get("questions", []))
    if session.graded_at is None:
        answered = sum(1 for v in (session.answers or {}).values() if v is not None)
        return {"graded": False, "questions": questions, "answered": answered}
    return {
        "graded": True,
        "questions": questions,
        "awarded": float(session.marks_awarded or 0),
        "total": float(session.marks_total or 0),
        "percent": float(session.percent or 0),
        "passed": bool(session.passed),
        "pass_percent": int((session.policy or {}).get("pass_percent", 50)),
        "sections": list(session.section_results or []),
    }


def result_breakdown(session: ExamSession) -> dict | None:
    """Every question with the chosen and the right answer, for reviewers only.

    ``order`` lists the options as this candidate saw them (option ids are their place in
    the exam as written), so letters can match what the candidate saw.
    """
    result = session_result(session)
    if result is None:
        return None
    orders = {item["id"]: item["options"] for item in session.paper.get("questions", [])}
    data = result.to_dict()
    written = [q.id for q in sorted(paper_questions(session), key=lambda q: q.position)]
    data["shuffled_questions"] = [q["id"] for q in data["questions"]] != written
    data["shuffled_options"] = False
    for q in data["questions"]:
        q["order"] = orders.get(q["id"]) or list(range(len(q["options"])))
        if q["order"] != sorted(q["order"]):
            data["shuffled_options"] = True
    return data


# --------------------------------------------------------------------------- validation

def validate_code(value) -> str:
    code = (value or "").strip().upper() if isinstance(value, str) else ""
    if not CODE_PATTERN.match(code):
        raise ExamError("Use 2 to 32 capital letters, digits or dashes, such as MATH-101.",
                        "code")
    return code


def id_documents(exam: Exam) -> list[str]:
    """The ID documents the drive accepts, in ID_DOCUMENTS order (the college ID first)."""
    return list(exam.id_documents) if exam.id_documents else list(ID_DOCUMENTS)


def _id_documents_field(value) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ExamError("Choose the kinds of ID to accept.", "id_documents")
    unknown = set(value) - set(ID_DOCUMENTS)
    if unknown:
        raise ExamError("Choose from the kinds of ID shown.", "id_documents")
    if not value:
        raise ExamError("Accept at least one kind of ID.", "id_documents")
    return [kind for kind in ID_DOCUMENTS if kind in value]


def apply_exam_fields(exam: Exam, data: dict, partial: bool = False) -> None:
    """Validate the admin's input and write it onto ``exam``."""
    if not partial or "name" in data:
        exam.name = text_field(data, "name", 120, "Name")
    if not partial or "code" in data:
        code = validate_code(data.get("code"))
        if code != exam.code:
            clash = db.session.scalar(select(Exam.id).where(Exam.code == code))
            if clash is not None and clash != exam.id:
                raise ExamError("Another drive already uses this code.", "code", 409)
            if exam.id is not None and exam_locked(exam):
                raise ExamError("The code can't change once candidates have used it.", "code",
                                409, "exam_locked")
            exam.code = code
    for key, (lo, hi) in SETTING_LIMITS.items():
        if key in data:
            setattr(exam, key, int_field(data, key, lo, hi))
    for key, allowed in CHOICES.items():
        if key in data:
            if data[key] not in allowed:
                raise ExamError("Choose one of the options.", key)
            setattr(exam, key, data[key])
    for key in FLAGS:
        if key in data:
            if not isinstance(data[key], bool):
                raise ExamError("Must be true or false.", key)
            setattr(exam, key, data[key])
    if "id_documents" in data:
        exam.id_documents = _id_documents_field(data["id_documents"])
    if exam.active and data.get("active") is True:
        ensure_ready(exam)


def _tags(value) -> list[str] | None:
    if value in (None, "", []):
        return None
    if isinstance(value, str):
        value = value.split(",")
    if not isinstance(value, list) or not all(isinstance(t, str) for t in value):
        raise ExamError("Tags are words separated by commas.", "tags")
    tags = []
    for tag in (t.strip() for t in value):
        if tag and tag.casefold() not in (t.casefold() for t in tags):
            if len(tag) > MAX_TAG_LEN:
                raise ExamError(f"A tag can be at most {MAX_TAG_LEN} characters.", "tags")
            tags.append(tag)
    if len(tags) > MAX_TAGS:
        raise ExamError(f"Use at most {MAX_TAGS} tags.", "tags")
    return tags or None


def validate_question(data: dict) -> dict:
    """Check one question: text, 2-6 distinct options, the right number of correct ones
    (exactly one for single, at least one for multi), sensible marks, and the extras."""
    if not isinstance(data, dict):
        raise ExamError("Expected a question.")
    text = text_field(data, "text", 4000, "Question")
    kind = data.get("kind") or "single"
    if kind not in QUESTION_KINDS:
        raise ExamError("A question is single or multiple answer.", "kind")
    options = data.get("options")
    if not isinstance(options, list) or not MIN_OPTIONS <= len(options) <= MAX_OPTIONS:
        raise ExamError(f"Give {MIN_OPTIONS} to {MAX_OPTIONS} options.", "options")
    texts, correct = [], []
    for i, option in enumerate(options):
        if not isinstance(option, dict) or not isinstance(option.get("text"), str):
            raise ExamError("Each option needs its text.", "options")
        value = option["text"].strip()
        if not value:
            raise ExamError(f"Option {LETTERS[i]} is empty.", "options")
        if len(value) > 1000:
            raise ExamError(f"Option {LETTERS[i]} can be at most 1000 characters.", "options")
        if value.casefold() in (t.casefold() for t in texts):
            raise ExamError(f"Option {LETTERS[i]} repeats an earlier option.", "options")
        texts.append(value)
        if option.get("correct") is True:
            correct.append(i)
    if kind == "single" and len(correct) != 1:
        raise ExamError("Mark exactly one option as correct.", "correct")
    if kind == "multi" and not correct:
        raise ExamError("Mark at least one option as correct.", "correct")
    marks = marks_field(data, "marks", Decimal("0.01"), Decimal(100), "Marks")
    negative = marks_field({"negative_marks": data.get("negative_marks", 0)}, "negative_marks",
                           Decimal(0), Decimal(100), "Negative marks")
    if negative > marks:
        raise ExamError("Negative marks can't be more than the question's marks.",
                        "negative_marks")
    partial = data.get("partial_marks", False)
    if not isinstance(partial, bool):
        raise ExamError("Must be true or false.", "partial_marks")
    difficulty = data.get("difficulty") or None
    if difficulty is not None and difficulty not in DIFFICULTIES:
        raise ExamError("Difficulty is easy, medium, hard or expert.", "difficulty")
    explanation = _optional_text(data, "explanation", 4000, "The explanation")
    active = data.get("active", True)
    if not isinstance(active, bool):
        raise ExamError("Must be true or false.", "active")
    return {"text": text, "kind": kind, "options": texts, "correct_index": correct[0],
            "correct_options": correct if kind == "multi" else None,
            "partial_marks": partial and kind == "multi", "marks": marks,
            "negative_marks": negative, "difficulty": difficulty, "tags": _tags(data.get("tags")),
            "explanation": explanation,
            "topic": _optional_text(data, "topic", MAX_TOPIC_LEN, "A topic"),
            "source": _optional_text(data, "source", MAX_SOURCE_LEN, "The source"),
            "active": active}


def _optional_text(data: dict, key: str, max_len: int, label: str) -> str | None:
    value = data.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or len(value.strip()) > max_len:
        raise ExamError(f"{label} can be at most {max_len} characters.", key)
    return value.strip() or None


# --------------------------------------------------------------------------- admin helpers

def session_count(exam: Exam) -> int:
    return db.session.scalar(
        select(func.count()).select_from(ExamSession).where(ExamSession.exam_id == exam.id)
    ) or 0


def live_count(exam: Exam) -> int:
    return db.session.scalar(select(func.count()).select_from(ExamSession).where(
        ExamSession.exam_id == exam.id, ExamSession.status == "live")) or 0


def confirm_lock_mode(exam: Exam, data: dict) -> None:
    """Candidates in the exam read the old rules, so changing them takes a second yes."""
    mode = data.get("lock_mode")
    if mode not in LOCK_MODES or mode == exam.lock_mode or data.get("confirm_live") is True:
        return
    live = live_count(exam)
    if live:
        raise ExamError(
            f"{live} {'candidate is' if live == 1 else 'candidates are'} in this drive now. The "
            "new setting applies the next time one of their exams would lock.", "lock_mode", 409,
            "live_sessions", live=live)


def exam_locked(exam: Exam) -> bool:
    """Questions, sections and the code are fixed once anyone has checked in to the drive."""
    return session_count(exam) > 0


def ensure_unlocked(exam: Exam) -> None:
    if exam_locked(exam):
        raise ExamError("Candidates have already taken this drive, so its questions and "
                        "sections can't change. Duplicate it to make an editable copy.", None,
                        409, "exam_locked")


def unused_code(base: str) -> str:
    taken = set(db.session.scalars(select(Exam.code)))
    for n in range(2, 1000):
        suffix = f"-{n}"
        candidate = base[: 32 - len(suffix)] + suffix
        if candidate not in taken:
            return candidate
    return new_uuid()[:8].upper()


def new_exam() -> Exam:
    return Exam(**EXAM_DEFAULTS)


def new_drive() -> Exam:
    """A new drive: closed, with the standard tracks and their placeholder questions."""
    exam = new_exam()
    add_default_tracks(exam)
    return exam


def duplicate_exam(exam: Exam, code: str | None = None, name: str | None = None) -> Exam:
    copy = new_exam()
    apply_exam_fields(copy, {
        "code": code or unused_code(exam.code),
        "name": name or f"Copy of {exam.name}"[:120],
        **{key: getattr(exam, key) for key in (*SETTING_LIMITS, *FLAGS, *CHOICES)
           if key != "active"},
        "id_documents": id_documents(exam),
    })
    copy_structure(exam, copy)
    db.session.add(copy)
    return copy


def question_dict(q: Question) -> dict:
    """Admin view of a question, including which options are correct."""
    correct = q.correct_set
    return {
        "id": q.id,
        "section_id": q.section_id,
        "position": q.position,
        "kind": q.kind,
        "text": q.text,
        "options": [{"text": t, "correct": i in correct} for i, t in enumerate(q.options)],
        "marks": float(q.marks),
        "negative_marks": float(q.negative_marks),
        "partial_marks": q.partial_marks,
        "difficulty": q.difficulty,
        "tags": list(q.tags or []),
        "explanation": q.explanation,
        "topic": q.topic,
        "source": q.source,
        "external_id": q.external_id,
        "active": is_active(q),
        # Changes with the image, so the admin page's cached copy is never a stale one.
        "image": q.image.rsplit("/", 1)[-1][:8] if q.image else None,
        "placeholder": is_placeholder(q),
    }


def exam_dict(exam: Exam, origin: str = "", with_questions: bool = False) -> dict:
    sessions = session_count(exam)
    pools = pool_sections(exam)
    drawable = [q for p in pools for q in active_questions(p)]
    data = {
        "id": exam.id,
        "code": exam.code,
        "name": exam.name,
        **{key: getattr(exam, key) for key in (*SETTING_LIMITS, *FLAGS, *CHOICES)},
        "id_documents": id_documents(exam),
        "question_count": len(drawable),
        "inactive_count": sum(1 for p in pools for q in p.questions if not is_active(q)),
        # The whole bank; a track's paper may draw only some of it.
        "total_marks": float(sum((q.marks for q in drawable), Decimal(0))),
        "track_count": sum(1 for t in exam.tracks if t.enabled),
        "placeholders": placeholder_count(exam),
        "problems": readiness(exam),
        "listed": len(exam.roster_entries),
        "session_count": sessions,
        "locked": sessions > 0,
        "link": f"{origin}/?code={exam.code}",
        "created_at": iso(exam.created_at),
        "updated_at": iso(exam.updated_at),
    }
    if with_questions:
        data["tracks"] = [track_dict(t) for t in exam.tracks]
        bank = [q for p in pools for q in p.questions]
        data["questions_inline"] = len(bank) <= INLINE_QUESTIONS
        if data["questions_inline"]:
            data["questions"] = [question_dict(q) for q in bank]
    return data


def find_exam(code: str) -> Exam | None:
    return db.session.scalar(select(Exam).where(Exam.code == code))
