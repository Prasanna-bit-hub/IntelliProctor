"""A drive's question bank in and out of spreadsheets, and question images.

Import reads a CSV (UTF-8) or XLSX file with one question per row, in the columns of
``docs/question-template.csv``:

    track, section, type, question, option_a ... option_f, correct, marks, negative_marks,
    difficulty, tags, explanation[, partial_marks]

Every row is checked first, and the admin sees a preview: each row's problems, and rows
whose question repeats another row or a question already in the bank (compared after
normalising case, spacing and Unicode). Nothing is saved while any row has a problem;
duplicates can be skipped. An unknown track is a problem; an unknown section of a known
track is created. Export writes the bank back in the same columns, so it round-trips.
"""

from __future__ import annotations

import csv
import io
import re
import unicodedata
import uuid
from dataclasses import dataclass, field
from decimal import Decimal

from flask import current_app
from PIL import Image, UnidentifiedImageError

from .exams import LETTERS, MAX_OPTIONS, validate_question
from .extensions import db
from .models import Exam, Question, Section, Track
from .storage import question_image_key
from .tracks import (
    MAX_SECTIONS,
    PLACEHOLDER_MARK,
    find_section,
    find_track,
    pool_sections,
)
from .validation import ExamError

COLUMNS = ["track", "section", "type", "question",
           *[f"option_{letter.lower()}" for letter in LETTERS],
           "correct", "marks", "negative_marks", "difficulty", "tags", "explanation",
           "partial_marks"]
REQUIRED_COLUMNS = ("track", "section", "question", "option_a", "option_b", "correct")
MAX_ROWS = 2000
MAX_IMAGE_BYTES = 2_000_000
MAX_IMAGE_SIDE = 1600
FORMULA_START = ("=", "+", "-", "@")
YES = {"yes", "y", "true", "1"}
NO = {"no", "n", "false", "0", ""}


class ImportFileError(ExamError):
    def __init__(self, message: str):
        super().__init__(message, "file", 400, "invalid_file")


# --------------------------------------------------------------------------- reading files

def header_name(value) -> str:
    """'Type (single|multi)' -> 'type', 'Option A' -> 'option_a'."""
    text = re.sub(r"\(.*?\)", "", str(value or "")).strip().lower()
    return re.sub(r"[\s-]+", "_", text).strip("_")


def cell_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value).replace("\r\n", "\n").replace("\r", "\n").strip()
    # Undo the apostrophe export adds before what a spreadsheet would run as a formula.
    if text.startswith("'") and text[1:2] in FORMULA_START:
        text = text[1:]
    return text


def read_table(filename: str, data: bytes, max_rows: int) -> list[list]:
    """The cells of a .csv or of the first sheet of an .xlsx, header row first."""
    name = (filename or "").lower()
    if name.endswith(".xlsx"):
        table = _xlsx_rows(data, max_rows)
    elif name.endswith((".csv", ".txt")):
        table = _csv_rows(data)
    else:
        raise ImportFileError("Upload a .csv or .xlsx file.")
    if not table:
        raise ImportFileError("The file is empty.")
    return table


def read_rows(filename: str, data: bytes) -> list[tuple[int, dict]]:
    """[(row number as the spreadsheet shows it, {column: text})], blank rows left out."""
    table = read_table(filename, data, MAX_ROWS)
    headers = [header_name(h) for h in table[0]]
    missing = [c for c in REQUIRED_COLUMNS if c not in headers]
    if missing:
        raise ImportFileError("The first row must name the columns, as in the template. "
                              f"Missing: {', '.join(missing)}.")
    rows = []
    for number, values in enumerate(table[1:], start=2):
        row = {h: cell_text(v) for h, v in zip(headers, values, strict=False) if h in COLUMNS}
        if any(row.values()):
            rows.append((number, row))
    if not rows:
        raise ImportFileError("The file has no questions under its header row.")
    if len(rows) > MAX_ROWS:
        raise ImportFileError(f"Import at most {MAX_ROWS} questions at a time.")
    return rows


def _csv_rows(data: bytes) -> list[list[str]]:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ImportFileError("Save the file as “CSV UTF-8” and upload it again.") from None
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    try:
        return [row for row in csv.reader(io.StringIO(text), dialect)]
    except csv.Error as exc:
        raise ImportFileError(f"This CSV can’t be read: {exc}.") from None


def _xlsx_rows(data: bytes, max_rows: int) -> list[list]:
    from openpyxl import load_workbook

    try:
        book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except Exception:  # openpyxl raises many kinds for a file that isn't a workbook
        raise ImportFileError("This file isn’t a readable .xlsx workbook.") from None
    try:
        sheet = book.worksheets[0]
        rows = []
        for values in sheet.iter_rows(values_only=True):
            rows.append(list(values))
            if len(rows) > max_rows + 1:
                break
        return rows
    finally:
        book.close()


# --------------------------------------------------------------------------- checking rows

def normalise(text: str) -> str:
    """The form questions are compared in to find duplicates."""
    return " ".join(unicodedata.normalize("NFKC", text or "").casefold().split())


def _correct_letters(value: str, option_count: int) -> list[int]:
    letters = [c for c in re.split(r"[\s,;/]+", value.upper()) if c]
    if len(letters) == 1 and len(letters[0]) > 1 and letters[0].isalpha():
        letters = list(letters[0])  # "AC"
    picked = []
    for letter in letters:
        if len(letter) != 1 or letter not in LETTERS:
            raise ExamError(f"“{letter}” isn’t an option letter. Use A to F, like A or A,C.",
                            "correct")
        index = LETTERS.index(letter)
        if index >= option_count:
            raise ExamError(f"The correct answer {letter} has no option text.", "correct")
        if index not in picked:
            picked.append(index)
    if not picked:
        raise ExamError("Give the correct answer as a letter, like A or A,C.", "correct")
    return picked


def row_question(row: dict) -> dict:
    """Turn a spreadsheet row into a validated question (exams.validate_question)."""
    texts = [row.get(f"option_{letter.lower()}", "") for letter in LETTERS[:MAX_OPTIONS]]
    while texts and not texts[-1]:
        texts.pop()
    gap = next((LETTERS[i] for i, t in enumerate(texts) if not t), None)
    if gap:
        raise ExamError(f"Option {gap} is empty, but a later option isn’t.", "options")
    kind = (row.get("type") or "single").lower()
    if kind in ("multiple", "multi-answer", "multi_answer"):
        kind = "multi"
    correct = _correct_letters(row.get("correct", ""), len(texts))
    partial = (row.get("partial_marks") or "").lower()
    if partial not in YES | NO:
        raise ExamError("partial_marks is yes or no.", "partial_marks")
    return validate_question({
        "text": row.get("question", ""),
        "kind": kind,
        "options": [{"text": t, "correct": i in correct} for i, t in enumerate(texts)],
        "marks": row.get("marks") or "1",
        "negative_marks": row.get("negative_marks") or "0",
        "partial_marks": partial in YES,
        "difficulty": (row.get("difficulty") or "").lower() or None,
        "tags": row.get("tags", ""),
        "explanation": row.get("explanation") or None,
    })


@dataclass
class PreviewRow:
    row: int
    track: str
    section: str
    question: str
    kind: str = "single"
    errors: list[str] = field(default_factory=list)
    duplicate: str | None = None
    new_section: bool = False
    fields: dict | None = None
    target: tuple | None = None  # (track, section or None) when the row is valid

    def to_dict(self) -> dict:
        text = self.question if len(self.question) <= 140 else self.question[:137] + "…"
        return {"row": self.row, "track": self.track, "section": self.section,
                "question": text, "kind": self.kind, "errors": self.errors,
                "duplicate": self.duplicate, "new_section": self.new_section}


def preview(exam: Exam, rows: list[tuple[int, dict]]) -> list[PreviewRow]:
    bank = {normalise(q.text): (pool.track.name, pool.name)
            for pool in pool_sections(exam) for q in pool.questions}
    seen: dict[str, int] = {}
    new_sections: dict[tuple[int, str], int] = {}
    out = []
    for number, row in rows:
        item = PreviewRow(number, row.get("track", ""), row.get("section", ""),
                          row.get("question", ""), (row.get("type") or "single").lower())
        track = find_track(exam, item.track) if item.track else None
        if not item.track:
            item.errors.append("Name the track.")
        elif track is None:
            item.errors.append(f"This drive has no track called “{item.track}”.")
        if not item.section:
            item.errors.append("Name the section.")
        elif track is not None:
            section = find_section(track, item.section)
            if section is None:
                item.new_section = True
                key = (track.id, item.section.casefold())
                new_sections.setdefault(key, number)
                if len(track.sections) + len({k for k in new_sections if k[0] == track.id}) \
                        > MAX_SECTIONS:
                    item.errors.append(f"A track can have at most {MAX_SECTIONS} sections.")
            elif section.shares_section_id is not None:
                item.errors.append(f"{track.name} › {section.name} uses another section’s "
                                   "questions; import them into that section.")
            item.target = (track, section)
        try:
            item.fields = row_question(row)
            item.kind = item.fields["kind"]
        except ExamError as exc:
            item.errors.append(exc.message)
        key = normalise(item.question)
        if key and key in seen:
            item.duplicate = f"Same question as row {seen[key]}."
        elif key and key in bank:
            item.duplicate = "Already in the bank, in {} › {}.".format(*bank[key])
        if key:
            seen.setdefault(key, number)
        out.append(item)
    return out


def summary(rows: list[PreviewRow]) -> dict:
    errors = [r for r in rows if r.errors]
    duplicates = [r for r in rows if r.duplicate and not r.errors]
    return {"rows": len(rows), "errors": len(errors), "duplicates": len(duplicates),
            "ready": len(rows) - len(errors),
            "new_sections": sorted({f"{r.target[0].name} › {r.section}" for r in rows
                                    if r.new_section and r.target and not r.errors})}


def import_rows(exam: Exam, rows: list[PreviewRow], skip_duplicates: bool = True) -> dict:
    """Save the previewed rows. Refused while any row has a problem."""
    if any(r.errors for r in rows):
        raise ExamError("Fix the rows with problems, then import again.", "file", 409,
                        "rows_invalid")
    created: dict[tuple[int, str], Section] = {}
    imported = skipped = 0
    for item in rows:
        if item.duplicate and skip_duplicates:
            skipped += 1
            continue
        track, section = item.target
        if section is None:
            key = (track.id, item.section.casefold())
            section = created.get(key)
            if section is None:
                section = Section(name=item.section, position=len(track.sections))
                track.sections.append(section)
                created[key] = section
        db.session.add(Question(exam=exam, section=section, position=len(section.questions),
                                **item.fields))
        imported += 1
    db.session.flush()
    return {"imported": imported, "skipped": skipped,
            "created_sections": [f"{s.track.name} › {s.name}" for s in created.values()]}


# --------------------------------------------------------------------------- export

# The template's example rows only show the format. They start with the placeholder mark,
# so a drive that imports them as they are can't open until they're replaced.
TEMPLATE_ROWS = [
    ["Frontend Developer", "Frontend Developer", "single",
     f"{PLACEHOLDER_MARK} Your question. One option is correct.",
     "First option", "Second option", "Third option", "Fourth option", "", "",
     "B", "1", "0", "easy", "html, css", "Only admins see this.", ""],
    ["Frontend Developer", "Frontend Developer", "multi",
     f"{PLACEHOLDER_MARK} A question with code. Put code between two lines of three "
     "backticks:\n```\nyour code here\n```\nSeveral options can be correct.",
     "First option", "Second option", "Third option", "Fourth option", "Fifth option", "",
     "A,C", "2", "0.5", "medium", "javascript", "", "yes"],
]


def template_csv() -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(COLUMNS)
    writer.writerows(TEMPLATE_ROWS)
    return out.getvalue()


def _export_cell(value: str) -> str:
    return f"'{value}" if value.startswith(FORMULA_START) else value


def export_csv(exam: Exam) -> str:
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(COLUMNS)
    for pool in pool_sections(exam):
        track: Track = pool.track
        for q in pool.questions:
            options = list(q.options) + [""] * (MAX_OPTIONS - len(q.options))
            writer.writerow([_export_cell(v) for v in [
                track.name, pool.name, q.kind, q.text, *options,
                ",".join(LETTERS[i] for i in sorted(q.correct_set)),
                _number(q.marks), _number(q.negative_marks), q.difficulty or "",
                ", ".join(q.tags or []), q.explanation or "",
                ("yes" if q.partial_marks else "no") if q.kind == "multi" else "",
            ]])
    return out.getvalue()


def _number(value) -> str:
    text = f"{Decimal(str(value)):f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


# --------------------------------------------------------------------------- images

def clean_question_image(data: bytes) -> bytes:
    """Accept a JPEG, PNG or WebP, and keep a re-encoded JPEG (no metadata, at most
    1600 px on its longer side)."""
    if not data:
        raise ExamError("Choose an image.", "image")
    if len(data) > MAX_IMAGE_BYTES:
        raise ExamError("Use an image under 2 MB.", "image", 413)
    try:
        with Image.open(io.BytesIO(data)) as probe:
            if probe.format not in ("JPEG", "PNG", "WEBP"):
                raise ExamError("Use a JPEG, PNG or WebP image.", "image", 415)
            probe.verify()
        with Image.open(io.BytesIO(data)) as img:
            if img.width < 16 or img.height < 16 or img.width * img.height > 6000 * 6000:
                raise ExamError("That image is too small or too large.", "image")
            if img.mode in ("RGBA", "LA", "P"):
                img = img.convert("RGBA")
                flat = Image.new("RGB", img.size, (255, 255, 255))  # diagrams on white
                flat.paste(img, mask=img.getchannel("A"))
                img = flat
            else:
                img = img.convert("RGB")
            img.thumbnail((MAX_IMAGE_SIDE, MAX_IMAGE_SIDE))
            out = io.BytesIO()
            img.save(out, "JPEG", quality=85, optimize=True)
            return out.getvalue()
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise ExamError("That file isn’t an image that can be used.", "image") from None


def set_question_image(question: Question, data: bytes) -> list[str]:
    """Store the image under a new key; returns the old key(s) to delete after commit."""
    key = question_image_key(str(uuid.uuid4()))
    current_app.extensions["snapshot_storage"].save(key, data)
    old = [question.image] if question.image else []
    question.image = key
    return old


def question_image_keys(questions) -> list[str]:
    return [q.image for q in questions if q.image]
