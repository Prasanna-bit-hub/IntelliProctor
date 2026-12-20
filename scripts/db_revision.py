r"""Write a migration for changes to models.py.

    .\venv\Scripts\python.exe scripts\db_revision.py "what changed"

The models are compared with a scratch database built from the existing migrations, never
with yours, and the app isn't started (it would query the new columns before they exist).
Read the file before committing: autogenerate misses renames and some type changes, and
revisions must only add tables or nullable columns so the running version keeps working
while a deploy switches over.
"""

from __future__ import annotations

import argparse
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from alembic import command  # noqa: E402
from alembic.script import ScriptDirectory  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402

from intelliproctor import models  # noqa: E402, F401  (registers every table)
from intelliproctor.database import alembic_config  # noqa: E402


def write_revision(message: str) -> str:
    # alembic_version.version_num is VARCHAR(32), so the id ("0004_" + slug) must fit in 32.
    slug = re.sub(r"[^a-z0-9]+", "_", message.lower()).strip("_")[:27].rstrip("_") or "change"
    count = len(list(ScriptDirectory.from_config(alembic_config()).walk_revisions()))
    rev_id = f"{count + 1:04d}_{slug}"
    with tempfile.TemporaryDirectory() as tmp:
        engine = create_engine(f"sqlite:///{Path(tmp, 'scratch.db').as_posix()}")
        try:
            with engine.begin() as conn:
                config = alembic_config(conn)
                config.set_main_option("file_template", "%%(rev)s")  # the id has the slug
                command.upgrade(config, "head")
                script = command.revision(config, message=message, rev_id=rev_id,
                                          autogenerate=True)
        finally:
            engine.dispose()
    return script.path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("message", help='what changed, e.g. "exam retake limit"')
    path = write_revision(parser.parse_args().message)
    print(f"Wrote {path}. Read it before committing.")
