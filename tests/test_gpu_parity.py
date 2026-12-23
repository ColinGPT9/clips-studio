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


# ---- phase 2: the YOLO comparisons -----------------------------------------------------


def test_crop_paths():
    ref = {"mode": "track", "path": [(0.0, 0.5), (0.125, 0.52)]}
    near = {"mode": "track", "path": [(0.0, 0.501), (0.125, 0.5215)]}  # 1.9 px and 2.9 px at 1920
    far = {"mode": "track", "path": [(0.0, 0.5), (0.125, 0.523)]}      # 5.8 px
    assert _passed(gp.compare_paths(ref, near, 1920))
    assert not _passed(gp.compare_paths(ref, far, 1920))
    assert not _passed(gp.compare_paths(ref, {"mode": "fit_blur"}, 1920))
    assert not _passed(gp.compare_paths(ref, {"mode": "track", "path": [(0.0, 0.5)]}, 1920))


def test_boxes_across_a_decision_cut_are_counted():
    ref = [[(0, 0, 10, 10, 0.405, 0), (20, 20, 30, 30, 0.8, 0)]]
    same_side = [[(0, 0, 10, 10, 0.409, 0), (20, 20, 30, 30, 0.8, 0)]]
    flipped = [[(0, 0, 10, 10, 0.398, 0), (20, 20, 30, 30, 0.8, 0)]]
    assert gp.near_cut_flips(ref, same_side) == (1, 0)
    assert gp.near_cut_flips(ref, flipped) == (1, 1)
    assert gp.near_cut_flips(ref, [[]]) == (1, 1)


def test_keypoints():
    box = [(0, 0, 100, 200, 0.9, 0)]
    pts = np.zeros((1, 17, 3))
    pts[0, :, 2] = 0.9
    moved = pts.copy()
    moved[0, 0, 0] += 1.5
    far = pts.copy()
    far[0, 0, 0] += 3.0
    unsure = far.copy()
    unsure[0, 0, 2] = 0.3  # the app ignores a keypoint under 0.5
    assert _passed(gp.compare_keypoints([box], [pts], [box], [moved]))
    assert not _passed(gp.compare_keypoints([box], [pts], [box], [far]))
    assert _passed(gp.compare_keypoints([box], [pts], [box], [unsure]))


def test_an_info_report_never_fails_the_run():
    bad = gp.Check("x", 9, 1, False)
    assert gp.Report("noise", "a", "b", [bad], info=True).passed
    assert gp.Report("noise", "a", "b", [bad], info=True).lines()[0].startswith("INFO")
    assert not gp.Report("real", "a", "b", [bad]).passed


def test_the_vision_stages_are_registered():
    assert {"yolo-pose", "yolo-detect", "yolo-sports", "tracker-crop"} <= set(gp.STAGES)


def test_tf32_is_turned_off_for_the_reference_and_put_back():
    """The vision marks hold DirectML against CUDA's exact fp32 maths."""
    torch = pytest.importorskip("torch")
    b = torch.backends
    before = (b.cudnn.allow_tf32, b.cuda.matmul.allow_tf32)
    with gp._TF32(False):
        if torch.cuda.is_available():
            assert (b.cudnn.allow_tf32, b.cuda.matmul.allow_tf32) == (False, False)
    assert (b.cudnn.allow_tf32, b.cuda.matmul.allow_tf32) == before


def _talknet_groups():
    """One tracker stretch with two faces over 100 frames (the second is off
    screen for the last 10), and one gaming stretch with a lone face."""
    rng = np.random.default_rng(3)
    on = np.ones((100, 4, 4), np.uint8)
    half = on.copy()
    half[90:] = 0
    tracker = [(on, None), (half, None)]
    gaming = [(on[:50], None)]
    first = rng.normal(0, 1, 100).astype(np.float32)
    scores = [[first, first - 2.0], [rng.normal(-1, 1, 50).astype(np.float32)]]
    return [("tracker", tracker), ("gaming", gaming)], scores


def test_talknet_verdicts_follow_the_apps_rules():
    pytest.importorskip("cv2", reason="the tracker needs OpenCV")
    groups, scores = _talknet_groups()
    verdicts = gp.talknet_verdicts(groups, scores)
    # 90 frames with both faces (face 0 leads by 2, past _ASD_LEAD), then 50 gaming frames.
    assert verdicts[:90] == [0] * 90 and len(verdicts) == 140
    assert all(isinstance(v, tuple) for v in verdicts[90:])


def test_talknet_comparison():
    pytest.importorskip("cv2", reason="the tracker needs OpenCV")
    groups, scores = _talknet_groups()
    near = [[x + 1e-4 for x in g] for g in scores]
    assert _passed(gp.compare_talknet(groups, scores, near))
    # The second face wins 10 of 140 decided frames instead of the first.
    swapped = [[x.copy() for x in g] for g in scores]
    swapped[0][1][:10] = swapped[0][0][:10] + 1.0
    checks = gp.compare_talknet(groups, scores, swapped)
    assert "same speaking face" in [c.name for c in checks if not c.passed]
