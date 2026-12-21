"""Active speaker detection: who, out of the faces on screen, is talking.

Mouth-region pixel motion cannot answer this. It measures MOVEMENT, and two
people in a lively room move about equally — measured on a real two-person
clip the speaker and the listener scored 0.0746 and 0.0801, a 7% difference,
while their on-screen sizes differed by 45%. Anything built on that signal
ends up following whoever is bigger.

TalkNet-ASD answers it properly: a network trained on labelled footage to
judge whether a face's mouth movement matches the sound. It is the same class
of model the commercial clipping tools use.

Everything here runs locally. The weights ship with the app the same way the
YOLO weights do (see clips-studio.spec) — nothing is fetched at runtime.

COST, measured on a 60s clip on an RTX 3060, because the obvious way to feed
this model is five times slower than the careful way and that is not evident
from reading it:

    tracking as it stands (8fps)              62.3s
    TalkNet forward pass, two people           1.2s   <- not the expensive part
    frame reads + crops, reusing 8fps boxes     8.4s   -> +15% overall
    re-detecting with YOLO at 25fps          280.2s   -> +452% overall

The model is nearly free. The cost is entirely in getting frames to it, and
the trap is that TalkNet wants 25fps while the tracker samples at 8. Running
the detector again at 25fps to satisfy that makes every job five times
slower; interpolating the boxes already computed at 8fps and reading frames
between them costs 15%. Do not "simplify" this by detecting at 25fps.

At 15% it can run on everything rather than behind a "does this look like two
people talking?" test — which would be a heuristic guarding the very question
the model exists to answer, and would fall back silently to the mouth-motion
path when it guessed wrong. The one worthwhile skip is not a judgement at
all: with fewer than two faces on screen there is nobody to choose between.

The model itself is vendored, unmodified, under third_party/talknet/ (MIT,
(c) 2021 Tao Ruijie). This module is the adapter: it owns loading, the input
format, and a single scoring call, so the vendored files stay exactly as
published and can be re-fetched or upgraded without untangling our changes
from theirs.
"""

import os
import sys
import threading
from contextlib import contextmanager
from pathlib import Path

import numpy as np

_ROOT = Path(__file__).resolve().parent.parent
_VENDOR = _ROOT / "third_party" / "talknet"

# What the network was trained on; none of these are free parameters.
FPS = 25            # visual frames per second
AUDIO_SR = 16000    # audio sample rate for the MFCCs
FACE_SIZE = 112     # face crop, greyscale, square
_MFCC_PER_FRAME = 4  # 100fps MFCC against 25fps video

_runner = None
_LOCK = threading.RLock()

# AMD and Intel cards (#227, #296): when core.gpu.gpu_backend() says DirectML,
# the model runs as an ONNX copy (scripts/export_talknet_onnx.py, hash in
# config/talknet-onnx.json) on the card through ONNX Runtime's DirectML
# provider. The same five calls, as one graph; the MFCCs, the windows and the
# averaging below stay this module's own. CUDA, Intel XPU and processor-only
# PCs run the PyTorch model exactly as before.
#
# Any problem moves speaker detection to the PyTorch model on the processor
# (never CUDA, even on an NVIDIA card where the DirectML path is forced), with
# one line in the job log, and never mark_gpu_unusable(): that is CUDA's switch
# and would move other stages. The problems: the copy is missing or not the
# recorded file, DirectML cannot start, the first test inference fails or
# gives NaN, or DirectML fails partway (an ONNX Runtime error, or scores that
# hold NaN or infinity): the same batch then runs again on the processor and
# the job goes on, and core.dml.failed() keeps it there for the rest of the run.
STAGE = "speaker detection"
ONNX_FILE = "talknet.onnx"
ONNX_MANIFEST = _ROOT / "config" / "talknet-onnx.json"
EXPORT_COMMAND = "python scripts/export_talknet_onnx.py"
# Test only: "load" makes DirectML fail while the model loads; a number N
# makes it fail at the Nth call, to see a job finish on the processor.
FAIL_ENV = "CLIPS_KITTY_TEST_DML_ASD_FAIL"


@contextmanager
def _vendor_on_path():
    """TalkNet's modules import each other flatly ("from model.talkNetModel
    import ..."), which only resolves with its own root on sys.path. Adding it
    for the duration of the import keeps the vendored files unmodified."""
    sys.path.insert(0, str(_VENDOR))
    try:
        yield
    finally:
        try:
            sys.path.remove(str(_VENDOR))
        except ValueError:
            # Already gone: something else cleaned sys.path while the import
            # ran. The goal is "this entry is not left behind", which is
            # satisfied either way, so there is nothing to report.
            pass


def weights_path() -> Path:
    """Where the checkpoint lives, frozen build or checkout."""
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "pretrain_TalkSet.model"  # type: ignore[attr-defined]
    return _ROOT / "models" / "pretrain_TalkSet.model"


def available() -> bool:
    """True when speaker detection can actually run. Callers fall back to the
    motion heuristic rather than failing a render."""
    return weights_path().exists() and _VENDOR.exists()


class _Torch:
    """The PyTorch model on `device` ("cuda", "xpu" or "cpu")."""

    kind = "torch"

    def __init__(self, model, head, device: str):
        self.model, self.head, self.device = model, head, device
        self.words = device  # for bug reports; a fallback says why

    def scores(self, a: np.ndarray, v: np.ndarray) -> np.ndarray:
        import torch

        model = self.model
        with torch.no_grad():
            at = torch.tensor(a, dtype=torch.float32, device=self.device)
            vt = torch.tensor(v, dtype=torch.float32, device=self.device)
            ae = model.forward_audio_frontend(at)
            ve = model.forward_visual_frontend(vt)
            ae, ve = model.forward_cross_attention(ae, ve)
            out = model.forward_audio_visual_backend(ae, ve)
            return np.asarray(self.head.forward(out, labels=None)).reshape(-1)


class _DirectML:
    """talknet.onnx on a DirectML card. Anything that goes wrong in a run, and
    any score that is not a finite number, is a DirectMLError.

    A batch goes through in calls of at most `call_frames` frames, and the
    answer is the same as in one call. That takes one extra input: the
    network's first layer looks two frames back and two ahead, across the
    edges of the windows in a batch (the batch is one long run of frames to
    it), so each call also gets the two frames either side of it ("around").
    Without them the frames at a cut scored differently from CUDA's, by up to
    0.09 on a gaming clip at 750 frames a call and 0.6 at 150."""

    kind = "directml"

    def __init__(self, session, words: str):
        self.session, self.words = session, words
        self.call_frames = _DML_CALL_FRAMES
        self.calls = 0

    def scores(self, a: np.ndarray, v: np.ndarray) -> np.ndarray:
        n, step = v.shape[:2]
        per = max(1, self.call_frames // step)
        run = v.reshape(n * step, FACE_SIZE, FACE_SIZE)
        return np.concatenate([self._call(a[lo:lo + per], v[lo:lo + per],
                                          _around(run, lo * step, min(n, lo + per) * step))
                               for lo in range(0, n, per)])

    def _call(self, a: np.ndarray, v: np.ndarray, around: np.ndarray) -> np.ndarray:
        from core.dml import DirectMLError

        self.calls += 1
        try:
            _injected(self.calls)
            out = self.session.run(None, {"mfcc": np.ascontiguousarray(a, dtype=np.float32),
                                          "faces": np.ascontiguousarray(v, dtype=np.float32),
                                          "around": around})[0]
        except DirectMLError:
            raise
        except Exception as e:
            raise DirectMLError(f"{type(e).__name__}: {str(e)[:160]}") from e
        out = np.asarray(out, dtype=np.float32).reshape(-1)
        if not np.isfinite(out).all():
            raise DirectMLError("the card returned non-finite scores (NaN or infinity)")
        return out


def _around(run: np.ndarray, start: int, end: int) -> np.ndarray:
    """The two frames before `start` and the two from `end` on in a batch's
    run of frames, float32. Past either end of the batch: _NOTHING, the pixel
    value the network turns into 0, which is what its first layer pads with."""
    out = np.full((4, FACE_SIZE, FACE_SIZE), _NOTHING, dtype=np.float32)
    for k, i in enumerate((start - 2, start - 1, end, end + 1)):
        if 0 <= i < len(run):
            out[k] = run[i]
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


def _torch_model(device: str) -> _Torch:
    """Build the network and load the checkpoint on `device`."""
    import torch

    with _vendor_on_path():
        from loss import lossAV
        from model.talkNetModel import talkNetModel

    model, head = talkNetModel().to(device), lossAV().to(device)

    # The checkpoint was saved from the training wrapper, so its keys carry
    # "model." and "lossAV." prefixes for the two halves.
    state = torch.load(weights_path(), map_location=device, weights_only=True)
    model.load_state_dict(
        {k[len("model."):]: v for k, v in state.items() if k.startswith("model.")}
    )
    head.load_state_dict(
        {k[len("lossAV."):]: v for k, v in state.items() if k.startswith("lossAV.")}
    )
    model.eval()
    head.eval()
    return _Torch(model, head, device)


def _directml_card():
    """(card name, DirectML device_id) when speaker detection should run on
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
    """A DirectML session for talknet.onnx at `path` on adapter `device_id`,
    proven with one inference (one 1 s window) that must give finite scores.
    Checks no hash and has no fallback: _load() does both; the parity harness
    calls this directly."""
    from core import dml

    session = dml.session(path, device_id)
    t = FPS
    a = ((np.arange(t * _MFCC_PER_FRAME * 13, dtype=np.float32) % 41) - 20).reshape(1, t * _MFCC_PER_FRAME, 13)
    v = (np.arange(t * FACE_SIZE * FACE_SIZE, dtype=np.float32) % 256).reshape(1, t, FACE_SIZE, FACE_SIZE)
    out = np.asarray(session.run(None, {"mfcc": a, "faces": v, "around": _around(v[0], 0, t)})[0])
    if out.shape != (t,) or not np.isfinite(out).all():
        raise RuntimeError(f"the test inference gave {'non-finite scores' if out.shape == (t,) else out.shape}")
    return session


def card_state() -> str | None:
    """For preflight: whether speaker detection will run on the DirectML card
    (core/dml.stage_state), or None when the backend is not DirectML."""
    if _directml_card() is None:
        return None
    from core import dml

    return dml.stage_state(STAGE, ONNX_FILE, ONNX_MANIFEST)


def _on_cpu(why: str) -> _Torch:
    """PyTorch on the processor, with the reason in the log. Never
    torch_device(): on an NVIDIA card with DirectML forced that says CUDA."""
    runner = _torch_model("cpu")
    runner.words = f"CPU ({why})"
    print(f"      Speaker detection (TalkNet) on the CPU ({why})")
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
    try:
        _injected(None)
        session = open_directml(path, index)
    except Exception as e:
        why = f"{type(e).__name__}: {str(e)[:120]}"
        dml.mark_failed(STAGE, why)
        return _on_cpu(f"DirectML failed: {why}")
    from core.gpu import describe_backend

    words = describe_backend(("directml", card, index))
    print(f"      Speaker detection (TalkNet) loaded on {words}")
    return _DirectML(session, words)


def _load():
    """The model, ready to score: PyTorch on torch_device(), or the ONNX copy
    on a DirectML card. Cached: this is expensive and every clip in a video
    needs it."""
    global _runner
    with _LOCK:
        if _runner is not None:
            return _runner
        chosen = _directml_card()
        if chosen is not None:
            _runner = _load_directml(*chosen)
            return _runner

        # NOT torch.cuda.is_available(): that answers 'is a driver and card
        # present', not 'can this build run on it'. See core/gpu.py.
        from core.gpu import torch_device

        device = torch_device()
        _runner = _torch_model(device)
        # Said once, like the tracker's "Tracking: GPU (CUDA) active": a job log
        # then shows which models a run actually started.
        print(f"      Speaker detection (TalkNet) loaded on {device}")
        return _runner


def _fall_back(error: BaseException) -> _Torch:
    """DirectML failed partway: PyTorch on the processor from now on."""
    global _runner
    from core import dml

    why = f"{type(error).__name__}: {str(error)[:160]}"
    dml.mark_failed(STAGE, why)
    print(f"      Speaker detection (TalkNet): DirectML failed partway ({why}); carrying on on the CPU")
    with _LOCK:
        _runner = _torch_model("cpu")
        _runner.words = f"CPU (DirectML failed: {why})"
        return _runner


def ran_on() -> str | None:
    """For bug reports: where speaker detection ran in this run, or None
    when it has not loaded."""
    runner = _runner
    if runner is None:
        return None
    return runner.words


def _reset() -> None:
    """Forget the loaded model (tests)."""
    global _runner
    with _LOCK:
        _runner = None


def mfcc(pcm: np.ndarray) -> np.ndarray:
    """13-band MFCCs at 100fps, the audio side of the model's input.

    `pcm` is ordinary normalised audio, floats in -1..1.

    python_speech_features is what TalkNet was written against; its default
    settings are part of the trained model's expected input, so they are
    spelled out rather than left to a different library's defaults.

    The x32768 matters and is not cosmetic. Upstream reads its audio with
    scipy's wavfile.read, which hands back INT16 sample values, so every MFCC
    the model was trained on carries the energy of a signal 32768 times
    larger. MFCCs are log-energy, so getting this wrong does not scale the
    features, it OFFSETS them by about 20 per band — a constant the model has
    never seen. Passing normalised floats scored a minute of two-way
    conversation as nobody speaking at all.
    """
    from python_speech_features import mfcc as _mfcc

    return _mfcc(pcm * 32768.0, AUDIO_SR, numcep=13, winlen=0.025, winstep=0.010)


# How the model is asked, and it is not "all of it at once".
#
# TalkNet was trained on short segments and its own evaluation scores a track
# in windows of a few seconds, then averages the windows. Handing it a whole
# 60s clip in one forward pass is far outside what it ever saw: measured that
# way on real two-person footage EVERY frame of EVERY face came back negative
# — a confident "nobody here is speaking" for a minute of conversation. The
# model was not wrong, it was being asked a question in a shape it does not
# take. Windowing it fixed that.
#
# Several window lengths, averaged, because a 1s window is decisive but
# twitchy and a 6s window is stable but smears the moment somebody starts.
_WINDOWS = (1, 2, 4, 6)   # seconds
# Visual frames per forward pass. The 3D frontend expands each frame a long
# way, so this is the knob that decides peak VRAM; 1500 is 60 seconds of video
# and fits comfortably beside YOLO on a 6GB card.
_BATCH_FRAMES = 1500
# Frames per call on a DirectML card: half, the batch split without changing
# its scores (see _DirectML). Measured on the RTX 3060 with DirectML forced:
# 750 frames a call holds about 2.7 GB of video memory, 1500 about 4.2 GB, and
# an 8 GB AMD or Intel card may hold Ollama's model at the same time.
_DML_CALL_FRAMES = 750
# The pixel value the network's own scaling, (x / 255 - 0.4161) / 0.1688, turns into 0.
_NOTHING = 0.4161 * 255


def _scores(runner, a: np.ndarray, v: np.ndarray) -> np.ndarray | None:
    """One batch through `runner`; None when DirectML failed (the module has
    then moved to the processor, _fall_back). Any other error is not about the
    card and is raised as it is."""
    if runner.kind != "directml":
        return runner.scores(a, v)
    from core.dml import DirectMLError

    try:
        return runner.scores(a, v)
    except DirectMLError as e:
        _fall_back(e.__cause__ or e)
        return None


def score_track(faces: np.ndarray, pcm: np.ndarray) -> np.ndarray:
    """How strongly this face is speaking, one value per visual frame.

    faces: (T, 112, 112) uint8 greyscale crops centred on ONE person's face,
           sampled at 25fps.
    pcm:   mono float32 at 16kHz covering the same span.

    Higher is more likely to be speaking; positive means speaking. The scale
    is the model's own logit, so the useful comparison is between faces at the
    same moment rather than against a fixed number.
    """
    runner = _load()

    audio = mfcc(pcm)
    # The two streams must line up: 4 MFCC rows per visual frame. Trim to
    # whichever runs out first — a face track can start or end mid-clip.
    frames = min(len(faces), audio.shape[0] // _MFCC_PER_FRAME)
    if frames < FPS:  # under a second: no window to put it in
        return np.zeros(len(faces), dtype=np.float32)
    audio = audio[: frames * _MFCC_PER_FRAME]
    vis = faces[:frames]

    passes = []
    for seconds in _WINDOWS:
        v_step = seconds * FPS
        got = np.zeros(frames, dtype=np.float32)
        # The windows are all the same length bar the last, so they go
        # through as ONE batch rather than one call each. Same arithmetic,
        # a fraction of the launches: scoring a 60s clip one window at a
        # time took 23s, batched it takes a few.
        whole = frames // v_step
        for start, count, step in ((0, whole, v_step),
                                   (whole * v_step, 1, frames - whole * v_step)):
            if count == 0 or step < 2:
                continue
            per = max(1, _BATCH_FRAMES // step)
            for lo in range(0, count, per):
                n = min(count - lo, per)
                off = start + lo * step
                v = vis[off:off + n * step].reshape(n, step, FACE_SIZE, FACE_SIZE)
                a = audio[off * _MFCC_PER_FRAME:
                          (off + n * step) * _MFCC_PER_FRAME]
                a = a.reshape(n, step * _MFCC_PER_FRAME, -1)
                s = _scores(runner, a, v)
                if s is None:  # DirectML failed: this batch again, on the processor
                    runner = _runner
                    s = runner.scores(a, v)
                got[off:off + n * step] = s[: n * step]
        passes.append(got)

    scores = np.mean(np.stack(passes), axis=0)
    if len(scores) < len(faces):  # pad the trimmed tail with its last value
        scores = np.concatenate([scores, np.repeat(scores[-1:], len(faces) - len(scores))])
    return scores[: len(faces)]
