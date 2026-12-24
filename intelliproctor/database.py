"""Database start-up: bring the schema up to date and, on Postgres, lock the tables down.

Schema changes are Alembic migrations in ``intelliproctor/migrations/versions``. They run
when the app starts, because Render's free plan has no separate pre-deploy step:

* Everything happens in one transaction, under a Postgres advisory lock, so two servers
  starting at once never migrate together and a failed migration changes nothing. The
  server then fails to start, and Render keeps the previous version running.
* A database made by version 2 (tables but no ``alembic_version``) is first recorded as
  the baseline revision, which is exactly version 2's schema, then upgraded.
* Migrations only add things (tables, nullable columns), so the previous version keeps
  working against the new schema while a deploy switches over.
"""

from __future__ import annotations

import logging
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text
from sqlalchemy.engine import Connection

from .extensions import db

log = logging.getLogger(__name__)

MIGRATIONS_DIR = Path(__file__).resolve().parent / "migrations"
BASELINE_REVISION = "0001_v2"
# Any fixed number; it names the lock that serialises migrations across servers.
MIGRATION_LOCK_ID = 7_310_442_001


def alembic_config(connection: Connection | None = None) -> Config:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    config.attributes["connection"] = connection
    return config


def upgrade_database() -> None:
    """Apply any pending migrations (safe to run on every start)."""
    with db.engine.begin() as conn:
        if conn.dialect.name == "postgresql":
            conn.execute(text("SELECT pg_advisory_xact_lock(:id)"), {"id": MIGRATION_LOCK_ID})
            # Give up rather than queue behind a long transaction of the running server.
            conn.execute(text("SET LOCAL lock_timeout = '15s'"))
        tables = set(inspect(conn).get_table_names())
        config = alembic_config(conn)
        if "alembic_version" not in tables and "sessions" in tables:
            log.info("database: version 2 tables found, recording them as %s", BASELINE_REVISION)
            command.stamp(config, BASELINE_REVISION)
        command.upgrade(config, "head")


def current_revision() -> str | None:
    with db.engine.connect() as conn:
        if "alembic_version" not in inspect(conn).get_table_names():
            return None
        return conn.execute(text("SELECT version_num FROM alembic_version")).scalar()


def prepare_database() -> None:
    """Migrate, then turn on row-level security for any new tables (Postgres)."""
    upgrade_database()
    if db.engine.dialect.name == "postgresql":
        _enable_row_level_security()


def _enable_row_level_security() -> None:
    """Turn on row-level security for our tables, with no policies.

    Supabase can publish the ``public`` schema through its own REST API. Row-level
    security without policies means that API returns nothing, whatever the project's
    settings are. This app connects as the tables' owner, which is exempt.
    """
    unprotected = set(db.session.scalars(text(
        "SELECT tablename FROM pg_tables "
        "WHERE schemaname = current_schema() AND NOT rowsecurity"
    )))
    quote = db.engine.dialect.identifier_preparer.quote
    ours = [table.name for table in db.metadata.sorted_tables] + ["alembic_version"]
    for name in ours:
        if name in unprotected:
            db.session.execute(text(f"ALTER TABLE {quote(name)} ENABLE ROW LEVEL SECURITY"))
    db.session.commit()
