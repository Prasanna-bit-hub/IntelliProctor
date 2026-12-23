"""Who may check in: attempts, blocks and retakes. The one place that decides it.

A candidate is their ID in one drive: ``candidate_key`` (trimmed, upper case) with the drive's
code. The name is only shown. At check-in the first rule that applies wins:

1. **live**: a session of theirs is still going. Refused, unless the request carries that
   session's own token (the same browser coming back).
2. **blocked**: a reviewer blocked the ID, for this drive or for all, or rejected its ID card.
3. A **grant** is waiting (a reviewer allowed a retake, or unflagged an attempt that ended
   early): let in.
4. **review**: the last attempt is Flagged, or was ended by the server or a reviewer.
5. The drive's ``attempts_allowed`` aren't used up: let in.
6. **used**: they are, and the last attempt was submitted. If it was cut off instead (the
   connection dropped), it's **review**: only a reviewer can resume it or allow another.

A grant is used up by the check-in that needed it. A session that never began (the page was
closed during the setup check) isn't an attempt, unless it was flagged or a reviewer ended it.

What a refused candidate is told never says why: see REFUSALS. Blocked and review look the
same to them, with a reference code a reviewer can search for.
"""

from __future__ import annotations

import hashlib
import hmac
import threading
from collections import defaultdict
from collections.abc import Iterable, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from flask import current_app
from sqlalchemy import func, or_, select, update

from .audit import SYSTEM, log_dict, log_entry
from .extensions import db
from .models import (
    CandidateAccess,
    Event,
    Exam,
    ExamSession,
    IdVerification,
    RosterPhoto,
    SessionLog,
    candidate_key,
    iso,
    new_uuid,
    utcnow,
)
from .rules import rule_for

NOTE_MAX = 500
DUPLICATE_EVENT = "duplicate_checkin"
# Somebody pressing the button again and again is one entry in the log, not fifty.
REPEAT_GAP = timedelta(seconds=60)
# Session log entries that belong to the candidate ID, not to one session: the pages and the
# PDF show them together, across the attempts, as the access history.
HISTORY = ("unflagged", "retake_allowed", "retake_withdrawn", "retake_started", "access_blocked",
           "access_unblocked", "checkin_refused", "name_differs")
ENDED_EARLY = ("auto_ended", "terminated")

# state: (HTTP status, error code, what the candidate reads)
_ON_HOLD = (403, "attempt_blocked", "You can’t take this exam right now. Your previous attempt "
            "is being reviewed.")
REFUSALS = {
    "live": (409, "already_live", "This candidate ID is already in an exam."),
    "blocked": _ON_HOLD,
    "review": _ON_HOLD,
    "used": (409, "attempts_used", "You’ve already completed this exam."),
}


class AccessError(ValueError):
    def __init__(self, code: str, message: str, status: int = 409):
        super().__init__(message)
        self.code, self.message, self.status = code, message, status


# --------------------------------------------------------------------------- the decision

def is_attempt(session) -> bool:
    """Whether a session uses up one of the candidate's attempts."""
    return (session.status == "live" or session.started_at is not None
            or session.final_verdict == "FLAGGED"
            or session.end_reason in ("admin", "id_rejected"))


def on_hold(session) -> bool:
    """Whether a reviewer has to act before the candidate may try again after this attempt."""
    return (session.final_verdict == "FLAGGED" or session.status == "auto_ended"
            or (session.status == "terminated" and session.end_reason != "connection_lost"))


@dataclass(frozen=True)
class Decision:
    state: str  # open, live, blocked, review or used
    uses_grant: bool = False


def decide(sessions: Sequence, *, allowed: int, extra: int = 0, blocked: bool = False) -> Decision:
    """The rules at the top, from one candidate's sessions in a drive, oldest first."""
    if any(s.status == "live" for s in sessions):
        return Decision("live")
    if blocked:
        return Decision("blocked")
    attempts = [s for s in sessions if is_attempt(s)]
    last = attempts[-1] if attempts else None
    used_up = len(attempts) >= allowed
    if last is None:
        return Decision("open")
    if extra > 0:
        return Decision("open", uses_grant=used_up or on_hold(last))
    if on_hold(last):
        return Decision("review")
    if not used_up:
        return Decision("open")
    return Decision("used" if last.status == "completed" else "review")


# --------------------------------------------------------------------------- the facts

_KEY = func.coalesce(ExamSession.candidate_key, func.upper(func.trim(ExamSession.candidate_id)))
_COLUMNS = (ExamSession.id, ExamSession.exam_code, _KEY.label("key"), ExamSession.candidate_name,
            ExamSession.attempt_no, ExamSession.status, ExamSession.end_reason,
            ExamSession.started_at, ExamSession.created_at, ExamSession.final_verdict)


def key_of(session: ExamSession) -> str:
    return session.candidate_key or candidate_key(session.candidate_id)


@dataclass
class Facts:
    """Everything the decision needs about one candidate ID in one drive."""

    code: str
    key: str
    allowed: int = 1
    sessions: list = field(default_factory=list)  # rows of _COLUMNS, oldest first
    here: CandidateAccess | None = None  # this drive's row
    everywhere: CandidateAccess | None = None  # the row for all exams
    rejected_at: datetime | None = None  # their ID card was rejected in this drive
    refused_at: datetime | None = None  # the last time a check-in was refused

    @property
    def block(self) -> dict | None:
        """Why the ID can't check in, whoever set it, or None."""
        for row, all_exams in ((self.everywhere, True), (self.here, False)):
            if row is not None and row.status == "blocked":
                return {"all_exams": all_exams, "reason": row.reason, "by": row.by,
                        "at": iso(row.at), "source": "reviewer"}
        lifted = self.here is not None and self.here.at is not None and self.rejected_at \
            and self.here.at >= self.rejected_at
        if self.rejected_at and not lifted:
            return {"all_exams": False, "reason": "Their ID was rejected.", "by": None,
                    "at": iso(self.rejected_at), "source": "id_check"}
        return None

    @property
    def extra(self) -> int:
        return self.here.extra_attempts if self.here is not None else 0

    @property
    def attempts(self) -> list:
        return [s for s in self.sessions if is_attempt(s)]

    @property
    def last(self):
        """The attempt that counts now: the newest, or the newest session if none counts."""
        attempts = self.attempts
        return attempts[-1] if attempts else self.sessions[-1] if self.sessions else None

    @property
    def decision(self) -> Decision:
        return decide(self.sessions, allowed=self.allowed, extra=self.extra,
                      blocked=self.block is not None)

    def summary(self, session: ExamSession) -> dict:
        """What the sessions list needs about this session's candidate ID. ``attempts`` is
        how many they have in all: the drive's, or those already made if that's more, and the
        ones a reviewer has granted since."""
        latest = self.last is not None and self.last.id == session.id
        block = self.block
        number = session.attempt_no or 1
        made = max(len(self.attempts), number if latest else 0)
        # A refusal from before this attempt was about the one before it.
        refused = (self.refused_at if latest and self.refused_at
                   and self.refused_at >= session.created_at else None)
        return {"attempt": number,
                "attempts": max(self.allowed, made) + self.extra,
                "latest": latest, "state": self.decision.state if latest else "past",
                "blocked": block is not None,
                "all_exams": bool(block and block["all_exams"]),
                "counts": is_attempt(session),
                "unflag_grants": (session.final_verdict == "FLAGGED"
                                  and unflag_grants(session, self)),
                "reference": reference(self.code, self.key),
                "refused_at": iso(refused)}


def reference(code: str, key: str) -> str:
    """The short code a refused candidate quotes. It's made from the ID with the server's
    key, so it says nothing by itself; reviewers find it with the sessions search."""
    secret = str(current_app.config["SECRET_KEY"]).encode()
    digest = hmac.new(secret, f"access:{code}:{key}".encode(), hashlib.sha256).hexdigest()
    return f"IP-{digest[:4].upper()}"


def load_facts(pairs: Iterable[tuple[str, str]]) -> dict[tuple[str, str], Facts]:
    """Facts for many (exam code, candidate key) pairs in a handful of queries."""
    facts = {pair: Facts(*pair) for pair in set(pairs)}
    if not facts:
        return facts
    codes = {code for code, _ in facts}
    keys = {key for _, key in facts}
    exam_codes = {}
    for exam_id, code, allowed in db.session.execute(
            select(Exam.id, Exam.code, Exam.attempts_allowed).where(Exam.code.in_(codes))):
        exam_codes[exam_id] = code
        for pair, item in facts.items():
            if pair[0] == code:
                item.allowed = allowed
    for row in db.session.execute(
            select(*_COLUMNS).where(ExamSession.exam_code.in_(codes), _KEY.in_(keys))
            .order_by(ExamSession.created_at, ExamSession.id)):
        if (row.exam_code, row.key) in facts:
            facts[row.exam_code, row.key].sessions.append(row)
    for row in db.session.scalars(
            select(CandidateAccess).where(CandidateAccess.candidate_key.in_(keys))):
        for (code, key), item in facts.items():
            if key != row.candidate_key:
                continue
            if row.exam_id is None:
                item.everywhere = row
            elif exam_codes.get(row.exam_id) == code:
                item.here = row
    for code, key, at in db.session.execute(
            select(ExamSession.exam_code, _KEY, func.max(IdVerification.decided_at))
            .join(IdVerification).where(IdVerification.state == "rejected",
                                        ExamSession.exam_code.in_(codes), _KEY.in_(keys))
            .group_by(ExamSession.exam_code, _KEY)):
        if (code, key) in facts:
            facts[code, key].rejected_at = at
    for code, key, at in db.session.execute(
            select(ExamSession.exam_code, _KEY, func.max(SessionLog.at))
            .join(SessionLog).where(SessionLog.kind == "checkin_refused",
                                    ExamSession.exam_code.in_(codes), _KEY.in_(keys))
            .group_by(ExamSession.exam_code, _KEY)):
        if (code, key) in facts:
            facts[code, key].refused_at = at
    return facts


def facts_for(code: str, key: str) -> Facts:
    return load_facts([(code, key)])[code, key]


def session_facts(session: ExamSession) -> Facts:
    return facts_for(session.exam_code, key_of(session))


def summaries(sessions: Sequence[ExamSession]) -> dict[str, dict]:
    """{session id: summary} for the sessions list."""
    pairs = {s.id: (s.exam_code, key_of(s)) for s in sessions}
    facts = load_facts(pairs.values())
    return {s.id: facts[pairs[s.id]].summary(s) for s in sessions}


def summary(session: ExamSession) -> dict:
    if session.status != "live":
        return session_facts(session).summary(session)
    # Sent with every event and heartbeat of a running exam, when only a reviewer's decision
    # can change it, so it's one query instead of five.
    facts = Facts(session.exam_code, key_of(session), sessions=[session],
                  allowed=session.exam.attempts_allowed if session.exam else 1)
    for row in db.session.scalars(select(CandidateAccess).where(
            CandidateAccess.candidate_key == facts.key,
            or_(CandidateAccess.exam_id.is_(None), CandidateAccess.exam_id == session.exam_id))):
        if row.exam_id is None:
            facts.everywhere = row
        else:
            facts.here = row
    return facts.summary(session)


# --------------------------------------------------------------------------- at check-in

# Two check-ins with the same ID at the same moment must not both pass the rules, so a
# decision and what it leads to happen one at a time per candidate. A lock in this process is
# enough: the app runs as one (see CLAUDE.md, Server).
_LOCKS = [threading.RLock() for _ in range(256)]


@contextmanager
def candidate_lock(code: str, key: str):
    with _LOCKS[hash((code, key)) % len(_LOCKS)]:
        yield


def _name(value: str) -> str:
    return " ".join((value or "").split()).casefold()


def number_attempt(session: ExamSession, facts: Facts) -> None:
    """Give a new session its place in the chain, and say when the name isn't the same."""
    attempts = facts.attempts
    previous = attempts[-1] if attempts else None
    session.attempt_no = max((s.attempt_no or 1 for s in attempts), default=0) + 1
    session.previous_session_id = previous.id if previous else None
    if previous and _name(previous.candidate_name) != _name(session.candidate_name):
        log_entry(session, "name_differs", previous=previous.candidate_name,
                  attempt=previous.attempt_no or 1)


def use_grant(facts: Facts) -> None:
    """The check-in used the extra attempt a reviewer granted."""
    facts.here.extra_attempts = max(facts.here.extra_attempts - 1, 0)
    last = db.session.get(ExamSession, facts.last.id)
    log_entry(last, "retake_started", attempt=(facts.last.attempt_no or 1) + 1)


def log_duplicate(live: ExamSession, typed_name: str, now: datetime | None = None) -> Event | None:
    """Someone else tried to check in with the ID of a session that's going: a High event on
    it, worth no points (a stranger typing an ID mustn't cost the candidate anything). None
    when it only adds to an event from the last minute."""
    now = now or utcnow()
    last = next((e for e in reversed(live.events) if e.type == DUPLICATE_EVENT), None)
    if last is not None and now - last.started_at < REPEAT_GAP:
        last.meta = {**(last.meta or {}), "tries": (last.meta or {}).get("tries", 1) + 1}
        return None
    severity = rule_for(DUPLICATE_EVENT)["severity"]
    event = Event(id=new_uuid(), type=DUPLICATE_EVENT, severity=severity, started_at=now,
                  duration_ms=0, ongoing=False,
                  meta={"typed_name": typed_name, "tries": 1})
    live.events.append(event)
    return event


def log_refused(facts: Facts, now: datetime | None = None) -> ExamSession | None:
    """Note on the candidate's latest attempt that they tried again. Returns that session,
    or None when the drive has none of theirs (an ID blocked for all exams)."""
    now = now or utcnow()
    if facts.last is None:
        return None
    session = db.session.get(ExamSession, facts.last.id)
    if facts.refused_at is None or now - facts.refused_at >= REPEAT_GAP:
        log_entry(session, "checkin_refused", at=now)
    return session


# --------------------------------------------------------------------------- reviewers

def clean_note(value) -> str:
    """Every access decision needs a note for the history."""
    if not isinstance(value, str) or not value.strip():
        raise AccessError("note_required", "Add a short note, so other reviewers know why.", 400)
    if len(value.strip()) > NOTE_MAX:
        raise AccessError("invalid_note", f"Keep the note under {NOTE_MAX} characters.", 400)
    return value.strip()


def _exam_id(session: ExamSession) -> int | None:
    return session.exam_id or db.session.scalar(
        select(Exam.id).where(Exam.code == session.exam_code))


def _row(facts: Facts, session: ExamSession) -> CandidateAccess:
    """This drive's row for the candidate, created on the first decision about them."""
    if facts.here is None:
        exam_id = _exam_id(session)
        if exam_id is None:  # without it the row would apply to every exam
            raise AccessError("no_exam", "This session’s exam was deleted, so there’s nothing "
                              "to check in to.")
        facts.here = CandidateAccess(exam_id=exam_id, candidate_key=facts.key,
                                     candidate_id=session.candidate_id.strip(),
                                     status="allowed", extra_attempts=0)
        db.session.add(facts.here)
    return facts.here


def ended_early(session: ExamSession) -> bool:
    return session.status in ENDED_EARLY


def granted_by_unflag(session: ExamSession) -> bool:
    """Whether unflagging this session gave a fresh attempt that hasn't been taken back."""
    balance = 0
    for entry in session.log:
        if entry.kind in ("unflagged", "retake_withdrawn"):
            balance += int((entry.data or {}).get("attempts", 0))
    return balance > 0


def unflag_grants(session: ExamSession, facts: Facts) -> bool:
    """Whether unflagging this session also gives a fresh attempt: it ended early, so they
    never finished; it's their latest; and no other attempt is waiting for them already."""
    return (ended_early(session) and facts.last is not None and facts.last.id == session.id
            and facts.extra == 0
            # One flagged before the exam began stops counting once it's unflagged.
            and (session.started_at is not None or session.end_reason in ("admin", "id_rejected"))
            and not granted_by_unflag(session))


def after_verdict_change(session: ExamSession, was: str, actor: str, note: str | None) -> bool:
    """Call after a reviewer changes a verdict, with the one it had. Unflagging an attempt
    that ended early grants a fresh one; flagging it again takes that back if it wasn't used.
    Returns whether an attempt was granted."""
    flagged = session.final_verdict == "FLAGGED"
    if (was == "FLAGGED") == flagged:
        return False
    facts = session_facts(session)
    if flagged:
        withdraw_grant(session, facts, actor)
        return False
    grants = unflag_grants(session, facts)
    if grants:
        _row(facts, session).extra_attempts += 1
    log_entry(session, "unflagged", actor=actor, note=note, verdict=session.final_verdict,
              attempts=int(grants))
    return grants


def withdraw_grant(session: ExamSession, facts: Facts, actor: str = SYSTEM) -> None:
    """Take back an attempt that unflagging gave, if it's still unused: the session was
    flagged again, or a reviewer resumed it instead."""
    if facts.extra > 0 and granted_by_unflag(session):
        facts.here.extra_attempts -= 1
        log_entry(session, "retake_withdrawn", actor=actor, attempts=-1)


def allow_retake(session: ExamSession, actor: str, note) -> None:
    note = clean_note(note)
    facts = session_facts(session)
    state = facts.decision.state
    if state == "live":
        raise AccessError("session_live", "They’re in the exam now. Allow a retake once it has "
                          "ended.")
    if state == "blocked":
        raise AccessError("id_blocked", "This candidate ID is blocked. Unblock it first.")
    if state == "open":
        raise AccessError("already_allowed", "They can already check in for another attempt.")
    _row(facts, session).extra_attempts += 1
    log_entry(session, "retake_allowed", actor=actor, note=note,
              attempt=(facts.last.attempt_no or 1) + 1)


def block(session: ExamSession, actor: str, note, all_exams: bool = False) -> None:
    note = clean_note(note)
    facts = session_facts(session)
    current = facts.block
    if current and current["source"] == "reviewer" and (current["all_exams"] or not all_exams):
        raise AccessError("already_blocked", "This candidate ID is already blocked.")
    row = facts.everywhere if all_exams else _row(facts, session)
    if row is None:
        row = CandidateAccess(exam_id=None, candidate_key=facts.key,
                              candidate_id=session.candidate_id.strip(), extra_attempts=0)
        db.session.add(row)
    row.status, row.reason, row.by, row.at = "blocked", note, actor, utcnow()
    log_entry(session, "access_blocked", actor=actor, note=note, all_exams=bool(all_exams))


def unblock(session: ExamSession, actor: str, note) -> None:
    """Lift whatever blocks the ID here: this drive's block, the one for all exams, and a
    rejected ID card. The other rules still apply to their next check-in."""
    note = clean_note(note)
    facts = session_facts(session)
    current = facts.block
    if current is None:
        raise AccessError("not_blocked", "This candidate ID isn’t blocked.")
    now = utcnow()
    rows = [row for row in (facts.here, facts.everywhere) if row and row.status == "blocked"]
    if facts.rejected_at is not None:
        rows.append(_row(facts, session))
    for row in rows:
        row.status, row.reason, row.by, row.at = "allowed", note, actor, now
    log_entry(session, "access_unblocked", actor=actor, note=note, at=now,
              all_exams=current["all_exams"])


def unblock_row(row: CandidateAccess, actor: str, note) -> ExamSession | None:
    """Lift one block from the list of blocked IDs, which also has IDs without a session.
    Returns the session it was noted on, if there is one."""
    note = clean_note(note)
    if row.status != "blocked":
        raise AccessError("not_blocked", "This candidate ID isn’t blocked.")
    row.status, row.reason, row.by, row.at = "allowed", note, actor, utcnow()
    query = select(ExamSession).where(row.candidate_key == _KEY)
    if row.exam_id is not None:
        query = query.where(ExamSession.exam_id == row.exam_id)
    session = db.session.scalar(query.order_by(ExamSession.created_at.desc()).limit(1))
    if session is not None:
        log_entry(session, "access_unblocked", actor=actor, note=note,
                  all_exams=row.exam_id is None)
    return session


def blocked_rows() -> list[dict]:
    rows = db.session.execute(
        select(CandidateAccess, Exam).outerjoin(Exam, Exam.id == CandidateAccess.exam_id)
        .where(CandidateAccess.status == "blocked").order_by(CandidateAccess.at.desc())).all()
    return [{"id": row.id, "candidate_id": row.candidate_id, "all_exams": row.exam_id is None,
             "exam_code": exam.code if exam else None, "exam_name": exam.name if exam else None,
             "reason": row.reason, "by": row.by, "at": iso(row.at)} for row, exam in rows]


# --------------------------------------------------------------------------- the attempts

def newer_attempt(session: ExamSession, facts: Facts | None = None) -> bool:
    """Whether the candidate has a later attempt in the same drive, going or over."""
    return any(s.created_at > session.created_at and s.id != session.id
               for s in (facts or session_facts(session)).attempts)


def chain(session: ExamSession) -> list[ExamSession]:
    """Every session of this candidate ID in the drive, oldest first."""
    return list(db.session.scalars(
        select(ExamSession).where(ExamSession.exam_code == session.exam_code,
                                  key_of(session) == _KEY)
        .order_by(ExamSession.created_at, ExamSession.id)))


def history(sessions: Sequence[ExamSession]) -> list[dict]:
    """The access history across a candidate's attempts, oldest first."""
    entries = [{**log_dict(entry), "attempt": s.attempt_no or 1, "session_id": s.id}
               for s in sessions for entry in s.log if entry.kind in HISTORY]
    return sorted(entries, key=lambda e: (e["at"], e["id"] or 0))


def actions(session: ExamSession, facts: Facts) -> dict:
    """Which access decisions the session page offers now, and what they'd do."""
    state = facts.decision.state
    return {"unflag": session.final_verdict == "FLAGGED",
            "unflag_grants": unflag_grants(session, facts),
            "retake": state in ("review", "used"),
            "block": facts.block is None, "unblock": facts.block is not None}


def on_roster(exam: Exam, key: str) -> bool:
    """For drives with Roster only on: the ID is on the candidate list or has a roster photo."""
    if any(entry.candidate_key == key for entry in exam.roster_entries):
        return True
    return db.session.scalar(select(RosterPhoto.id).where(
        RosterPhoto.exam_id == exam.id, RosterPhoto.candidate_key == key).limit(1)) is not None


def forget_session(session: ExamSession) -> None:
    """Before a session is deleted: link the attempt after it to the one before it."""
    db.session.execute(update(ExamSession)
                       .where(ExamSession.previous_session_id == session.id)
                       .values(previous_session_id=session.previous_session_id))


def number_old_sessions() -> int:
    """Number the sessions from before attempts were counted, and link them. Runs at start-up;
    a session from version 2 also gets the key its ID is matched by."""
    missing = db.session.scalars(
        select(ExamSession).where(or_(ExamSession.attempt_no.is_(None),
                                      ExamSession.candidate_key.is_(None)))).all()
    if not missing:
        return 0
    codes = {s.exam_code for s in missing}
    groups: dict[tuple[str, str], list[ExamSession]] = defaultdict(list)
    for s in db.session.scalars(select(ExamSession).where(ExamSession.exam_code.in_(codes))
                                .order_by(ExamSession.created_at, ExamSession.id)):
        groups[s.exam_code, key_of(s)].append(s)
    for (_, key), sessions in groups.items():
        number, previous = 1, None
        for s in sessions:
            s.candidate_key = s.candidate_key or key
            if s.attempt_no is None:
                s.attempt_no, s.previous_session_id = number, previous
            if is_attempt(s):
                number, previous = max(number, s.attempt_no) + 1, s.id
    db.session.commit()
    return len(missing)
