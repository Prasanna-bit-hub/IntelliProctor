"""Runs the browser engine's unit tests (tests/js/*.test.mjs) under Node.

The rule engine has to run in the browser (it times warnings and snapshots), so its tests
are JavaScript; this wrapper makes a single `pytest` run cover them too.
"""

import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
NODE = shutil.which("node")


@pytest.mark.skipif(NODE is None, reason="Node.js is required for the JS engine tests")
def test_js_engine_suite():
    files = sorted(str(p) for p in (ROOT / "tests" / "js").glob("*.test.mjs"))
    assert files, "no JS test files found"
    result = subprocess.run(  # noqa: S603 (fixed argv, no shell)
        [NODE, "--test", *files], cwd=ROOT, capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-2000:]
