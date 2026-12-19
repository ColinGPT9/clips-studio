"""DirectML: the one graphics path that works on any DirectX 12 card (#227, #296).

Games and most Windows apps reach an AMD, Intel or NVIDIA card the same way,
through DirectX. DirectML is DirectX's machine-learning layer, and ONNX
Runtime's DirectML provider runs ONNX models on it. So one code path serves an
AMD Radeon, an Intel Arc and an NVIDIA card alike, which is also what lets the
developer's RTX 3060 test the exact AMD/Intel path for real.

This module only makes sessions and picks the card. Which backend a stage uses
is core/gpu.gpu_backend()'s answer: CUDA stays first on NVIDIA, DirectML is
for AMD/Intel cards and for an NVIDIA card whose CUDA cannot run.

Three rules from ONNX Runtime's DirectML documentation, kept here so no caller
has to know them:

- `device_id` counts adapters in DXGI's EnumAdapters1 order, and 0 is "the
  default adapter". On a laptop or a Ryzen with built-in graphics that can be
  the built-in graphics, so the index is always the DXGI place of the card we
  chose (core/display_adapters.Adapter.dxgi_index), never 0 blindly. A list
  that came from the registry fallback has no DXGI order: no DirectML then.
- DirectML does not support memory-pattern optimisation or parallel execution,
  so every session turns both off.
- Any operator DirectML lacks runs on the CPU provider listed after it, so a
  result is always computed; only its speed changes.

Importing this module is free (onnxruntime loads only when a session is made),
so transcription can name DirectMLError without touching ONNX Runtime.
"""

from __future__ import annotations

import threading

PROVIDER = "DmlExecutionProvider"
CPU = "CPUExecutionProvider"

_LOCK = threading.Lock()


class DirectMLError(RuntimeError):
    """A stage's DirectML run failed partway (a driver reset, out of memory).
    The stage catches exactly this, finishes on the CPU and mark_failed()s."""


_SMOKE: dict[int, tuple[bool, str]] = {}

# ONNX Runtime 1.24's DirectML provider: freeing the most recently created
# session breaks every other session on the card, and their next run is an
# access violation that kills the engine (found in phase 2, when the tracker's
# model outlived a newer one). Freeing an older session is harmless, and so is
# freeing the newest once another has been made. So the newest session is
# always held here until a newer one takes its place: at most one session
# outlives its user, and none is ever freed while it is the newest.
_NEWEST = None


def available() -> bool:
    """Whether the installed ONNX Runtime has the DirectML provider at all.

    False on the plain `onnxruntime` package (a source install that did not
    swap in onnxruntime-directml), off Windows, and when ORT will not load.
    """
    try:
        import onnxruntime as ort

        return PROVIDER in ort.get_available_providers()
    except Exception:
        return False


def session_options():
    """SessionOptions DirectML needs: no memory patterns, one node at a time."""
    import onnxruntime as ort

    opts = ort.SessionOptions()
    opts.enable_mem_pattern = False
    opts.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
    return opts


def providers(device_id: int, options: dict | None = None) -> list:
    """The provider list for a DirectML session on adapter `device_id`, with
    the CPU behind it for any operator DirectML lacks. `options`: more
    DirectML provider options (e.g. {"disable_metacommands": "True"})."""
    return [(PROVIDER, {"device_id": int(device_id), **(options or {})}), CPU]


def session(model, device_id: int, opts=None, options: dict | None = None):
    """An InferenceSession on DirectML adapter `device_id`. `model` is a path
    or the model's bytes. Raises when DirectML cannot be used, so the caller
    can fall back to the CPU and say why."""
    import onnxruntime as ort

    if not available():
        raise RuntimeError("this ONNX Runtime has no DirectML provider")
    global _NEWEST
    sess = ort.InferenceSession(model if isinstance(model, (bytes, bytearray)) else str(model),
                               sess_options=opts or session_options(), providers=providers(device_id, options))
    with _LOCK:
        _NEWEST = sess
    if PROVIDER not in sess.get_providers():
        raise RuntimeError(f"DirectML did not start on adapter {device_id}")
    return sess


def _smoke_model() -> str:
    """A model shipped inside every onnxruntime wheel (y = x * W), so the
    smoke test needs no file of ours and no `onnx` package."""
    from onnxruntime.datasets import get_example

    return get_example("mul_1.onnx")


def smoke(device_id: int) -> tuple[bool, str]:
    """`(ok, reason)`: one tiny inference on DirectML adapter `device_id`,
    checked against the right answer. Cached per adapter for the process.

    A driver can list a card and still fail the first real inference, which is
    the same gap core/gpu.xpu_usable() closes for Intel's PyTorch."""
    with _LOCK:
        if device_id in _SMOKE:
            return _SMOKE[device_id]
    try:
        import numpy as np

        sess = session(_smoke_model(), device_id)
        x = np.arange(1, 7, dtype=np.float32).reshape(3, 2)
        got = sess.run(None, {sess.get_inputs()[0].name: x})[0]
        want = x * np.array([[1, 2], [3, 4], [5, 6]], dtype=np.float32)
        result = (True, "ok") if np.allclose(got, want) else (False, "DirectML gave a wrong answer")
    except Exception as e:
        result = (False, f"DirectML test inference failed ({type(e).__name__}: {str(e)[:120]})")
    with _LOCK:
        _SMOKE[device_id] = result
    return result


# Stages whose DirectML run failed in this process, with why: the next run of
# that stage goes straight to the CPU instead of failing the same way again.
_FAILED: dict[str, str] = {}


def mark_failed(stage: str, reason: str) -> None:
    """Remember that `stage` (e.g. "transcription") failed on DirectML."""
    with _LOCK:
        _FAILED[stage] = reason


def failed(stage: str) -> str | None:
    """Why `stage` failed on DirectML earlier in this process, or None."""
    with _LOCK:
        return _FAILED.get(stage)


def _reset() -> None:
    """Forget smoke results, failed stages and hash checks (tests)."""
    with _LOCK:
        _SMOKE.clear()
        _FAILED.clear()
        _VERIFIED.clear()


# The ONNX copies phase 3 added (TalkNet's talknet.onnx and later ones) are
# checked here against their manifest in config/, once per file per run, the
# same check core/yolo.verified_onnx makes for the YOLO copies.
_VERIFIED: dict[tuple, str | None] = {}


def verified_copy(filename: str, manifest_path) -> tuple[str | None, str | None]:
    """(path, None) when the ONNX copy `filename` is installed (looked for
    where core/binaries finds the YOLO copies) and is the file the manifest at
    `manifest_path` records, else (None, why)."""
    import hashlib
    import json
    import os
    from pathlib import Path

    from core import binaries

    found = binaries.onnx_weights(filename)
    if found is None:
        return None, f"{filename} is not installed"
    try:
        entry = (json.loads(Path(manifest_path).read_text(encoding="utf-8")).get("models") or {}).get(filename)
    except (OSError, ValueError):
        entry = None
    if not entry:
        return None, f"{filename} is not listed in {Path(manifest_path).name}"
    path = Path(found)
    try:
        st = path.stat()
    except OSError as e:
        return None, f"{filename} cannot be read ({type(e).__name__})"
    key = (os.path.normcase(os.path.abspath(path)), st.st_size, st.st_mtime_ns, entry.get("sha256"))
    with _LOCK:
        if key in _VERIFIED:
            why = _VERIFIED[key]
            return (None, why) if why else (str(path), None)
    if st.st_size != int(entry.get("size") or -1):
        why = f"{filename} is not the file this version expects (size)"
    else:
        try:
            digest = hashlib.sha256()
            with open(path, "rb") as f:
                for block in iter(lambda: f.read(1 << 20), b""):
                    digest.update(block)
            why = None if digest.hexdigest() == entry.get("sha256") else f"{filename} is not the file this version expects"
        except OSError as e:
            why = f"{filename} cannot be read ({type(e).__name__})"
    with _LOCK:
        _VERIFIED[key] = why
    return (None, why) if why else (str(path), None)
