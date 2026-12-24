"""Postgres-only behaviour. Runs in CI, where TEST_DATABASE_URL points at a real server."""

import pytest
from conftest import TEST_DATABASE_URL
from sqlalchemy import text
from test_ladder import stored
from test_lock import lock

from intelliproctor.database import prepare_database
from intelliproctor.extensions import db

pytestmark = pytest.mark.skipif(not TEST_DATABASE_URL, reason="needs TEST_DATABASE_URL")


def test_every_table_has_row_level_security(app):
    with app.app_context():
        rows = db.session.execute(text(
            "SELECT tablename, rowsecurity FROM pg_tables WHERE schemaname = 'public'")).all()
        assert {name for name, _ in rows} == {*db.metadata.tables, "alembic_version"}
        assert all(enabled for _, enabled in rows)
        prepare_database()  # a second boot changes nothing and doesn't fail


def test_a_role_that_is_not_the_owner_sees_no_rows(app):
    """What Supabase's public API role would get, even if it were granted access."""
    with app.app_context():
        assert db.session.scalar(text("SELECT count(*) FROM admins")) == 1
        db.session.execute(text("CREATE ROLE api_visitor"))
        db.session.execute(text("GRANT USAGE ON SCHEMA public TO api_visitor"))
        db.session.execute(text("GRANT SELECT ON admins TO api_visitor"))
        db.session.execute(text("SET LOCAL ROLE api_visitor"))
        assert db.session.scalar(text("SELECT count(*) FROM admins")) == 0
        db.session.rollback()


def test_supabases_public_api_can_neither_see_nor_lift_a_lock(app, client, candidate):
    """Admins sign in to Flask, not Supabase, so no database role but the owner's may touch a
    lock: row-level security is on, with no policy that lets anyone else in. Even a role that
    had been granted every right on the tables gets nowhere."""
    session_id = candidate[0]
    assert lock(client, candidate).status_code == 201
    with app.app_context():
        for statement in (
            "CREATE ROLE api_writer",
            "GRANT USAGE ON SCHEMA public TO api_writer",
            "GRANT ALL ON sessions, session_locks TO api_writer",
            "SET LOCAL ROLE api_writer",
        ):
            db.session.execute(text(statement))
        assert db.session.scalar(text("SELECT count(*) FROM session_locks")) == 0
        for statement in (
            "UPDATE sessions SET lock_id = NULL, paused_since = NULL",
            "UPDATE session_locks SET decision = 'unlocked'",
            "DELETE FROM session_locks",
        ):
            assert db.session.execute(text(statement)).rowcount == 0
        db.session.rollback()
    assert stored(app, session_id).lock_id is not None
