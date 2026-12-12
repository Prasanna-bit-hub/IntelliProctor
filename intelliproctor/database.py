"""Database start-up: create missing tables and, on Postgres, lock them down."""

from __future__ import annotations

from sqlalchemy import text

from .extensions import db


def prepare_database() -> None:
    """Create any missing tables (safe to run on every boot)."""
    db.create_all()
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
    for table in db.metadata.sorted_tables:
        if table.name in unprotected:
            db.session.execute(text(f"ALTER TABLE {quote(table.name)} ENABLE ROW LEVEL SECURITY"))
    db.session.commit()
