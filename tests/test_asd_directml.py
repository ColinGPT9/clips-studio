"""Speaker detection on AMD and Intel cards: video/asd.py on DirectML (#227, #296).

On CUDA, XPU and the processor nothing may change: the PyTorch model loads on
core.gpu.torch_device() and scores exactly as before. Under DirectML the ONNX
copy (talknet.onnx) runs on the card, and every problem moves speaker
detection to PyTorch on the processor, never to CUDA and never through
mark_gpu_unusable(). These use a fake model and a fake ONNX session; the
export tests are in tests/test_export_talknet_onnx.py.
"""

from __future__ import annotations

import hashlib
import json

import pytest

np = pytest.importorskip("numpy", reason="CI's light install has no numpy")

from core import binaries, dml  # noqa: E402
from core import gpu as core_gpu  # noqa: E402
from video import asd  # noqa: E402

CARD = ("AMD Radeon RX 9060 XT", 1)
# Taken at import, before conftest's fixture keeps every test off DirectML.
REAL_DIRECTML_CARD = asd._directml_card


def fake_scores(a, v, around=None):
    """What the fake model and the fake session both answer: one number per
    frame, from the audio and the frame's own pixels and those two before and
    two after it, as TalkNet's first layer reads them (a batch is one run of
    frames, with "nothing" past its ends). So a wrong slice, or a split that
    loses its neighbours, shows."""
    n, t = v.shape[:2]
    a, v = np.asarray(a, np.float32), np.asarray(v, np.float32)  # as both real paths take them
    if around is None:
        around = np.full((4, *v.shape[2:]), asd._NOTHING, np.float32)
    run = np.concatenate([around[:2], v.reshape(n * t, *v.shape[2:]), around[2:]])
    each = run.reshape(len(run), -1).mean(axis=1)
    seen = sum(w * each[k:k + n * t] for k, w in enumerate((1, 2, 4, 8, 16)))
    return (seen + a.reshape(n * t, -1).mean(axis=1)).astype(np.float32)


class FakeTorch(asd._Torch):
    def __init__(self, device):
        super().__init__(None, None, device)
        self.shapes = []

    def scores(self, a, v):
        self.shapes.append(v.shape)
        return fake_scores(a, v)


class FakeSession:
    """An ONNX Runtime session: `fail_at` (1-based run number) raises like a
    driver reset, `nan_at` returns NaN instead."""

    def __init__(self, fail_at=None, nan_at=None):
        self.runs = []
        self.fail_at, self.nan_at = fail_at, nan_at

    def run(self, _names, feeds):
        self.runs.append(feeds["faces"].shape)
        assert feeds["mfcc"].dtype == np.float32 and feeds["faces"].dtype == np.float32
        if self.fail_at and len(self.runs) >= self.fail_at:
            raise RuntimeError("887A0005 the GPU device instance has been suspended")
        assert feeds["around"].shape == (4, 112, 112) and feeds["around"].dtype == np.float32
        out = fake_scores(feeds["mfcc"], feeds["faces"], feeds["around"])
        if self.nan_at and len(self.runs) >= self.nan_at:
            out[:] = np.nan
        return [out]


@pytest.fixture
def setup(monkeypatch, tmp_path, capsys):
    """Fake torch models, a talknet.onnx with a manifest that matches it, a
    fake DirectML session and a record of every GPU switch touched."""
    made = []

    def torch_model(device):
        model = FakeTorch(device)
        made.append(model)
        return model

    copy = tmp_path / "talknet.onnx"
    copy.write_bytes(b"talknet graph")
    manifest = tmp_path / "talknet-onnx.json"
    manifest.write_text(json.dumps({"models": {"talknet.onnx": {
        "size": copy.stat().st_size, "sha256": hashlib.sha256(copy.read_bytes()).hexdigest()}}}))
    pins = []
    state = {"session": FakeSession(), "opened": []}

    def open_directml(path, device_id):
        state["opened"].append((path, device_id))
        return state["session"]

    monkeypatch.setattr(asd, "_torch_model", torch_model)
    monkeypatch.setattr(asd, "ONNX_MANIFEST", manifest)
    monkeypatch.setattr(asd, "open_directml", open_directml)
    monkeypatch.setattr(asd, "mfcc", lambda pcm: (np.arange(len(pcm) // 40, dtype=np.float64) % 7)[:, None]
                        * np.ones(13))
    monkeypatch.setattr(binaries, "onnx_weights", lambda name: str(copy) if name == "talknet.onnx" and copy.exists() else None)
    monkeypatch.setattr(core_gpu, "mark_gpu_unusable", lambda reason: pins.append(reason))
    monkeypatch.setattr(core_gpu, "torch_device", lambda: "cuda")
    monkeypatch.delenv(asd.FAIL_ENV, raising=False)
    asd._reset()
    dml._reset()

    def card(value):
        monkeypatch.setattr(asd, "_directml_card", lambda: value)

    yield {"made": made, "copy": copy, "pins": pins, "state": state, "card": card, "capsys": capsys}
    asd._reset()
    dml._reset()


def track(seconds=7.4):
    """A face track and its audio: 25 fps faces, 16 kHz audio."""
    frames = int(seconds * asd.FPS)
    faces = (np.arange(frames * 112 * 112) % 251).astype(np.uint8).reshape(frames, 112, 112)
    pcm = np.zeros(int(seconds * asd.AUDIO_SR), dtype=np.float32)
    return faces, pcm


def reference(setup, seconds=7.4):
    """The scores PyTorch on the processor gives, with nothing on DirectML."""
    setup["card"](None)
    asd._reset()
    got = asd.score_track(*track(seconds))
    asd._reset()
    return got


# ---- CUDA, XPU and the processor: exactly as before -----------------------------------


def test_without_directml_the_torch_model_loads_on_torch_device(setup):
    setup["card"](None)
    asd.score_track(*track())
    assert [m.device for m in setup["made"]] == ["cuda"]
    assert setup["state"]["opened"] == [] and setup["pins"] == []
    assert "loaded on cuda" in setup["capsys"].readouterr().out
    assert asd.ran_on() == "cuda"


def test_the_real_card_check_follows_gpu_backend(monkeypatch):
    for answer, want in ((("cuda", "NVIDIA GeForce RTX 3060", 0), None), (("xpu", "Intel Arc", 0), None),
                         (("cpu", "no card", None), None), (("directml", CARD[0], CARD[1]), CARD)):
        monkeypatch.setattr(core_gpu, "gpu_backend", lambda config=None, a=answer: a)
        assert REAL_DIRECTML_CARD() == want


# ---- DirectML -------------------------------------------------------------------------


def test_directml_runs_the_copy_and_never_cuda(setup):
    want = reference(setup)
    before = len(setup["made"])
    setup["card"](CARD)
    got = asd.score_track(*track())
    assert setup["state"]["opened"] == [(str(setup["copy"]), 1)]
    assert len(setup["made"]) == before  # no PyTorch model at all, so nothing on CUDA
    np.testing.assert_array_equal(got, want)
    assert setup["pins"] == []
    out = setup["capsys"].readouterr().out
    assert f"loaded on GPU (DirectML) on {CARD[0]}" in out
    assert asd.ran_on() == f"GPU (DirectML) on {CARD[0]}"


def test_directml_takes_smaller_calls_and_the_scores_do_not_change(setup):
    faces, pcm = track(70)
    setup["card"](None)
    want = asd.score_track(faces, pcm)
    asd._reset()
    setup["card"](CARD)
    got = asd.score_track(faces, pcm)
    np.testing.assert_array_equal(got, want)
    runs = setup["state"]["session"].runs
    assert max(n * t for n, t, _h, _w in runs) <= asd._DML_CALL_FRAMES == 750
    batches = setup["made"][0].shapes
    assert max(n * t for n, t, _h, _w in batches) == 1500  # PyTorch's batches are unchanged
    assert len(runs) > len(batches)


@pytest.mark.parametrize("break_it, why", [
    (lambda s: s["copy"].unlink(), "talknet.onnx is not installed; run python scripts/export_talknet_onnx.py"),
    (lambda s: s["copy"].write_bytes(b"talknet grapH"), "talknet.onnx is not the file this version expects"),
    (lambda s: s["copy"].write_bytes(b"longer than the record"), "is not the file this version expects (size)"),
])
def test_a_missing_or_wrong_copy_runs_on_the_processor(setup, break_it, why):
    want = reference(setup)
    break_it(setup)
    setup["card"](CARD)
    got = asd.score_track(*track())
    np.testing.assert_array_equal(got, want)
    assert setup["state"]["opened"] == []
    assert setup["made"][-1].device == "cpu"
    assert why in setup["capsys"].readouterr().out
    assert setup["pins"] == [] and dml.failed(asd.STAGE) is None  # a missing file is not DirectML failing


def test_a_copy_not_in_the_manifest_runs_on_the_processor(setup):
    asd.ONNX_MANIFEST.write_text(json.dumps({"models": {}}))
    setup["card"](CARD)
    asd.score_track(*track())
    assert "talknet.onnx is not listed in talknet-onnx.json" in setup["capsys"].readouterr().out
    assert setup["made"][-1].device == "cpu"


def test_directml_failing_at_load_runs_on_the_processor(setup, monkeypatch):
    def broken(path, device_id):
        raise RuntimeError("DirectML did not start on adapter 1")

    monkeypatch.setattr(asd, "open_directml", broken)
    setup["card"](CARD)
    asd.score_track(*track())
    assert [m.device for m in setup["made"]] == ["cpu"]
    assert "DirectML failed: RuntimeError: DirectML did not start" in setup["capsys"].readouterr().out
    assert dml.failed(asd.STAGE) and setup["pins"] == []
    # The next load in this run goes straight to the processor.
    asd._reset()
    asd.score_track(*track())
    assert "DirectML failed earlier in this run" in setup["capsys"].readouterr().out


def test_the_load_hook_fails_directml(setup, monkeypatch):
    monkeypatch.setenv(asd.FAIL_ENV, "load")
    setup["card"](CARD)
    asd.score_track(*track())
    assert setup["state"]["opened"] == [] and [m.device for m in setup["made"]] == ["cpu"]
    assert "injected DirectML failure while loading" in setup["capsys"].readouterr().out


@pytest.mark.parametrize("session, said", [
    (FakeSession(fail_at=3), "887A0005"),
    (FakeSession(nan_at=2), "non-finite scores"),
    (None, "injected DirectML failure partway"),
])
@pytest.mark.parametrize("seconds", [7.4, 70])  # 70 s: the second call is half of a batch
def test_directml_failing_partway_finishes_on_the_processor(setup, monkeypatch, session, said, seconds):
    if session is not None:  # a fresh one per run: it counts its runs
        session = FakeSession(session.fail_at, session.nan_at)
    faces, pcm = track(seconds)
    want = reference(setup, seconds)
    if session is None:
        monkeypatch.setenv(asd.FAIL_ENV, "2")
    else:
        setup["state"]["session"] = session
    setup["card"](CARD)
    got = asd.score_track(faces, pcm)
    np.testing.assert_array_equal(got, want)  # the failed batch ran again on the processor
    assert setup["made"][-1].device == "cpu"
    assert said in setup["capsys"].readouterr().out
    assert said in dml.failed(asd.STAGE)
    assert setup["pins"] == []
    assert asd.ran_on().startswith("CPU (DirectML failed:")


def test_an_error_that_is_not_about_the_card_is_raised(setup, monkeypatch):
    setup["card"](CARD)
    monkeypatch.setattr(asd, "mfcc", lambda pcm: (_ for _ in ()).throw(ValueError("bad audio")))
    with pytest.raises(ValueError, match="bad audio"):
        asd.score_track(*track())
    assert dml.failed(asd.STAGE) is None


def test_the_bug_report_names_where_speaker_detection_ran(setup, monkeypatch):
    from server import feedback

    setup["card"](CARD)
    asd.score_track(*track())
    monkeypatch.setattr("core.yolo.describe", lambda: {"tracking": "x"})
    assert feedback._tracking()["speaker_detection"] == f"GPU (DirectML) on {CARD[0]}"


def test_open_directml_proves_the_session(monkeypatch):
    class Session:
        def __init__(self, out):
            self.out = out

        def run(self, _names, feeds):
            assert feeds["mfcc"].shape == (1, 100, 13) and feeds["faces"].shape == (1, 25, 112, 112)
            assert feeds["around"].shape == (4, 112, 112)
            return [self.out]

    monkeypatch.setattr(dml, "session", lambda path, device_id: Session(np.zeros(25, np.float32)))
    assert asd.open_directml("x.onnx", 1) is not None
    monkeypatch.setattr(dml, "session", lambda path, device_id: Session(np.full(25, np.nan, np.float32)))
    with pytest.raises(RuntimeError, match="non-finite"):
        asd.open_directml("x.onnx", 1)
    monkeypatch.setattr(dml, "session", lambda path, device_id: Session(np.zeros(3, np.float32)))
    with pytest.raises(RuntimeError, match="test inference"):
        asd.open_directml("x.onnx", 1)


def test_preflight_asks_without_loading_the_model(setup, monkeypatch):
    # Off DirectML there is nothing to say; on it, the copy and what already
    # failed in this run decide, and no session or network is made for it.
    assert asd.card_state() is None
    monkeypatch.setattr(asd, "_directml_card", lambda: CARD)
    assert asd.card_state() == "ready"
    dml.mark_failed(asd.STAGE, "887A0005")
    assert asd.card_state() == "failed"
    dml._reset()
    asd.ONNX_MANIFEST.write_text("{}")
    assert asd.card_state() == "missing"
    assert asd._runner is None
