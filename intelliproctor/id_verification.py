"""The ID document check: is the person who checked in the person on the ID they hold?

After the face check-in, the candidate photographs their ID close up, then holds it beside
their face. Their browser finds the faces and embeds them with SFace; everything that decides
happens here:

* The face beside the card must be the checked-in face (IDENTITY_THRESHOLD), so the person
  holding the card is the person taking the exam.
* The card's face against the checked-in face: at ID_MATCH_THRESHOLD or above it's a match,
  from ID_WEAK_THRESHOLD a weak match (carry on, and a reviewer looks later), below that no
  match. ID photos are small, old and glary, so these bands are lower than the live ones.
* A roster photo outranks the card: a face that doesn't match the roster goes to a person
  even if the card matched, and one that does match carries on (for review) even if the
  card didn't.
* No match after ``max_tries`` attempts, or a card whose face can't be read, follows the
  drive's policy: ``hold_for_approval`` (the candidate waits until a reviewer approves or
  rejects, or the drive's time limit runs out) or ``allow_and_flag`` (carry on, with a HIGH
  "ID mismatch" event).
* A rejection ends the session and blocks the candidate ID on that drive, and the card's
  face too, until its photos are deleted. No document number is ever read or stored.

The candidate only ever learns whether to retake, wait or carry on: never a score, a band
or a threshold.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from flask import current_app
from sqlalchemy import case, func, or_, select

from .audit import CANDIDATE, SYSTEM, log_entry
from .extensions import db
from .identity import IdentityError, parse_embedding, roster_photo_for, similarity, threshold
from .models import (
    ID_DOCUMENTS,
    Event,
    ExamSession,
    IdVerification,
    iso,
    new_uuid,
    utcnow,
)
from .outcome import NOT_ELIGIBLE
from .rules import identity_settings
from .storage import StorageError, check_key

log = logging.getLogger(__name__)

ID_MISMATCH = "id_mismatch"
ID_REVIEW = "id_check_review"
DOCUMENT_LABELS = {"college_id": "College ID card", "aadhaar": "Aadhaar (masked)",
                   "driving_licence": "Driving licence", "pan": "PAN card",
                   "passport": "Passport"}
PHOTOS = {"card": "pending_card", "together": "pending_together"}
# The check is done and the exam may start (a reviewer may still look at review/allowed).
SETTLED = ("passed", "review", "allowed", "approved")
# A reviewer is needed: now (held), or afterwards (review, allowed) until one decides.
WAITING = ("held",)
TO_REVIEW = ("review", "allowed")
# Why a person has to look, in the reviewer's words.
WHY_TEXT = {
    "weak": "The face on the ID is only a weak match.",
    "no_match": "The face on the ID didn’t match, after every try.",
    "unreadable": "No face could be read on the ID.",
    "together": "The face beside the ID didn’t match the check-in face.",
    "roster": "The check-in face doesn’t match the roster photo.",
    "roster_vouches": "The face on the ID didn’t match, but the roster photo did.",
    "no_checkin_face": "No face was checked in, so the ID couldn’t be compared.",
}
REASON_MAX = 500


class IdCheckError(IdentityError):
    pass


# --------------------------------------------------------------------------- reading

def required(session: ExamSession) -> bool:
    """Whether this session's drive asked for the ID check when the candidate checked in."""
    return bool((session.policy or {}).get("id_check"))


def documents(session: ExamSession) -> list[str]:
    accepted = (session.policy or {}).get("id_documents") or ID_DOCUMENTS
    return [kind for kind in ID_DOCUMENTS if kind in accepted]


def max_tries() -> int:
    return int(identity_settings()["id_card"]["max_tries"])


def bands() -> tuple[float, float]:
    """(match, weak): server settings the browser never sees."""
    config = current_app.config
    return float(config["ID_MATCH_THRESHOLD"]), float(config["ID_WEAK_THRESHOLD"])


def band_of(score: float) -> str:
    match, weak = bands()
    return "match" if score >= match else "weak" if score >= weak else "no_match"


def settled(session: ExamSession) -> bool:
    """Whether the exam may start as far as the ID check goes."""
    if not required(session):
        return True
    v = session.id_verification
    return v is not None and v.state in SETTLED


def blocked(exam_id: int, key: str) -> bool:
    """Whether a reviewer rejected this candidate ID's ID on this drive."""
    return db.session.scalar(
        select(IdVerification.id).join(ExamSession)
        .where(ExamSession.exam_id == exam_id, ExamSession.candidate_key == key,
               IdVerification.state == "rejected").limit(1)
    ) is not None


def _blocked_card(session: ExamSession, card: list[float]) -> bool:
    """Whether this card's face is the face of a card rejected earlier on the same drive."""
    rejected = db.session.scalars(
        select(IdVerification.card_embedding).join(ExamSession)
        .where(ExamSession.exam_id == session.exam_id, ExamSession.id != session.id,
               IdVerification.state == "rejected", IdVerification.card_embedding.is_not(None))
    ).all()
    limit = threshold()
    return any(similarity(card, other) >= limit for other in rejected if other)


# --------------------------------------------------------------------------- the candidate

def _verification(session: ExamSession) -> IdVerification:
    if session.id_verification is None:
        session.id_verification = IdVerification(state="capturing", tries=0)
    return session.id_verification


def _in_check_in(session: ExamSession) -> None:
    if not required(session):
        raise IdCheckError("This exam doesn’t ask for an ID.", "id_check_off", 409)
    if session.status != "live" or session.started_at is not None:
        raise IdCheckError("Check-in has finished.", "id_check_closed", 409)


def _storage():
    return current_app.extensions["snapshot_storage"]


def _delete_keys(keys: list[str | None]) -> None:
    keys = [k for k in keys if k]
    if not keys:
        return
    try:
        _storage().delete_many(keys)
    except StorageError:
        log.warning("couldn't delete %d ID photos", len(keys))


def store_photo(session: ExamSession, kind: str, data: bytes) -> None:
    """Keep one photo for the next attempt: the card close up, or the card beside the face."""
    if kind not in PHOTOS:
        raise IdCheckError("Unknown photo.", "unknown_photo", 404)
    _in_check_in(session)
    v = _verification(session)
    if v.state not in ("capturing", "retake"):
        raise IdCheckError("Your ID check isn’t waiting for photos.", "id_check_not_open", 409)
    key = check_key(f"{session.id}/{new_uuid()}.jpg")
    _storage().save(key, data)
    old = getattr(v, PHOTOS[kind])
    setattr(v, PHOTOS[kind], key)
    _delete_keys([old])


def _event(session: ExamSession, event_type: str, severity: str, now: datetime,
           why: str) -> Event:
    event = Event(id=new_uuid(), type=event_type, severity=severity, started_at=now,
                  duration_ms=0, ongoing=False, meta={"why": why})
    session.events.append(event)
    return event


def _to_a_person(session: ExamSession, v: IdVerification, why: str,
                 now: datetime) -> Event | None:
    """The drive's policy for an ID nobody could match."""
    v.why = why
    if (session.policy or {}).get("id_policy") == "allow_and_flag":
        v.state = "allowed"
        log_entry(session, "id_allowed", at=now, why=why)
        return _event(session, ID_MISMATCH, "high", now, why)
    v.state = "held"
    v.held_at = now
    log_entry(session, "id_held", at=now, why=why)
    return None


def submit(session: ExamSession, data: dict, now: datetime | None = None
           ) -> tuple[IdVerification, str | None, Event | None]:
    """One attempt: {"document", "masked_confirmed", "card_embedding" (or "unreadable":
    true), "together_embedding"}, after both photos were stored. Returns the verification,
    what to fix if the candidate should try again ("no_match" or "together"), and any event
    raised. The caller commits."""
    now = now or utcnow()
    _in_check_in(session)
    v = _verification(session)
    if v.state not in ("capturing", "retake"):
        raise IdCheckError("Your ID check isn’t waiting for photos.", "id_check_not_open", 409)
    if not isinstance(data, dict):
        raise IdCheckError("Expected the ID check.", "invalid_field")
    document = data.get("document")
    if document not in documents(session):
        raise IdCheckError("Choose one of the IDs this exam accepts.", "invalid_document")
    if document == "aadhaar" and data.get("masked_confirmed") is not True:
        raise IdCheckError("Confirm that your Aadhaar number is masked.", "aadhaar_not_masked")
    if not v.pending_card or not v.pending_together:
        raise IdCheckError("Take both photos first.", "photos_missing", 409)
    unreadable = data.get("unreadable") is True
    card = None if unreadable else parse_embedding(data.get("card_embedding"))
    together = parse_embedding(data.get("together_embedding"))
    reference = session.face_reference

    # This attempt's photos replace the last attempt's.
    _delete_keys([v.card_photo, v.together_photo])
    v.card_photo, v.together_photo = v.pending_card, v.pending_together
    v.pending_card = v.pending_together = None
    v.document = document
    v.masked_confirmed = document == "aadhaar"
    v.submitted_at = now
    v.ask = None
    v.together_similarity = None if reference is None else similarity(together, reference)
    v.similarity = None if card is None or reference is None else similarity(card, reference)
    v.band = ("unreadable" if card is None else None if reference is None
              else band_of(v.similarity))
    if card is not None:
        v.card_embedding = card
    log_entry(session, "id_submitted", actor=CANDIDATE, at=now,
              document=document, band=v.band)

    if card is not None and _blocked_card(session, card):
        reject(session, SYSTEM, "This ID was rejected earlier on this drive.", now)
        return v, None, None
    if reference is None:  # the face check-in didn't work: nothing to compare with
        return v, None, _to_a_person(session, v, "no_checkin_face", now)

    # A roster photo added after this candidate checked in hasn't been compared: it counts
    # neither way.
    roster = (roster_photo_for(session) if session.roster_similarity is not None else None)
    roster_bad = roster is not None and session.roster_similarity < threshold()
    together_ok = v.together_similarity >= threshold()
    if roster_bad:
        return v, None, _to_a_person(session, v, "roster", now)
    if together_ok and v.band == "match":
        v.state, v.why = "passed", None
        return v, None, None
    if together_ok and v.band == "weak":
        v.state, v.why = "review", "weak"
        return v, None, _event(session, ID_REVIEW, "medium", now, "weak")
    if together_ok and roster is not None:  # the roster matched: it outranks the card
        v.state, v.why = "review", "roster_vouches"
        return v, None, _event(session, ID_REVIEW, "medium", now, "roster_vouches")
    if v.band == "unreadable":  # the browser already tried max_tries times
        return v, None, _to_a_person(session, v, "unreadable", now)
    v.tries = (v.tries or 0) + 1
    retry = "together" if not together_ok else "no_match"
    if v.tries < max_tries():
        v.state = "capturing"
        return v, retry, None
    return v, None, _to_a_person(session, v, retry, now)


def before_enroll(session: ExamSession) -> None:
    """A new face check-in after the ID check would let someone else take over: the ID is
    checked again against the new face. Not while a reviewer is deciding."""
    v = session.id_verification
    if not required(session) or v is None or v.submitted_at is None:
        return
    if v.state in WAITING:
        raise IdCheckError("A reviewer is checking your ID. Wait for their answer.",
                           "id_waiting", 409)
    if v.state in SETTLED:
        v.state, v.ask = "capturing", "recheck"
        log_entry(session, "id_recheck")


def expire_hold(session: ExamSession, now: datetime | None = None) -> Event | None:
    """Nobody decided in time: the candidate carries on, flagged, so a reviewer who was away
    can't cost them their exam."""
    v = session.id_verification
    if v is None or v.state != "held" or v.held_at is None:
        return None
    now = now or utcnow()
    minutes = int((session.policy or {}).get("id_approval_timeout_min") or 10)
    if now - v.held_at < timedelta(minutes=minutes):
        return None
    v.state = "allowed"
    log_entry(session, "id_timed_out", at=now, minutes=minutes)
    return _event(session, ID_MISMATCH, "high", now, "timeout")


ASK_TEXT = {
    "retake": "A reviewer asked you to take your ID photos again.",
    "recheck": "You checked your face in again, so we need your ID photos again too.",
    "number_visible": ("Your Aadhaar number could be read, so that photo was deleted. Cover the "
                       "first 8 digits and take it again."),
}
RETRY_TEXT = {
    "no_match": ("We couldn’t match the photo on your ID to you. Hold the ID closer, out of "
                 "bright light, and try again."),
    "together": ("We couldn’t see you clearly next to your ID. Face the camera and hold the "
                 "ID beside your face."),
}


def candidate_view(session: ExamSession, retry: str | None = None) -> dict:
    """What the candidate's page acts on: never a score, a band or a threshold."""
    if not required(session):
        return {"required": False, "state": "done"}
    v = session.id_verification
    state = v.state if v else "capturing"
    shown = ("rejected" if state == "rejected" or session.end_reason == "id_rejected"
             else "waiting" if state in WAITING
             else "done" if state in SETTLED
             else "capture")
    body = {"required": True, "state": shown,
            "documents": [{"kind": k, "label": DOCUMENT_LABELS[k]} for k in documents(session)],
            "tries_left": max(max_tries() - (v.tries if v else 0), 0)}
    if shown == "capture" and v is not None and v.ask:
        body["message"] = ASK_TEXT.get(v.ask)
    if shown == "capture" and retry:
        body["message"] = RETRY_TEXT[retry]
    if shown == "rejected":
        body["message"] = ("You can’t take this exam. Contact the drive’s organisers if you "
                           "think this is a mistake.")
    return body


# --------------------------------------------------------------------------- reviewers

def _decided(v: IdVerification, actor: str, note: str | None, now: datetime) -> None:
    v.decided_at, v.decided_by, v.decision_note = now, actor, note


def _note(note, required_: bool) -> str | None:
    note = (note or "").strip() if isinstance(note, str) else ""
    if required_ and not note:
        raise IdCheckError("Say why, in a few words.", "reason_required")
    if len(note) > REASON_MAX:
        raise IdCheckError("Keep it under 500 characters.", "reason_too_long")
    return note or None


def _existing(session: ExamSession) -> IdVerification:
    v = session.id_verification
    if v is None or v.submitted_at is None:
        raise IdCheckError("This candidate hasn’t sent an ID yet.", "no_id_check", 404)
    return v


def approve(session: ExamSession, actor: str, note=None, now: datetime | None = None) -> None:
    """The reviewer is satisfied: a waiting candidate carries on; a weak or flagged one leaves
    the queue (the session keeps its events: change the verdict if one shouldn't count)."""
    now = now or utcnow()
    v = _existing(session)
    if v.state not in (*WAITING, *TO_REVIEW):
        raise IdCheckError("This ID doesn’t need a decision.", "nothing_to_decide", 409)
    v.state = "approved"
    _decided(v, actor, _note(note, False), now)
    log_entry(session, "id_approved", actor=actor, at=now, note=v.decision_note)


def reject(session: ExamSession, actor: str, reason, now: datetime | None = None) -> None:
    """Not the right person: the session ends, its outcome is Not eligible, and the candidate
    ID (and this card's face) can't check in to the drive again."""
    from .services import end_session  # services imports identity, which this builds on

    now = now or utcnow()
    v = _existing(session)
    if v.state == "rejected":
        raise IdCheckError("This ID was already rejected.", "already_rejected", 409)
    reason = _note(reason, True)
    v.state = "rejected"
    _decided(v, actor, reason, now)
    session.outcome_override = NOT_ELIGIBLE
    session.outcome_note = f"ID rejected: {reason}"
    session.outcome_overridden_at = now
    session.outcome_overridden_by = actor
    log_entry(session, "id_rejected", actor=actor, at=now, note=reason)
    if session.status == "live":
        end_session(session, "terminated", at=now, reason="id_rejected")


def ask_retake(session: ExamSession, actor: str, ask: str = "retake",
               now: datetime | None = None) -> None:
    """Send the candidate back to take their ID photos again, with fresh tries. Only while
    they're still checking in."""
    now = now or utcnow()
    v = _existing(session)
    if session.status != "live" or session.started_at is not None:
        raise IdCheckError("The exam has started, so the ID can’t be taken again now.",
                           "exam_started", 409)
    if v.state == "rejected":
        raise IdCheckError("This ID was rejected.", "already_rejected", 409)
    v.state, v.ask, v.tries, v.held_at = "retake", ask, 0, None
    _decided(v, actor, None, now)
    log_entry(session, "id_retake_requested", actor=actor, at=now, ask=ask)


def delete_for_visible_number(session: ExamSession, actor: str,
                              now: datetime | None = None) -> bool:
    """An Aadhaar photo shows the full number: delete its photos now, not at retention, and
    ask for new ones if the candidate is still checking in. Returns whether they were asked."""
    now = now or utcnow()
    v = _existing(session)
    if v.document != "aadhaar":
        raise IdCheckError("Only an Aadhaar photo is deleted for a visible number.",
                           "not_aadhaar", 409)
    if v.images_deleted_at is not None and not (v.card_photo or v.together_photo):
        raise IdCheckError("These photos were already deleted.", "already_deleted", 409)
    _delete_keys([v.card_photo, v.together_photo, v.pending_card, v.pending_together])
    v.card_photo = v.together_photo = v.pending_card = v.pending_together = None
    v.images_deleted_at, v.images_deleted_reason = now, "number_visible"
    log_entry(session, "id_photo_deleted", actor=actor, at=now, reason="number_visible")
    if session.status == "live" and session.started_at is None and v.state != "rejected":
        ask_retake(session, actor, "number_visible", now)
        return True
    return False


# --------------------------------------------------------------------------- for admins

def photo_key(session: ExamSession, which: str) -> str | None:
    v = session.id_verification
    if v is None:
        return None
    return {"card": v.card_photo, "together": v.together_photo}.get(which)


def _tag(key: str) -> str:
    return key.rsplit("/", 1)[-1][:8]


def admin_dict(session: ExamSession) -> dict | None:
    """The ID check for reviewers: photos, scores and decisions. Never the embedding."""
    v = session.id_verification
    if v is None:
        return {"required": True, "state": "not_started"} if required(session) else None
    match, weak = bands()
    base = f"/admin/id-photos/{session.id}"
    return {
        "required": required(session),
        "state": v.state,
        "document": v.document,
        "document_label": DOCUMENT_LABELS.get(v.document or "", ""),
        "masked_confirmed": v.masked_confirmed,
        "band": v.band,
        "similarity": None if v.similarity is None else round(v.similarity, 3),
        "together_similarity": (None if v.together_similarity is None
                                else round(v.together_similarity, 3)),
        "match_from": match, "weak_from": weak, "same_person_from": threshold(),
        "tries": v.tries,
        "why": v.why,
        "why_text": WHY_TEXT.get(v.why or ""),
        "policy": (session.policy or {}).get("id_policy"),
        "timeout_min": (session.policy or {}).get("id_approval_timeout_min"),
        "submitted_at": iso(v.submitted_at),
        "held_at": iso(v.held_at),
        "decided_at": iso(v.decided_at),
        "decided_by": v.decided_by,
        "decision_note": v.decision_note,
        # The key's last part changes with each retake, so a cached copy is never stale.
        "card_photo_url": f"{base}/card.jpg?v={_tag(v.card_photo)}" if v.card_photo else None,
        "together_photo_url": (f"{base}/together.jpg?v={_tag(v.together_photo)}"
                               if v.together_photo else None),
        "images_deleted_at": iso(v.images_deleted_at),
        "images_deleted_reason": v.images_deleted_reason,
        "can_retake": session.status == "live" and session.started_at is None
        and v.state != "rejected",
        "needs_decision": v.state in WAITING or (v.state in TO_REVIEW and v.decided_at is None),
    }


def issues(session: ExamSession) -> list[str]:
    """The ID check's part of identity_state: what a reviewer should look at."""
    v = session.id_verification
    if not required(session) or v is None:
        return []
    return {"held": ["id_waiting"], "review": ["id_review"], "allowed": ["id_mismatch"],
            "rejected": ["id_rejected"]}.get(v.state, [])


def queue_query():
    """Sessions whose ID needs a reviewer: waiting now (longest wait first), then the ones that
    carried on and aren't decided yet (oldest first)."""
    waiting_first = case((IdVerification.state.in_(WAITING), 0), else_=1)
    return (select(ExamSession).join(IdVerification)
            .where(or_(IdVerification.state.in_(WAITING),
                       IdVerification.state.in_(TO_REVIEW) & IdVerification.decided_at.is_(None)))
            .order_by(waiting_first, IdVerification.held_at, IdVerification.submitted_at))


def queue_count() -> int:
    """For the badge on the nav: IDs waiting for a person now, and ones carried on that a
    reviewer hasn't decided yet."""
    return db.session.scalar(select(func.count()).select_from(queue_query().subquery())) or 0


def announce(session: ExamSession, kind: str) -> None:
    """Tell every reviewer's page: the badge count, and a toast when someone starts waiting
    (kind "waiting"). Call after the commit."""
    from .extensions import socketio

    payload = {"kind": kind, "session_id": session.id, "pending": queue_count(),
               "candidate_name": session.candidate_name}
    try:
        socketio.emit("idcheck", payload, namespace="/admin")
    except Exception:  # never let a socket hiccup fail the request
        log.exception("socket emit failed")


def expire_holds(now: datetime | None = None) -> list[ExamSession]:
    """Every wait that ran out (on the queue page, and whenever a waiting candidate asks)."""
    now = now or utcnow()
    held = db.session.scalars(
        select(ExamSession).join(IdVerification).where(IdVerification.state == "held")
    ).all()
    return [s for s in held if expire_hold(s, now) is not None]


# --------------------------------------------------------------------------- retention

def id_keys(session: ExamSession) -> list[str]:
    v = session.id_verification
    if v is None:
        return []
    return [k for k in (v.card_photo, v.together_photo, v.pending_card, v.pending_together) if k]


def purge_id_photos(now: datetime | None = None, dry_run: bool = False) -> int:
    """Delete ID photos and the card's face ID_RETENTION_DAYS after the result was released,
    or RETENTION_DAYS after check-in if it never was. Returns how many items that is."""
    now = now or utcnow()
    config = current_app.config
    released_before = now - timedelta(days=config["ID_RETENTION_DAYS"])
    created_before = now - timedelta(days=config["RETENTION_DAYS"])
    rows = db.session.scalars(
        select(IdVerification).join(ExamSession).where(
            or_(IdVerification.card_photo.is_not(None), IdVerification.together_photo.is_not(None),
                IdVerification.pending_card.is_not(None),
                IdVerification.pending_together.is_not(None),
                IdVerification.card_embedding.is_not(None)),
            or_(ExamSession.results_released_at <= released_before,
                ExamSession.created_at <= created_before),
        )
    ).all()
    count = sum(len(id_keys(v.session)) + (v.card_embedding is not None) for v in rows)
    if dry_run or not count:
        return count
    keys = [k for v in rows for k in id_keys(v.session)]
    if keys:
        _storage().delete_many(keys)
    for v in rows:
        v.card_photo = v.together_photo = v.pending_card = v.pending_together = None
        v.card_embedding = None
        v.images_deleted_at = now
        v.images_deleted_reason = v.images_deleted_reason or "retention"
    return count
