"""Golden renders keep testing the processor's .pt path (scripts/golden_renders.py).

With onnxruntime-directml installed, as the release build has it, "no usable
CUDA" on an NVIDIA PC would otherwise move tracking to DirectML (core/yolo.py).
force_cpu_tracking forces every backend to the CPU."""

import sys
from pathlib import Path

import pytest

from core import gpu, yolo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

# Taken at import, before conftest's fixture keeps every test off DirectML.
REAL_DIRECTML_CARD = yolo.directml_card


def test_force_cpu_tracking_keeps_tracking_off_directml(monkeypatch):
    golden = pytest.importorskip("golden_renders")

    monkeypatch.setattr(gpu, "cuda_usable", gpu.cuda_usable)
    monkeypatch.setattr(gpu, "_DEVICE", gpu._DEVICE)
    monkeypatch.setenv(gpu.BACKEND_ENV, "auto")  # force_cpu_tracking sets it; put back after
    # A PC where auto would pick DirectML (an NVIDIA card with no usable CUDA
    # and onnxruntime-directml installed).
    monkeypatch.setattr(gpu, "_choose", lambda preference: (
        ("cpu", "forced to the CPU", None) if preference == "cpu" else ("directml", "Some Card", 1)))
    monkeypatch.setattr(yolo, "directml_card", REAL_DIRECTML_CARD)
    gpu._reset_backend()
    try:
        assert yolo.directml_card() == ("Some Card", 1)
        golden.force_cpu_tracking()
        assert gpu.gpu_backend()[0] == "cpu" and yolo.directml_card() is None
    finally:
        gpu._reset_backend()
