"""Flask CLI commands: ``flask --app app <command>``."""

from __future__ import annotations

import re
import tempfile
from pathlib import Path

import click
from flask import current_app
from flask.cli import with_appcontext
from sqlalchemy import create_engine, select

from .database import alembic_config, prepare_database
from .extensions import db
from .models import Admin
from .services import cleanup_snapshots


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
    """Delete evidence snapshots older than the retention window."""
    days = current_app.config["RETENTION_DAYS"] if days is None else days
    count = cleanup_snapshots(days=days, dry_run=dry_run)
    verb = "Would delete" if dry_run else "Deleted"
    click.echo(f"{verb} {count} snapshot(s) older than {days} days.")


@click.command("db-revision")
@click.argument("message")
def db_revision_command(message: str):
    """Write a migration for model changes (compared with a scratch database, not yours)."""
    from alembic import command
    from alembic.script import ScriptDirectory

    from . import models  # noqa: F401  (registers every table)

    slug = re.sub(r"[^a-z0-9]+", "_", message.lower()).strip("_")[:40] or "change"
    count = len(list(ScriptDirectory.from_config(alembic_config()).walk_revisions()))
    rev_id = f"{count + 1:04d}_{slug}"
    with tempfile.TemporaryDirectory() as tmp:
        engine = create_engine(f"sqlite:///{Path(tmp, 'scratch.db').as_posix()}")
        try:
            with engine.begin() as conn:
                config = alembic_config(conn)
                config.set_main_option("file_template", "%%(rev)s")  # the id already has the slug
                command.upgrade(config, "head")
                script = command.revision(config, message=message, rev_id=rev_id,
                                          autogenerate=True)
        finally:
            engine.dispose()
    click.echo(f"Wrote {script.path}. Read it before committing: autogenerate misses renames.")


def register_cli(app) -> None:
    for command in (init_db_command, create_admin_command, cleanup_snapshots_command,
                    db_revision_command):
        app.cli.add_command(command)
