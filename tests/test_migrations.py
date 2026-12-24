"""Schema migrations: what they build, and upgrading a version 2 database in place.

Runs on SQLite locally and on Postgres in CI (TEST_DATABASE_URL), where the live database is.
"""

from pathlib import Path

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from conftest import ADMIN_EMAIL, TEST_DATABASE_URL, empty_postgres, make_app
from sqlalchemy import create_engine, inspect, text

from intelliproctor import create_app
from intelliproctor.config import engine_options
from intelliproctor.database import (
    BASELINE_REVISION,
    alembic_config,
    current_revision,
    upgrade_database,
)
from intelliproctor.extensions import db
from intelliproctor.models import ExamSession

HEAD = ScriptDirectory.from_config(alembic_config()).get_current_head()


def test_migrations_build_exactly_what_the_models_describe(app):
    with app.app_context(), db.engine.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn, opts={"compare_type": True}),
                                db.metadata)
        assert diff == []
        assert current_revision() == HEAD


def test_revision_ids_fit_the_version_column():
    # alembic_version.version_num is VARCHAR(32): a longer id breaks the deploy on Postgres.
    for revision in ScriptDirectory.from_config(alembic_config()).walk_revisions():
        assert len(revision.revision) <= 32, revision.revision


def test_every_revision_except_the_baseline_only_adds():
    script = ScriptDirectory.from_config(alembic_config())
    for revision in script.walk_revisions():
        if revision.revision == BASELINE_REVISION:
            continue
        source = Path(revision.path).read_text(encoding="utf-8")
        upgrade = source.split("def upgrade()")[1].split("def downgrade()")[0]
        for forbidden in ("drop_table", "drop_column", "alter_column", "drop_index",
                          "drop_constraint", "rename"):
            assert forbidden not in upgrade, f"{revision.revision} uses {forbidden}"
        # A column added to an existing table must allow NULL (or have a server default),
        # or the previous version couldn't insert rows while a deploy switches over.
        for line in upgrade.splitlines():
            if "add_column(" in line:
                assert "nullable=True" in line or "server_default" in line, line


def version_2_database(url: str) -> None:
    """Build the database exactly as version 2 left it, with some data in it."""
    engine = create_engine(url)
    with engine.begin() as conn:
        command.upgrade(alembic_config(conn), BASELINE_REVISION)
        conn.execute(text("DROP TABLE alembic_version"))  # version 2 never had one
        conn.execute(text("INSERT INTO admins (id, email, password_hash) VALUES (1, :e, 'x')"),
                     {"e": ADMIN_EMAIL})
        conn.execute(text(
            "INSERT INTO sessions (id, candidate_name, candidate_id, exam_code, exam_name, "
            "duration_min, created_at, started_at, ended_at, last_seen_at, status, "
            "integrity_score, final_verdict, answers) VALUES ('s-1', 'Old', 'V2-1', 'DEMO-101', "
            "'Sample Exam', 20, '2026-12-01 10:00:00', '2026-12-01 10:01:00', "
            "'2026-12-01 10:20:00', '2026-12-01 10:20:00', 'completed', 88, 'REVIEW', "
            "'{\"q1\": \"B\", \"q2\": \"C\"}')"))
        conn.execute(text(
            "INSERT INTO events (id, session_id, type, severity, started_at, duration_ms, ongoing, "
            "created_at, updated_at) VALUES ('e-1', 's-1', 'no_face', 'high', "
            "'2026-12-01 10:05:00', 8000, false, '2026-12-01 10:05:00', '2026-12-01 10:05:00')"))
    engine.dispose()


def app_on(url: str, tmp_path):
    return create_app({
        "TESTING": True, "SECRET_KEY": "test", "SQLALCHEMY_DATABASE_URI": url,
        "SQLALCHEMY_ENGINE_OPTIONS": engine_options(url), "UPLOAD_DIR": str(tmp_path / "u"),
        "STORAGE_BACKEND": "local", "ADMIN_EMAIL": "", "ADMIN_PASSWORD": "",
        "EXAMS": {"DEMO-101": {"code": "DEMO-101", "name": "Sample Exam", "duration_min": 20}},
        "RATELIMIT_ENABLED": False, "RETENTION_ON_STARTUP": False,
    })


def test_a_version_2_database_is_upgraded_in_place_and_keeps_its_data(tmp_path):
    url = TEST_DATABASE_URL or f"sqlite:///{(tmp_path / 'v2.db').as_posix()}"
    if TEST_DATABASE_URL:
        empty_postgres(url)
    version_2_database(url)

    app = app_on(url, tmp_path)
    with app.app_context():
        assert current_revision() == HEAD
        tables = set(inspect(db.engine).get_table_names())
        assert {"exams", "questions", "alembic_version"} <= tables
        session = db.session.get(ExamSession, "s-1")
        assert session.candidate_name == "Old" and session.integrity_score == 88
        assert len(session.events) == 1 and session.events[0].duration_ms == 8000
        # Seeded on first start, and the old session was marked against it: q1, q2 right.
        assert session.exam.code == "DEMO-101" and session.marks_awarded == 2

        upgrade_database()  # the next start: nothing to do, nothing changes
        assert current_revision() == HEAD
        assert db.session.get(ExamSession, "s-1").marks_awarded == 2
    with app.app_context():
        db.session.remove()
        db.engine.dispose()


def test_the_app_starts_on_an_empty_database(tmp_path):
    app = make_app(tmp_path)
    with app.app_context():
        assert current_revision() == HEAD
        db.session.remove()
        db.engine.dispose()
