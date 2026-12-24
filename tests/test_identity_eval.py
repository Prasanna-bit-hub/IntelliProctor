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


# --------------------------------------------------------------------------- --id

CARDS = {"asha": {"asha/card/1.jpg": unit(1, 0.1, 0)}, "ben": {"ben/card/1.jpg": unit(0, 0.1, 1)}}
LIVES = {"asha": {"asha/live/1.jpg": unit(1, 0, 0), "asha/live/2.jpg": unit(1, 0.3, 0)},
         "ben": {"ben/live/1.jpg": unit(0, 0, 1)}}


def test_id_pairs_put_each_card_against_every_live_photo():
    genuine, impostor = identity_eval.make_id_pairs(CARDS, LIVES)
    assert len(genuine) == 2 + 1
    assert len(impostor) == 1 + 2
    assert all("/card/" in p.a and "/live/" in p.b for p in genuine + impostor)
    assert all(p.a.split("/")[0] == p.b.split("/")[0] for p in genuine)
    assert all(p.a.split("/")[0] != p.b.split("/")[0] for p in impostor)


def test_bands_count_as_the_server_bands():
    pairs = [identity_eval.Pair("a", "b", s) for s in (0.35, 0.30, 0.25, 0.20, 0.19)]
    assert identity_eval.band_counts(pairs, 0.30, 0.20) == (2, 2, 1)  # edges go up a band


def test_suggested_bands_follow_the_targets():
    genuine = [identity_eval.Pair("g", "g", s) for s in [0.25] + [0.5] * 39]
    impostor = [identity_eval.Pair("i", "i", s) for s in [0.32] + [0.05] * 399]
    match, weak = identity_eval.suggest_bands(genuine, impostor)
    # At 0.05 all 400 different-people pairs match; from 0.055 only the 0.32 one (0.25%).
    assert match == 0.055
    assert weak == 0.055  # 0.5 would reject only 1 of 40, but weak never goes above match

    genuine = [identity_eval.Pair("g", "g", s) for s in [0.12, 0.15, 0.25] + [0.5] * 37]
    impostor = [identity_eval.Pair("i", "i", s) for s in [0.32, 0.31, 0.30] + [0.05] * 197]
    match, weak = identity_eval.suggest_bands(genuine, impostor)
    assert match == 0.315  # at 0.31 two of 200 match (1%); from 0.315 one (0.5%)
    assert weak == 0.25  # below 0.25: 2 of 40 (5%); below 0.255: 3 of 40


# The same 4 x 4 image is in tests/js/id-card.test.mjs: both sides must agree.
TINY = np.array([[0, 0, 0, 0], [0, 100, 0, 0], [0, 0, 0, 0], [0, 0, 0, 0]], dtype=np.float64)


def test_capture_measures_match_the_browser():
    assert identity_eval.laplacian_variance(TINY) == pytest.approx(42500)
    assert identity_eval.laplacian_variance(np.full((4, 4), 7.0)) == 0
    bgr = np.array([[[0, 0, 255], [0, 255, 0], [255, 0, 0]]], dtype=np.uint8)
    assert identity_eval.gray_of(bgr)[0].tolist() == pytest.approx([76.245, 149.685, 29.07])
    assert identity_eval.glare_fraction(np.array([255, 251, 249, 0.0]), 250) == 0.5


def test_card_problems_are_named_in_the_browsers_order():
    s = identity_eval.id_card_settings()
    assert identity_eval.card_problems(300, 0, 0.3, s) == []
    assert identity_eval.card_problems(20, 0.5, None, s) == ["blurry", "glare", "no_face"]
    assert identity_eval.card_problems(300, 0, 0.05, s) == ["too_far"]


def test_the_id_report_lists_refusals_and_never_shows_embeddings():
    s = identity_eval.id_card_settings()
    checks = [identity_eval.CardCheck("asha/card/1.jpg", 300, 0, 0.3, ()),
              identity_eval.CardCheck("ben/card/2.jpg", 12, 0, None, ("blurry", "no_face"))]
    genuine, impostor = identity_eval.make_id_pairs(CARDS, LIVES)
    text = identity_eval.id_report(CARDS, LIVES, checks, genuine, impostor, 0.30, 0.20, s)
    assert "the browser would refuse 1 of 2" in text
    assert "ben/card/2.jpg: blurry, no_face" in text
    assert "Bands now: match at 0.300 or higher, weak from 0.200" in text
    assert "not yet: that needs 200 different-people pairs" in text  # these give 3
    assert "[" not in text


def test_defaults_match_the_app():
    from intelliproctor import config
    from intelliproctor.rules import identity_settings

    assert identity_eval.DEFAULT_THRESHOLD == config.DEFAULT_IDENTITY_THRESHOLD
    assert identity_eval.DEFAULT_ID_MATCH == config.DEFAULT_ID_MATCH_THRESHOLD
    assert identity_eval.DEFAULT_ID_WEAK == config.DEFAULT_ID_WEAK_THRESHOLD
    assert identity_eval.id_card_settings() == identity_settings()["id_card"]


def test_the_browser_runs_the_published_yunet():
    import hashlib

    data = identity_eval.YUNET.read_bytes()
    assert len(data) == identity_eval.YUNET_SIZE
    assert hashlib.sha256(data).hexdigest() == identity_eval.YUNET_SHA256
