"""Admin area for exams and their questions: pages and the JSON API behind them.

Every route requires an admin. Writes are CSRF-protected (X-CSRFToken header). Questions
can't change once a candidate has checked in, so a finished paper always means the same
thing; "Duplicate" gives an editable copy.
"""

from __future__ import annotations

from datetime import UTC, datetime

from flask import Blueprint, Response, abort, current_app, jsonify, render_template, request
from flask_login import login_required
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
    renumber,
    validate_question,
)
from .export import results_csv
from .extensions import db
from .models import Exam, Question
from .report import resolve_tz

bp = Blueprint("exam_admin", __name__, url_prefix="/admin")


def _origin() -> str:
    return current_app.config["APP_ORIGIN"] or request.host_url.rstrip("/")


def _exam(exam_id: int) -> Exam:
    exam = db.session.get(Exam, exam_id)
    if exam is None:
        abort(404)
    return exam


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


# --------------------------------------------------------------------------- exams

@bp.get("/api/exams")
@login_required
def api_exams():
    exams = db.session.scalars(select(Exam).order_by(Exam.active.desc(), Exam.code)).all()
    return jsonify({"exams": [exam_dict(e, _origin()) for e in exams]})


@bp.post("/api/exams")
@login_required
def api_create_exam():
    exam = new_exam()
    apply_exam_fields(exam, _body())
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
        raise ExamError("Candidates have taken this exam, so it can't be deleted. Close it "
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


# --------------------------------------------------------------------------- questions

@bp.post("/api/exams/<int:exam_id>/questions")
@login_required
def api_add_question(exam_id: int):
    exam = _exam(exam_id)
    ensure_unlocked(exam)
    fields = validate_question(_body())
    exam.questions.append(Question(position=len(exam.questions), **fields))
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
    db.session.commit()
    return _detail(exam)


@bp.delete("/api/exams/<int:exam_id>/questions/<question_id>")
@login_required
def api_delete_question(exam_id: int, question_id: str):
    exam = _exam(exam_id)
    question = _question(exam, question_id)
    ensure_unlocked(exam)
    exam.questions.remove(question)
    renumber(exam)
    if not exam.questions:
        exam.active = False  # nothing left to sit
    db.session.commit()
    return _detail(exam)


@bp.put("/api/exams/<int:exam_id>/questions/order")
@login_required
def api_reorder_questions(exam_id: int):
    exam = _exam(exam_id)
    ensure_unlocked(exam)
    ids = _body().get("ids")
    current = {q.id: q for q in exam.questions}
    if not isinstance(ids, list) or sorted(map(str, ids)) != sorted(current):
        raise ExamError("Send every question id of this exam, once each, in the new order.",
                        "ids")
    for position, question_id in enumerate(ids):
        current[question_id].position = position
    db.session.commit()
    db.session.refresh(exam)
    return _detail(exam)
