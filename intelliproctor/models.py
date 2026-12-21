"""Database models: exams and their questions, exam sessions, proctoring events and admins.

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
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship
from werkzeug.security import check_password_hash, generate_password_hash

from .extensions import db

SESSION_STATUSES = ("live", "completed", "terminated", "auto_ended")
# Why a session stopped: submitted (or time ran out), an admin ended it, the integrity
# score fell below the exam's threshold, or the candidate's page stopped checking in.
END_REASONS = ("submitted", "admin", "auto_end", "connection_lost")
VERDICTS = ("CLEAN", "REVIEW", "FLAGGED")
# When the exam compares the candidate's face with their check-in: every ~45 s, when a face
# comes back after none was visible, after more than one person was seen, after a resume,
# and when the page is reloaded mid-exam.
IDENTITY_TRIGGERS = ("interval", "face_back", "people", "resume", "rejoin")


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def new_uuid() -> str:
    return str(uuid.uuid4())


def iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    return dt.replace(microsecond=(dt.microsecond // 1000) * 1000).isoformat() + "Z"


class Exam(db.Model):
    """An exam candidates check in to with its code. Its questions are fixed once anyone
    has checked in; a session keeps a copy of the settings it started with (``policy``)."""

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
    show_result_to_candidate: Mapped[bool] = mapped_column(Boolean, default=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)

    questions: Mapped[list[Question]] = relationship(
        back_populates="exam",
        cascade="all, delete-orphan",
        order_by="Question.position",
        passive_deletes=True,
    )


class Question(db.Model):
    """A multiple-choice question with exactly one correct option (``correct_index``)."""

    __tablename__ = "questions"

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

    exam: Mapped[Exam] = relationship(back_populates="questions")


class ExamSession(db.Model):
    __tablename__ = "sessions"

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

    exam: Mapped[Exam | None] = relationship()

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
