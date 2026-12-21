"""A drive's candidate list: who is expected, the address their result goes to, and, in
``assigned`` drives, their track.

The admin uploads a CSV with the columns ``candidate_id, name, email, track``. As with
questions, every row is checked and previewed before anything is saved. Saving adds new
candidates and updates the ones already listed (matched by candidate ID, ignoring case and
spaces); nobody is removed unless the admin removes them.

* In ``assigned`` drives only listed candidates can check in, and each sits their track.
* In ``candidate_picks`` drives anyone with the code can check in, listed or not.
* Either way a listed email is the one results go to, and the candidate can't change it.
  The name is always the one typed at check-in; the list's is for the admin's reference.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from flask_login import current_user

from .extensions import db
from .models import Exam, RosterEntry, candidate_key, utcnow
from .question_bank import ImportFileError, cell_text, header_name, read_table
from .tracks import find_track
from .validation import ExamError, clean_email

COLUMNS = ("candidate_id", "name", "email", "track")
MAX_ROWS = 5000
ALIASES = {"id": "candidate_id", "candidate": "candidate_id", "roll_no": "candidate_id",
           "roll_number": "candidate_id", "full_name": "name", "candidate_name": "name",
           "e_mail": "email", "email_address": "email", "role": "track"}


def read_rows(filename: str, data: bytes) -> list[tuple[int, dict]]:
    table = read_table(filename, data, MAX_ROWS)
    headers = [ALIASES.get(h, h) for h in (header_name(v) for v in table[0])]
    if "candidate_id" not in headers:
        raise ImportFileError("The first row must name the columns: candidate_id, name, email, "
                              "track.")
    rows = []
    for number, values in enumerate(table[1:], start=2):
        row = {h: cell_text(v) for h, v in zip(headers, values, strict=False) if h in COLUMNS}
        if any(row.values()):
            rows.append((number, row))
    if not rows:
        raise ImportFileError("The file has no candidates under its header row.")
    if len(rows) > MAX_ROWS:
        raise ImportFileError(f"Upload at most {MAX_ROWS} candidates at a time.")
    return rows


@dataclass
class ListRow:
    row: int
    candidate_id: str
    name: str
    email: str
    track: str
    errors: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    key: str = ""
    track_id: int | None = None
    clean_email: str | None = None

    def to_dict(self) -> dict:
        return {"row": self.row, "candidate_id": self.candidate_id, "name": self.name,
                "email": self.email, "track": self.track, "errors": self.errors,
                "notes": self.notes}


def preview(exam: Exam, rows: list[tuple[int, dict]]) -> list[ListRow]:
    listed = {e.candidate_key: e for e in exam.roster_entries}
    seen: dict[str, int] = {}
    out = []
    for number, row in rows:
        item = ListRow(number, row.get("candidate_id", ""), row.get("name", ""),
                       row.get("email", ""), row.get("track", ""))
        if not item.candidate_id:
            item.errors.append("Give the candidate ID.")
        elif len(item.candidate_id) > 64:
            item.errors.append("Candidate IDs are at most 64 characters.")
        else:
            item.key = candidate_key(item.candidate_id)
            if item.key in seen:
                item.errors.append(f"Same candidate ID as row {seen[item.key]}.")
            seen.setdefault(item.key, number)
            if item.key in listed:
                item.notes.append("Already listed: this row updates them.")
        if len(item.name) > 120:
            item.errors.append("Names are at most 120 characters.")
        if item.email:
            item.clean_email = clean_email(item.email)
            if item.clean_email is None:
                item.errors.append(f"“{item.email}” isn’t an email address.")
        elif exam.selection_mode == "assigned":
            item.notes.append("No email: they’ll type their own at check-in.")
        if item.track:
            track = find_track(exam, item.track)
            if track is None:
                item.errors.append(f"This drive has no track called “{item.track}”.")
            else:
                item.track_id = track.id
                if not track.enabled:
                    item.notes.append(f"{track.name} is turned off.")
        elif exam.selection_mode == "assigned":
            item.errors.append("Give the track. In this drive each candidate is assigned one.")
        out.append(item)
    return out


def summary(rows: list[ListRow]) -> dict:
    errors = sum(1 for r in rows if r.errors)
    return {"rows": len(rows), "errors": errors, "ready": len(rows) - errors,
            "updates": sum(1 for r in rows if not r.errors and r.key and
                           any(n.startswith("Already listed") for n in r.notes))}


def save_rows(exam: Exam, rows: list[ListRow]) -> dict:
    if any(r.errors for r in rows):
        raise ExamError("Fix the rows with problems, then upload again.", "file", 409,
                        "rows_invalid")
    listed = {e.candidate_key: e for e in exam.roster_entries}
    added = updated = 0
    who = getattr(current_user, "email", None)
    for item in rows:
        entry = listed.get(item.key)
        if entry is None:
            entry = RosterEntry(exam_id=exam.id, candidate_key=item.key)
            db.session.add(entry)
            exam.roster_entries.append(entry)
            listed[item.key] = entry
            added += 1
        else:
            updated += 1
        entry.candidate_id = item.candidate_id
        entry.name = item.name or None
        entry.email = item.clean_email
        entry.track_id = item.track_id
        entry.uploaded_at = utcnow()
        entry.uploaded_by = who
    db.session.flush()
    return {"added": added, "updated": updated}


def entry_dict(entry: RosterEntry) -> dict:
    return {"id": entry.id, "candidate_id": entry.candidate_id, "name": entry.name,
            "email": entry.email, "track_id": entry.track_id,
            "track": entry.track.name if entry.track else None}


def listed(exam: Exam, key: str) -> RosterEntry | None:
    return next((e for e in exam.roster_entries if e.candidate_key == key), None)
