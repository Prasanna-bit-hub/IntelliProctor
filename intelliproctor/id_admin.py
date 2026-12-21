"""Admin pages and API for the ID document check: the queue of IDs that need a person, the
decisions (approve, reject, ask to retake, delete an Aadhaar photo that shows the number) and
the ID photos. Every route needs a signed-in admin; the decisions are in id_verification."""

from __future__ import annotations

from flask import Blueprint, abort, jsonify, request
from flask_login import current_user, login_required
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload

from . import id_verification as idv
from .admin import _stored_photo
from .extensions import db
from .identity import IdentityError, roster_photo_for
from .models import ExamSession, utcnow
from .services import notify_admins, score_session, session_summary

bp = Blueprint("id_admin", __name__, url_prefix="/admin")


def _session(session_id: str, lock: bool = False) -> ExamSession:
    query = (select(ExamSession).where(ExamSession.id == session_id)
             .options(selectinload(ExamSession.events)))
    if lock:
        query = query.with_for_update()  # two reviewers can't both decide
    return db.session.scalar(query) or abort(404)


def queue_count() -> int:
    """For the badge on the nav: IDs waiting for a person now, and ones carried on that a
    reviewer hasn't decided yet."""
    return db.session.scalar(select(func.count()).select_from(idv.queue_query().subquery())) or 0


def _item(session: ExamSession) -> dict:
    roster = roster_photo_for(session)
    return {
        "session": session_summary(session),
        "id_check": idv.admin_dict(session),
        "checkin_photo_url": (f"/admin/identity/{session.id}/checkin.jpg"
                              if session.checkin_photo else None),
        "roster_photo_url": f"/admin/roster-photos/{roster.id}.jpg" if roster else None,
        "roster_similarity": session.roster_similarity,
    }


@bp.get("/api/id-checks")
@login_required
def api_queue():
    """Waiting candidates first (oldest wait first), then the ones to look at afterwards."""
    expired = idv.expire_holds()
    if expired:
        for session in expired:
            score_session(session)
        db.session.commit()
        for session in expired:
            notify_admins(session)
    sessions = db.session.scalars(
        idv.queue_query().options(selectinload(ExamSession.events))
    ).unique().all()
    body = {"items": [_item(s) for s in sessions], "server_now": utcnow().isoformat() + "Z"}
    db.session.rollback()  # session_summary refreshed cached columns; this only reads
    return jsonify(body)


@bp.post("/api/sessions/<session_id>/id-check/<action>")
@login_required
def api_decide(session_id: str, action: str):
    """approve {note?} | reject {reason} | retake | delete-photos (Aadhaar, number visible)."""
    if action not in ("approve", "reject", "retake", "delete-photos"):
        abort(404)
    session = _session(session_id, lock=True)
    data = request.get_json(silent=True) or {}
    actor = current_user.email
    try:
        idv.expire_hold(session)
        if action == "approve":
            idv.approve(session, actor, data.get("note"))
        elif action == "reject":
            idv.reject(session, actor, data.get("reason"))
        elif action == "retake":
            idv.ask_retake(session, actor)
        else:
            idv.delete_for_visible_number(session, actor)
    except IdentityError as exc:
        db.session.rollback()
        return jsonify({"error": exc.code, "message": exc.message}), exc.status
    result = score_session(session)
    db.session.commit()
    notify_admins(session, result=result)
    return jsonify(_item(session))


@bp.get("/id-photos/<session_id>/<which>.jpg")
@login_required
def id_photo(session_id: str, which: str):
    """The ID close up (card) or held beside the face (together), for reviewers only."""
    session = db.session.get(ExamSession, session_id) or abort(404)
    key = idv.photo_key(session, which)
    if not key:
        abort(404)
    return _stored_photo(key)

