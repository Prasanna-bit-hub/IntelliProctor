"""scripts/identity_eval.py: the pairs and rates it reports (the models aren't loaded here)."""

import importlib.util
import sys
from pathlib import Path

import numpy as np
import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "identity_eval.py"
spec = importlib.util.spec_from_file_location("identity_eval", SCRIPT)
identity_eval = importlib.util.module_from_spec(spec)
sys.modules["identity_eval"] = identity_eval  # dataclasses look their module up here
spec.loader.exec_module(identity_eval)


def unit(*values):
    v = np.array(values, dtype=np.float32)
    return v / np.linalg.norm(v)


FACES = {
    "asha": {"asha/1.jpg": unit(1, 0, 0), "asha/2.jpg": unit(1, 0.2, 0),
             "asha/3.jpg": unit(1, 1.2, 0)},
    "ben": {"ben/1.jpg": unit(0, 0, 1), "ben/2.jpg": unit(0.1, 0, 1)},
}


def test_pairs_cover_every_combination_once():
    genuine, impostor = identity_eval.make_pairs(FACES)
    assert len(genuine) == 3 + 1           # 3 choose 2, plus 2 choose 2
    assert len(impostor) == 3 * 2
    assert all(p.a.split("/")[0] == p.b.split("/")[0] for p in genuine)
    assert all(p.a.split("/")[0] != p.b.split("/")[0] for p in impostor)


def test_rates_match_the_server_rule():
    genuine, impostor = identity_eval.make_pairs(FACES)
    frr, fmr = identity_eval.rates(genuine, impostor, 0.5)
    # asha/1 vs asha/3 is about 0.64 and asha/2 vs asha/3 about 0.75: all same-person pairs pass.
    assert frr == 0
    assert fmr == 0
    frr, fmr = identity_eval.rates(genuine, impostor, 0.9)
    assert frr == pytest.approx(2 / 4)
    # Exactly at the threshold counts as a match, as on the server.
    pair = identity_eval.Pair("x/1", "y/1", 0.363)
    assert identity_eval.rates([pair], [pair], 0.363) == (0.0, 1.0)


def test_the_sweep_and_report_never_show_embeddings():
    genuine, impostor = identity_eval.make_pairs(FACES)
    rows = identity_eval.sweep(genuine, impostor)
    assert rows[0][0] == 0.2 and rows[-1][0] == 0.6
    rejects = [frr for _, frr, _ in rows]
    assert rejects == sorted(rejects)  # a higher threshold never rejects fewer
    text = identity_eval.report(FACES, genuine, impostor, 0.363)
    assert "2 people, 5 photos" in text
    current = [line.split() for line in text.splitlines() if "<- current" in line]
    assert [row[0] for row in current] == ["0.363"]  # its own row, not the nearest step
    assert "0.375" in text
    assert "[" not in text  # no vectors


def test_a_tampered_detector_download_is_refused(monkeypatch, tmp_path):
    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, n):
            return b"not the model"

    monkeypatch.setattr(identity_eval.urllib.request, "urlopen", lambda *a, **k: Response())
    target = tmp_path / "yunet.onnx"
    with pytest.raises(SystemExit):
        identity_eval.fetch_yunet(target)
    assert not target.exists()
