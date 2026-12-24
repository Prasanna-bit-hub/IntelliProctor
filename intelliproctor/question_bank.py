"""A drive's question bank in and out of spreadsheets, and question images.

Import reads a CSV (UTF-8) or XLSX file with one question per row, in one of two layouts:

* The template, ``docs/question-template.csv``: track, section, type, question,
  option_a ... option_f, correct, marks, negative_marks, difficulty, tags, explanation,
  partial_marks, topic, external_id, source (the last four are optional).
* A question bank file: ID, Track, Topic, Difficulty, Question, Option A-D, Correct Option,
  Correct Answer, Explanation, Source. Track names are mapped onto the standard ones
  (“Technical Test” is Technical (General)), questions go in the track's own section, and a
  row whose Correct Option letter doesn't hold its Correct Answer is rejected.

Every row is checked first, and the admin sees a preview: each row's problems, and rows
whose question repeats another row or a question already in the bank (compared after
normalising case, spacing and Unicode). Nothing is saved while any row has a problem;
duplicates can be skipped. An unknown track is a problem; an unknown section of a known
track is created.

A row with an ID (``external_id``) updates the drive's question with that ID instead of
adding another. The questions of the sections a file fills that have an ID the file no
longer has are marked inactive, not deleted: they stop being drawn, and a later file with
their ID brings them back. Placeholders in those sections are removed. Export writes the
bank's active questions back in the template's columns, so it round-trips.
"""

from __future__ import annotations

import csv
import io
import re
import unicodedata
import uuid
from collections import Counter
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
    active_questions,
    find_section,
    find_track,
    is_active,
    is_placeholder,
    pool_sections,
    renumber_questions,
)
from .validation import ExamError

OPTION_COLUMNS = [f"option_{letter.lower()}" for letter in LETTERS]
COLUMNS = ["track", "section", "type", "question", *OPTION_COLUMNS,
           "correct", "marks", "negative_marks", "difficulty", "tags", "explanation",
           "partial_marks", "topic", "external_id", "source"]
REQUIRED_COLUMNS = ("track", "section", "question", "option_a", "option_b", "correct")
# A question bank file. Section, marks and negative marks may be added; the rest is as given.
BANK_COLUMNS = ["id", "track", "section", "topic", "difficulty", "question", *OPTION_COLUMNS,
                "correct_option", "correct_answer", "marks", "negative_marks", "explanation",
                "source"]
BANK_REQUIRED = ("id", "track", "question", "option_a", "option_b", "correct_option",
                 "correct_answer")
# A bank file's track names that differ from the standard tracks' (tracks.DEFAULT_TRACKS).
TRACK_ALIASES = {"technical test": "Technical (General)", "aptitude test": "Aptitude",
                 "full stack developer": "Full-Stack Developer"}
EXTERNAL_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,31}$")
MAX_ROWS = 5000
MAX_IMAGE_BYTES = 2_000_000
MAX_IMAGE_SIDE = 1600
FORMULA_START = ("=", "+", "-", "@")
YES = {"yes", "y", "true", "1"}
NO = {"no", "n", "false", "0", ""}
# What a row's question changes, compared with the question already there.
COMPARED = ("text", "kind", "options", "correct_index", "correct_options", "partial_marks",
            "marks", "negative_marks", "difficulty", "tags", "explanation", "topic", "source")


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


@dataclass
class QuestionFile:
    """The rows of an uploaded file, in the template's columns whichever layout it used."""
    format: str  # "template" or "bank"
    rows: list[tuple[int, dict]]  # (row number as the spreadsheet shows it, {column: text})
    columns: frozenset[str]  # the template columns the file gave


def read_questions(filename: str, data: bytes) -> QuestionFile:
    table = read_table(filename, data, MAX_ROWS)
    headers = [header_name(h) for h in table[0]]
    bank = "correct_option" in headers and "correct" not in headers
    known, required = (BANK_COLUMNS, BANK_REQUIRED) if bank else (COLUMNS, REQUIRED_COLUMNS)
    missing = [c for c in required if c not in headers]
    if missing:
        layout = "a question bank file" if bank else "the template"
        raise ImportFileError(f"The first row must name the columns, as in {layout}. "
                              f"Missing: {', '.join(missing)}.")
    rows = []
    for number, values in enumerate(table[1:], start=2):
        row = {h: cell_text(v) for h, v in zip(headers, values, strict=False) if h in known}
        if any(row.values()):
            rows.append((number, bank_row(row) if bank else row))
    if not rows:
        raise ImportFileError("The file has no questions under its header row.")
    if len(rows) > MAX_ROWS:
        raise ImportFileError(f"Import at most {MAX_ROWS} questions at a time.")
    given = set(headers) & set(known)
    if bank:
        given = {"track", "section", "question", "correct", "difficulty", "explanation",
                 "topic", "external_id", "source", *(given & {*OPTION_COLUMNS, "marks",
                                                             "negative_marks"})}
    return QuestionFile("bank" if bank else "template", rows, frozenset(given))


def read_rows(filename: str, data: bytes) -> list[tuple[int, dict]]:
    return read_questions(filename, data).rows


def bank_row(row: dict) -> dict:
    """A question bank file's row in the template's columns. ``correct_answer`` is kept to
    check against the option its letter names."""
    track = row.get("track", "")
    out = {key: row.get(key, "") for key in OPTION_COLUMNS}
    out.update({
        "track": TRACK_ALIASES.get(track.casefold(), track),
        "section": row.get("section", ""),
        "type": "single",
        "question": row.get("question", ""),
        "correct": row.get("correct_option", ""),
        "marks": row.get("marks", ""),
        "negative_marks": row.get("negative_marks", ""),
        "difficulty": row.get("difficulty", ""),
        "explanation": row.get("explanation", ""),
        "topic": row.get("topic", ""),
        "external_id": row.get("id", ""),
        "source": row.get("source", ""),
        "correct_answer": row.get("correct_answer", ""),
    })
    return out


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
    fields = validate_question({
        "text": row.get("question", ""),
        "kind": kind,
        "options": [{"text": t, "correct": i in correct} for i, t in enumerate(texts)],
        "marks": row.get("marks") or "1",
        "negative_marks": row.get("negative_marks") or "0",
        "partial_marks": partial in YES,
        "difficulty": (row.get("difficulty") or "").lower() or None,
        "tags": row.get("tags", ""),
        "explanation": row.get("explanation") or None,
        "topic": row.get("topic") or None,
        "source": row.get("source") or None,
    })
    answer = row.get("correct_answer")
    if answer is not None:
        _check_answer(fields, answer)
    return fields


def _check_answer(fields: dict, answer: str) -> None:
    """A bank file names the right option twice: by letter and by its text. They must agree."""
    letter = LETTERS[fields["correct_index"]]
    option = fields["options"][fields["correct_index"]]
    if not answer.strip():
        raise ExamError("Give the Correct Answer: the text of the right option.",
                        "correct_answer")
    if normalise(option) != normalise(answer):
        raise ExamError(f"Correct Option {letter} is “{_short(option)}”, but Correct Answer is "
                        f"“{_short(answer)}”.", "correct_answer")


def _short(text: str, n: int = 60) -> str:
    return text if len(text) <= n else text[: n - 1] + "…"


def default_section(track: Track) -> Section | None:
    """Where a bank file's questions for ``track`` go: its section of the same name, or
    else its first section with questions of its own."""
    own = [s for s in track.sections if s.shares_section_id is None]
    named = next((s for s in own if s.name.casefold() == track.name.casefold()), None)
    return named or (own[0] if own else None)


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
    external_id: str | None = None
    existing: Question | None = None  # the question with this ID, which the row updates
    changed: bool = True

    @property
    def action(self) -> str:
        """What saving the row does: new, update, unchanged or reactivate."""
        if self.existing is None:
            return "new"
        if not is_active(self.existing):
            return "reactivate"
        return "update" if self.changed else "unchanged"

    def to_dict(self) -> dict:
        text = self.question if len(self.question) <= 140 else self.question[:137] + "…"
        return {"row": self.row, "track": self.track, "section": self.section,
                "question": text, "kind": self.kind, "errors": self.errors,
                "duplicate": self.duplicate, "new_section": self.new_section,
                "external_id": self.external_id, "action": self.action,
                "topic": (self.fields or {}).get("topic"),
                "difficulty": (self.fields or {}).get("difficulty")}


@dataclass
class Preview:
    format: str
    rows: list[PreviewRow]
    columns: frozenset[str]
    deactivate: list[Question]  # active questions with an ID the file no longer has
    placeholders: list[Question]  # removed from the sections the file fills


def preview(exam: Exam, rows: list[tuple[int, dict]] | QuestionFile) -> Preview:
    upload = rows if isinstance(rows, QuestionFile) else QuestionFile(
        "template", rows, frozenset(COLUMNS))
    bank_format = upload.format == "bank"
    existing = {q.external_id: q for q in exam.questions if q.external_id}
    file_ids = {r.get("external_id") for _, r in upload.rows if r.get("external_id")}
    # Text already in the bank. A row with an ID is only compared with its own section,
    # leaving out the questions this file updates: the same question in another track's
    # pool is a deliberate share.
    bank = {}
    by_pool: dict[int, dict[str, str]] = {}
    for pool in pool_sections(exam):
        for q in pool.questions:
            key, where = normalise(q.text), (pool.track.name, pool.name)
            bank.setdefault(key, where)
            if q.external_id not in file_ids:
                by_pool.setdefault(id(pool), {}).setdefault(key, where)
    seen: dict[str, int] = {}
    ids: dict[str, int] = {}
    new_sections: dict[tuple[int, str], int] = {}
    out = []
    for number, row in upload.rows:
        item = PreviewRow(number, row.get("track", ""), row.get("section", ""),
                          row.get("question", ""), (row.get("type") or "single").lower())
        track = find_track(exam, item.track) if item.track else None
        if not item.track:
            item.errors.append("Name the track.")
        elif track is None:
            item.errors.append(f"This drive has no track called “{item.track}”.")
        if track is not None and not item.section and bank_format:
            section = default_section(track)
            if section is not None:
                item.section = section.name
            elif track.sections:
                item.errors.append(f"Every section of {track.name} uses another section’s "
                                   "questions. Add a section with its own, or name one in a "
                                   "Section column.")
            else:
                item.section = track.name
        if not item.section and not bank_format:
            item.errors.append("Name the section.")
        elif track is not None and item.section:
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
        external_id = row.get("external_id") or None
        if external_id:
            item.external_id = external_id
            if not EXTERNAL_ID.match(external_id):
                item.errors.append("An ID is 1 to 32 letters, digits, dots, dashes or "
                                   "underscores, like TECH-0001.")
            elif external_id in ids:
                item.errors.append(f"ID {external_id} is also on row {ids[external_id]}.")
            else:
                ids[external_id] = number
                item.existing = existing.get(external_id)
        try:
            item.fields = row_question(row)
            item.kind = item.fields["kind"]
        except ExamError as exc:
            item.errors.append(exc.message)
        if item.existing is not None and item.fields is not None:
            item.changed = _changes(item, upload.columns) != {}
        key = normalise(item.question)
        target_pool = item.target[1] if item.target and item.target[1] is not None else None
        if key and key in seen:
            item.duplicate = f"Same question as row {seen[key]}."
        elif key and external_id and target_pool is not None \
                and key in by_pool.get(id(target_pool), {}):
            item.duplicate = "Already in the bank, in {} › {}.".format(
                *by_pool[id(target_pool)][key])
        elif key and not external_id and key in bank:
            item.duplicate = "Already in the bank, in {} › {}.".format(*bank[key])
        if key:
            seen.setdefault(key, number)
        out.append(item)

    # The sections the file brings real questions to lose their placeholders. Those it fills
    # with rows that have an ID: their questions with an ID the file no longer has are the
    # ones marked inactive.
    filled = {id(r.target[1]): r.target[1] for r in out
              if r.target and r.target[1] is not None and not r.errors and not r.duplicate
              and PLACEHOLDER_MARK not in r.question}
    by_id = {id(r.target[1]) for r in out
             if r.external_id and r.target and r.target[1] is not None and not r.errors}
    keep = {r.external_id for r in out if r.external_id}
    updated = {id(r.existing) for r in out if r.existing is not None}
    deactivate = [q for q in exam.questions
                  if q.external_id and is_active(q) and q.external_id not in keep
                  and id(q.section) in by_id]
    placeholders = [q for s in filled.values() for q in s.questions
                    if is_placeholder(q) and id(q) not in updated]
    return Preview(upload.format, out, upload.columns, deactivate, placeholders)


def _changes(item: PreviewRow, columns: frozenset[str]) -> dict:
    """The fields the row would change on its existing question. A column the file doesn't
    have (a bank file has no tags) leaves the question's value as it is."""
    q = item.existing
    fields = {k: v for k, v in item.fields.items() if k in _updated_fields(columns)}
    out = {k: v for k, v in fields.items() if k in COMPARED and _value(getattr(q, k)) != _value(v)}
    if item.target and item.target[1] is not None and q.section is not item.target[1]:
        out["section"] = item.target[1]
    return out


def _updated_fields(columns: frozenset[str]) -> set[str]:
    fields = {"text", "kind", "options", "correct_index", "correct_options", "partial_marks"}
    for column, names in (("marks", {"marks"}), ("negative_marks", {"negative_marks"}),
                          ("difficulty", {"difficulty"}), ("tags", {"tags"}),
                          ("explanation", {"explanation"}), ("topic", {"topic"}),
                          ("source", {"source"})):
        if column in columns:
            fields |= names
    return fields


def _value(value):
    if isinstance(value, Decimal):
        return value.normalize()
    if isinstance(value, list):
        return [int(v) if isinstance(v, int) else v for v in value]
    return value


def summary(result: Preview | list[PreviewRow]) -> dict:
    rows = result.rows if isinstance(result, Preview) else result
    errors = [r for r in rows if r.errors]
    duplicates = [r for r in rows if r.duplicate and not r.errors]
    actions = Counter(r.action for r in rows if not r.errors and not r.duplicate)
    out = {"rows": len(rows), "errors": len(errors), "duplicates": len(duplicates),
           "ready": len(rows) - len(errors),
           "new": actions["new"], "updated": actions["update"],
           "unchanged": actions["unchanged"], "reactivated": actions["reactivate"],
           "new_sections": sorted({f"{r.target[0].name} › {r.section}" for r in rows
                                   if r.new_section and r.target and not r.errors})}
    if isinstance(result, Preview):
        out.update({"format": result.format, "deactivate": len(result.deactivate),
                    "placeholders": len(result.placeholders)})
    return out


def import_rows(exam: Exam, result: Preview | list[PreviewRow],
                skip_duplicates: bool = True) -> dict:
    """Save the previewed rows. Refused while any row has a problem."""
    if not isinstance(result, Preview):
        result = Preview("template", result, frozenset(COLUMNS), [], [])
    rows = result.rows
    if any(r.errors for r in rows):
        raise ExamError("Fix the rows with problems, then import again.", "file", 409,
                        "rows_invalid")
    for q in result.placeholders:
        section = q.section
        section.questions.remove(q)
        exam.questions.remove(q)
        renumber_questions(section)
    created: dict[tuple[int, str], Section] = {}
    counts = Counter()
    for item in rows:
        if item.duplicate and skip_duplicates:
            counts["skipped"] += 1
            continue
        track, section = item.target
        if section is None:
            key = (track.id, item.section.casefold())
            section = created.get(key)
            if section is None:
                section = Section(name=item.section, position=len(track.sections))
                track.sections.append(section)
                created[key] = section
        if item.existing is None:
            db.session.add(Question(exam=exam, section=section, position=len(section.questions),
                                    external_id=item.external_id, **item.fields))
            counts["created"] += 1
            continue
        q, action = item.existing, item.action
        for key, value in _changes(item, result.columns).items():
            if key != "section":
                setattr(q, key, value)
        if q.section is not section:
            old = q.section
            if old is not None:
                old.questions.remove(q)
                renumber_questions(old)
            q.section = section
            q.position = len(section.questions) - 1
        q.active = True
        counts[{"reactivate": "reactivated", "update": "updated",
                "unchanged": "unchanged"}[action]] += 1
    for q in result.deactivate:
        q.active = False
    db.session.flush()
    return {"imported": counts["created"] + counts["updated"] + counts["reactivated"]
            + counts["unchanged"],
            "created": counts["created"], "updated": counts["updated"],
            "reactivated": counts["reactivated"], "unchanged": counts["unchanged"],
            "deactivated": len(result.deactivate),
            "placeholders_removed": len(result.placeholders),
            "skipped": counts["skipped"],
            "created_sections": [f"{s.track.name} › {s.name}" for s in created.values()]}


# --------------------------------------------------------------------------- export

# The template's example rows only show the format. They start with the placeholder mark,
# so a drive that imports them as they are can't open until they're replaced.
TEMPLATE_ROWS = [
    ["Frontend Developer", "Frontend Developer", "single",
     f"{PLACEHOLDER_MARK} Your question. One option is correct.",
     "First option", "Second option", "Third option", "Fourth option", "", "",
     "B", "1", "0", "easy", "html, css", "Only admins see this.", "", "CSS", "", ""],
    ["Frontend Developer", "Frontend Developer", "multi",
     f"{PLACEHOLDER_MARK} A question with code. Put code between two lines of three "
     "backticks:\n```\nyour code here\n```\nSeveral options can be correct.",
     "First option", "Second option", "Third option", "Fourth option", "Fifth option", "",
     "A,C", "2", "0.5", "medium", "javascript", "", "yes", "JavaScript", "", ""],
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
    """The active questions, in the template's columns (an import of it updates by ID)."""
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(COLUMNS)
    for pool in pool_sections(exam):
        track: Track = pool.track
        for q in active_questions(pool):
            options = list(q.options) + [""] * (MAX_OPTIONS - len(q.options))
            writer.writerow([_export_cell(v) for v in [
                track.name, pool.name, q.kind, q.text, *options,
                ",".join(LETTERS[i] for i in sorted(q.correct_set)),
                _number(q.marks), _number(q.negative_marks), q.difficulty or "",
                ", ".join(q.tags or []), q.explanation or "",
                ("yes" if q.partial_marks else "no") if q.kind == "multi" else "",
                q.topic or "", q.external_id or "", q.source or "",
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
