"""PANNs MobileNetV1: an AudioSet sound tagger, for game sounds.

The network is Kong et al.'s MobileNetV1 from "PANNs: Large-Scale Pretrained
Audio Neural Networks for Audio Pattern Recognition" (2020), adapted from
qiuqiangkong/audioset_tagging_cnn, pytorch/models.py:

    Copyright (c) 2018-2020 Qiuqiang Kong. MIT License: permission is hereby
    granted, free of charge, to any person obtaining a copy of this software
    and associated documentation files (the "Software"), to deal in the
    Software without restriction, including without limitation the rights to
    use, copy, modify, merge, publish, distribute, sublicense, and/or sell
    copies of the Software, and to permit persons to whom the Software is
    furnished to do so, subject to the following conditions: The above
    copyright notice and this permission notice shall be included in all
    copies or substantial portions of the Software. THE SOFTWARE IS PROVIDED
    "AS IS", WITHOUT WARRANTY OF ANY KIND.

Not in third_party/: that folder holds verbatim copies, and upstream builds
its front end on torchlibrosa and librosa, which this app doesn't ship. The
layers and their names are upstream's, so the published checkpoint loads
as-is; what changed is the front end (torch.stft, and the mel filterbank
the checkpoint carries), and training-only parts (SpecAugment, mixup,
dropout) are gone. The weights (Zenodo record 3987831, CC BY 4.0) are
fetched by scripts/fetch_panns.py.
"""

import os
import sys
import threading
from pathlib import Path

import numpy as np

_ROOT = Path(__file__).resolve().parent.parent
WEIGHTS = "panns_mobilenetv1.pth"
LABELS = _ROOT / "config" / "audioset_labels.txt"

# What the network was trained on; none of these are free parameters.
SAMPLE_RATE = 32000
N_FFT = 1024
HOP = 320
MEL_BINS = 64
CLASSES = 527

_runner = None
_LOCK = threading.RLock()

# AMD and Intel cards (#227, #296), the same way as video/asd.py: when
# core.gpu.gpu_backend() says DirectML, the network runs as an ONNX copy
# (scripts/export_panns_onnx.py, hash in config/panns-onnx.json) on the card.
# The copy starts at bn0: the STFT, the mel filterbank and the log before it
# stay in PyTorch, on the processor, because the exporter has no complex
# numbers and they are the cheap part. CUDA, Intel XPU and processor-only PCs
# run the whole PyTorch network exactly as before.
#
# A missing or wrong copy, and DirectML failing at load, partway or with NaN,
# move game sounds to PyTorch on the processor (never CUDA, and never
# mark_gpu_unusable(), which is CUDA's switch) with one line in the job log;
# the batch that failed runs again there.
STAGE = "game sounds"
ONNX_FILE = "panns.onnx"
ONNX_MANIFEST = _ROOT / "config" / "panns-onnx.json"
EXPORT_COMMAND = "python scripts/export_panns_onnx.py"
# Test only: "load" makes DirectML fail while the network loads; a number N
# makes it fail at the Nth call, to see a job finish on the processor.
FAIL_ENV = "CLIPS_KITTY_TEST_DML_PANNS_FAIL"


def weights_path() -> Path:
    """Where the checkpoint lives, frozen build or checkout."""
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / WEIGHTS  # type: ignore[attr-defined]
    return _ROOT / "models" / WEIGHTS


def available() -> bool:
    """True when game sounds can be listened for. Without the weights the
    gaming profile goes on without this signal."""
    try:
        import torch  # noqa: F401
    except ImportError:
        return False
    return weights_path().exists()


def labels() -> list[str]:
    """The 527 AudioSet class names, in the network's output order."""
    return LABELS.read_text(encoding="utf-8").splitlines()


def _network():
    import torch
    from torch import nn

    def conv_bn(inp, oup, stride):
        return nn.Sequential(nn.Conv2d(inp, oup, 3, 1, 1, bias=False), nn.AvgPool2d(stride),
                             nn.BatchNorm2d(oup), nn.ReLU(inplace=True))

    def conv_dw(inp, oup, stride):
        return nn.Sequential(nn.Conv2d(inp, inp, 3, 1, 1, groups=inp, bias=False), nn.AvgPool2d(stride),
                             nn.BatchNorm2d(inp), nn.ReLU(inplace=True),
                             nn.Conv2d(inp, oup, 1, 1, 0, bias=False), nn.BatchNorm2d(oup),
                             nn.ReLU(inplace=True))

    class MobileNetV1(nn.Module):
        def __init__(self):
            super().__init__()
            self.register_buffer("window", torch.hann_window(N_FFT, periodic=True))
            self.register_buffer("melW", torch.zeros(N_FFT // 2 + 1, MEL_BINS))
            self.bn0 = nn.BatchNorm2d(MEL_BINS)
            self.features = nn.Sequential(
                conv_bn(1, 32, 2), conv_dw(32, 64, 1), conv_dw(64, 128, 2), conv_dw(128, 128, 1),
                conv_dw(128, 256, 2), conv_dw(256, 256, 1), conv_dw(256, 512, 2),
                conv_dw(512, 512, 1), conv_dw(512, 512, 1), conv_dw(512, 512, 1),
                conv_dw(512, 512, 1), conv_dw(512, 512, 1), conv_dw(512, 1024, 2),
                conv_dw(1024, 1024, 1))
            self.fc1 = nn.Linear(1024, 1024, bias=True)
            self.fc_audioset = nn.Linear(1024, CLASSES, bias=True)

        def logmel(self, wave):
            """wave: (batch, samples) at 32 kHz -> (batch, 1, time, 64) in dB."""
            spec = torch.stft(wave, N_FFT, HOP, N_FFT, self.window, center=True,
                              pad_mode="reflect", return_complex=True)
            power = spec.real ** 2 + spec.imag ** 2                  # (batch, freq, time)
            mel = torch.matmul(power.transpose(1, 2), self.melW)    # (batch, time, mel)
            return (10.0 * torch.log10(torch.clamp(mel, min=1e-10))).unsqueeze(1)

        def classify(self, x):
            """log-mel (batch, 1, time, 64) -> (batch, 527) probabilities.
            What panns.onnx holds (scripts/export_panns_onnx.py)."""
            x = self.bn0(x.transpose(1, 3)).transpose(1, 3)
            x = self.features(x)
            x = torch.mean(x, dim=3)
            x = torch.max(x, dim=2)[0] + torch.mean(x, dim=2)
            x = torch.relu(self.fc1(x))
            return torch.sigmoid(self.fc_audioset(x))

        def forward(self, wave):
            """wave: (batch, samples) at 32 kHz -> (batch, 527) probabilities."""
            return self.classify(self.logmel(wave))

    return MobileNetV1()


def _torch_model(device: str, weights: Path | None = None):
    """Build the network and load the checkpoint on `device`."""
    import torch

    state = torch.load(weights or weights_path(), map_location="cpu", weights_only=True)
    state = state.get("model", state)
    model = _network()
    # The checkpoint's STFT is a convolution with the window baked in
    # (torchlibrosa); torch.stft computes the same thing, so only its mel
    # filterbank is kept.
    state = {k: v for k, v in state.items() if not k.startswith("spectrogram_extractor.")}
    state["melW"] = state.pop("logmel_extractor.melW")
    state["window"] = model.window
    model.load_state_dict(state)
    model.eval().to(device)
    return model


class _Torch:
    """The PyTorch network on `device` ("cuda", "xpu" or "cpu")."""

    kind = "torch"

    def __init__(self, model, device: str):
        self.model, self.device = model, device
        self.words = device  # for bug reports; a fallback says why

    def probs(self, x: np.ndarray) -> np.ndarray:
        import torch

        with torch.inference_mode():
            return self.model(torch.from_numpy(x).to(self.device)).float().cpu().numpy()


class _DirectML:
    """panns.onnx on a DirectML card, fed the log-mel the PyTorch network's
    own front end makes on the processor (`model`, which is also the
    fallback). Anything that goes wrong in a run, and any answer that is not a
    finite number, is a DirectMLError."""

    kind = "directml"

    def __init__(self, session, model, words: str):
        self.session, self.model, self.words = session, model, words
        self.calls = 0
        # One run at a time: DirectML does not allow two at once on a session.
        self._running = threading.Lock()

    def probs(self, x: np.ndarray) -> np.ndarray:
        import torch

        from core.dml import DirectMLError

        with torch.inference_mode():
            mel = self.model.logmel(torch.from_numpy(x)).numpy()
        try:
            with self._running:
                self.calls += 1
                _injected(self.calls)
                out = self.session.run(None, {"logmel": np.ascontiguousarray(mel)})[0]
        except DirectMLError:
            raise
        except Exception as e:
            raise DirectMLError(f"{type(e).__name__}: {str(e)[:160]}") from e
        out = np.asarray(out, dtype=np.float32)
        # Broken audio (NaN samples) gives NaN on any device: not the card's doing.
        if not np.isfinite(out).all() and np.isfinite(mel).all():
            raise DirectMLError("the card returned non-finite probabilities (NaN or infinity)")
        return out


def _injected(call: int | None) -> None:
    """The test hook (FAIL_ENV)."""
    want = str(os.environ.get(FAIL_ENV) or "").strip().lower()
    if not want:
        return
    if call is None and want == "load":
        raise RuntimeError("injected DirectML failure while loading (test)")
    if call is not None and want.isdigit() and call >= int(want):
        from core.dml import DirectMLError

        raise DirectMLError("injected DirectML failure partway through (test)")


def _directml_card():
    """(card name, DirectML device_id) when game sounds should run on
    DirectML, else None (CUDA, XPU and the processor keep PyTorch)."""
    try:
        from core import gpu

        kind, reason, index = gpu.gpu_backend()
    except Exception:
        return None
    if kind != "directml" or index is None:
        return None
    return str(reason), int(index)


def open_directml(path, device_id: int):
    """A DirectML session for panns.onnx at `path` on adapter `device_id`,
    proven with one inference (one 2 s window) that must give finite
    probabilities. Checks no hash and has no fallback: _load() does both; the
    parity harness calls this directly."""
    from core import dml

    session = dml.session(path, device_id)
    frames = 2 * SAMPLE_RATE // HOP + 1
    mel = (-(np.arange(frames * MEL_BINS, dtype=np.float32) % 97)).reshape(1, 1, frames, MEL_BINS)
    out = np.asarray(session.run(None, {"logmel": mel})[0])
    if out.shape != (1, CLASSES) or not np.isfinite(out).all():
        raise RuntimeError("the test inference gave "
                           f"{'non-finite probabilities' if out.shape == (1, CLASSES) else out.shape}")
    return session


def card_state() -> str | None:
    """For preflight: whether game sounds will run on the DirectML card
    (core/dml.stage_state), or None when the backend is not DirectML."""
    if _directml_card() is None:
        return None
    from core import dml

    return dml.stage_state(STAGE, ONNX_FILE, ONNX_MANIFEST)


def _on_cpu(why: str, model=None) -> _Torch:
    """PyTorch on the processor, with the reason in the log. Never
    torch_device(): on an NVIDIA card with DirectML forced that says CUDA."""
    runner = _Torch(model or _torch_model("cpu"), "cpu")
    runner.words = f"CPU ({why})"
    print(f"      Game sounds (PANNs) on the CPU ({why})")
    return runner


def _load_directml(card: str, index: int):
    from core import dml

    earlier = dml.failed(STAGE)
    if earlier:
        return _on_cpu(f"DirectML failed earlier in this run: {earlier}")
    path, problem = dml.verified_copy(ONNX_FILE, ONNX_MANIFEST)
    if problem:
        # From source the copy is made by a script; an installer carries it.
        if problem.endswith("is not installed") and not getattr(sys, "frozen", False):
            problem += f"; run {EXPORT_COMMAND} to make it"
        return _on_cpu(problem)
    model = _torch_model("cpu")  # its front end; a problem here is not the card's
    try:
        _injected(None)
        session = open_directml(path, index)
    except Exception as e:
        why = f"{type(e).__name__}: {str(e)[:120]}"
        dml.mark_failed(STAGE, why)
        return _on_cpu(f"DirectML failed: {why}", model)
    from core.gpu import describe_backend

    words = describe_backend(("directml", card, index))
    print(f"      Game sounds (PANNs) loaded on {words}")
    return _DirectML(session, model, words)


def _load():
    """The network, ready to listen: PyTorch on torch_device(), or the ONNX
    copy on a DirectML card. Cached: loading costs a second, a video only
    needs it once."""
    global _runner
    with _LOCK:
        if _runner is not None:
            return _runner
        chosen = _directml_card()
        if chosen is not None:
            _runner = _load_directml(*chosen)
            return _runner

        # NOT torch.cuda.is_available(): see core/gpu.py.
        from core.gpu import torch_device

        device = torch_device()
        _runner = _Torch(_torch_model(device), device)
        print(f"      Game sounds (PANNs) loaded on {device}")
        return _runner


def _fall_back(runner: _DirectML, error: BaseException) -> _Torch:
    """DirectML failed partway: PyTorch on the processor from now on."""
    global _runner
    from core import dml

    why = f"{type(error).__name__}: {str(error)[:160]}"
    dml.mark_failed(STAGE, why)
    print(f"      Game sounds (PANNs): DirectML failed partway ({why}); carrying on on the CPU")
    with _LOCK:
        _runner = _Torch(runner.model, "cpu")
        _runner.words = f"CPU (DirectML failed: {why})"
        return _runner


def ran_on() -> str | None:
    """For bug reports: where game sounds ran in this run, or None when the
    network has not loaded."""
    runner = _runner
    return None if runner is None else runner.words


def _reset() -> None:
    """Forget the loaded network (tests)."""
    global _runner
    with _LOCK:
        _runner = None


def tag(windows: np.ndarray, batch: int = 32) -> np.ndarray:
    """(n, samples) float32 audio at 32 kHz -> (n, 527) probabilities."""
    from core.dml import DirectMLError

    runner = _load()
    out = []
    for i in range(0, len(windows), batch):
        x = np.ascontiguousarray(windows[i:i + batch], dtype=np.float32)
        try:
            out.append(runner.probs(x))
        except DirectMLError as e:  # this batch again, on the processor
            runner = _fall_back(runner, e.__cause__ or e)
            out.append(runner.probs(x))
    return np.concatenate(out) if out else np.zeros((0, CLASSES), dtype=np.float32)
