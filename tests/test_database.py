"""Postgres-only behaviour. Runs in CI, where TEST_DATABASE_URL points at a real server."""

import pytest
from conftest import TEST_DATABASE_URL
from sqlalchemy import text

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
