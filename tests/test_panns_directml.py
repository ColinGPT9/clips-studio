"""Game sounds on AMD and Intel cards: analysis/panns.py on DirectML (#227, #296).

On CUDA, XPU and the processor nothing may change: the PyTorch network loads
on core.gpu.torch_device() and takes the sound itself. Under DirectML the ONNX
copy (panns.onnx) runs on the card, and every problem moves game sounds to
PyTorch on the processor, never to CUDA and never through
mark_gpu_unusable(). These use a tiny stand-in network and a fake ONNX
session; the export tests are in tests/test_export_panns_onnx.py.
"""

from __future__ import annotations

import hashlib
import json

import pytest

np = pytest.importorskip("numpy", reason="CI's light install has no numpy")
torch = pytest.importorskip("torch", reason="CI's light install has no torch")

from analysis import panns  # noqa: E402
from core import binaries, dml  # noqa: E402
from core import gpu as core_gpu  # noqa: E402

CARD = ("AMD Radeon RX 9060 XT", 1)
# Taken at import, before conftest's fixture keeps every test off DirectML.
REAL_DIRECTML_CARD = panns._directml_card


class FakeNetwork:
    """Split like the real one: logmel() then classify(). What it answers
    depends on every sample's window, so a batch that is lost, run twice or
    out of order shows."""

    def __init__(self, device):
        self.device, self.waves = device, 0

    def logmel(self, wave):
        return wave.reshape(len(wave), 1, -1, panns.MEL_BINS) * 2.0

    def classify(self, x):
        return x.mean(dim=(1, 2, 3))[:, None].repeat(1, panns.CLASSES)

    def __call__(self, wave):
        self.waves += 1
        return self.classify(self.logmel(wave))


class FakeSession:
    """An ONNX Runtime session: `fail_at` (1-based run number) raises like a
    driver reset, `nan_at` returns NaN instead."""

    def __init__(self, fail_at=None, nan_at=None):
        self.runs = []
        self.fail_at, self.nan_at = fail_at, nan_at

    def run(self, _names, feeds):
        mel = feeds["logmel"]
        self.runs.append(mel.shape)
        assert list(feeds) == ["logmel"] and mel.dtype == np.float32
        if self.fail_at and len(self.runs) >= self.fail_at:
            raise RuntimeError("887A0005 the GPU device instance has been suspended")
        out = FakeNetwork("card").classify(torch.from_numpy(mel)).numpy()
        if self.nan_at and len(self.runs) >= self.nan_at:
            out = np.full_like(out, np.nan)
        return [out]


@pytest.fixture
def setup(monkeypatch, tmp_path, capsys):
    """Stand-in networks, a panns.onnx with a manifest that matches it, a fake
    DirectML session and a record of every GPU switch touched."""
    made = []

    def torch_model(device, weights=None):
        made.append(FakeNetwork(device))
        return made[-1]

    copy = tmp_path / "panns.onnx"
    copy.write_bytes(b"panns graph")
    manifest = tmp_path / "panns-onnx.json"
    manifest.write_text(json.dumps({"models": {"panns.onnx": {
        "size": copy.stat().st_size, "sha256": hashlib.sha256(copy.read_bytes()).hexdigest()}}}))
    pins = []
    state = {"session": FakeSession(), "opened": []}

    def open_directml(path, device_id):
        state["opened"].append((path, device_id))
        return state["session"]

    monkeypatch.setattr(panns, "_torch_model", torch_model)
    monkeypatch.setattr(panns, "ONNX_MANIFEST", manifest)
    monkeypatch.setattr(panns, "open_directml", open_directml)
    monkeypatch.setattr(binaries, "onnx_weights",
                        lambda name: str(copy) if name == "panns.onnx" and copy.exists() else None)
    monkeypatch.setattr(core_gpu, "mark_gpu_unusable", lambda reason: pins.append(reason))
    # Nothing reaches a real card in these tests: "cuda" only where a test asks.
    monkeypatch.setattr(core_gpu, "torch_device", lambda: "cpu")
    monkeypatch.delenv(panns.FAIL_ENV, raising=False)
    panns._reset()
    dml._reset()

    def card(value):
        monkeypatch.setattr(panns, "_directml_card", lambda: value)

    yield {"made": made, "copy": copy, "pins": pins, "state": state, "card": card, "capsys": capsys}
    panns._reset()
    dml._reset()


WINDOWS = np.arange(75 * panns.MEL_BINS * 4, dtype=np.float32).reshape(75, -1) / 1e4


def reference():
    return FakeNetwork("cpu")(torch.from_numpy(WINDOWS)).numpy()


# ---- CUDA, XPU and the processor: exactly as before -----------------------------------


@pytest.mark.parametrize("device", ["cuda", "xpu", "cpu"])
def test_without_directml_the_network_loads_on_torch_device(setup, monkeypatch, device):
    monkeypatch.setattr(core_gpu, "torch_device", lambda: device)
    setup["card"](None)
    runner = panns._load()
    assert runner.kind == "torch" and runner.device == device
    assert [m.device for m in setup["made"]] == [device]
    assert panns._load() is runner  # loaded once
    assert setup["state"]["opened"] == [] and setup["pins"] == []
    assert f"Game sounds (PANNs) loaded on {device}\n" in setup["capsys"].readouterr().out
    assert panns.ran_on() == device


def test_without_directml_the_network_takes_the_sound_itself(setup):
    setup["card"](None)
    np.testing.assert_array_equal(panns.tag(WINDOWS), reference())
    assert setup["made"][0].waves == 3  # 75 windows, 32 at a time


def test_the_real_card_check_follows_gpu_backend(monkeypatch):
    for answer, want in ((("cuda", "NVIDIA GeForce RTX 3060", 0), None), (("xpu", "Intel Arc", 0), None),
                         (("cpu", "no card", None), None), (("directml", CARD[0], CARD[1]), CARD)):
        monkeypatch.setattr(core_gpu, "gpu_backend", lambda config=None, a=answer: a)
        assert REAL_DIRECTML_CARD() == want


# ---- DirectML -------------------------------------------------------------------------


def test_directml_runs_the_copy_and_never_cuda(setup, monkeypatch):
    monkeypatch.setattr(core_gpu, "torch_device", lambda: pytest.fail("asked for the PyTorch device"))
    setup["card"](CARD)
    np.testing.assert_array_equal(panns.tag(WINDOWS), reference())
    assert setup["state"]["opened"] == [(str(setup["copy"]), 1)]
    assert [s[0] for s in setup["state"]["session"].runs] == [32, 32, 11]
    # One PyTorch network, on the processor, for the sound-to-log-mel step only.
    assert [(m.device, m.waves) for m in setup["made"]] == [("cpu", 0)]
    assert setup["pins"] == []
    assert f"Game sounds (PANNs) loaded on GPU (DirectML) on {CARD[0]}" in setup["capsys"].readouterr().out
    assert panns.ran_on() == f"GPU (DirectML) on {CARD[0]}"


def test_no_windows_gives_no_rows(setup):
    setup["card"](CARD)
    assert panns.tag(np.zeros((0, 64), np.float32)).shape == (0, panns.CLASSES)


@pytest.mark.parametrize("break_it, why", [
    (lambda s: s["copy"].unlink(), "panns.onnx is not installed; run python scripts/export_panns_onnx.py"),
    (lambda s: s["copy"].write_bytes(b"panns grapH"), "panns.onnx is not the file this version expects"),
    (lambda s: s["copy"].write_bytes(b"longer than the record"), "is not the file this version expects (size)"),
    (lambda s: panns.ONNX_MANIFEST.write_text('{"models": {}}'), "panns.onnx is not listed in panns-onnx.json"),
])
def test_a_missing_or_wrong_copy_runs_on_the_processor(setup, monkeypatch, break_it, why):
    monkeypatch.setattr(core_gpu, "torch_device", lambda: "cuda")
    break_it(setup)
    setup["card"](CARD)
    np.testing.assert_array_equal(panns.tag(WINDOWS), reference())
    assert setup["state"]["opened"] == [] and [m.device for m in setup["made"]] == ["cpu"]
    assert why in setup["capsys"].readouterr().out
    assert setup["pins"] == [] and dml.failed(panns.STAGE) is None  # a missing file is not DirectML failing


def test_directml_failing_at_load_runs_on_the_processor(setup, monkeypatch):
    def broken(path, device_id):
        raise RuntimeError("DirectML did not start on adapter 1")

    monkeypatch.setattr(panns, "open_directml", broken)
    setup["card"](CARD)
    np.testing.assert_array_equal(panns.tag(WINDOWS), reference())
    assert [m.device for m in setup["made"]] == ["cpu"]  # the one already loaded for its front end
    assert "DirectML failed: RuntimeError: DirectML did not start" in setup["capsys"].readouterr().out
    assert dml.failed(panns.STAGE) and setup["pins"] == []
    # The next load in this run goes straight to the processor.
    panns._reset()
    panns.tag(WINDOWS)
    assert "DirectML failed earlier in this run" in setup["capsys"].readouterr().out


def test_the_load_hook_fails_directml(setup, monkeypatch):
    monkeypatch.setenv(panns.FAIL_ENV, "load")
    setup["card"](CARD)
    panns.tag(WINDOWS)
    assert setup["state"]["opened"] == [] and [m.device for m in setup["made"]] == ["cpu"]
    assert "injected DirectML failure while loading" in setup["capsys"].readouterr().out


@pytest.mark.parametrize("session, said", [
    (FakeSession(fail_at=2), "887A0005"),
    (FakeSession(nan_at=2), "non-finite probabilities"),
    (None, "injected DirectML failure partway"),
])
def test_directml_failing_partway_finishes_on_the_processor(setup, monkeypatch, session, said):
    if session is None:
        monkeypatch.setenv(panns.FAIL_ENV, "2")
    else:
        setup["state"]["session"] = session
    setup["card"](CARD)
    np.testing.assert_array_equal(panns.tag(WINDOWS), reference())  # the failed batch ran again
    assert [(m.device, m.waves) for m in setup["made"]] == [("cpu", 2)]
    assert said in setup["capsys"].readouterr().out
    assert said in dml.failed(panns.STAGE)
    assert setup["pins"] == []
    assert panns.ran_on().startswith("CPU (DirectML failed:")


def test_broken_audio_is_not_the_cards_fault(setup):
    setup["card"](CARD)
    windows = WINDOWS.copy()
    windows[3, 5] = np.nan
    got = panns.tag(windows)
    assert np.isnan(got[3]).all() and np.isfinite(np.delete(got, 3, axis=0)).all()
    assert dml.failed(panns.STAGE) is None


def test_the_bug_report_names_where_game_sounds_ran(setup, monkeypatch):
    from server import feedback

    monkeypatch.setattr("core.yolo.describe", lambda: {"tracking": "x"})
    assert "game_sounds" not in feedback._tracking()
    setup["card"](CARD)
    panns.tag(WINDOWS)
    assert feedback._tracking()["game_sounds"] == f"GPU (DirectML) on {CARD[0]}"


def test_open_directml_proves_the_session(monkeypatch):
    class Session:
        def __init__(self, out):
            self.out = out

        def run(self, _names, feeds):
            assert feeds["logmel"].shape == (1, 1, 201, 64) and feeds["logmel"].dtype == np.float32
            return [self.out]

    def gives(out):
        monkeypatch.setattr(dml, "session", lambda path, device_id: Session(out))

    gives(np.zeros((1, 527), np.float32))
    assert panns.open_directml("x.onnx", 1) is not None
    gives(np.full((1, 527), np.nan, np.float32))
    with pytest.raises(RuntimeError, match="non-finite"):
        panns.open_directml("x.onnx", 1)
    gives(np.zeros((1, 3), np.float32))
    with pytest.raises(RuntimeError, match="test inference"):
        panns.open_directml("x.onnx", 1)


def test_preflight_asks_without_loading_the_model(setup, monkeypatch):
    # Off DirectML there is nothing to say; on it, the copy and what already
    # failed in this run decide, and no session or network is made for it.
    assert panns.card_state() is None
    monkeypatch.setattr(panns, "_directml_card", lambda: CARD)
    assert panns.card_state() == "ready"
    dml.mark_failed(panns.STAGE, "887A0005")
    assert panns.card_state() == "failed"
    dml._reset()
    panns.ONNX_MANIFEST.write_text("{}")
    assert panns.card_state() == "missing"
    assert panns._runner is None
