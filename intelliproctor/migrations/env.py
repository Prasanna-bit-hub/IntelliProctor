"""Alembic environment.

Migrations are run by :func:`intelliproctor.database.upgrade_database`, which hands over an
open connection (and its transaction). New revisions are written with
``python scripts/db_revision.py "what changed"``.
"""

from alembic import context

from intelliproctor import models  # noqa: F401  (registers every table on the metadata)
from intelliproctor.extensions import db

connection = context.config.attributes["connection"]
context.configure(
    connection=connection,
    target_metadata=db.metadata,
    # SQLite can't alter columns or constraints in place; batch mode copies the table.
    render_as_batch=connection.dialect.name == "sqlite",
    compare_type=True,
)
with context.begin_transaction():
    context.run_migrations()
