"""The YOLO models on AMD and Intel cards: core/yolo.py (#227, #296).

On CUDA, XPU and the processor nothing may change: the .pt loads and predicts
exactly as before. Under DirectML the ONNX copy runs on the card, with every
fallback going to the .pt on the processor and never to mark_gpu_unusable().
Most tests use a fake ultralytics; the last ones run the real one, with the
DirectML session swapped for a CPU one where onnxruntime-directml is absent.
"""

from __future__ import annotations

import hashlib
import inspect
import json
import sys
import types
from pathlib import Path
from typing import ClassVar

import pytest

from core import binaries, dml, yolo
from core import gpu as core_gpu

ROOT = Path(__file__).resolve().parent.parent
CARD = ("AMD Radeon RX 9060 XT", 1)
# Taken at import, before conftest's fixture keeps every test off DirectML.
REAL_DIRECTML_CARD = yolo.directml_card


class Result:
    """One ultralytics Results, as far as the callers read it."""

    boxes: ClassVar[list] = []
    keypoints = None

    def __init__(self, src: str):
        self.src = src


class FakeYolo:
    """Records how it was made and every predict call. A path in `failing`
    raises on predict: for the .onnx a DirectMLError, as the real backend's
    forward() raises for an ONNX Runtime error. The frame "bad" raises a
    ValueError on any model (an error that is not about the card)."""

    made: ClassVar[list] = []
    failing: ClassVar[set] = set()

    def __init__(self, path, task=None):
        self.path, self.task = str(path), task
        self.calls = []
        self.devices = []
        self.names = {0: "person"}
        type(self).made.append(self)

    def to(self, device):
        self.devices.append(device)
        return self

    def predict(self, frame, **kw):
        self.calls.append((frame, kw))
        if isinstance(frame, str) and frame == "bad":
            raise ValueError("the frame is empty")
        if any(self.path.endswith(f) for f in type(self).failing):
            error = RuntimeError("887A0005 the GPU device instance has been suspended")
            if self.path.endswith(".onnx"):
                raise dml.DirectMLError(f"RuntimeError: {error}") from error
            raise error
        return [Result(Path(self.path).name)]


@pytest.fixture
def fake(monkeypatch, tmp_path, capsys):
    """A fake ultralytics, a weights folder with both files of each model and a
    manifest that matches them, and the DirectML answer of `fake(card)`."""
    pytest.importorskip("numpy", reason="CI's light install has no numpy")

    class Yolo(FakeYolo):
        made: ClassVar[list] = []
        failing: ClassVar[set] = set()

    monkeypatch.setitem(sys.modules, "ultralytics", types.SimpleNamespace(YOLO=Yolo))
    record = {}
    for pt in ("yolov8n-pose.pt", "yolov8n.pt", "BODD_yolov8n_0001.pt"):
        (tmp_path / pt).write_bytes(b"pt " + pt.encode())
        onnx = tmp_path / yolo.onnx_name(pt)
        onnx.write_bytes(b"onnx " + pt.encode())
        record[onnx.name] = {"size": onnx.stat().st_size, "sha256": hashlib.sha256(onnx.read_bytes()).hexdigest()}
    manifest = tmp_path / "vision-onnx.json"
    manifest.write_text(json.dumps({"models": record}), encoding="utf-8")
    monkeypatch.setattr(yolo, "MANIFEST", manifest)
    monkeypatch.setattr(binaries, "_find_weights",
                        lambda filename: str(tmp_path / filename) if (tmp_path / filename).exists() else None)
    monkeypatch.setattr(yolo, "_install", lambda: None)
    monkeypatch.delenv(yolo.FAIL_ENV, raising=False)
    pins = []
    monkeypatch.setattr(core_gpu, "mark_gpu_unusable", lambda reason: pins.append(reason))
    yolo._reset()
    dml._reset()

    def apply(card=CARD):
        monkeypatch.setattr(yolo, "directml_card", lambda: card)
        return types.SimpleNamespace(Yolo=Yolo, folder=tmp_path, pins=pins, out=capsys)

    yield apply
    yolo._reset()
    dml._reset()


# ---- which backend ---------------------------------------------------------------------


@pytest.mark.parametrize("kind, want", [
    ("cuda", None), ("xpu", None), ("cpu", None), ("directml", ("AMD Radeon RX 9060 XT", 1)),
])
def test_only_the_directml_backend_moves_the_models(monkeypatch, kind, want):
    real = REAL_DIRECTML_CARD
    monkeypatch.setattr(core_gpu, "gpu_backend",
                        lambda config=None: (kind, "AMD Radeon RX 9060 XT", 1 if kind == "directml" else 0))
    assert real() == want


def test_a_backend_that_cannot_be_read_keeps_todays_path(monkeypatch):
    real = REAL_DIRECTML_CARD

    def broken(config=None):
        raise RuntimeError("no adapters")

    monkeypatch.setattr(core_gpu, "gpu_backend", broken)
    assert real() is None


def test_load_says_none_off_directml(fake):
    f = fake(None)
    assert yolo.load("yolov8n-pose.pt") is None
    assert f.Yolo.made == []


@pytest.mark.parametrize("device", ["cuda", "xpu", "cpu"])
def test_the_tracker_is_unchanged_on_cuda_xpu_and_the_cpu(fake, monkeypatch, device):
    """Today's .pt object, today's device and today's predict arguments."""
    pytest.importorskip("cv2", reason="CI's light install has no OpenCV")
    from video import tracker

    f = fake(None)
    monkeypatch.setattr(core_gpu, "_DEVICE", device)
    monkeypatch.setattr(core_gpu, "_REASON", "test card")
    monkeypatch.setattr(core_gpu, "_PINNED_REASON", None)
    monkeypatch.setattr(tracker, "_model", None)
    monkeypatch.setattr(tracker, "_model_device", None)
    model = tracker._get_model("yolov8n-pose.pt")
    assert type(model) is f.Yolo and model.path.endswith("yolov8n-pose.pt")
    assert model.devices == ([] if device == "cpu" else [device])
    model.calls.clear()
    frame = object()
    tracker._detect(model, frame, 0.4)
    assert model.calls == [(frame, {"classes": [0], "conf": 0.4, "device": device, "verbose": False})]
    assert f.pins == []


@pytest.mark.parametrize("device", ["cuda", "cpu"])
def test_sports_are_unchanged_on_cuda_and_the_cpu(fake, monkeypatch, device):
    pytest.importorskip("cv2", reason="CI's light install has no OpenCV")
    from sports.basketball.crop import sources
    from sports.soccer import ball

    f = fake(None)
    monkeypatch.setattr(core_gpu, "_DEVICE", device)
    monkeypatch.setattr(ball, "_models", {})
    model = ball._model("yolov8n.pt")
    assert type(model) is f.Yolo and model.devices == ([] if device == "cpu" else [device])
    assert ball._model("yolov8n.pt", augment=True) is model

    class Frame:
        shape = (1080, 1920, 3)

    frame = Frame()
    ball.detect(model, frame, 1280)
    assert model.calls[-1] == (frame, {"classes": [0, 32], "conf": ball.BALL_CONF, "imgsz": 1280,
                                       "device": device, "verbose": False})
    sources._predict(model, frame, 960, 0.1, [0], augment=True)
    assert model.calls[-1] == (frame, {"classes": [0], "conf": 0.1, "imgsz": 960, "device": device,
                                       "verbose": False, "augment": True})


# ---- DirectML --------------------------------------------------------------------------


def test_directml_runs_the_onnx_copy_with_the_torch_side_on_the_cpu(fake, monkeypatch):
    """On the forced NVIDIA test PC torch_device() still says "cuda"; the
    DirectML model must predict on "cpu" whatever the caller passed."""
    pytest.importorskip("cv2", reason="CI's light install has no OpenCV")
    from video import tracker

    f = fake()
    monkeypatch.setattr(core_gpu, "_DEVICE", "cuda")
    monkeypatch.setattr(tracker, "_model", None)
    monkeypatch.setattr(tracker, "_model_device", None)
    model = tracker._get_model("yolov8n-pose.pt")
    assert isinstance(model, yolo.Detector) and model.kind == "directml" and model.card == CARD[0]
    assert model.yolo.path.endswith("yolov8n-pose.onnx") and model.yolo.task == "pose"
    assert tracker.model_device() == "cpu"
    frame = object()
    tracker._detect(model, frame, 0.4)
    assert model.yolo.calls[-1] == (frame, {"classes": [0], "conf": 0.4, "device": "cpu", "verbose": False})
    assert model.names == {0: "person"}
    assert "Tracking: GPU (DirectML) on AMD Radeon RX 9060 XT" in f.out.readouterr().out
    assert f.pins == [] and dml.failed(yolo.TRACKING) is None


def test_a_failure_at_load_uses_the_pt_on_the_cpu(fake):
    f = fake()
    f.Yolo.failing.add("yolov8n-pose.onnx")
    det = yolo.load("yolov8n-pose.pt", yolo.TRACKING)
    assert det.kind == "pt" and det.device == "cpu" and det.yolo.path.endswith("yolov8n-pose.pt")
    assert det.yolo.devices == []
    assert "887A0005" in dml.failed(yolo.TRACKING)
    assert "Tracking: CPU (DirectML failed: RuntimeError: 887A0005" in f.out.readouterr().out
    assert f.pins == []
    # The next load in this run goes straight to the CPU.
    f.Yolo.made.clear()
    again = yolo.load("yolov8n-pose.pt", yolo.TRACKING)
    assert again.kind == "pt" and [m.path[-3:] for m in f.Yolo.made] == [".pt"]


def test_a_failure_mid_job_reruns_the_same_frame_on_the_cpu(fake):
    f = fake()
    det = yolo.load("yolov8n.pt", yolo.SPORTS)
    assert det.kind == "directml"
    first = det.predict("frame 1", conf=0.1, device="cuda")
    assert first[0].src == "yolov8n.onnx"
    f.Yolo.failing.add("yolov8n.onnx")
    second = det.predict("frame 2", conf=0.1, device="cuda")
    assert second[0].src == "yolov8n.pt"
    assert det.kind == "pt" and det.device == "cpu"
    assert det.yolo.calls == [("frame 2", {"conf": 0.1, "device": "cpu"})]
    assert "887A0005" in dml.failed(yolo.SPORTS) and dml.failed(yolo.TRACKING) is None
    assert "DirectML failed partway" in f.out.readouterr().out
    assert det.predict("frame 3", conf=0.1)[0].src == "yolov8n.pt"
    assert f.pins == []


def test_a_failure_of_the_pt_after_the_swap_is_not_hidden(fake):
    f = fake()
    det = yolo.load("yolov8n.pt", yolo.SPORTS)
    f.Yolo.failing |= {"yolov8n.onnx", "yolov8n.pt"}
    with pytest.raises(RuntimeError, match="887A0005"):
        det.predict("frame")


def test_an_error_that_is_not_about_the_card_is_raised_as_it_is(fake):
    """A bad frame raises on the .pt too: it must not move the stage to the
    processor for the rest of the run."""
    f = fake()
    det = yolo.load("yolov8n-pose.pt")
    with pytest.raises(ValueError, match="the frame is empty"):
        det.predict("bad")
    assert det.kind == "directml" and dml.failed(yolo.TRACKING) is None
    assert det.predict("good")[0].src == "yolov8n-pose.onnx"
    assert "failed partway" not in f.out.readouterr().out


def test_non_finite_outputs_are_a_directml_error():
    np = pytest.importorskip("numpy", reason="CI's light install has no numpy")
    yolo._check_finite([np.zeros((1, 56, 8), np.float32), np.arange(3)])
    for bad in (np.nan, np.inf, -np.inf):
        out = np.zeros((1, 56, 8), np.float32)
        out[0, 4, 2] = bad
        with pytest.raises(dml.DirectMLError, match="non-finite"):
            yolo._check_finite([out])
    with pytest.raises(dml.DirectMLError):
        yolo._check_finite(np.full((2, 2), np.nan, np.float32))


def test_the_injected_failure_hook(fake, monkeypatch):
    fake()
    monkeypatch.setenv(yolo.FAIL_ENV, "2")
    det = yolo.load("yolov8n-pose.pt")
    assert det.predict("a")[0].src == "yolov8n-pose.onnx"
    assert det.predict("b")[0].src == "yolov8n-pose.pt"
    monkeypatch.setenv(yolo.FAIL_ENV, "load")
    dml._reset()
    assert yolo.load("yolov8n.pt").kind == "pt"


def test_a_missing_copy_uses_the_pt_on_the_cpu(fake):
    f = fake()
    (f.folder / "yolov8n-pose.onnx").unlink()
    det = yolo.load("yolov8n-pose.pt")
    assert det.kind == "pt" and det.yolo.path.endswith("yolov8n-pose.pt")
    out = f.out.readouterr().out
    assert "yolov8n-pose.onnx is not installed; run python scripts/export_vision_onnx.py" in out
    assert dml.failed(yolo.TRACKING) is None and f.pins == []


def test_an_installed_copy_never_names_the_script(fake, monkeypatch):
    f = fake()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    (f.folder / "yolov8n-pose.onnx").unlink()
    yolo.load("yolov8n-pose.pt")
    out = f.out.readouterr().out
    assert "is not installed" in out and "scripts/" not in out


def test_a_copy_with_the_wrong_hash_uses_the_pt_on_the_cpu(fake):
    f = fake()
    copy = f.folder / "yolov8n.onnx"
    copy.write_bytes(copy.read_bytes()[:-1] + b"X")  # same size, other bytes
    det = yolo.load("yolov8n.pt", yolo.SPORTS)
    assert det.kind == "pt"
    assert "yolov8n.onnx is not the file this version expects" in f.out.readouterr().out
    assert yolo.verified_onnx("yolov8n-pose.pt")[1] is None


def test_a_copy_the_manifest_does_not_list_is_not_used(fake, monkeypatch):
    f = fake()
    monkeypatch.setattr(yolo, "MANIFEST", f.folder / "nowhere.json")
    yolo._reset()
    assert yolo.load("yolov8n.pt").kind == "pt"


def test_registration_failure_uses_the_pt_without_marking_directml_failed(fake, monkeypatch):
    f = fake()

    def refuse():
        raise RuntimeError("ultralytics' ONNX backend is Something, not the one this version was built for")

    monkeypatch.setattr(yolo, "_install", refuse)
    # Preflight and the bug report say so before any job, and after one.
    assert yolo.tracking_state() == "unsupported"
    assert yolo.describe()["tracking"] == "CPU (the DirectML backend could not be set up)"
    det = yolo.load("yolov8n-pose.pt")
    assert det.kind == "pt"
    assert "the DirectML backend could not be set up" in f.out.readouterr().out
    assert dml.failed(yolo.TRACKING) is None
    assert yolo.describe()["tracking"].startswith("CPU (the DirectML backend could not be set up")


def test_the_report_says_where_tracking_actually_ran(fake, monkeypatch):
    f = fake()
    det = yolo.load("yolov8n-pose.pt")
    f.Yolo.failing.add("yolov8n-pose.onnx")
    det.predict("frame")
    assert yolo.describe()["tracking"].startswith("CPU (DirectML failed: RuntimeError: 887A0005")


def test_a_failed_install_is_remembered_for_preflight(monkeypatch):
    """The real _install: a backend map it does not know is reported."""
    pytest.importorskip("torch", reason="CI's light install has no PyTorch")
    pytest.importorskip("ultralytics", reason="CI's light install has no ultralytics")
    from ultralytics.nn.autobackend import AutoBackend

    monkeypatch.setattr(yolo, "_BACKEND_CLASS", None)
    monkeypatch.setattr(yolo, "_INSTALL_ERROR", None)
    monkeypatch.setitem(AutoBackend._BACKEND_MAP, "onnx", type("SomethingElse", (), {}))
    assert "SomethingElse" in yolo.backend_ready()
    assert "SomethingElse" in yolo._INSTALL_ERROR


def test_test_time_augmentation_keeps_ebard_on_the_pt(fake):
    """ultralytics augments .pt models only; on ONNX it would skip it silently."""
    pytest.importorskip("cv2", reason="CI's light install has no OpenCV")
    from sports.basketball.crop import sources
    from sports.soccer import ball

    f = fake()
    ball._models.clear()
    try:
        # Asked for with augmentation only: no DirectML session is made.
        tta_only = ball._model("BODD_yolov8n_0001.pt", augment=True)
        assert tta_only.kind == "pt" and [Path(m.path).name for m in f.Yolo.made] == ["BODD_yolov8n_0001.pt"]
        ball._models.clear()
        yolo._reset()
        plain = ball._model("BODD_yolov8n_0001.pt")
        tta = ball._model("BODD_yolov8n_0001.pt", augment=True)
        assert plain.kind == "directml" and tta.kind == "pt" and tta.device == "cpu"
        assert "test-time augmentation needs the .pt file" in f.out.readouterr().out
        assert ball._model("BODD_yolov8n_0001.pt", augment=True) is tta
        source = sources.EbardSource("BODD_yolov8n_0001.pt", balls=True, hoops=False, people=False, augment=True)
        assert source.model is tta
    finally:
        ball._models.clear()


def test_each_input_shape_gets_its_own_directml_session(monkeypatch):
    """DirectML is fast only on the first shape a session sees."""
    made = []
    monkeypatch.setattr(dml, "session", lambda weight, device_id: made.append((weight, device_id)) or f"s{len(made)}")
    backend = types.SimpleNamespace(_dml_sessions={}, _dml_spare="first", _dml_weight="m.onnx", _dml_device=1)
    assert yolo._session_for(backend, (1, 3, 384, 640)) == "first"
    assert yolo._session_for(backend, (1, 3, 384, 640)) == "first"
    assert yolo._session_for(backend, (1, 3, 736, 1280)) == "s1"
    assert made == [("m.onnx", 1)]
    for i in range(yolo.SHAPE_SESSIONS - 2):
        yolo._session_for(backend, (1, 3, 32, 32 * (i + 1)))
    assert len(backend._dml_sessions) == yolo.SHAPE_SESSIONS
    assert yolo._session_for(backend, (1, 3, 64, 2048)) == "first"  # past the cap: the first serves
    assert len(made) == yolo.SHAPE_SESSIONS - 1


def test_device_for():
    det = yolo.Detector(object(), "directml", "yolov8n.pt", yolo.SPORTS)
    assert yolo.device_for(det) == "cpu"
    assert yolo.device_for(object()) == core_gpu.torch_device()


def test_tracking_state_and_the_report(fake):
    fake(None)
    assert yolo.tracking_state() is None
    f = fake()
    assert yolo.tracking_state() == "ready"
    assert yolo.describe()["tracking"] == "GPU (DirectML) on AMD Radeon RX 9060 XT"
    yolo.load("yolov8n-pose.pt")
    assert yolo.describe()["models"] == {"yolov8n-pose.pt": "GPU (DirectML) on AMD Radeon RX 9060 XT"}
    (f.folder / "yolov8n-pose.onnx").unlink()
    yolo._reset()
    assert yolo.tracking_state() == "missing"
    dml.mark_failed(yolo.TRACKING, "device removed")
    assert yolo.tracking_state() == "failed"
    assert yolo.describe()["tracking"] == "CPU (DirectML failed)"


def test_the_feedback_report_names_where_tracking_runs(fake):
    from server import feedback

    fake()
    assert feedback._tracking()["tracking"] == "GPU (DirectML) on AMD Radeon RX 9060 XT"


def test_onnx_weights_finds_the_copy_beside_the_pt(monkeypatch, tmp_path):
    (tmp_path / "yolov8n.onnx").write_bytes(b"x")
    monkeypatch.setattr(binaries, "_search_roots", lambda folder: [tmp_path])
    assert binaries.onnx_weights("yolov8n.pt") == str(tmp_path / "yolov8n.onnx")
    assert binaries.onnx_weights("yolov8n.onnx") == str(tmp_path / "yolov8n.onnx")
    assert binaries.onnx_weights("not-a-model.pt") is None


def test_the_frozen_engine_check_names_a_missing_copy(tmp_path):
    sys.path.insert(0, str(ROOT / "scripts"))
    try:
        import build_installer
    finally:
        sys.path.remove(str(ROOT / "scripts"))
    internal = tmp_path / "_internal"
    (internal / "config").mkdir(parents=True)
    for name in ("yolov8n-pose.onnx", "yolov8n.onnx", "config/vision-onnx.json"):
        (internal / name).write_bytes(b"x")
    assert build_installer.missing_vision_onnx(tmp_path) == []
    (internal / "BODD_yolov8n_0001.pt").write_bytes(b"x")
    assert build_installer.missing_vision_onnx(tmp_path) == ["BODD_yolov8n_0001.onnx"]
    (internal / "yolov8n.onnx").unlink()
    assert "yolov8n.onnx" in build_installer.missing_vision_onnx(tmp_path)


def test_the_spec_bundles_and_checks_the_copies():
    spec = (ROOT / "clips-studio.spec").read_text(encoding="utf-8")
    assert '"config" / "vision-onnx.json"), "config")' in spec
    assert '_onnx_copy("BODD_yolov8n_0001.onnx")' in spec
    assert "digest != want[\"sha256\"]" in spec


# ---- the ultralytics internals DmlOnnxBackend relies on (the pin test) ----------------


def test_the_ultralytics_internals_are_the_ones_the_backend_was_written_for():
    """An ultralytics bump that moves any of this fails here, not in a job."""
    pytest.importorskip("torch", reason="CI's light install has no PyTorch")
    ultralytics = pytest.importorskip("ultralytics", reason="CI's light install has no ultralytics")
    from ultralytics.engine import model as engine_model
    from ultralytics.engine import predictor
    from ultralytics.nn.autobackend import AutoBackend
    from ultralytics.nn.backends.base import BaseBackend
    from ultralytics.nn.backends.onnx import ONNXBackend

    version = tuple(int(p) for p in ultralytics.__version__.split(".")[:3])
    assert (8, 4, 116) <= version < (8, 4, 119), ultralytics.__version__
    req = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    assert "ultralytics>=8.4.116,<8.4.119" in req

    # The map is a class dict, and "onnx" holds ONNXBackend (or ours, a subclass).
    entry = AutoBackend._BACKEND_MAP["onnx"]
    assert entry is ONNXBackend or (issubclass(entry, ONNXBackend) and entry.__name__ == "DmlOnnxBackend")
    assert "self._BACKEND_MAP[format](model, **backend_kwargs)" in inspect.getsource(AutoBackend.__init__)

    # What load_model sets, and what forward reads.
    load = inspect.getsource(ONNXBackend.load_model)
    for field in ("self.session =", "self.output_names =", "self.apply_metadata(", "self.dynamic =",
                  "self.fp16 =", "self.use_io_binding =", "check_requirements("):
        assert field in load, field
    forward = inspect.getsource(ONNXBackend.forward)
    for field in ("self.use_io_binding", "self.session.run(self.output_names", "self.format"):
        assert field in forward, field
    assert set(inspect.signature(ONNXBackend.__init__).parameters) >= {"weight", "device", "fp16", "format"}
    assert hasattr(BaseBackend, "apply_metadata")

    # Test-time augmentation reaches .pt models only (the TTA rule).
    assert 'if self.format == "pt":' in inspect.getsource(AutoBackend.forward)
    # A dynamic ONNX letterboxes like a .pt (minimum padding), and keeps the
    # caller's imgsz: the reason the copies are exported dynamic.
    pre = inspect.getsource(predictor.BasePredictor)
    assert 'getattr(self.model, "dynamic", False)' in pre
    # A change of device= rebuilds the predictor (why a Detector always
    # passes its own device).
    assert "self.predictor.args.device != args.get(\"device\"" in inspect.getsource(engine_model.Model.predict)


# ---- the real thing ----------------------------------------------------------------------


@pytest.fixture
def real_copy(monkeypatch):
    """The real ultralytics with the repo's own yolov8n.pt and its ONNX copy.
    Where this onnxruntime has no DirectML, core.dml.session makes a CPU
    session instead: the subclass, the registration and ultralytics' code
    around it are what is under test."""
    pytest.importorskip("torch", reason="CI's light install has no PyTorch")
    pytest.importorskip("ultralytics", reason="CI's light install has no ultralytics")
    ort = pytest.importorskip("onnxruntime", reason="CI's light install has no ONNX Runtime")
    np = pytest.importorskip("numpy")
    pt, onnx = binaries.yolo_weights("yolov8n.pt"), binaries.onnx_weights("yolov8n.pt")
    if not Path(pt).is_file() or onnx is None:
        pytest.skip("yolov8n.pt or its ONNX copy is not in this checkout (scripts/export_vision_onnx.py)")
    if yolo.verified_onnx("yolov8n.pt")[1]:
        pytest.skip("yolov8n.onnx is not the file config/vision-onnx.json records")
    if not dml.available():
        monkeypatch.setattr(dml, "session", lambda model, device_id, *a, **k: ort.InferenceSession(
            str(model), providers=["CPUExecutionProvider"]))
    import ultralytics.nn.backends.onnx as ult_onnx

    asked = []
    monkeypatch.setattr(ult_onnx, "check_requirements", lambda *a, **k: asked.append(a))
    monkeypatch.setattr(yolo, "directml_card", lambda: ("test card", 0))
    dml._reset()
    yolo._reset()
    yield types.SimpleNamespace(np=np, pt=pt, asked=asked)
    yolo._reset()
    dml._reset()


def test_the_real_onnx_copy_gives_the_pt_answer(real_copy):
    from ultralytics import YOLO

    np = real_copy.np
    rng = np.random.default_rng(0)
    frame = (rng.random((360, 640, 3)) * 255).astype(np.uint8)
    frame[100:300, 200:320] = 40  # something box-shaped
    det = yolo.load("yolov8n.pt", yolo.SPORTS)
    assert det.kind == "directml", det.why
    from ultralytics.nn.autobackend import AutoBackend

    assert AutoBackend._BACKEND_MAP["onnx"].__name__ == "DmlOnnxBackend"
    backend = det.yolo.predictor.model.backend
    assert type(backend).__name__ == "DmlOnnxBackend" and backend.dynamic and not backend.use_io_binding
    assert real_copy.asked == []  # never ultralytics' pip-running requirement check

    got = det.predict(frame, conf=0.01, imgsz=640, device="cuda", verbose=False)[0]
    want = YOLO(real_copy.pt).predict(frame, conf=0.01, imgsz=640, device="cpu", verbose=False)[0]
    assert str(got.boxes.xyxy.device) == "cpu"
    assert got.orig_shape == want.orig_shape
    assert len(got.boxes) == len(want.boxes)
    if len(want.boxes):
        assert np.allclose(got.boxes.xyxy.numpy(), want.boxes.xyxy.numpy(), atol=1.0)
        assert np.allclose(got.boxes.conf.numpy(), want.boxes.conf.numpy(), atol=0.01)
    assert det.names == YOLO(real_copy.pt).names
    # One session per input shape: the 384x640 one from loading served this
    # frame; another size gets its own.
    assert list(backend._dml_sessions) == [(1, 3, 384, 640)]
    det.predict(frame, conf=0.25, imgsz=320, verbose=False)
    assert list(backend._dml_sessions) == [(1, 3, 384, 640), (1, 3, 192, 320)]


def test_an_onnx_file_nobody_registered_keeps_ultralytics_own_loading(real_copy, tmp_path):
    import shutil

    from ultralytics import YOLO

    yolo.load("yolov8n.pt", yolo.SPORTS)  # installs the backend
    other = tmp_path / "other.onnx"
    shutil.copyfile(binaries.onnx_weights("yolov8n.pt"), other)
    model = YOLO(str(other), task="detect")
    model.predict(real_copy.np.zeros((64, 64, 3), real_copy.np.uint8), device="cpu", verbose=False)
    assert model.predictor.model.backend.session.get_providers() == ["CPUExecutionProvider"]
    assert real_copy.asked, "ultralytics' own load_model ran (its requirement check is the sign)"


def test_a_card_that_returns_nan_moves_the_job_to_the_processor(real_copy, monkeypatch):
    """A bad driver can return NaN without an error; ultralytics' NMS would
    drop those boxes and the tracker would see no one. It counts as DirectML
    failing: the same frame reruns on the .pt on the processor."""
    from ultralytics import YOLO

    np = real_copy.np
    state = {"nan": False}
    real_session = dml.session

    class Session:
        def __init__(self, inner):
            self.inner = inner

        def __getattr__(self, attr):
            return getattr(self.inner, attr)

        def run(self, names, feeds, *a, **k):
            out = self.inner.run(names, feeds, *a, **k)
            return [np.full_like(o, np.nan) for o in out] if state["nan"] else out

    monkeypatch.setattr(dml, "session", lambda *a, **k: Session(real_session(*a, **k)))
    frame = (np.random.default_rng(1).random((360, 640, 3)) * 255).astype(np.uint8)
    det = yolo.load("yolov8n.pt", yolo.SPORTS)
    assert det.kind == "directml", det.why
    state["nan"] = True
    got = det.predict(frame, conf=0.01, imgsz=640, verbose=False)[0]
    assert det.kind == "pt" and "non-finite" in dml.failed(yolo.SPORTS)
    want = YOLO(real_copy.pt).predict(frame, conf=0.01, imgsz=640, device="cpu", verbose=False)[0]
    assert len(got.boxes) == len(want.boxes)
    # From the start (the load's test inference): the .pt on the processor.
    dml._reset()
    yolo._reset()
    assert yolo.load("yolov8n.pt", yolo.TRACKING).kind == "pt"
    assert "non-finite" in dml.failed(yolo.TRACKING)


def test_an_onnx_runtime_error_in_forward_is_a_directml_error(real_copy, monkeypatch):
    np = real_copy.np
    det = yolo.load("yolov8n.pt", yolo.SPORTS)
    assert det.kind == "directml", det.why
    backend = det.yolo.predictor.model.backend

    class Broken:
        def __init__(self, inner):
            self.inner = inner

        def __getattr__(self, attr):
            return getattr(self.inner, attr)

        def run(self, *a, **k):
            raise RuntimeError("887A0005 device removed")

    for shape, session in list(backend._dml_sessions.items()):
        backend._dml_sessions[shape] = Broken(session)
    det.predict(np.zeros((360, 640, 3), np.uint8), conf=0.25, verbose=False)
    assert det.kind == "pt" and "887A0005" in dml.failed(yolo.SPORTS)
