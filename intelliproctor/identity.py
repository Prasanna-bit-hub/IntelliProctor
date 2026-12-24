"""Identity check: is it the same person all the way through, and is it the right person?

The candidate's browser turns a face into an embedding: 128 numbers from OpenCV's SFace model.
Everything that decides happens here. The server holds the check-in reference and the
threshold, measures the similarity and raises the events. Embeddings are biometric data, so
they are never logged, never returned by any API and deleted after RETENTION_DAYS.

Without a roster photo this only shows that one person sat the whole exam, not who they are.
"""

from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta

from flask import current_app
from sqlalchemy import or_, select

from .extensions import db
from .models import (
    IDENTITY_TRIGGERS,
    Event,
    ExamSession,
    IdentityCheck,
    RosterPhoto,
    candidate_key,
    iso,
    new_uuid,
    utcnow,
)
from .rules import identity_settings
from .storage import StorageError, check_key, roster_key

log = logging.getLogger(__name__)

EMBEDDING_SIZE = 128
MISMATCH_RUN = 2  # failed checks in a row before "Identity mismatch" is raised
MISMATCH = "identity_mismatch"
ROSTER_MISMATCH = "roster_mismatch"
# The reference frames must follow a liveness attempt this closely.
LIVENESS_FRESH = timedelta(minutes=2)
PHOTO_KINDS = {"checkin": "checkin_photo", "id_card": "id_card_photo"}


class IdentityError(ValueError):
    """A request the identity check refuses. The message never includes an embedding."""

    def __init__(self, message: str, code: str = "invalid_identity", status: int = 400):
        super().__init__(message)
        self.message = message
        self.code = code
        self.status = status


def threshold() -> float:
    return float(current_app.config["IDENTITY_THRESHOLD"])


# --------------------------------------------------------------------------- maths

def parse_embedding(value) -> list[float]:
    """Validate one embedding from a browser and return it scaled to length 1."""
    if not isinstance(value, list) or len(value) != EMBEDDING_SIZE:
        raise IdentityError("An embedding is a list of 128 numbers.", "invalid_embedding")
    numbers = []
    for x in value:
        if isinstance(x, bool) or not isinstance(x, int | float) or not math.isfinite(x) \
                or abs(x) > 1e4:
            raise IdentityError("An embedding is a list of 128 numbers.", "invalid_embedding")
        numbers.append(float(x))
    norm = math.sqrt(sum(x * x for x in numbers))
    if norm < 1e-6:
        raise IdentityError("That embedding is empty.", "invalid_embedding")
    return [x / norm for x in numbers]


def similarity(a: list[float], b: list[float]) -> float:
    """Cosine similarity, -1..1. SFace's own match() measures the same thing."""
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return round(dot / norm, 4) if norm else 0.0


def mean_embedding(vectors: list[list[float]]) -> list[float]:
    """Average several frames of one face into a reference, scaled to length 1."""
    total = [sum(values) for values in zip(*vectors, strict=True)]
    norm = math.sqrt(sum(x * x for x in total)) or 1.0
    return [round(x / norm, 6) for x in total]


def _number(data: dict, field: str, lo: float, hi: float) -> float:
    value = data.get(field)
    if isinstance(value, bool) or not isinstance(value, int | float) or not math.isfinite(value):
        raise IdentityError(f"{field} must be a number.", "invalid_field")
    if not lo <= value <= hi:
        raise IdentityError(f"{field} is out of range.", "invalid_field")
    return float(value)


# --------------------------------------------------------------------------- check-in

def _in_setup(session: ExamSession) -> None:
    if session.status != "live" or session.started_at is not None:
        raise IdentityError("Check-in has finished, so the reference can't change now.",
                            "enrollment_closed", 409)


def judge_liveness(session: ExamSession, report: dict, at: datetime | None = None) -> dict:
    """Decide whether the blinks and head turns the browser measured are enough.

    The browser counts blinks from MediaPipe's blendshapes and measures how far the head
    turned from its pose. A photo held up to the camera can't blink, and turning a flat
    photo doesn't look like a head turning."""
    _in_setup(session)
    if not isinstance(report, dict):
        raise IdentityError("Expected the liveness measurements.", "invalid_field")
    rules = identity_settings()["liveness"]
    blinks = int(_number(report, "blinks", 0, 100))
    left = _number(report, "left_deg", 0, 90)
    right = _number(report, "right_deg", 0, 90)
    ms = int(_number(report, "ms", 0, 600_000))
    faces = int(_number(report, "max_faces", 0, 10))
    passed = (blinks >= rules["blinks"] and left >= rules["turn_deg"]
              and right >= rules["turn_deg"] and faces == 1 and ms <= rules["timeout_ms"] + 5000)
    previous = session.liveness or {}
    in_a_row = 0 if passed else previous.get("failed_in_a_row", 0) + 1
    session.liveness = {
        "passed": passed, "at": iso(at or utcnow()), "used": False,
        "attempts": previous.get("attempts", 0) + 1, "failed_in_a_row": in_a_row,
        "blinks": blinks, "left_deg": round(left, 1), "right_deg": round(right, 1), "ms": ms,
        "max_faces": faces,
    }
    return session.liveness


def attempts_left(session: ExamSession) -> int:
    rules = identity_settings()["liveness"]
    return max(rules["max_attempts"] - (session.liveness or {}).get("failed_in_a_row", 0), 0)


def _liveness_settled(session: ExamSession, now: datetime) -> bool:
    """A fresh, unused liveness attempt that passed, or the last of the failed ones allowed.
    Enrolling without a pass is recorded, and the reviewers see "Liveness not confirmed"."""
    live = session.liveness or {}
    if not live.get("at") or live.get("used"):
        return False
    at = datetime.fromisoformat(live["at"].rstrip("Z"))
    if now - at > LIVENESS_FRESH:
        return False
    return bool(live.get("passed")) or attempts_left(session) == 0


def roster_photo_for(session: ExamSession) -> RosterPhoto | None:
    if session.exam_id is None:
        return None
    return db.session.scalar(select(RosterPhoto).where(
        RosterPhoto.exam_id == session.exam_id,
        RosterPhoto.candidate_key == candidate_key(session.candidate_id)))


def enroll(session: ExamSession, embeddings, at: datetime | None = None) -> Event | None:
    """Store the check-in reference from several frames, and compare it with the roster photo.
    Returns the "doesn't match roster photo" event when there is one."""
    from .id_verification import before_enroll  # it builds on this module

    _in_setup(session)
    before_enroll(session)
    now = at or utcnow()
    need = identity_settings()["enroll_frames"]
    if not isinstance(embeddings, list) or not need <= len(embeddings) <= max(need, 5):
        raise IdentityError(f"Send {need} embeddings of the face.", "invalid_embedding")
    vectors = [parse_embedding(v) for v in embeddings]
    if not _liveness_settled(session, now):
        raise IdentityError("Do the liveness check first.", "liveness_required", 409)
    limit = threshold()
    if any(similarity(a, b) < limit for i, a in enumerate(vectors) for b in vectors[i + 1:]):
        # The frames aren't all one face: someone moved in or out during the capture.
        raise IdentityError("The check-in frames don't show the same face. Try again.",
                            "frames_disagree", 409)
    reference = mean_embedding(vectors)
    session.face_reference = reference
    session.identity_enrolled_at = now
    session.identity_failures = 0
    session.identity_event_id = None
    session.liveness = {**session.liveness, "used": True}

    # Enrolling again before the exam starts (a reload) replaces the earlier comparison.
    for event in [e for e in session.events if e.type == ROSTER_MISMATCH]:
        session.events.remove(event)
    session.roster_similarity = None
    roster = roster_photo_for(session)
    if roster is None:
        return None
    session.roster_similarity = similarity(reference, roster.embedding)
    if session.roster_similarity >= limit:
        return None
    event = Event(id=new_uuid(), type=ROSTER_MISMATCH, severity="high", started_at=now,
                  duration_ms=0, ongoing=False, meta={"similarity": session.roster_similarity})
    session.events.append(event)
    return event


def store_photo(session: ExamSession, kind: str, data: bytes) -> None:
    """Keep the check-in photo or the ID card photo (one of each; a retake replaces it)."""
    if kind not in PHOTO_KINDS:
        raise IdentityError("Unknown photo.", "unknown_photo", 404)
    _in_setup(session)
    storage = current_app.extensions["snapshot_storage"]
    key = check_key(f"{session.id}/{new_uuid()}.jpg")
    storage.save(key, data)
    old = getattr(session, PHOTO_KINDS[kind])
    setattr(session, PHOTO_KINDS[kind], key)
    if old:
        try:
            storage.delete_many([old])
        except StorageError:
            log.warning("couldn't delete a replaced identity photo")


# --------------------------------------------------------------------------- during the exam

def record_check(session: ExamSession, data: dict,
                 at: datetime | None = None) -> tuple[IdentityCheck, Event | None, bool]:
    """Compare one frame's embedding with the reference.

    Returns (check, mismatch event or None, whether the event is new). Frames with the head
    turned too far or the face too small are skipped: they don't count either way. Only
    MISMATCH_RUN failures in a row raise "Identity mismatch", which stays open until a check
    matches again."""
    if session.face_reference is None:
        raise IdentityError("This session has no check-in reference.", "not_enrolled", 409)
    if session.started_at is None or session.paused_since is not None:
        raise IdentityError("Checks happen during the exam.", "exam_not_started", 409)
    trigger = data.get("trigger")
    if trigger not in IDENTITY_TRIGGERS:
        raise IdentityError("Unknown trigger.", "invalid_field")
    yaw = _number(data, "yaw", -180, 180)
    face_width = _number(data, "face_width", 0, 1)
    embedding = parse_embedding(data.get("embedding"))
    now = at or utcnow()
    rules = identity_settings()

    check = IdentityCheck(at=now, trigger=trigger, yaw=round(yaw, 1),
                          face_width=round(face_width, 3), result="skipped")
    if abs(yaw) <= rules["max_yaw_deg"] and face_width >= rules["min_face_width"]:
        check.similarity = similarity(embedding, session.face_reference)
        check.result = "match" if check.similarity >= threshold() else "mismatch"
    session.identity_checks.append(check)
    if check.result == "skipped":
        return check, None, False
    if check.result == "match":
        session.identity_failures = 0
        return check, _close_mismatch(session, now), False

    session.identity_failures = (session.identity_failures or 0) + 1
    if session.identity_failures < MISMATCH_RUN:
        return check, None, False
    return _open_mismatch(session, check, now)


def _open_mismatch(session: ExamSession, check: IdentityCheck,
                   now: datetime) -> tuple[IdentityCheck, Event, bool]:
    event = db.session.get(Event, session.identity_event_id) if session.identity_event_id else None
    if event is not None and event.ongoing:
        meta = event.meta or {}
        event.duration_ms = int((now - event.started_at).total_seconds() * 1000)
        event.meta = {**meta, "lowest": min(meta.get("lowest", 1.0), check.similarity),
                      "checks": meta.get("checks", 0) + 1}
        return check, event, False
    # The mismatch began at the first failed check of this run.
    failed = [c for c in session.identity_checks if c.result != "skipped"][-MISMATCH_RUN:]
    started = max(min(c.at for c in failed), session.started_at)
    event = Event(id=new_uuid(), type=MISMATCH, severity="high", started_at=started,
                  duration_ms=int((now - started).total_seconds() * 1000), ongoing=True,
                  meta={"lowest": min(c.similarity for c in failed), "checks": len(failed)})
    session.events.append(event)
    session.identity_event_id = event.id
    return check, event, True


def _close_mismatch(session: ExamSession, now: datetime) -> Event | None:
    if not session.identity_event_id:
        return None
    event = db.session.get(Event, session.identity_event_id)
    session.identity_event_id = None
    if event is None or not event.ongoing:
        return None
    event.duration_ms = int((now - event.started_at).total_seconds() * 1000)
    event.ongoing = False
    return event


# --------------------------------------------------------------------------- for reviewers

def identity_state(session: ExamSession) -> tuple[str, list[str]]:
    """("ok" | "warn" | "none", issues). "none": no face checked in yet, or a session from
    before the identity check existed."""
    from .id_verification import issues as id_issues  # it builds on this module

    if session.identity_enrolled_at is None:
        # Version 2 papers predate the check, whatever policy they were given when attached.
        before = (session.paper or {}).get("legacy")
        skipped = (session.started_at is not None and not before
                   and (session.policy or {}).get("identity_check"))
        issues = (["not_checked"] if skipped else []) + id_issues(session)
        return ("warn", issues) if issues else ("none", [])
    types = {e.type for e in session.events}
    issues = [name for name, found in (
        ("mismatch", MISMATCH in types),
        ("roster", ROSTER_MISMATCH in types),
        ("liveness", not (session.liveness or {}).get("passed")),
    ) if found] + id_issues(session)
    return ("warn" if issues else "ok"), issues


def identity_detail(session: ExamSession) -> dict:
    """What the Identity card on the session page shows. Similarities, never embeddings."""
    from .id_verification import admin_dict

    state, issues = identity_state(session)
    roster = roster_photo_for(session)
    live = session.liveness or {}
    shown = ("passed", "attempts", "blinks", "left_deg", "right_deg", "ms")
    return {
        "state": state,
        "issues": issues,
        "enrolled_at": iso(session.identity_enrolled_at),
        "purged_at": iso(session.identity_purged_at),
        "threshold": threshold(),
        "liveness": {key: live.get(key) for key in shown} if live else None,
        "roster": {
            "photo_url": f"/admin/roster-photos/{roster.id}.jpg" if roster else None,
            "similarity": session.roster_similarity,
            "matched": None if session.roster_similarity is None else "roster" not in issues,
        },
        "checkin_photo_url": (f"/admin/identity/{session.id}/checkin.jpg"
                              if session.checkin_photo else None),
        "id_card_photo_url": (f"/admin/identity/{session.id}/id_card.jpg"
                              if session.id_card_photo else None),
        "checks": [{"at": iso(c.at), "trigger": c.trigger, "result": c.result,
                    "similarity": c.similarity} for c in session.identity_checks],
        "id_check": admin_dict(session),
    }


# --------------------------------------------------------------------------- roster photos

def roster_dict(photo: RosterPhoto) -> dict:
    return {"id": photo.id, "candidate_id": photo.candidate_id,
            "uploaded_at": iso(photo.uploaded_at), "uploaded_by": photo.uploaded_by,
            "url": f"/admin/roster-photos/{photo.id}.jpg"}


def save_roster_photo(exam_id: int, candidate_id: str, embedding, data: bytes,
                      admin_email: str | None) -> tuple[RosterPhoto, bool]:
    """Add or replace the roster photo for one candidate ID. The embedding comes from the
    admin's browser, made with the same model the candidates use. Returns (photo, created)."""
    candidate_id = (candidate_id or "").strip()
    if not candidate_id or len(candidate_id) > 64 or any(ord(c) < 32 for c in candidate_id):
        raise IdentityError("Give the candidate ID the photo belongs to (up to 64 characters).",
                            "invalid_candidate_id")
    vector = [round(x, 6) for x in parse_embedding(embedding)]
    storage = current_app.extensions["snapshot_storage"]
    key = roster_key(new_uuid())
    storage.save(key, data)
    photo = db.session.scalar(select(RosterPhoto).where(
        RosterPhoto.exam_id == exam_id, RosterPhoto.candidate_key == candidate_key(candidate_id)))
    created = photo is None
    if created:
        photo = RosterPhoto(exam_id=exam_id, candidate_key=candidate_key(candidate_id))
        db.session.add(photo)
    else:
        try:
            storage.delete_many([photo.photo])
        except StorageError:
            log.warning("couldn't delete a replaced roster photo")
    photo.candidate_id = candidate_id
    photo.photo = key
    photo.embedding = vector
    photo.uploaded_at = utcnow()
    photo.uploaded_by = admin_email
    return photo, created


def delete_roster_photo(photo: RosterPhoto) -> None:
    current_app.extensions["snapshot_storage"].delete_many([photo.photo])
    db.session.delete(photo)


# --------------------------------------------------------------------------- retention

def identity_keys(session: ExamSession) -> list[str]:
    """Every identity photo of the session, the ID check's included (to delete with it)."""
    from .id_verification import id_keys

    return [key for key in (session.checkin_photo, session.id_card_photo) if key] + id_keys(session)


def purge_identity(cutoff: datetime, dry_run: bool = False) -> int:
    """Delete face data captured before ``cutoff``: check-in references, check-in and ID card
    photos, and roster photos with their embeddings. Returns how many items that is."""
    sessions = db.session.scalars(select(ExamSession).where(
        ExamSession.created_at < cutoff,
        or_(ExamSession.face_reference.is_not(None), ExamSession.checkin_photo.is_not(None),
            ExamSession.id_card_photo.is_not(None)),
    )).all()
    roster = db.session.scalars(select(RosterPhoto).where(RosterPhoto.uploaded_at < cutoff)).all()
    count = sum(len(identity_keys(s)) + (s.face_reference is not None) for s in sessions)
    count += len(roster)
    if dry_run or not count:
        return count
    keys = [key for s in sessions for key in identity_keys(s)] + [r.photo for r in roster]
    if keys:
        current_app.extensions["snapshot_storage"].delete_many(keys)
    now = utcnow()
    for session in sessions:
        session.face_reference = None
        session.checkin_photo = None
        session.id_card_photo = None
        session.identity_purged_at = now
    for photo in roster:
        db.session.delete(photo)
    return count
