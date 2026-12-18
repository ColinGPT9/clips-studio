"""YOLO on any graphics card: the .pt files, or their ONNX copies on DirectML (#227, #296).

The tracker, gaming's facecam finder, the reactions stage, soccer and
basketball all run YOLOv8n weights through ultralytics. On an NVIDIA card
(CUDA), an Intel card with Intel's PyTorch (XPU) or the processor alone they
load the .pt files exactly as before, and nothing here is used: load() says
None and the caller carries on with its own code.

When core.gpu.gpu_backend() says DirectML (an AMD or Intel card, an NVIDIA card
whose CUDA cannot run, or the path forced with CLIPS_KITTY_GPU_BACKEND=directml),
load() gives a Detector that runs the ONNX copy of the same weights
(scripts/export_vision_onnx.py, hashes in config/vision-onnx.json) on that card
through ONNX Runtime's DirectML provider. Only the network's maths moves: the
letterbox, NMS, box scaling and keypoints stay ultralytics' own Python, run on
the processor, the same code the .pt path runs. That is why every DirectML
model predicts with device="cpu": the torch side must never touch CUDA, even
on the NVIDIA test PC where the path is forced.

How it plugs in: ultralytics picks a backend class per file type from
AutoBackend._BACKEND_MAP. DmlOnnxBackend, a subclass of its ONNX backend,
replaces the "onnx" entry. For a file this module registered it builds the
session with core.dml.session (DirectML with the CPU behind it). Any other
.onnx file goes to ultralytics' own code unchanged. The subclass never calls
ultralytics' requirement check, which would run pip inside the app;
YOLO_AUTOINSTALL is switched off as well, as a guard.
tests/test_yolo.py pins the ultralytics internals this relies on.

Fallbacks, all to the .pt on the processor, with one line in the job log, and
never mark_gpu_unusable() (that is CUDA's switch and would move other stages):
- the ONNX copy is missing (a source install that never ran the export), or
  its sha256 is not the one in vision-onnx.json;
- the backend cannot be registered (an ultralytics this code does not know);
- DirectML cannot start, or the first test inference fails;
- DirectML fails partway through a job (an ONNX Runtime error, or outputs
  that hold NaN or infinity, which a bad driver can return without an error):
  the same frame is run again on the processor and the job goes on;
  dml.failed() then keeps that stage on the processor for the rest of the run.
  An error that is not about the card (a bad frame) is raised as it is;
- E-BARD with test-time augmentation on (sports.basketball ebard_tta):
  ultralytics only augments .pt models, and would silently skip it on ONNX.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
from pathlib import Path

TRACKING = "tracking"
SPORTS = "sports"
_LABELS = {TRACKING: "Tracking", SPORTS: "Sports detection"}

MANIFEST = Path(__file__).resolve().parent.parent / "config" / "vision-onnx.json"
EXPORT_COMMAND = "python scripts/export_vision_onnx.py"

# Test only: "load" makes DirectML fail while a model loads; a number N makes
# it fail at the Nth frame a DirectML model runs, to see a job finish on the
# processor (the desktop scenario in the phase 2 plan).
FAIL_ENV = "CLIPS_KITTY_TEST_DML_VISION_FAIL"

_LOCK = threading.RLock()
_REGISTERED: dict[str, int] = {}          # ONNX file (normalised path) -> DirectML device_id
_BACKEND_CLASS = None                     # DmlOnnxBackend once installed
_INSTALL_ERROR: str | None = None         # why it could not be installed, once tried
_VERIFIED: dict[tuple, str | None] = {}   # (path, size, mtime) -> None when the hash matched, else why
_MANIFEST: dict | None = None
_ACTIVE: dict[str, str] = {}              # model file -> where it runs, for bug reports


class Detector:
    """A YOLO model loaded under the DirectML backend.

    kind "directml": the ONNX copy on the card. kind "pt": the .pt on the
    processor, because DirectML could not be used (`why`). `device` is the
    torch device every predict passes: always "cpu" here. Attributes the
    callers read from the YOLO object (names, task) are passed through."""

    def __init__(self, yolo, kind: str, name: str, stage: str, card: str | None = None, why: str = ""):
        self.yolo = yolo
        self.kind = kind
        self.device = "cpu"
        self.name = name
        self.stage = stage
        self.card = card
        self.why = why
        self.frames = 0

    def predict(self, frame, **kw):
        return predict(self, frame, **kw)

    def __getattr__(self, attr):
        yolo = self.__dict__.get("yolo")
        if yolo is None or attr.startswith("__"):
            raise AttributeError(attr)
        return getattr(yolo, attr)

    def __repr__(self) -> str:
        return f"Detector({self.name!r}, {self.kind}, {self.card or self.why})"


def _key(path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


def _say(stage: str, text: str) -> None:
    print(f"  {_LABELS.get(stage, stage)}: {text}")


def directml_card() -> tuple[str, int] | None:
    """(card name, DirectML device_id) when the vision models should run on
    DirectML, else None (CUDA, XPU and the processor keep the .pt files).
    The DirectML log line's words come from core.gpu.describe_backend."""
    try:
        from core import gpu

        kind, reason, index = gpu.gpu_backend()
    except Exception:
        return None
    if kind != "directml" or index is None:
        return None
    return str(reason), int(index)


def onnx_name(name: str) -> str:
    return Path(name).with_suffix(".onnx").name


def _task(name: str) -> str:
    return "pose" if "-pose" in Path(name).stem else "detect"


def manifest() -> dict:
    """config/vision-onnx.json, read once; {} when it cannot be read."""
    global _MANIFEST
    with _LOCK:
        if _MANIFEST is None:
            try:
                _MANIFEST = json.loads(MANIFEST.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                _MANIFEST = {}
        return _MANIFEST


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def verified_onnx(name: str) -> tuple[str | None, str | None]:
    """(path, None) when the ONNX copy of weights `name` is here and is the
    file vision-onnx.json records, else (None, why). The hash is checked once
    per file per run (12-13 MB, a few tens of milliseconds)."""
    from core import binaries

    target = onnx_name(name)
    found = binaries.onnx_weights(name)
    if found is None:
        return None, f"{target} is not installed"
    entry = (manifest().get("models") or {}).get(target)
    if not entry:
        return None, f"{target} is not listed in vision-onnx.json"
    path = Path(found)
    try:
        st = path.stat()
    except OSError as e:
        return None, f"{target} cannot be read ({type(e).__name__})"
    key = (_key(path), st.st_size, st.st_mtime_ns)
    with _LOCK:
        if key in _VERIFIED:
            why = _VERIFIED[key]
            return (None, why) if why else (str(path), None)
    if st.st_size != int(entry.get("size") or -1):
        why = f"{target} is not the file this version expects (size)"
    else:
        try:
            why = None if _sha256(path) == entry.get("sha256") else f"{target} is not the file this version expects"
        except OSError as e:
            why = f"{target} cannot be read ({type(e).__name__})"
    with _LOCK:
        _VERIFIED[key] = why
    return (None, why) if why else (str(path), None)


def _install():
    """Put DmlOnnxBackend in ultralytics' backend map, once. Raises when the
    map does not hold the ONNX backend this was written against."""
    global _BACKEND_CLASS, _INSTALL_ERROR
    with _LOCK:
        if _BACKEND_CLASS is not None:
            return _BACKEND_CLASS
        try:
            return _install_once()
        except Exception as e:
            _INSTALL_ERROR = str(e)[:120] or type(e).__name__
            raise


def _install_once():
    global _BACKEND_CLASS
    with _LOCK:
        # The guard: a requirement check that misses fails instead of running
        # pip with the app's own executable. ultralytics reads the variable
        # once, when it is first imported, so its copy is set too.
        os.environ["YOLO_AUTOINSTALL"] = "false"
        from ultralytics.utils import checks

        checks.AUTOINSTALL = False
        from ultralytics.nn.autobackend import AutoBackend
        from ultralytics.nn.backends.onnx import ONNXBackend

        current = AutoBackend._BACKEND_MAP.get("onnx")
        if current is not ONNXBackend:
            raise RuntimeError(f"ultralytics' ONNX backend is {getattr(current, '__name__', current)}, "
                               "not the one this version of Clips Kitty was built for")

        class DmlOnnxBackend(ONNXBackend):
            """ultralytics' ONNX backend, with DirectML for the files core.yolo
            registered. load_model sets exactly what ONNXBackend.load_model
            sets. forward() is the inherited one (a plain session.run, no IO
            binding) on the session made for that input shape (SHAPE_SESSIONS);
            anything that goes wrong in it, and any output that is not a
            finite number, is a DirectMLError, which predict() catches."""

            _dml_sessions = None  # input shape -> session; None: not a DirectML file

            def load_model(self, weight):
                with _LOCK:
                    device_id = _REGISTERED.get(_key(weight))
                if device_id is None or self.format != "onnx":
                    return super().load_model(weight)
                from core import dml

                self._dml_weight, self._dml_device = str(weight), device_id
                self.session = dml.session(weight, device_id)
                self._dml_spare = self.session
                self._dml_sessions = {}
                self.output_names = [x.name for x in self.session.get_outputs()]
                metadata = self.session.get_modelmeta().custom_metadata_map
                if metadata:
                    self.apply_metadata(dict(metadata))
                self.dynamic = isinstance(self.session.get_outputs()[0].shape[0], str)
                self.fp16 = "float16" in self.session.get_inputs()[0].type
                self.use_io_binding = False

            def forward(self, im):
                if self._dml_sessions is None:
                    return super().forward(im)
                from core.dml import DirectMLError

                try:
                    self.session = _session_for(self, tuple(im.shape))
                    out = super().forward(im)
                except DirectMLError:
                    raise
                except Exception as e:
                    raise DirectMLError(f"{type(e).__name__}: {str(e)[:160]}") from e
                _check_finite(out)
                return out

        AutoBackend._BACKEND_MAP["onnx"] = DmlOnnxBackend
        _BACKEND_CLASS = DmlOnnxBackend
        return DmlOnnxBackend


# DirectML compiles a fast graph for the first input shape a session sees;
# every other shape then runs on a path about eight times slower (measured on
# the RTX 3060: 6 ms against 48 ms per frame at 640). Each video gives one
# shape per model (soccer's 1280, basketball's 512-1280, a vertical video's
# 384x640), so a model gets one session per shape, made the first time it is
# seen: the first takes about a second to compile, every frame after is fast.
# Past SHAPE_SESSIONS shapes the first session serves the rest, slower but right.
SHAPE_SESSIONS = 8


def _session_for(backend, shape: tuple):
    """The DirectML session for input `shape` on this backend, made once."""
    with _LOCK:
        sessions = backend._dml_sessions
        if shape in sessions:
            return sessions[shape]
        spare = backend.__dict__.pop("_dml_spare", None)
        if spare is not None:
            sessions[shape] = spare
            return spare
        if len(sessions) >= SHAPE_SESSIONS:
            return next(iter(sessions.values()))
    from core import dml

    made = dml.session(backend._dml_weight, backend._dml_device)
    with _LOCK:
        return sessions.setdefault(shape, made)


def _check_finite(out) -> None:
    """Raise DirectMLError when a DirectML output holds NaN or infinity. A
    bad driver can return them without an error, and ultralytics' NMS would
    quietly drop those boxes: the tracker would see no one for the whole
    video. Whisper's DirectML path treats non-finite output the same way."""
    import numpy as np

    from core.dml import DirectMLError

    for arr in out if isinstance(out, (list, tuple)) else [out]:
        a = np.asarray(arr)
        if a.dtype.kind == "f" and not np.isfinite(a).all():
            raise DirectMLError("the card returned non-finite outputs (NaN or infinity)")


def _injected(det: Detector | None, when: str) -> None:
    """The test hook (FAIL_ENV)."""
    want = str(os.environ.get(FAIL_ENV) or "").strip().lower()
    if not want:
        return
    if when == "load" and want == "load":
        raise RuntimeError("injected DirectML failure while loading (test)")
    if when == "frame" and det is not None and want.isdigit() and det.frames >= int(want):
        from core.dml import DirectMLError

        raise DirectMLError("injected DirectML failure partway through (test)")


def _on_cpu(name: str, stage: str, why: str) -> Detector:
    """The .pt on the processor, with the reason in the log."""
    from ultralytics import YOLO

    from core.binaries import yolo_weights

    model = YOLO(yolo_weights(name))
    _say(stage, f"CPU ({why})" if stage == TRACKING else f"{Path(name).name} on the CPU ({why})")
    with _LOCK:
        _ACTIVE[Path(name).name] = f"CPU ({why})"
    return Detector(model, "pt", name, stage, why=why)


def load(name: str, stage: str = TRACKING, *, augment: bool = False) -> Detector | None:
    """The model for weights `name` under the DirectML backend, or None when
    the backend is not DirectML: the caller then loads the .pt exactly as it
    always has. `augment`: the caller wants test-time augmentation, which only
    the .pt has."""
    chosen = directml_card()
    if chosen is None:
        return None
    card, index = chosen
    from core import dml

    earlier = dml.failed(stage)
    if earlier:
        return _on_cpu(name, stage, f"DirectML failed earlier in this run: {earlier}")
    if augment:
        return _on_cpu(name, stage, "test-time augmentation needs the .pt file")
    path, problem = verified_onnx(name)
    if problem:
        # From source the copies are made by a script; an installer carries them.
        if problem.endswith("is not installed") and not _frozen():
            problem += f"; run {EXPORT_COMMAND} to make it"
        return _on_cpu(name, stage, problem)
    try:
        _install()
    except Exception as e:
        return _on_cpu(name, stage, f"the DirectML backend could not be set up ({str(e)[:120]})")
    try:
        _injected(None, "load")
        model = open_directml(name, index)
    except Exception as e:
        err = e.__cause__ if isinstance(e, dml.DirectMLError) and e.__cause__ is not None else e
        why = f"{type(err).__name__}: {str(err)[:120]}"
        dml.mark_failed(stage, why)
        return _on_cpu(name, stage, f"DirectML failed: {why}")
    from core.gpu import describe_backend

    words = describe_backend(("directml", card, index))
    _say(stage, words if stage == TRACKING else f"{Path(name).name} on {words}")
    with _LOCK:
        _ACTIVE[Path(name).name] = words
    return Detector(model, "directml", name, stage, card=card)


def open_directml(name: str, device_id: int):
    """The YOLO object for the ONNX copy of weights `name` on DirectML adapter
    `device_id`, proven with one inference. Raises when it cannot be made.
    Checks no hash and has no fallback: load() does both; the parity harness
    (scripts/gpu_parity.py) calls this directly."""
    import numpy as np
    from ultralytics import YOLO

    from core import binaries

    path = binaries.onnx_weights(name)
    if path is None:
        raise FileNotFoundError(f"{onnx_name(name)} is not installed")
    _install()
    with _LOCK:
        _REGISTERED[_key(path)] = int(device_id)
    model = YOLO(binaries.onnx_weights(name), task=_task(name))
    # Builds the session and proves it with one inference, before a job
    # depends on it (the same reason the CUDA path runs one). A 16:9 frame:
    # at 640 that is the 384x640 shape most videos give the tracker, so its
    # session is compiled here rather than at the first frame.
    model.predict(np.zeros((360, 640, 3), np.uint8), device="cpu", verbose=False)
    return model


def _frozen() -> bool:
    import sys

    return bool(getattr(sys, "frozen", False))


def _fall_back(det: Detector, error: BaseException) -> None:
    """DirectML failed partway: the .pt on the processor from now on."""
    from ultralytics import YOLO

    from core import dml
    from core.binaries import yolo_weights

    why = f"{type(error).__name__}: {str(error)[:160]}"
    dml.mark_failed(det.stage, why)
    det.yolo = YOLO(yolo_weights(det.name))
    det.kind, det.device, det.why = "pt", "cpu", f"DirectML failed: {why}"
    _say(det.stage, f"DirectML failed partway ({why}); carrying on on the CPU")
    with _LOCK:
        _ACTIVE[Path(det.name).name] = f"CPU ({det.why})"


def predict(det, frame, device=None, **kw):
    """One inference. A Detector always predicts on its own torch device (the
    processor), whatever `device` the caller passed; on a DirectML failure it
    moves to the .pt on the processor and runs the same frame again. Any other
    model is predicted exactly as asked.

    Only a DirectMLError counts as DirectML failing: the backend's forward()
    raises it for an ONNX Runtime error or a non-finite output. Anything else
    (a bad frame, a wrong argument) is not about the card and is raised as it
    is, the same as on the .pt path."""
    if not isinstance(det, Detector):
        return det.predict(frame, device=device, **kw)
    if det.kind != "directml":
        return det.yolo.predict(frame, device=det.device, **kw)
    from core.dml import DirectMLError

    try:
        det.frames += 1
        _injected(det, "frame")
        return det.yolo.predict(frame, device=det.device, **kw)
    except DirectMLError as e:
        _fall_back(det, e.__cause__ or e)
        return det.yolo.predict(frame, device=det.device, **kw)


def device_for(model) -> str:
    """The torch device to predict with: a Detector's own (the processor),
    else core.gpu.torch_device(), as every call site passed before."""
    if isinstance(model, Detector):
        return model.device
    from core.gpu import torch_device

    return torch_device()


def backend_ready() -> str | None:
    """None when DmlOnnxBackend is (or can be) installed in ultralytics'
    backend map, else why not. Tries the install once (it imports
    ultralytics, a fraction of a second once torch is loaded)."""
    try:
        _install()
        return None
    except Exception:
        return _INSTALL_ERROR or "the DirectML backend could not be set up"


def tracking_state(detector: str = "yolov8n-pose.pt") -> str | None:
    """For preflight: "ready" (tracking will run on the card), "missing" (the
    ONNX copy is not here or not the right file), "failed" (DirectML failed
    earlier in this run), "unsupported" (the backend cannot be set up in this
    ultralytics), or None when the backend is not DirectML."""
    if directml_card() is None:
        return None
    from core import dml

    if dml.failed(TRACKING):
        return "failed"
    if verified_onnx(detector)[1]:
        return "missing"
    return "unsupported" if backend_ready() else "ready"


def describe() -> dict:
    """For bug reports: where tracking runs on this PC, and where each model
    loaded in this run actually ran."""
    out: dict = {}
    try:
        chosen = directml_card()
        if chosen is not None:
            state = tracking_state()
            from core.gpu import describe_backend

            out["tracking"] = (describe_backend(("directml", chosen[0], chosen[1])) if state == "ready"
                               else "CPU (the DirectML backend could not be set up)" if state == "unsupported"
                               else f"CPU (DirectML {state})")
            # What actually ran this run wins over what should run.
            with _LOCK:
                ran = _ACTIVE.get("yolov8n-pose.pt")
            if ran:
                out["tracking"] = ran
        else:
            from core.gpu import describe_backend, gpu_status

            device, reason = gpu_status()
            out["tracking"] = describe_backend((device, reason, None))
    except Exception as e:
        out["tracking"] = f"could not check ({type(e).__name__})"
    with _LOCK:
        if _ACTIVE:
            out["models"] = dict(_ACTIVE)
    return out


def _reset() -> None:
    """Forget registrations, hash checks and the manifest (tests). The backend
    class stays installed: ultralytics' map is process-wide."""
    global _MANIFEST
    with _LOCK:
        _REGISTERED.clear()
        _VERIFIED.clear()
        _ACTIVE.clear()
        _MANIFEST = None
