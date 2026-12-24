"""Flask CLI commands: ``flask --app app <command>``."""

from __future__ import annotations

from collections import Counter
from pathlib import Path

import click
from flask import current_app
from flask.cli import with_appcontext
from sqlalchemy import select

from . import question_bank
from .database import prepare_database
from .exams import ExamError, apply_exam_fields, ensure_unlocked, find_exam, new_drive
from .extensions import db
from .models import Admin
from .services import cleanup_snapshots
from .tracks import active_questions, apply_track_fields, track_question_count


def seed_admin(email: str, password: str) -> Admin | None:
    """Create the admin, or reset its password if it no longer matches the env value."""
    email = (email or "").strip().lower()
    if not email or not password:
        return None
    admin = db.session.scalar(select(Admin).where(Admin.email == email))
    if admin is None:
        admin = Admin(email=email)
        admin.set_password(password)
        db.session.add(admin)
    elif not admin.check_password(password):
        admin.set_password(password)
    db.session.commit()
    return admin


@click.command("init-db")
@with_appcontext
def init_db_command():
    """Create all tables (safe to run repeatedly)."""
    prepare_database()
    click.echo("Database ready.")


@click.command("create-admin")
@with_appcontext
@click.option("--email", prompt=True)
@click.password_option()
def create_admin_command(email: str, password: str):
    """Create an admin account, or reset its password."""
    if len(password) < 10:
        raise click.BadParameter("use at least 10 characters", param_hint="password")
    seed_admin(email, password)
    click.echo(f"Admin {email.strip().lower()} is ready.")


@click.command("cleanup-snapshots")
@with_appcontext
@click.option("--days", type=int, default=None, help="Override RETENTION_DAYS.")
@click.option("--dry-run", is_flag=True, help="Only count what would be deleted.")
def cleanup_snapshots_command(days: int | None, dry_run: bool):
    """Delete evidence snapshots and face data older than the retention window."""
    days = current_app.config["RETENTION_DAYS"] if days is None else days
    count = cleanup_snapshots(days=days, dry_run=dry_run)
    verb = "Would delete" if dry_run else "Deleted"
    click.echo(f"{verb} {count} snapshot(s) and face data item(s) older than {days} days.")


@click.command("import-questions")
@with_appcontext
@click.argument("code")
@click.argument("files", nargs=-1, required=True,
                type=click.Path(exists=True, dir_okay=False, path_type=Path))
@click.option("--create", "create_name", metavar="NAME",
              help="Create the drive, with the standard tracks, if no drive has this code.")
@click.option("--dry-run", is_flag=True, help="Check the files and report; save nothing.")
@click.option("--keep-duplicates", is_flag=True,
              help="Also import rows whose question repeats another.")
@click.option("--stop-offering-empty", is_flag=True,
              help="Afterwards, stop offering tracks that still have no questions.")
def import_questions_command(code: str, files: tuple[Path, ...], create_name: str | None,
                             dry_run: bool, keep_duplicates: bool, stop_offering_empty: bool):
    """Import question files (the template or question bank files) into a drive, one file
    at a time, and print a report. A file with a rejected row is left out whole."""
    exam = find_exam(code.strip().upper())
    if exam is None and create_name:
        exam = new_drive()
        apply_exam_fields(exam, {"name": create_name, "code": code.strip().upper()})
        db.session.add(exam)
        db.session.flush()
        click.echo(f"Created the drive {exam.code} with the standard tracks.")
    if exam is None:
        raise click.UsageError(f"No drive has the code {code}. Create it on the Drives page, "
                               "or pass --create NAME.")
    try:
        ensure_unlocked(exam)
    except ExamError as exc:
        raise click.UsageError(exc.message) from None
    rows_by = {"track": Counter(), "topic": Counter(), "difficulty": Counter()}
    for path in files:
        upload = question_bank.read_questions(path.name, path.read_bytes())
        checked = question_bank.preview(exam, upload)
        _report_file(path, checked, rows_by)
        if any(r.errors for r in checked.rows):
            click.echo("  Left out: fix the rejected rows, then import the file again.")
            continue
        done = question_bank.import_rows(exam, checked, skip_duplicates=not keep_duplicates)
        click.echo(f"  Saved: {done['created']} new, {done['updated']} updated, "
                   f"{done['unchanged']} unchanged, {done['reactivated']} reactivated, "
                   f"{done['deactivated']} marked inactive, {done['skipped']} duplicates left "
                   f"out, {done['placeholders_removed']} placeholders removed.")
        db.session.flush()
        db.session.expire(exam)
    if stop_offering_empty:
        for track in exam.tracks:
            if track.enabled and not track_question_count(track):
                apply_track_fields(exam, track, {"enabled": False}, partial=True)
                click.echo(f"Stopped offering {track.name}: it has no questions.")
    _report_totals(rows_by)
    _report_drive(exam)
    if dry_run:
        db.session.rollback()
        click.echo("\nDry run: nothing was saved.")
    else:
        db.session.commit()
        click.echo(f"\nSaved to {exam.code}.")


def _report_file(path: Path, checked, rows_by: dict) -> None:
    summary = question_bank.summary(checked)
    layout = "question bank file" if checked.format == "bank" else "template"
    click.echo(f"\n== {path.name} ({layout}): {summary['rows']} rows")
    rejected = [r for r in checked.rows if r.errors]
    click.echo(f"  Rejected rows: {len(rejected)}")
    for r in rejected[:50]:
        click.echo(f"    row {r.row}{f' ({r.external_id})' if r.external_id else ''}: "
                   + " ".join(r.errors))
    for r in [r for r in checked.rows if r.duplicate and not r.errors][:20]:
        click.echo(f"    duplicate, row {r.row} ({r.external_id or '-'}): {r.duplicate}")
    click.echo(f"  By ID: {summary['new']} new, {summary['updated']} to update, "
               f"{summary['unchanged']} unchanged, {summary['reactivated']} to reactivate, "
               f"{summary['deactivate']} to mark inactive, {summary['duplicates']} duplicates")
    for action in ("update", "reactivate"):
        ids = [r.external_id for r in checked.rows if r.action == action and not r.errors]
        if ids:
            click.echo(f"    {action}: {', '.join(ids[:30])}{' ...' if len(ids) > 30 else ''}")
    if checked.deactivate:
        ids = [q.external_id for q in checked.deactivate]
        click.echo(f"    inactive: {', '.join(ids[:30])}{' ...' if len(ids) > 30 else ''}")
    for r in checked.rows:
        if r.errors or not r.fields:
            continue
        where = f"{r.target[0].name} / {r.section}" if r.target else r.track
        rows_by["track"][where] += 1
        rows_by["topic"][(where, r.fields.get("topic") or "(no topic)")] += 1
        rows_by["difficulty"][(where, r.fields.get("difficulty") or "(not set)")] += 1


def _report_totals(rows_by: dict) -> None:
    click.echo("\n== Rows per track")
    for where, n in rows_by["track"].items():
        click.echo(f"  {where}: {n}")
        levels = sorted((d, c) for (w, d), c in rows_by["difficulty"].items() if w == where)
        click.echo("    difficulty: " + ", ".join(f"{d} {c}" for d, c in levels))
        topics = sorted(((t, c) for (w, t), c in rows_by["topic"].items() if w == where),
                        key=lambda tc: (-tc[1], tc[0]))
        click.echo("    topics: " + ", ".join(f"{t} {c}" for t, c in topics))


def _report_drive(exam) -> None:
    click.echo(f"\n== {exam.code}: what each track can draw")
    for track in exam.tracks:
        count = track_question_count(track)
        state = "offered" if track.enabled else "not offered"
        if not count:
            click.echo(f"  {track.name} ({state}): 0 questions: import a file to enable")
            continue
        click.echo(f"  {track.name} ({state}): {count} questions")
        for section in track.sections:
            pool = len(active_questions(section))
            draw = section.draw_count
            line = f"    {section.name}: pool {pool}, draws {draw if draw else 'all'}"
            if draw and pool < 3 * draw:
                line += f"  (warning: the pool is under 3x the draw of {draw})"
            click.echo(line)


def register_cli(app) -> None:
    for command in (init_db_command, create_admin_command, cleanup_snapshots_command,
                    import_questions_command):
        app.cli.add_command(command)
