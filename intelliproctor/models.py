"""Database models: drives (the ``exams`` table) with their tracks, sections and questions,
exam sessions, proctoring events, emails and admins.

Works unchanged on SQLite (local) and Postgres (production). Timestamps are stored
as naive UTC and serialised with a trailing ``Z``.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal

from flask_login import UserMixin
from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    false,
    text,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from werkzeug.security import check_password_hash, generate_password_hash

from .extensions import db

SESSION_STATUSES = ("live", "completed", "terminated", "auto_ended")
# Why a session stopped: submitted (or time ran out), an admin ended it, the integrity
# score fell below the exam's threshold, the candidate's page stopped checking in, or the
# candidate's ID was rejected.
END_REASONS = ("submitted", "admin", "auto_end", "connection_lost", "id_rejected")
VERDICTS = ("CLEAN", "REVIEW", "FLAGGED")
# What leaving the exam does in a drive (exam_lock.py): every lock waits for a reviewer; or the
# first brief exit is forgiven; or nothing locks and each one is only recorded.
LOCK_MODES = ("strict", "grace", "flag_only")
# How a lock was settled: a reviewer let them back in or ended the exam, the server forgave a
# brief exit, or the drive only records.
LOCK_DECISIONS = ("unlocked", "ended", "forgiven", "flagged")
# When the exam compares the candidate's face with their check-in: every ~45 s, when a face
# comes back after none was visible, after more than one person was seen, after a resume,
# and when the page is reloaded mid-exam.
IDENTITY_TRIGGERS = ("interval", "face_back", "people", "resume", "rejoin")
# How a drive's candidates get their track: they pick one, or the roster CSV assigns it.
SELECTION_MODES = ("candidate_picks", "assigned")
# When result emails go out: an admin releases them, or clean results go by themselves.
RELEASE_POLICIES = ("manual", "auto_clear")
QUESTION_KINDS = ("single", "multi")
DIFFICULTIES = ("easy", "medium", "hard", "expert")
EMAIL_KINDS = ("receipt", "result", "correction")
EMAIL_STATUSES = ("queued", "sent", "failed")
# The ID documents a drive can accept (the college ID first), and what happens when the face
# on one doesn't match: the candidate waits for a reviewer, or carries on, flagged.
ID_DOCUMENTS = ("college_id", "aadhaar", "driving_licence", "pan", "passport")
ID_POLICIES = ("hold_for_approval", "allow_and_flag")


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def new_uuid() -> str:
    return str(uuid.uuid4())


def iso(dt: datetime | None) -> str | None:
    """UTC text, always with three decimals: a fixed width, so it sorts as the times do."""
    if dt is None:
        return None
    return dt.isoformat(timespec="milliseconds") + "Z"


class Exam(db.Model):
    """A drive: what candidates check in to with its code. It holds tracks (roles), each an
    ordered list of sections that draw from question pools. Its questions are fixed once
    anyone has checked in; a session keeps a copy of the settings it started with
    (``policy``). The table keeps its version 3 name, so codes and sessions carry over."""

    __tablename__ = "exams"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(32), unique=True)
    name: Mapped[str] = mapped_column(String(120))
    duration_min: Mapped[int] = mapped_column(Integer, default=20)
    pass_percent: Mapped[int] = mapped_column(Integer, default=50)
    eligibility_min_integrity: Mapped[int] = mapped_column(Integer, default=70)
    auto_end_below: Mapped[int] = mapped_column(Integer, default=50)
    max_resumes: Mapped[int] = mapped_column(Integer, default=1)
    shuffle_questions: Mapped[bool] = mapped_column(Boolean, default=False)
    shuffle_options: Mapped[bool] = mapped_column(Boolean, default=False)
    # Version 3 showed marks at the end when this was on. Results now go by email only, so
    # nothing reads it; the column stays because migrations never drop anything.
    show_result_to_candidate: Mapped[bool] = mapped_column(Boolean, default=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    # Added in version 5.
    selection_mode: Mapped[str] = mapped_column(
        String(16), default="candidate_picks", server_default="candidate_picks"
    )
    release_policy: Mapped[str] = mapped_column(
        String(16), default="manual", server_default="manual"
    )
    # The ID document check (id_verification.py). New drives have it on; drives from before
    # it existed keep it off until an admin turns it on. id_documents None: all of them.
    id_check: Mapped[bool] = mapped_column(Boolean, default=True, server_default=false())
    id_documents: Mapped[list | None] = mapped_column(JSON)
    id_policy: Mapped[str] = mapped_column(
        String(24), default="hold_for_approval", server_default="hold_for_approval"
    )
    id_approval_timeout_min: Mapped[int] = mapped_column(
        Integer, default=10, server_default=text("10")
    )
    # Who may check in (access.py): how many times each candidate ID may take the exam, and
    # whether only the IDs on the drive's candidate list or with a roster photo may.
    attempts_allowed: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))
    roster_only: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    # One of LOCK_MODES. Read when an exam locks, not copied at check-in, so a change applies to
    # candidates who are in the exam too. Each lock keeps the mode it happened under.
    lock_mode: Mapped[str] = mapped_column(String(16), default="grace", server_default="grace")

    # Every question of the drive, whichever section holds it. Deleting a drive deletes its
    # children through the ORM (not passive_deletes): SQLite here doesn't enforce foreign
    # keys, and an orphaned question would turn up in a new section that reuses an id.
    questions: Mapped[list[Question]] = relationship(
        back_populates="exam",
        cascade="all, delete-orphan",
        order_by="Question.position",
    )
    tracks: Mapped[list[Track]] = relationship(
        back_populates="exam",
        cascade="all, delete-orphan",
        order_by="Track.position",
    )
    roster_entries: Mapped[list[RosterEntry]] = relationship(cascade="all, delete-orphan")
    access_rows: Mapped[list[CandidateAccess]] = relationship(cascade="all, delete-orphan")


class Track(db.Model):
    """A role a candidate is tested for, such as Frontend Developer: an ordered list of
    sections and its own pass mark."""

    __tablename__ = "tracks"
    __table_args__ = (UniqueConstraint("exam_id", "name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    exam_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("exams.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(80))
    position: Mapped[int] = mapped_column(Integer, default=0)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    pass_percent: Mapped[int] = mapped_column(Integer, default=50)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)

    exam: Mapped[Exam] = relationship(back_populates="tracks")
    sections: Mapped[list[Section]] = relationship(
        back_populates="track",
        cascade="all, delete-orphan",
        order_by="Section.position",
        foreign_keys="Section.track_id",
    )


class Section(db.Model):
    """Part of a track. It draws ``draw_count`` questions (all when empty) at random from its
    pool: its own questions, or those of the section it shares (``shares_section_id``), so
    several tracks can use one Aptitude bank."""

    __tablename__ = "sections"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    track_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("tracks.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(80))
    position: Mapped[int] = mapped_column(Integer, default=0)
    draw_count: Mapped[int | None] = mapped_column(Integer)
    time_limit_min: Mapped[int | None] = mapped_column(Integer)
    cutoff_percent: Mapped[int | None] = mapped_column(Integer)
    shares_section_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("sections.id", ondelete="SET NULL")
    )
    # How a draw is spread (draws.py): {topic: count} the admin fixed, the most any one topic
    # gives, and {difficulty: percent}. Empty: even across topics, any difficulty.
    topic_quotas: Mapped[dict | None] = mapped_column(JSON)
    topic_cap: Mapped[int | None] = mapped_column(Integer)
    difficulty_mix: Mapped[dict | None] = mapped_column(JSON)
    # Seconds a candidate has for each question, from when they open it (question_clock.py).
    question_limit_s: Mapped[int | None] = mapped_column(Integer)

    track: Mapped[Track] = relationship(back_populates="sections", foreign_keys=[track_id])
    shares: Mapped[Section | None] = relationship(remote_side=[id])
    questions: Mapped[list[Question]] = relationship(
        back_populates="section",
        order_by="Question.position",
        passive_deletes=True,
    )


class Question(db.Model):
    """A multiple-choice question. ``single``: exactly one correct option
    (``correct_index``). ``multi``: the correct options are ``correct_options``, and
    ``correct_index`` holds the first of them. An inactive question is no longer drawn, but
    stays so the papers that used it keep their meaning."""

    __tablename__ = "questions"
    # A question bank file's own ID for the question: importing the file again updates it.
    __table_args__ = (Index("ix_questions_exam_external", "exam_id", "external_id",
                            unique=True),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    exam_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("exams.id", ondelete="CASCADE"), index=True
    )
    position: Mapped[int] = mapped_column(Integer, default=0)
    text: Mapped[str] = mapped_column(Text)
    options: Mapped[list] = mapped_column(JSON)
    correct_index: Mapped[int] = mapped_column(Integer)
    marks: Mapped[Decimal] = mapped_column(Numeric(6, 2), default=Decimal(1))
    negative_marks: Mapped[Decimal] = mapped_column(Numeric(6, 2), default=Decimal(0))
    # Added in version 5. Questions from version 3 are given a section when the app starts.
    section_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("sections.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(8), default="single", server_default="single")
    correct_options: Mapped[list | None] = mapped_column(JSON)
    partial_marks: Mapped[bool] = mapped_column(Boolean, default=False,
                                                server_default=false())
    difficulty: Mapped[str | None] = mapped_column(String(8))
    tags: Mapped[list | None] = mapped_column(JSON)
    explanation: Mapped[str | None] = mapped_column(Text)  # for admins only
    image: Mapped[str | None] = mapped_column(String(255))  # storage key
    external_id: Mapped[str | None] = mapped_column(String(32))
    topic: Mapped[str | None] = mapped_column(String(80))  # what draws spread papers across
    source: Mapped[str | None] = mapped_column(String(255))  # for admins only
    active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=true())

    exam: Mapped[Exam] = relationship(back_populates="questions")
    section: Mapped[Section | None] = relationship(back_populates="questions")

    @property
    def correct_set(self) -> frozenset[int]:
        if self.kind == "multi" and self.correct_options:
            return frozenset(int(i) for i in self.correct_options)
        return frozenset({self.correct_index})


class ExamSession(db.Model):
    __tablename__ = "sessions"
    __table_args__ = (Index("ix_sessions_exam_candidate", "exam_id", "candidate_key"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_uuid)
    candidate_name: Mapped[str] = mapped_column(String(120))
    candidate_id: Mapped[str] = mapped_column(String(64))
    exam_code: Mapped[str] = mapped_column(String(32), index=True)
    exam_name: Mapped[str] = mapped_column(String(120))
    duration_min: Mapped[int] = mapped_column(Integer, default=20)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # started_at is set when the candidate finishes calibration and the exam begins.
    started_at: Mapped[datetime | None] = mapped_column(DateTime)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    status: Mapped[str] = mapped_column(String(16), default="live", index=True)

    # Cached output of scoring.compute_score(); refreshed on every change.
    integrity_score: Mapped[int] = mapped_column(Integer, default=100)
    # Effective verdict: the admin override when set, else the computed verdict.
    final_verdict: Mapped[str] = mapped_column(String(16), default="CLEAN", index=True)
    verdict_override: Mapped[str | None] = mapped_column(String(16))
    override_note: Mapped[str | None] = mapped_column(Text)
    overridden_at: Mapped[datetime | None] = mapped_column(DateTime)
    overridden_by: Mapped[str | None] = mapped_column(String(255))  # the admin's email

    calibration: Mapped[dict | None] = mapped_column(JSON)
    client_info: Mapped[dict | None] = mapped_column(JSON)
    # {question id: index of the chosen option in Question.options}, saved as chosen.
    answers: Mapped[dict | None] = mapped_column(JSON)

    # Added in version 3. Every new column allows NULL, so version 2 can still write rows
    # while a deploy switches over; sessions from version 2 have NULLs here.
    exam_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("exams.id", ondelete="SET NULL"), index=True
    )
    # This candidate's paper: question order and option order, fixed at check-in.
    paper: Mapped[dict | None] = mapped_column(JSON)
    # The exam's settings at check-in, so later edits don't change this session's result.
    policy: Mapped[dict | None] = mapped_column(JSON)
    # Cached output of grading.grade(), set whenever the session ends.
    marks_awarded: Mapped[Decimal | None] = mapped_column(Numeric(8, 2))
    marks_total: Mapped[Decimal | None] = mapped_column(Numeric(8, 2))
    percent: Mapped[Decimal | None] = mapped_column(Numeric(5, 1))
    passed: Mapped[bool | None] = mapped_column(Boolean)
    graded_at: Mapped[datetime | None] = mapped_column(DateTime)
    # Outcome (eligible for the next round?) is calculated by outcome.session_outcome;
    # only a reviewer's override is stored.
    outcome_override: Mapped[str | None] = mapped_column(String(16))
    outcome_note: Mapped[str | None] = mapped_column(Text)
    outcome_overridden_at: Mapped[datetime | None] = mapped_column(DateTime)
    outcome_overridden_by: Mapped[str | None] = mapped_column(String(255))

    end_reason: Mapped[str | None] = mapped_column(String(32))
    # Warning ladder, decided on the server: 1 after the first warning, 2 after the final one.
    warning_level: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    final_warning_at: Mapped[datetime | None] = mapped_column(DateTime)
    final_warning_score: Mapped[int | None] = mapped_column(Integer)
    final_warning_ack_at: Mapped[datetime | None] = mapped_column(DateTime)
    # Emergency resume: the stopped time is added to the deadline. While paused_since is set,
    # the session is live again but the candidate is still redoing the camera check.
    resume_count: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    paused_since: Mapped[datetime | None] = mapped_column(DateTime)
    paused_seconds: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    # Identity check. face_reference is the candidate's face as 128 numbers from the SFace
    # model, averaged over three check-in frames. It's biometric: never logged, never sent
    # anywhere, and deleted with the photos after RETENTION_DAYS (identity_purged_at).
    face_reference: Mapped[list | None] = mapped_column(JSON)
    identity_enrolled_at: Mapped[datetime | None] = mapped_column(DateTime)
    liveness: Mapped[dict | None] = mapped_column(JSON)  # what the server decided, and why
    checkin_photo: Mapped[str | None] = mapped_column(String(255))  # storage keys
    id_card_photo: Mapped[str | None] = mapped_column(String(255))
    roster_similarity: Mapped[float | None] = mapped_column(Float)
    # Failed checks in a row; at two an "Identity mismatch" event opens (identity_event_id)
    # and stays open until a check matches again.
    identity_failures: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    identity_event_id: Mapped[str | None] = mapped_column(String(36))
    identity_purged_at: Mapped[datetime | None] = mapped_column(DateTime)
    # Added in version 5: the track (a copy of its name, as with the exam's), the address the
    # result goes to, and the candidate ID as matched (per drive, for V4's retake rules).
    track_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("tracks.id", ondelete="SET NULL"), index=True
    )
    track_name: Mapped[str | None] = mapped_column(String(80))
    email: Mapped[str | None] = mapped_column(String(254))
    candidate_key: Mapped[str | None] = mapped_column(String(64))
    # Cached per-section marks from grading.grade(), set with marks_awarded.
    section_results: Mapped[list | None] = mapped_column(JSON)
    # {section id: {"opened_at": iso, "paused": seconds stopped before it opened}}, for timed
    # sections: their clock starts when the candidate first opens them.
    section_clock: Mapped[dict | None] = mapped_column(JSON)
    results_released_at: Mapped[datetime | None] = mapped_column(DateTime)
    results_released_by: Mapped[str | None] = mapped_column(String(255))  # email or "system"
    # Which attempt of this candidate ID in the drive this is, and the one before it
    # (access.py). NULL on sessions from before attempts were counted, until the next start.
    attempt_no: Mapped[int | None] = mapped_column(Integer)
    previous_session_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("sessions.id", ondelete="SET NULL")
    )

    # Added in version 6. While lock_id is set the exam is locked (exam_lock.py): nothing is sent
    # or saved until a reviewer decides, and paused_since holds when the clock stopped.
    lock_id: Mapped[str | None] = mapped_column(String(36), index=True)
    lock_count: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    # When each question was opened and answered, and how long it was shown (question_clock.py).
    question_log: Mapped[dict | None] = mapped_column(JSON)
    # The page load that holds the exam; a different one on a running exam is a reload.
    page_id: Mapped[str | None] = mapped_column(String(36))
    # Heartbeats only, unlike last_seen_at: a page that saves answers but has stopped sending
    # them isn't being monitored.
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime)
    # Exits that never waited for a reviewer, so they aren't in lock_count: forgiven ones, and
    # ones a flag-only drive just recorded.
    brief_exits: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    flagged_exits: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    # The page's size when it last passed the check before the exam: what a brief exit has to
    # come back to. Kept here so that the page can't choose it when it returns.
    start_view: Mapped[dict | None] = mapped_column(JSON)
    # Why a person should look at this session whatever its score, in words. Cached output of
    # scoring, like final_verdict.
    review_reasons: Mapped[list | None] = mapped_column(JSON)

    exam: Mapped[Exam | None] = relationship()
    track: Mapped[Track | None] = relationship()

    locks: Mapped[list[SessionLock]] = relationship(
        back_populates="session",
        cascade="all, delete-orphan",
        order_by="SessionLock.locked_at",
        passive_deletes=True,
    )
    events: Mapped[list[Event]] = relationship(
        back_populates="session",
        cascade="all, delete-orphan",
        order_by="Event.started_at",
        passive_deletes=True,
    )
    log: Mapped[list[SessionLog]] = relationship(
        back_populates="session",
        cascade="all, delete-orphan",
        order_by="SessionLog.at",
        passive_deletes=True,
    )
    resume_requests: Mapped[list[ResumeRequest]] = relationship(
        back_populates="session",
        cascade="all, delete-orphan",
        order_by="ResumeRequest.requested_at",
        passive_deletes=True,
    )
    identity_checks: Mapped[list[IdentityCheck]] = relationship(
        back_populates="session",
        cascade="all, delete-orphan",
        order_by="IdentityCheck.at",
        passive_deletes=True,
    )
    emails: Mapped[list[EmailLog]] = relationship(
        back_populates="session",
        cascade="all, delete-orphan",
        order_by="EmailLog.created_at",
        passive_deletes=True,
    )
    id_verification: Mapped[IdVerification | None] = relationship(
        back_populates="session",
        cascade="all, delete-orphan",
        uselist=False,
        passive_deletes=True,
    )


class SessionLog(db.Model):
    """What the proctoring system and reviewers did to a session: warnings, the auto-end,
    emergency requests and their decisions. Shown on the timeline and in the PDF; it never
    changes the integrity score."""

    __tablename__ = "session_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    session_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("sessions.id", ondelete="CASCADE"), index=True
    )
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    kind: Mapped[str] = mapped_column(String(32))
    actor: Mapped[str] = mapped_column(String(255))  # "system", "candidate" or an admin's email
    score: Mapped[int | None] = mapped_column(Integer)
    note: Mapped[str | None] = mapped_column(Text)
    data: Mapped[dict | None] = mapped_column(JSON)

    session: Mapped[ExamSession] = relationship(back_populates="log")


class SessionLock(db.Model):
    """One time the candidate left the exam, and how it was settled: by a reviewer, by the
    server (a brief exit), or not at all (a drive that only records). Its photo and its cost in
    points are those of ``event_id``, the event that caused it."""

    __tablename__ = "session_locks"

    # Generated by the candidate's page, so sending the same lock twice makes one.
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    session_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("sessions.id", ondelete="CASCADE"), index=True
    )
    reason: Mapped[str] = mapped_column(String(32))  # a rule in rules.json with locks_exam
    event_id: Mapped[str | None] = mapped_column(String(36))
    locked_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    # {"width", "height", "screen_width", "screen_height", "zoom", "fullscreen"}, as measured.
    viewport_before: Mapped[dict | None] = mapped_column(JSON)
    viewport_after: Mapped[dict | None] = mapped_column(JSON)
    decision: Mapped[str | None] = mapped_column(String(16))  # LOCK_DECISIONS
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)
    decided_by: Mapped[str | None] = mapped_column(String(255))
    note: Mapped[str | None] = mapped_column(Text)
    resumed_at: Mapped[datetime | None] = mapped_column(DateTime)  # back in the exam
    # The drive's lock mode at the time. NULL on locks from before there were modes: strict.
    mode: Mapped[str | None] = mapped_column(String(16))
    # Until when a brief exit can still be forgiven. NULL once it can't be: the lock then waits
    # for a reviewer.
    grace_until: Mapped[datetime | None] = mapped_column(DateTime)
    # From the lock until the page passed the check again, on the server's clock.
    away_seconds: Mapped[float | None] = mapped_column(Float)
    return_view: Mapped[dict | None] = mapped_column(JSON)  # the page's size as it came back
    # Unlocked together with others after a possible network outage.
    outage: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())

    session: Mapped[ExamSession] = relationship(back_populates="locks")


class ResumeRequest(db.Model):
    """A candidate's emergency request to continue a stopped exam, and the decision."""

    __tablename__ = "resume_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    session_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("sessions.id", ondelete="CASCADE"), index=True
    )
    requested_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    reason: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="pending", index=True)
    score: Mapped[int | None] = mapped_column(Integer)  # integrity when it was sent
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)
    decided_by: Mapped[str | None] = mapped_column(String(255))
    note: Mapped[str | None] = mapped_column(Text)

    session: Mapped[ExamSession] = relationship(back_populates="resume_requests")


class IdentityCheck(db.Model):
    """One comparison of the candidate's face with their check-in reference during the exam.
    Only the similarity is kept, never the embedding it came from."""

    __tablename__ = "identity_checks"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    session_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("sessions.id", ondelete="CASCADE"), index=True
    )
    at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    trigger: Mapped[str] = mapped_column(String(16))  # IDENTITY_TRIGGERS
    result: Mapped[str] = mapped_column(String(16))  # match, mismatch or skipped
    similarity: Mapped[float | None] = mapped_column(Float)  # None when skipped
    yaw: Mapped[float | None] = mapped_column(Float)
    face_width: Mapped[float | None] = mapped_column(Float)

    session: Mapped[ExamSession] = relationship(back_populates="identity_checks")


class RosterPhoto(db.Model):
    """A reference photo for a candidate ID on one exam, uploaded by an admin. The embedding
    is computed in the admin's browser with the same model the candidates use."""

    __tablename__ = "roster_photos"
    __table_args__ = (UniqueConstraint("exam_id", "candidate_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    exam_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("exams.id", ondelete="CASCADE"), index=True
    )
    candidate_id: Mapped[str] = mapped_column(String(64))  # as uploaded
    candidate_key: Mapped[str] = mapped_column(String(64))  # matched case-insensitively
    photo: Mapped[str] = mapped_column(String(255))  # storage key
    embedding: Mapped[list] = mapped_column(JSON)
    uploaded_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    uploaded_by: Mapped[str | None] = mapped_column(String(255))


class CandidateAccess(db.Model):
    """What reviewers decided about a candidate ID: a block, extra attempts not used yet, and
    the text version of the questions (text_version.py). ``exam_id`` NULL is a block for every
    exam. The history of decisions is in the session log (access.HISTORY); reason, by and at
    are about the current status."""

    __tablename__ = "candidate_access"
    __table_args__ = (UniqueConstraint("exam_id", "candidate_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    exam_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("exams.id", ondelete="CASCADE"), index=True
    )
    candidate_key: Mapped[str] = mapped_column(String(64), index=True)
    candidate_id: Mapped[str] = mapped_column(String(64))  # as typed at check-in
    status: Mapped[str] = mapped_column(String(16), default="allowed")  # or blocked
    extra_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    reason: Mapped[str | None] = mapped_column(Text)
    by: Mapped[str | None] = mapped_column(String(255))
    at: Mapped[datetime | None] = mapped_column(DateTime)
    text_version: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    text_version_by: Mapped[str | None] = mapped_column(String(255))
    text_version_at: Mapped[datetime | None] = mapped_column(DateTime)


class RosterEntry(db.Model):
    """A row of a drive's roster CSV: who may check in, the address their result goes to,
    and, in ``assigned`` drives, their track."""

    __tablename__ = "roster_entries"
    __table_args__ = (UniqueConstraint("exam_id", "candidate_key"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    exam_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("exams.id", ondelete="CASCADE"), index=True
    )
    candidate_id: Mapped[str] = mapped_column(String(64))  # as uploaded
    candidate_key: Mapped[str] = mapped_column(String(64))
    name: Mapped[str | None] = mapped_column(String(120))
    email: Mapped[str | None] = mapped_column(String(254))
    track_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("tracks.id", ondelete="SET NULL")
    )
    uploaded_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    uploaded_by: Mapped[str | None] = mapped_column(String(255))

    track: Mapped[Track | None] = relationship()


class EmailLog(db.Model):
    """One email to a candidate: queued, then sent or failed. ``data`` keeps what a result
    email said (shortlisted or not), so a later change of outcome can be corrected."""

    __tablename__ = "email_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    session_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("sessions.id", ondelete="CASCADE"), index=True
    )
    to_address: Mapped[str] = mapped_column(String(254))
    kind: Mapped[str] = mapped_column(String(16))  # EMAIL_KINDS
    status: Mapped[str] = mapped_column(String(8), default="queued", index=True)
    provider: Mapped[str | None] = mapped_column(String(16))
    provider_message_id: Mapped[str | None] = mapped_column(String(255))
    error: Mapped[str | None] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_by: Mapped[str | None] = mapped_column(String(255))  # "system" or an admin
    data: Mapped[dict | None] = mapped_column(JSON)

    session: Mapped[ExamSession] = relationship(back_populates="emails")


class IdVerification(db.Model):
    """The ID document check of one session (see id_verification.py). No document number is
    ever stored: a reviewer compares the name by eye. The photos and the card's face are
    deleted ID_RETENTION_DAYS after the result is released (images_deleted_at)."""

    __tablename__ = "id_verifications"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    session_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("sessions.id", ondelete="CASCADE"), unique=True
    )
    document: Mapped[str | None] = mapped_column(String(24))  # ID_DOCUMENTS
    masked_confirmed: Mapped[bool] = mapped_column(Boolean, default=False,
                                                   server_default=false())
    # capturing, retake, passed, review, held, allowed, approved or rejected.
    state: Mapped[str] = mapped_column(String(16), default="capturing", index=True)
    # The last attempt: match, weak, no_match or unreadable, and its similarities.
    band: Mapped[str | None] = mapped_column(String(12))
    similarity: Mapped[float | None] = mapped_column(Float)  # card face vs check-in face
    together_similarity: Mapped[float | None] = mapped_column(Float)  # face beside the card
    tries: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    why: Mapped[str | None] = mapped_column(String(24))  # why a person has to look
    ask: Mapped[str | None] = mapped_column(String(24))  # why the candidate retakes
    # Storage keys: the last attempt's photos, and the next attempt's while it uploads.
    card_photo: Mapped[str | None] = mapped_column(String(255))
    together_photo: Mapped[str | None] = mapped_column(String(255))
    pending_card: Mapped[str | None] = mapped_column(String(255))
    pending_together: Mapped[str | None] = mapped_column(String(255))
    # The card's face as 128 numbers: biometric, never logged or sent. Kept so a rejected
    # card can't be used again on the drive, until the photos are deleted.
    card_embedding: Mapped[list | None] = mapped_column(JSON)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime)
    held_at: Mapped[datetime | None] = mapped_column(DateTime)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)
    decided_by: Mapped[str | None] = mapped_column(String(255))  # an admin, or "system"
    decision_note: Mapped[str | None] = mapped_column(Text)
    images_deleted_at: Mapped[datetime | None] = mapped_column(DateTime)
    images_deleted_reason: Mapped[str | None] = mapped_column(String(24))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    session: Mapped[ExamSession] = relationship(back_populates="id_verification")


def candidate_key(candidate_id: str) -> str:
    """Candidate IDs match whatever their case and surrounding spaces."""
    return (candidate_id or "").strip().upper()


class Event(db.Model):
    __tablename__ = "events"

    # Generated by the client so retries and start/end updates are idempotent.
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    session_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("sessions.id", ondelete="CASCADE"), index=True
    )
    type: Mapped[str] = mapped_column(String(32), index=True)
    severity: Mapped[str] = mapped_column(String(8))
    started_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    ongoing: Mapped[bool] = mapped_column(Boolean, default=True)
    confidence: Mapped[float | None] = mapped_column(Float)
    # Storage key of the evidence JPEG (resolved to a URL only when an admin views it).
    snapshot_url: Mapped[str | None] = mapped_column(String(255))
    meta: Mapped[dict | None] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    session: Mapped[ExamSession] = relationship(back_populates="events")


class Admin(UserMixin, db.Model):
    __tablename__ = "admins"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[str] = mapped_column(String(255), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))

    def set_password(self, password: str) -> None:
        self.password_hash = generate_password_hash(password)

    def check_password(self, password: str) -> bool:
        return check_password_hash(self.password_hash, password)
