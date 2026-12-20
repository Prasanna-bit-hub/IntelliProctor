"""Exams and questions: seeding, validation, each candidate's paper, and marking sessions.

The answer key (``Question.correct_index``) is only ever read here and in the admin area.
Nothing in this module that builds candidate responses includes it.
"""

from __future__ import annotations

import logging
import random
import re
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from .extensions import db
from .grading import GradeResult, grade
from .models import Exam, ExamSession, Question, iso, new_uuid, utcnow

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
}
FLAGS = ("shuffle_questions", "shuffle_options", "show_result_to_candidate", "active")
# A new exam starts closed, with these settings, until the admin changes them.
EXAM_DEFAULTS = {"duration_min": 20, "pass_percent": 50, "eligibility_min_integrity": 70,
                 "auto_end_below": 50, "max_resumes": 1, "shuffle_questions": False,
                 "shuffle_options": False, "show_result_to_candidate": False, "active": False}
POLICY_KEYS = ("pass_percent", "eligibility_min_integrity", "auto_end_below", "max_resumes",
               "show_result_to_candidate")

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


class ExamError(ValueError):
    """A request the admin can fix; ``field`` names the input at fault, if any."""

    def __init__(self, message: str, field: str | None = None, status: int = 400,
                 code: str = "invalid_field"):
        super().__init__(message)
        self.message, self.field, self.status, self.code = message, field, status, code

    def to_dict(self) -> dict:
        body = {"error": self.code, "message": self.message}
        if self.field:
            body["field"] = self.field
        return body


# --------------------------------------------------------------------------- seeding

def seed_exams(configured: Mapping[str, dict]) -> int:
    """On the first start (no exams yet), create the sample exam and any ``EXAM_CODES``.

    After that the database is the only source of exams and ``EXAM_CODES`` is ignored.
    The sample exam gets its five questions and is open; other codes start closed and
    empty, for an admin to fill in.
    """
    if db.session.scalar(select(func.count()).select_from(Exam)):
        return 0
    demo = configured.get(DEMO_CODE, {})
    exams = [Exam(**{**EXAM_DEFAULTS, "code": DEMO_CODE, "name": demo.get("name") or "Sample Exam",
                     "duration_min": demo.get("duration_min") or 20, "active": True})]
    for position, (text, options, correct) in enumerate(DEMO_QUESTIONS):
        exams[0].questions.append(Question(position=position, text=text, options=options,
                                           correct_index=correct, marks=Decimal(1),
                                           negative_marks=Decimal(0)))
    for code, exam in configured.items():
        if code != DEMO_CODE:
            exams.append(Exam(**{**EXAM_DEFAULTS, "code": code, "name": exam["name"],
                                 "duration_min": exam["duration_min"]}))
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
        session.policy = policy_of(exam)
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

def policy_of(exam: Exam) -> dict:
    # identity_check: sessions from version 3 on check a face in before the exam, so one that
    # started without it skipped it (an old page, or on purpose) and the reviewers are told.
    return {**{key: getattr(exam, key) for key in POLICY_KEYS}, "identity_check": True}


def build_paper(exam: Exam, session_id: str) -> dict:
    """This candidate's question and option order, seeded by the session id."""
    # Not a secret: the shuffle only has to be fair and repeatable, and an option's place
    # says nothing about whether it is right.
    rng = random.Random(f"intelliproctor-paper:{session_id}")  # noqa: S311
    questions = list(exam.questions)
    if exam.shuffle_questions:
        rng.shuffle(questions)
    paper = []
    for q in questions:
        order = list(range(len(q.options)))
        if exam.shuffle_options:
            rng.shuffle(order)
        paper.append({"id": q.id, "options": order})
    return {"questions": paper}


def paper_questions(session: ExamSession) -> list[Question]:
    """The session's questions in the order the candidate saw them."""
    if not session.paper:
        return []
    ids = [item["id"] for item in session.paper.get("questions", [])]
    found = {q.id: q for q in db.session.scalars(select(Question).where(Question.id.in_(ids)))}
    return [found[qid] for qid in ids if qid in found]


def candidate_paper(session: ExamSession) -> dict:
    """Questions as the candidate sees them. Never includes the answer key."""
    questions = {q.id: q for q in paper_questions(session)}
    out = []
    for item in session.paper.get("questions", []):
        q = questions.get(item["id"])
        if q is None:
            continue
        out.append({
            "id": q.id,
            "number": len(out) + 1,
            "text": q.text,
            "marks": float(q.marks),
            "negative_marks": float(q.negative_marks),
            # An option's id is its place in the exam as written, which says nothing
            # about whether it is right.
            "options": [{"id": i, "text": q.options[i]} for i in item["options"]
                        if 0 <= i < len(q.options)],
        })
    return {"questions": out, "answers": dict(session.answers or {})}


def option_count(session: ExamSession, question_id: str) -> int | None:
    for item in (session.paper or {}).get("questions", []):
        if item["id"] == question_id:
            return len(item["options"])
    return None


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
        elif isinstance(value, int) and not isinstance(value, bool) and value in item["options"]:
            out[key] = value
    return out


# --------------------------------------------------------------------------- marking

def grade_session(session: ExamSession) -> GradeResult | None:
    """Mark the session and cache the totals on it. None for sessions without a paper."""
    questions = paper_questions(session)
    if not questions:
        return None
    pass_percent = (session.policy or {}).get("pass_percent", 50)
    result = grade(questions, session.answers, pass_percent)
    session.marks_awarded = result.awarded
    session.marks_total = result.total
    session.percent = result.percent
    session.passed = result.passed
    session.graded_at = utcnow()
    return result


def session_result(session: ExamSession) -> GradeResult | None:
    """The marked result of an ended session, recomputed for display (no caching)."""
    if session.graded_at is None:
        return None
    questions = paper_questions(session)
    if not questions:
        return None
    return grade(questions, session.answers, (session.policy or {}).get("pass_percent", 50))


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

def _text(data: dict, key: str, max_len: int, label: str) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ExamError(f"{label} is required.", key)
    value = value.strip()
    if len(value) > max_len:
        raise ExamError(f"{label} can be at most {max_len} characters.", key)
    return value


def _int(data: dict, key: str, lo: int, hi: int) -> int:
    value = data.get(key)
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        value = int(value)
    if isinstance(value, bool) or not isinstance(value, int) or not lo <= value <= hi:
        raise ExamError(f"Enter a whole number from {lo} to {hi}.", key)
    return value


def _marks(data: dict, key: str, lo: Decimal, hi: Decimal, label: str) -> Decimal:
    value = data.get(key)
    try:
        if isinstance(value, bool) or value is None or value == "":
            raise InvalidOperation
        number = Decimal(str(value).strip())
    except InvalidOperation:
        raise ExamError(f"{label} must be a number.", key) from None
    if not number.is_finite() or number.as_tuple().exponent < -2:
        raise ExamError(f"{label} can have at most two decimal places.", key)
    if not lo <= number <= hi:
        raise ExamError(f"{label} must be from {lo} to {hi}.", key)
    return number


def validate_code(value) -> str:
    code = (value or "").strip().upper() if isinstance(value, str) else ""
    if not CODE_PATTERN.match(code):
        raise ExamError("Use 2 to 32 capital letters, digits or dashes, such as MATH-101.",
                        "code")
    return code


def apply_exam_fields(exam: Exam, data: dict, partial: bool = False) -> None:
    """Validate the admin's input and write it onto ``exam``."""
    if not partial or "name" in data:
        exam.name = _text(data, "name", 120, "Name")
    if not partial or "code" in data:
        code = validate_code(data.get("code"))
        if code != exam.code:
            clash = db.session.scalar(select(Exam.id).where(Exam.code == code))
            if clash is not None and clash != exam.id:
                raise ExamError("Another exam already uses this code.", "code", 409)
            if exam.id is not None and exam_locked(exam):
                raise ExamError("The code can't change once candidates have used it.", "code",
                                409, "exam_locked")
            exam.code = code
    for key, (lo, hi) in SETTING_LIMITS.items():
        if key in data:
            setattr(exam, key, _int(data, key, lo, hi))
    for key in FLAGS:
        if key in data:
            if not isinstance(data[key], bool):
                raise ExamError("Must be true or false.", key)
            setattr(exam, key, data[key])
    if exam.active and not exam.questions:
        raise ExamError("Add at least one question before opening this exam to candidates.",
                        "active", 409, "no_questions")


def validate_question(data: dict) -> dict:
    """Check one question: text, 2-6 distinct options, exactly one correct, sensible marks."""
    if not isinstance(data, dict):
        raise ExamError("Expected a question.")
    text = _text(data, "text", 2000, "Question")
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
        if len(value) > 500:
            raise ExamError(f"Option {LETTERS[i]} can be at most 500 characters.", "options")
        if value.casefold() in (t.casefold() for t in texts):
            raise ExamError(f"Option {LETTERS[i]} repeats an earlier option.", "options")
        texts.append(value)
        if option.get("correct") is True:
            correct.append(i)
    if len(correct) != 1:
        raise ExamError("Mark exactly one option as correct.", "correct")
    marks = _marks(data, "marks", Decimal("0.01"), Decimal(100), "Marks")
    negative = _marks({"negative_marks": data.get("negative_marks", 0)}, "negative_marks",
                      Decimal(0), Decimal(100), "Negative marks")
    if negative > marks:
        raise ExamError("Negative marks can't be more than the question's marks.",
                        "negative_marks")
    return {"text": text, "options": texts, "correct_index": correct[0], "marks": marks,
            "negative_marks": negative}


# --------------------------------------------------------------------------- admin helpers

def session_count(exam: Exam) -> int:
    return db.session.scalar(
        select(func.count()).select_from(ExamSession).where(ExamSession.exam_id == exam.id)
    ) or 0


def exam_locked(exam: Exam) -> bool:
    """Questions and the code are fixed once anyone has checked in to the exam."""
    return session_count(exam) > 0


def ensure_unlocked(exam: Exam) -> None:
    if exam_locked(exam):
        raise ExamError("Candidates have already taken this exam, so its questions can't "
                        "change. Duplicate it to make an editable copy.", None, 409,
                        "exam_locked")


def renumber(exam: Exam) -> None:
    for position, q in enumerate(exam.questions):
        q.position = position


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


def duplicate_exam(exam: Exam, code: str | None = None, name: str | None = None) -> Exam:
    copy = new_exam()
    apply_exam_fields(copy, {
        "code": code or unused_code(exam.code),
        "name": name or f"Copy of {exam.name}"[:120],
        **{key: getattr(exam, key) for key in (*SETTING_LIMITS, *FLAGS) if key != "active"},
    })
    for q in exam.questions:
        copy.questions.append(Question(position=q.position, text=q.text, options=list(q.options),
                                       correct_index=q.correct_index, marks=q.marks,
                                       negative_marks=q.negative_marks))
    db.session.add(copy)
    return copy


def question_dict(q: Question) -> dict:
    """Admin view of a question, including which option is correct."""
    return {
        "id": q.id,
        "position": q.position,
        "text": q.text,
        "options": [{"text": t, "correct": i == q.correct_index} for i, t in enumerate(q.options)],
        "marks": float(q.marks),
        "negative_marks": float(q.negative_marks),
    }


def exam_dict(exam: Exam, origin: str = "", with_questions: bool = False) -> dict:
    sessions = session_count(exam)
    data = {
        "id": exam.id,
        "code": exam.code,
        "name": exam.name,
        **{key: getattr(exam, key) for key in (*SETTING_LIMITS, *FLAGS)},
        "question_count": len(exam.questions),
        "total_marks": float(sum((q.marks for q in exam.questions), Decimal(0))),
        "session_count": sessions,
        "locked": sessions > 0,
        "link": f"{origin}/?code={exam.code}",
        "created_at": iso(exam.created_at),
        "updated_at": iso(exam.updated_at),
    }
    if with_questions:
        data["questions"] = [question_dict(q) for q in exam.questions]
    return data


def find_exam(code: str) -> Exam | None:
    return db.session.scalar(select(Exam).where(Exam.code == code))
