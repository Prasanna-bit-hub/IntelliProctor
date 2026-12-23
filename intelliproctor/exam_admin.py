"""Admin area for drives (the ``exams`` table): their tracks, sections and questions. Pages
and the JSON API behind them.

Every route requires an admin. Writes are CSRF-protected (X-CSRFToken header). Questions and
sections can't change once a candidate has checked in, so a finished paper always means the
same thing; "Duplicate" gives an editable copy. Tracks can still be renamed, reordered and
turned on or off, and their pass mark changed (sessions keep the one they started with).
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime

from flask import Blueprint, Response, abort, current_app, jsonify, render_template, request
from flask_login import current_user, login_required
from sqlalchemy import select
from werkzeug.exceptions import RequestEntityTooLarge

from . import candidate_list, question_bank, text_version
from .admin import LogoutForm, _stored_photo
from .exams import (
    ExamError,
    apply_exam_fields,
    confirm_lock_mode,
    duplicate_exam,
    ensure_unlocked,
    exam_dict,
    exam_locked,
    new_exam,
    question_dict,
    validate_question,
)
from .export import results_csv
from .extensions import db
from .identity import IdentityError, delete_roster_photo, roster_dict, save_roster_photo
from .models import Exam, Question, RosterPhoto, Section, Track
from .report import resolve_tz
from .services import SnapshotError, clean_snapshot, notify_admins
from .storage import StorageError, question_image_key
from .tracks import (
    MAX_SECTIONS,
    MAX_TRACKS,
    add_default_tracks,
    all_sections,
    apply_section_fields,
    apply_track_fields,
    ensure_ready,
    is_active,
    pool_of,
    pool_sections,
    readiness,
    renumber_questions,
    renumber_sections,
    renumber_tracks,
)

bp = Blueprint("exam_admin", __name__, url_prefix="/admin")
log = logging.getLogger(__name__)
MAX_UPLOAD_BYTES = 5_000_000  # a spreadsheet of questions or candidates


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


@bp.errorhandler(RequestEntityTooLarge)
def too_large(_exc):
    return jsonify({"error": "too_large", "field": "file",
                    "message": "That file is too large."}), 413


def _upload(field: str, limit: int):
    """The uploaded file (FileStorage) and its bytes; larger bodies than usual are allowed."""
    request.max_content_length = limit + 64_000  # room for the rest of the form
    upload = request.files.get(field)
    if upload is None or not upload.filename:
        raise ExamError("Choose a file.", field)
    data = upload.read(limit + 1)
    if len(data) > limit:
        raise ExamError(f"Use a file under {limit // 1_000_000} MB.", field, 413, "too_large")
    return upload, data


def _drop_files(keys: list[str]) -> None:
    """Delete stored question images once the change that dropped them is committed."""
    keys = [k for k in keys if k]
    if not keys:
        return
    try:
        current_app.extensions["snapshot_storage"].delete_many(keys)
    except StorageError:
        log.warning("couldn't delete %d question image(s); they're no longer used", len(keys))


def _detail(exam: Exam, status: int = 200, **extra):
    return jsonify({"exam": exam_dict(exam, _origin(), with_questions=True), **extra}), status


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
    """Every candidate's marks, integrity and outcome. ?tz= sets the time zone of times;
    ?track= keeps one track's candidates."""
    exam = _exam(exam_id)
    track = _track(exam, request.args.get("track", type=int)) if request.args.get("track") \
        else None
    body = "\ufeff" + results_csv(exam, resolve_tz(request.args.get("tz")),
                                  track.id if track else None)  # BOM for Excel
    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M")
    part = f"-track-{track.position + 1}" if track else ""
    resp = Response(body, mimetype="text/csv")
    resp.headers["Content-Disposition"] = (  # codes are [A-Z0-9-]
        f'attachment; filename="results-{exam.code}{part}-{stamp}.csv"')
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
    exam, data = _exam(exam_id), _body()
    confirm_lock_mode(exam, data)
    apply_exam_fields(exam, data, partial=True)
    _still_ready(exam)
    db.session.commit()
    return _detail(exam)


@bp.delete("/api/exams/<int:exam_id>")
@login_required
def api_delete_exam(exam_id: int):
    exam = _exam(exam_id)
    if exam_locked(exam):
        raise ExamError("Candidates have taken this drive, so it can't be deleted. Close it "
                        "instead.", None, 409, "exam_locked")
    images = question_bank.question_image_keys(exam.questions)
    db.session.delete(exam)
    db.session.commit()
    _drop_files(images)
    return jsonify({"deleted": True})


@bp.post("/api/exams/<int:exam_id>/duplicate")
@login_required
def api_duplicate_exam(exam_id: int):
    data = request.get_json(silent=True) or {}
    copy = duplicate_exam(_exam(exam_id), data.get("code") or None, data.get("name") or None)
    _copy_images(copy)
    db.session.commit()
    return _detail(copy, 201)


def _copy_images(copy: Exam) -> None:
    """Give each copied question its own copy of the image, so deleting one keeps the other."""
    storage = current_app.extensions["snapshot_storage"]
    for q in copy.questions:
        if not q.image:
            continue
        try:
            data = storage.read(q.image)
            key = question_image_key(str(uuid.uuid4()))
            if data:
                storage.save(key, data)
            q.image = key if data else None
        except StorageError:
            log.warning("a question image wasn't copied")
            q.image = None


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
    images = question_bank.question_image_keys(q for s in track.sections for q in s.questions)
    for section in track.sections:
        for q in list(section.questions):
            exam.questions.remove(q)
    exam.tracks.remove(track)
    renumber_tracks(exam)
    _still_ready(exam)
    db.session.commit()
    _drop_files(images)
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
    images = question_bank.question_image_keys(section.questions)
    for q in list(section.questions):
        exam.questions.remove(q)
    track.sections.remove(section)
    renumber_sections(track)
    _still_ready(exam)
    db.session.commit()
    _drop_files(images)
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
    question = Question(exam=exam, section=section, position=len(section.questions), **fields)
    db.session.add(question)
    _still_ready(exam)
    db.session.commit()
    return _detail(exam, 201, question=question_dict(question))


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
    return _detail(exam, question=question_dict(question))


@bp.delete("/api/exams/<int:exam_id>/questions/<question_id>")
@login_required
def api_delete_question(exam_id: int, question_id: str):
    exam = _exam(exam_id)
    question = _question(exam, question_id)
    ensure_unlocked(exam)
    section = question.section
    image = question.image
    if section is not None:  # first: removing it from the drive deletes it at the next flush
        section.questions.remove(question)
        renumber_questions(section)
    exam.questions.remove(question)
    db.session.flush()
    db.session.expire(exam)
    if exam.active and readiness(exam):
        exam.active = False  # nothing left to sit in one of its sections
    db.session.commit()
    _drop_files([image])
    return _detail(exam)


@bp.get("/api/exams/<int:exam_id>/sections/<int:section_id>/questions")
@login_required
def api_pool_questions(exam_id: int, section_id: int):
    """A page of the questions in a section's pool, in order. ?topic= (blank: no topic),
    ?status=active|inactive, ?q= text or ID to find, ?offset=, ?limit= (at most 200)."""
    exam = _exam(exam_id)
    pool = pool_of(_section(exam, section_id))
    topic = request.args.get("topic")
    status = request.args.get("status", "")
    find = question_bank.normalise(request.args.get("q", ""))
    offset = max(request.args.get("offset", 0, type=int), 0)
    limit = min(max(request.args.get("limit", 50, type=int), 1), 200)
    found = [q for q in pool.questions
             if (topic is None or (q.topic or "") == topic)
             and (status != "active" or is_active(q)) and (status != "inactive" or not is_active(q))
             and (not find or find in question_bank.normalise(q.text)
                  or find == (q.external_id or "").casefold())]
    return jsonify({"questions": [question_dict(q) for q in found[offset:offset + limit]],
                    "total": len(found), "offset": offset, "limit": limit})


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


# --------------------------------------------------------------------------- question images

@bp.post("/api/exams/<int:exam_id>/questions/<question_id>/image")
@login_required
def api_set_question_image(exam_id: int, question_id: str):
    """multipart/form-data: image (JPEG, PNG or WebP, under 2 MB). Kept as a JPEG."""
    exam = _exam(exam_id)
    question = _question(exam, question_id)
    ensure_unlocked(exam)
    _, data = _upload("image", question_bank.MAX_IMAGE_BYTES)
    clean = question_bank.clean_question_image(data)
    try:
        old = question_bank.set_question_image(question, clean)
    except StorageError as exc:
        raise ExamError("Couldn't store the image. Try again.", "image", 502,
                        "storage_unavailable") from exc
    db.session.commit()
    _drop_files(old)
    return _detail(exam)


@bp.delete("/api/exams/<int:exam_id>/questions/<question_id>/image")
@login_required
def api_remove_question_image(exam_id: int, question_id: str):
    exam = _exam(exam_id)
    question = _question(exam, question_id)
    ensure_unlocked(exam)
    old, question.image = question.image, None
    db.session.commit()
    _drop_files([old])
    return _detail(exam)


@bp.get("/question-images/<question_id>.jpg")
@login_required
def question_image(question_id: str):
    question = db.session.get(Question, question_id)
    if question is None or not question.image:
        abort(404)
    return _stored_photo(question.image)


# --------------------------------------------------------------------------- import, export

@bp.get("/exams/question-template.csv")
@login_required
def question_template():
    resp = Response("\ufeff" + question_bank.template_csv(), mimetype="text/csv")
    resp.headers["Content-Disposition"] = 'attachment; filename="question-template.csv"'
    return resp


@bp.get("/exams/<int:exam_id>/questions.csv")
@login_required
def exam_questions_csv(exam_id: int):
    """The drive's question bank, in the import template's columns (answers included)."""
    exam = _exam(exam_id)
    resp = Response("\ufeff" + question_bank.export_csv(exam), mimetype="text/csv")
    resp.headers["Content-Disposition"] = (
        f'attachment; filename="questions-{exam.code}.csv"')
    resp.headers["Cache-Control"] = "no-store"
    return resp


@bp.post("/api/exams/<int:exam_id>/questions/import")
@login_required
def api_import_questions(exam_id: int):
    """multipart/form-data: file (.csv or .xlsx, the template or a question bank file).
    Without confirm=1 it only previews. With it, it saves every row (skip_duplicates=1, the
    default, leaves duplicates out): rows with an ID update the question with that ID."""
    exam = _exam(exam_id)
    ensure_unlocked(exam)
    upload, data = _upload("file", MAX_UPLOAD_BYTES)
    checked = question_bank.preview(exam, question_bank.read_questions(upload.filename, data))
    preview = {"summary": question_bank.summary(checked),
               "rows": [r.to_dict() for r in checked.rows]}
    if request.form.get("confirm") != "1":
        return jsonify(preview)
    done = question_bank.import_rows(exam, checked,
                                     skip_duplicates=request.form.get("skip_duplicates") != "0")
    _still_ready(exam)
    db.session.commit()
    db.session.refresh(exam)
    return jsonify({"imported": done, "exam": exam_dict(exam, _origin(), with_questions=True)})


# --------------------------------------------------------------------------- candidate list

def _entries(exam: Exam) -> list[dict]:
    return [candidate_list.entry_dict(e)
            for e in sorted(exam.roster_entries, key=lambda e: e.candidate_key)]


@bp.get("/api/exams/<int:exam_id>/candidates")
@login_required
def api_candidates(exam_id: int):
    return jsonify({"candidates": _entries(_exam(exam_id))})


@bp.post("/api/exams/<int:exam_id>/candidates")
@login_required
def api_upload_candidates(exam_id: int):
    """multipart/form-data: file (.csv or .xlsx: candidate_id, name, email, track). Without
    confirm=1 it only previews; with it, it adds and updates the listed candidates."""
    exam = _exam(exam_id)
    upload, data = _upload("file", MAX_UPLOAD_BYTES)
    rows = candidate_list.preview(exam, candidate_list.read_rows(upload.filename, data))
    preview = {"summary": candidate_list.summary(rows), "rows": [r.to_dict() for r in rows]}
    if request.form.get("confirm") != "1":
        return jsonify(preview)
    done = candidate_list.save_rows(exam, rows)
    _still_ready(exam)
    db.session.commit()
    return jsonify({"saved": done, "candidates": _entries(exam),
                    "exam": exam_dict(exam, _origin(), with_questions=True)})


@bp.delete("/api/exams/<int:exam_id>/candidates/<int:entry_id>")
@login_required
def api_delete_candidate(exam_id: int, entry_id: int):
    exam = _exam(exam_id)
    entry = next((e for e in exam.roster_entries if e.id == entry_id), None)
    if entry is None:
        abort(404)
    exam.roster_entries.remove(entry)
    _still_ready(exam)
    db.session.commit()
    return jsonify({"candidates": _entries(exam),
                    "exam": exam_dict(exam, _origin(), with_questions=True)})


@bp.delete("/api/exams/<int:exam_id>/candidates")
@login_required
def api_clear_candidates(exam_id: int):
    exam = _exam(exam_id)
    exam.roster_entries.clear()
    _still_ready(exam)
    db.session.commit()
    return jsonify({"candidates": [], "exam": exam_dict(exam, _origin(), with_questions=True)})


# --------------------------------------------------------------------------- text version

@bp.get("/api/exams/<int:exam_id>/text-version")
@login_required
def api_text_versions(exam_id: int):
    return jsonify({"candidates": text_version.listed(_exam(exam_id))})


@bp.post("/api/exams/<int:exam_id>/text-version")
@login_required
def api_set_text_version(exam_id: int):
    """{"candidate_id", "on"}: who gets this drive's questions as normal text, for a screen
    reader. The ID needn't be on the candidate list, or have checked in yet."""
    exam = _exam(exam_id)
    data = _body()
    if not isinstance(data.get("on"), bool):
        raise ExamError("Must be true or false.", "on")
    live = text_version.set_for(exam, data.get("candidate_id"), data["on"], current_user.email)
    db.session.commit()
    if live is not None:
        notify_admins(live)
    return jsonify({"candidates": text_version.listed(exam)})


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
