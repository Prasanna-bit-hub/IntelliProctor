"""Admin area for drives (the ``exams`` table): their tracks, sections and questions. Pages
and the JSON API behind them.

Every route requires an admin. Writes are CSRF-protected (X-CSRFToken header). Questions and
sections can't change once a candidate has checked in, so a finished paper always means the
same thing; "Duplicate" gives an editable copy. Tracks can still be renamed, reordered and
turned on or off, and their pass mark changed (sessions keep the one they started with).
"""

from __future__ import annotations

import json
from datetime import UTC, datetime

from flask import Blueprint, Response, abort, current_app, jsonify, render_template, request
from flask_login import current_user, login_required
from sqlalchemy import select

from .admin import LogoutForm
from .exams import (
    ExamError,
    apply_exam_fields,
    duplicate_exam,
    ensure_unlocked,
    exam_dict,
    exam_locked,
    new_exam,
    validate_question,
)
from .export import results_csv
from .extensions import db
from .identity import IdentityError, delete_roster_photo, roster_dict, save_roster_photo
from .models import Exam, Question, RosterPhoto, Section, Track
from .report import resolve_tz
from .services import SnapshotError, clean_snapshot
from .storage import StorageError
from .tracks import (
    MAX_SECTIONS,
    MAX_TRACKS,
    add_default_tracks,
    all_sections,
    apply_section_fields,
    apply_track_fields,
    ensure_ready,
    pool_sections,
    readiness,
    renumber_questions,
    renumber_sections,
    renumber_tracks,
)

bp = Blueprint("exam_admin", __name__, url_prefix="/admin")


def _origin() -> str:
    return current_app.config["APP_ORIGIN"] or request.host_url.rstrip("/")


def _exam(exam_id: int) -> Exam:
    exam = db.session.get(Exam, exam_id)
    if exam is None:
        abort(404)
    return exam


def _track(exam: Exam, track_id: int) -> Track:
    for track in exam.tracks:
        if track.id == track_id:
            return track
    abort(404)


def _section(exam: Exam, section_id: int) -> Section:
    for section in all_sections(exam):
        if section.id == section_id:
            return section
    abort(404)


def _question(exam: Exam, question_id: str) -> Question:
    for q in exam.questions:
        if q.id == question_id:
            return q
    abort(404)


def _body() -> dict:
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ExamError("Expected a JSON object.", code="invalid_json")
    return data


def _reorder(items: list, ids, what: str) -> list:
    current = {str(item.id): item for item in items}
    if not isinstance(ids, list) or sorted(map(str, ids)) != sorted(current):
        raise ExamError(f"Send every {what} id, once each, in the new order.", "ids")
    return [current[str(i)] for i in ids]


def _still_ready(exam: Exam) -> None:
    """An open drive must stay fit to sit: refuse a change that would break that."""
    if exam.active:
        db.session.flush()
        db.session.expire(exam)
        ensure_ready(exam)


@bp.errorhandler(ExamError)
def exam_error(exc: ExamError):
    db.session.rollback()
    return jsonify(exc.to_dict()), exc.status


def _detail(exam: Exam, status: int = 200):
    return jsonify({"exam": exam_dict(exam, _origin(), with_questions=True)}), status


# --------------------------------------------------------------------------- pages

@bp.get("/exams")
@login_required
def exams_page():
    return render_template("admin/exams.html", logout_form=LogoutForm())


@bp.get("/exams/<int:exam_id>")
@login_required
def exam_page(exam_id: int):
    return render_template("admin/exam.html", exam=_exam(exam_id), logout_form=LogoutForm())


@bp.get("/exams/<int:exam_id>/results.csv")
@login_required
def exam_results_csv(exam_id: int):
    """Every candidate's marks, integrity and outcome. ?tz= sets the time zone of times."""
    exam = _exam(exam_id)
    body = "\ufeff" + results_csv(exam, resolve_tz(request.args.get("tz")))  # BOM for Excel
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M")
    resp = Response(body, mimetype="text/csv")
    resp.headers["Content-Disposition"] = (
        f'attachment; filename="results-{exam.code}-{stamp}.csv"')  # codes are [A-Z0-9-]
    resp.headers["Cache-Control"] = "no-store"
    return resp


# --------------------------------------------------------------------------- drives

@bp.get("/api/exams")
@login_required
def api_exams():
    exams = db.session.scalars(select(Exam).order_by(Exam.active.desc(), Exam.code)).all()
    return jsonify({"exams": [exam_dict(e, _origin()) for e in exams]})


@bp.post("/api/exams")
@login_required
def api_create_exam():
    exam = new_exam()
    apply_exam_fields(exam, _body())  # before the tracks, so they take its pass mark
    add_default_tracks(exam)
    db.session.add(exam)
    db.session.commit()
    return _detail(exam, 201)


@bp.get("/api/exams/<int:exam_id>")
@login_required
def api_exam(exam_id: int):
    return _detail(_exam(exam_id))


@bp.patch("/api/exams/<int:exam_id>")
@login_required
def api_update_exam(exam_id: int):
    exam = _exam(exam_id)
    apply_exam_fields(exam, _body(), partial=True)
    db.session.commit()
    return _detail(exam)


@bp.delete("/api/exams/<int:exam_id>")
@login_required
def api_delete_exam(exam_id: int):
    exam = _exam(exam_id)
    if exam_locked(exam):
        raise ExamError("Candidates have taken this drive, so it can't be deleted. Close it "
                        "instead.", None, 409, "exam_locked")
    db.session.delete(exam)
    db.session.commit()
    return jsonify({"deleted": True})


@bp.post("/api/exams/<int:exam_id>/duplicate")
@login_required
def api_duplicate_exam(exam_id: int):
    data = request.get_json(silent=True) or {}
    copy = duplicate_exam(_exam(exam_id), data.get("code") or None, data.get("name") or None)
    db.session.commit()
    return _detail(copy, 201)


# --------------------------------------------------------------------------- tracks

@bp.post("/api/exams/<int:exam_id>/tracks")
@login_required
def api_add_track(exam_id: int):
    exam = _exam(exam_id)
    ensure_unlocked(exam)
    if len(exam.tracks) >= MAX_TRACKS:
        raise ExamError(f"A drive can have at most {MAX_TRACKS} tracks.", "name", 409)
    data = _body()
    track = Track(position=len(exam.tracks), enabled=False, pass_percent=exam.pass_percent)
    exam.tracks.append(track)
    apply_track_fields(exam, track, data)
    if not track.sections:
        track.sections.append(Section(name=track.name, position=0))
    _still_ready(exam)
    db.session.commit()
    return _detail(exam, 201)


@bp.patch("/api/exams/<int:exam_id>/tracks/<int:track_id>")
@login_required
def api_update_track(exam_id: int, track_id: int):
    exam = _exam(exam_id)
    apply_track_fields(exam, _track(exam, track_id), _body(), partial=True)
    _still_ready(exam)
    db.session.commit()
    return _detail(exam)


@bp.delete("/api/exams/<int:exam_id>/tracks/<int:track_id>")
@login_required
def api_delete_track(exam_id: int, track_id: int):
    exam = _exam(exam_id)
    track = _track(exam, track_id)
    ensure_unlocked(exam)
    own = {s.id for s in track.sections}
    if any(s.shares_section_id in own for s in all_sections(exam) if s.track is not track):
        raise ExamError("Sections of other tracks share this track's questions. Change them "
                        "first.", None, 409, "shared")
    for section in track.sections:
        for q in list(section.questions):
            exam.questions.remove(q)
    exam.tracks.remove(track)
    renumber_tracks(exam)
    _still_ready(exam)
    db.session.commit()
    return _detail(exam)


@bp.put("/api/exams/<int:exam_id>/tracks/order")
@login_required
def api_reorder_tracks(exam_id: int):
    exam = _exam(exam_id)
    for position, track in enumerate(_reorder(exam.tracks, _body().get("ids"), "track")):
        track.position = position
    db.session.commit()
    db.session.refresh(exam)
    return _detail(exam)


# --------------------------------------------------------------------------- sections

@bp.post("/api/exams/<int:exam_id>/tracks/<int:track_id>/sections")
@login_required
def api_add_section(exam_id: int, track_id: int):
    exam = _exam(exam_id)
    track = _track(exam, track_id)
    ensure_unlocked(exam)
    if len(track.sections) >= MAX_SECTIONS:
        raise ExamError(f"A track can have at most {MAX_SECTIONS} sections.", "name", 409)
    section = Section(position=len(track.sections))
    track.sections.append(section)
    apply_section_fields(exam, section, _body())
    _still_ready(exam)
    db.session.commit()
    return _detail(exam, 201)


@bp.patch("/api/exams/<int:exam_id>/sections/<int:section_id>")
@login_required
def api_update_section(exam_id: int, section_id: int):
    exam = _exam(exam_id)
    section = _section(exam, section_id)
    ensure_unlocked(exam)
    apply_section_fields(exam, section, _body(), partial=True)
    _still_ready(exam)
    db.session.commit()
    return _detail(exam)


@bp.delete("/api/exams/<int:exam_id>/sections/<int:section_id>")
@login_required
def api_delete_section(exam_id: int, section_id: int):
    exam = _exam(exam_id)
    section = _section(exam, section_id)
    ensure_unlocked(exam)
    if any(s.shares_section_id == section.id for s in all_sections(exam)):
        raise ExamError("Other sections share this section's questions. Change them first.",
                        None, 409, "shared")
    track = section.track
    for q in list(section.questions):
        exam.questions.remove(q)
    track.sections.remove(section)
    renumber_sections(track)
    _still_ready(exam)
    db.session.commit()
    return _detail(exam)


@bp.put("/api/exams/<int:exam_id>/tracks/<int:track_id>/sections/order")
@login_required
def api_reorder_sections(exam_id: int, track_id: int):
    exam = _exam(exam_id)
    track = _track(exam, track_id)
    ensure_unlocked(exam)
    for position, section in enumerate(_reorder(track.sections, _body().get("ids"), "section")):
        section.position = position
    db.session.commit()
    db.session.refresh(exam)
    return _detail(exam)


# --------------------------------------------------------------------------- questions

def _target_section(exam: Exam, data: dict) -> Section:
    """The section a new question goes in: the one named, or the drive's only pool."""
    section_id = data.get("section_id")
    if section_id in (None, ""):
        pools = pool_sections(exam)
        if len(pools) != 1:
            raise ExamError("Choose the section this question belongs to.", "section_id")
        return pools[0]
    section = next((s for s in all_sections(exam) if s.id == section_id), None)
    if section is None or isinstance(section_id, bool):
        raise ExamError("Choose a section of this drive.", "section_id")
    if section.shares_section_id is not None:
        raise ExamError("This section uses another section's questions; add the question "
                        "there.", "section_id")
    return section


@bp.post("/api/exams/<int:exam_id>/questions")
@login_required
def api_add_question(exam_id: int):
    exam = _exam(exam_id)
    ensure_unlocked(exam)
    data = _body()
    section = _target_section(exam, data)
    fields = validate_question(data)
    db.session.add(Question(exam=exam, section=section, position=len(section.questions),
                            **fields))
    _still_ready(exam)
    db.session.commit()
    return _detail(exam, 201)


@bp.put("/api/exams/<int:exam_id>/questions/<question_id>")
@login_required
def api_update_question(exam_id: int, question_id: str):
    exam = _exam(exam_id)
    question = _question(exam, question_id)
    ensure_unlocked(exam)
    for key, value in validate_question(_body()).items():
        setattr(question, key, value)
    _still_ready(exam)
    db.session.commit()
    return _detail(exam)


@bp.delete("/api/exams/<int:exam_id>/questions/<question_id>")
@login_required
def api_delete_question(exam_id: int, question_id: str):
    exam = _exam(exam_id)
    question = _question(exam, question_id)
    ensure_unlocked(exam)
    section = question.section
    if section is not None:  # first: removing it from the drive deletes it at the next flush
        section.questions.remove(question)
        renumber_questions(section)
    exam.questions.remove(question)
    db.session.flush()
    db.session.expire(exam)
    if exam.active and readiness(exam):
        exam.active = False  # nothing left to sit in one of its sections
    db.session.commit()
    return _detail(exam)


@bp.put("/api/exams/<int:exam_id>/questions/order")
@login_required
def api_reorder_questions(exam_id: int):
    """Reorder one section: send all its question ids in the new order."""
    exam = _exam(exam_id)
    ensure_unlocked(exam)
    ids = _body().get("ids")
    first = next((q for q in exam.questions if isinstance(ids, list) and ids
                  and q.id == str(ids[0])), None)
    if first is None or first.section is None:
        raise ExamError("Send every question id of one section, once each, in the new order.",
                        "ids")
    section = first.section
    for position, question in enumerate(_reorder(section.questions, ids, "question")):
        question.position = position
    db.session.commit()
    db.session.refresh(exam)
    return _detail(exam)


# --------------------------------------------------------------------------- roster photos
# A reference photo per candidate ID, so check-in can show it's the right person. The page
# finds the face and makes the embedding in the admin's browser, then sends both here.

def _roster_photo(exam: Exam, photo_id: int) -> RosterPhoto:
    photo = db.session.get(RosterPhoto, photo_id)
    if photo is None or photo.exam_id != exam.id:
        abort(404)
    return photo


@bp.get("/api/exams/<int:exam_id>/roster")
@login_required
def api_roster(exam_id: int):
    exam = _exam(exam_id)
    photos = db.session.scalars(select(RosterPhoto).where(RosterPhoto.exam_id == exam.id)
                                .order_by(RosterPhoto.candidate_key)).all()
    return jsonify({"photos": [roster_dict(p) for p in photos],
                    "retention_days": current_app.config["RETENTION_DAYS"]})


@bp.post("/api/exams/<int:exam_id>/roster")
@login_required
def api_add_roster_photo(exam_id: int):
    """multipart/form-data: candidate_id, embedding (JSON list of 128 numbers), photo (JPEG)."""
    exam = _exam(exam_id)
    upload = request.files.get("photo")
    if upload is None or upload.mimetype != "image/jpeg":
        raise ExamError("Send the photo as a JPEG.", "photo", 415, "unsupported_media_type")
    try:
        data = clean_snapshot(upload.read(), current_app.config["MAX_SNAPSHOT_BYTES"])
        embedding = json.loads(request.form.get("embedding") or "null")
        photo, created = save_roster_photo(exam.id, request.form.get("candidate_id", ""),
                                           embedding, data, current_user.email)
    except (SnapshotError, ValueError) as exc:
        message = exc.message if isinstance(exc, IdentityError) else "That photo can't be used."
        raise ExamError(message, "photo") from exc
    except StorageError as exc:
        raise ExamError("Couldn't store the photo. Try again.", None, 502,
                        "storage_unavailable") from exc
    db.session.commit()
    return jsonify({"photo": roster_dict(photo)}), 201 if created else 200


@bp.delete("/api/exams/<int:exam_id>/roster/<int:photo_id>")
@login_required
def api_delete_roster_photo(exam_id: int, photo_id: int):
    photo = _roster_photo(_exam(exam_id), photo_id)
    try:
        delete_roster_photo(photo)
    except StorageError as exc:
        raise ExamError("Couldn't delete the photo. Try again.", None, 502,
                        "storage_unavailable") from exc
    db.session.commit()
    return jsonify({"deleted": True})
