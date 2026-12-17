"""The parity harness's comparisons and pass marks (scripts/gpu_parity.py).

The harness itself runs real models on DirectML on the developer's RTX 3060;
these tests pin that its comparisons pass what should pass and fail what a
user would notice, with no GPU and no onnxruntime-directml."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
gp = pytest.importorskip("gpu_parity")
np = pytest.importorskip("numpy")


def _passed(checks):
    return all(c.passed for c in checks)


def test_arrays():
    a = np.ones((2, 3), np.float32)
    assert _passed(gp.compare_arrays(a, a + 1e-4))
    assert not _passed(gp.compare_arrays(a, a + 0.1))
    assert not _passed(gp.compare_arrays(a, np.ones((3, 2))))


def test_vectors():
    v = np.random.default_rng(1).normal(size=(4, 256))
    assert _passed(gp.compare_vectors(v, v * 3))          # scale does not matter
    w = v.copy()
    w[2] = -w[2]
    assert not _passed(gp.compare_vectors(v, w))
    assert _passed(gp.compare_vectors(np.zeros((1, 4)), np.zeros((1, 4))))


def test_decisions():
    a = np.zeros((1000, 3), int)
    b = a.copy()
    b[:4, 0] = 1                                          # 0.4 % of frames
    assert _passed(gp.compare_decisions(a, b))
    b[:10, 0] = 1                                         # 1 %
    assert not _passed(gp.compare_decisions(a, b))


def test_boxes():
    ref = [[(10, 10, 110, 210, 0.90, 0)], [(50, 50, 150, 150, 0.80, 0)]]
    near = [[(10.5, 10, 110.5, 210, 0.905, 0)], [(50, 50, 150, 150, 0.80, 0)]]
    assert _passed(gp.compare_boxes(ref, near))
    moved = [[(30, 10, 130, 210, 0.90, 0)], [(50, 50, 150, 150, 0.80, 0)]]
    assert not _passed(gp.compare_boxes(ref, moved))
    other_class = [[(10, 10, 110, 210, 0.90, 1)], [(50, 50, 150, 150, 0.80, 0)]]
    assert not _passed(gp.compare_boxes(ref, other_class))
    unsure = [[(10, 10, 110, 210, 0.85, 0)], [(50, 50, 150, 150, 0.80, 0)]]
    assert not _passed(gp.compare_boxes(ref, unsure))


def _words(text, shift=0.0):
    return [{"word": w, "start": i * 0.5 + shift, "end": i * 0.5 + 0.4 + shift} for i, w in enumerate(text.split())]


def test_words():
    text = " ".join(f"w{i}" for i in range(100))
    assert _passed(gp.compare_words(_words(text), _words(text, 0.02), 10, 10))
    assert not _passed(gp.compare_words(_words(text), _words(text, 0.08)))          # timing
    changed = text.replace("w5 ", "x ").replace("w50 ", "y ").replace("w70 ", "z ")
    assert not _passed(gp.compare_words(_words(text), _words(changed)))             # 3 % of words
    assert not _passed(gp.compare_words(_words(text), _words(text), 100, 105))      # segments


def test_probabilities_and_scores():
    p = np.random.default_rng(2).random((5, 527))
    assert _passed(gp.compare_probabilities(p, p + 0.001))
    assert not _passed(gp.compare_probabilities(p, p + 0.01))
    s = np.sin(np.arange(200) / 7)
    assert _passed(gp.compare_scores(s, s + 0.001))
    assert not _passed(gp.compare_scores(s, np.cos(np.arange(200) / 3)))


def test_a_report_with_no_checks_is_not_a_pass():
    assert not gp.Report("x", "a", "b").passed


def test_without_directml_it_says_so(monkeypatch, capsys):
    from core import dml
    monkeypatch.setattr(dml, "available", lambda: False)
    assert gp.main([]) == 2
    assert "no DirectML provider" in capsys.readouterr().out
