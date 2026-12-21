"""Which backend an ONNX stage uses: CUDA, Intel XPU, DirectML, CPU (#227, #296).

Like a game: one vendor-neutral path (DirectML) for AMD, Intel and NVIDIA
cards, with NVIDIA keeping CUDA first. The AMD/Intel cases are simulated
adapter lists (the developer has an RTX 3060 only); DirectML itself is stubbed
here and checked for real on the 3060 by scripts/gpu_parity.py.
"""

import pytest

import core.gpu as gpu
from core import display_adapters as da
from core import dml

GiB = 1024 ** 3
AMD, INTEL, NVIDIA, MS, META = 0x1002, 0x8086, 0x10DE, 0x1414, 0x1AB8

RX9060 = ("AMD Radeon RX 9060 XT", AMD, 0x7590, 16 * GiB)
RX_IGPU = ("AMD Radeon(TM) Graphics", AMD, 0x13C0, 512 * 1024 ** 2)
B580 = ("Intel(R) Arc(TM) B580 Graphics", INTEL, 0xE20B, 12 * GiB)
IRIS = ("Intel(R) Iris(R) Xe Graphics", INTEL, 0x9A49, 128 * 1024 ** 2)
RTX3060 = ("NVIDIA GeForce RTX 3060", NVIDIA, 0x2504, 12 * GiB)
META_VM = ("Meta Virtual Monitor", META, 0x0001, 0)
BASIC = ("Microsoft Basic Render Driver", MS, 0x008C, 0)


def _adapters(*rows, dxgi=True):
    return [da.make_adapter(name, vendor, device, memory, 2 if vendor == MS else 0,
                            luid=(0, 0x1000 + i), dxgi_index=i if dxgi else None)
            for i, (name, vendor, device, memory) in enumerate(rows)]


@pytest.fixture
def pc(monkeypatch):
    """pc(*rows, status=..., dml_ok=True, provider=True, dxgi=True): a PC."""
    monkeypatch.delenv(gpu.BACKEND_ENV, raising=False)
    gpu._reset_backend()
    dml._reset()
    smoked = []

    def apply(*rows, status=("cpu", gpu.NO_GPU), dml_ok=True, provider=True, dxgi=True):
        monkeypatch.setattr(da, "_ADAPTERS", _adapters(*rows, dxgi=dxgi))
        monkeypatch.setattr(gpu, "gpu_status", lambda: status)
        monkeypatch.setattr(dml, "available", lambda: provider)

        def smoke(index):
            smoked.append(index)
            return (True, "ok") if dml_ok else (False, "DirectML test inference failed (RuntimeError)")

        monkeypatch.setattr(dml, "smoke", smoke)
        gpu._reset_backend()
        return smoked

    yield apply
    gpu._reset_backend()


# ---- auto -----------------------------------------------------------------------


def test_an_nvidia_pc_with_working_cuda_keeps_cuda(pc):
    smoked = pc(RTX3060, BASIC, status=("cuda", "NVIDIA GeForce RTX 3060"))
    assert gpu.gpu_backend() == ("cuda", "NVIDIA GeForce RTX 3060", 0)
    assert smoked == [], "a working CUDA PC must not even try DirectML"


def test_intel_xpu_from_source_comes_before_directml(pc):
    pc(B580, status=("xpu", "Intel(R) Arc(TM) B580 Graphics"))
    assert gpu.gpu_backend()[0] == "xpu"


@pytest.mark.parametrize("rows, index, name", [
    ((RX9060, BASIC), 0, "AMD Radeon RX 9060 XT"),
    ((B580, BASIC), 0, "Intel(R) Arc(TM) B580 Graphics"),
    # Ryzen 9000 with a Radeon card: the built-in graphics is adapter 0
    ((RX_IGPU, RX9060, BASIC), 1, "AMD Radeon RX 9060 XT"),
    # a laptop: Iris Xe first, Arc second
    ((IRIS, B580, BASIC), 1, "Intel(R) Arc(TM) B580 Graphics"),
    # #364: a virtual monitor listed before the card
    ((META_VM, RX9060, BASIC), 1, "AMD Radeon RX 9060 XT"),
])
def test_an_amd_or_intel_card_runs_on_directml_with_its_own_dxgi_index(pc, rows, index, name):
    smoked = pc(*rows)
    assert gpu.gpu_backend() == ("directml", name, index)
    assert smoked == [index], "the smoke test must run on the chosen card, never index 0 blindly"


@pytest.mark.parametrize("rows", [(RX_IGPU, BASIC), (IRIS, BASIC), (BASIC,), (META_VM, BASIC), ()])
def test_built_in_graphics_virtual_and_software_adapters_stay_on_the_cpu(pc, rows):
    smoked = pc(*rows)
    assert gpu.gpu_backend() == ("cpu", gpu.NO_GPU, None)
    assert smoked == []


def test_a_cpu_only_pc_is_unchanged(pc):
    pc(status=("cpu", gpu.NO_GPU))
    assert gpu.gpu_backend() == ("cpu", gpu.NO_GPU, None)


def test_without_a_dxgi_index_there_is_no_directml(pc):
    """The registry fallback lists cards in an order DirectML does not use."""
    pc(RX_IGPU, RX9060, dxgi=False)
    assert gpu.gpu_backend()[0] == "cpu"


def test_without_the_directml_provider_the_card_stays_on_the_cpu(pc):
    pc(RX9060, provider=False)
    assert gpu.gpu_backend()[0] == "cpu"


def test_a_failed_smoke_test_stays_on_the_cpu(pc):
    pc(RX9060, dml_ok=False)
    assert gpu.gpu_backend() == ("cpu", gpu.NO_GPU, None)


@pytest.mark.parametrize("reason", [
    "NVIDIA GeForce RTX 5090 is compute capability sm_120, and this PyTorch build only goes up to sm_90",
    "NVIDIA GPU found, but the NVIDIA driver is too old for this PyTorch build (CUDA 13.0)",
    "NVIDIA GPU found, but this is a CPU-only PyTorch build",
])
def test_an_nvidia_card_whose_cuda_cannot_run_falls_back_to_directml_not_the_cpu(pc, reason):
    pc(RTX3060, BASIC, status=("cpu", reason))
    assert gpu.gpu_backend() == ("directml", "NVIDIA GeForce RTX 3060", 0)


def test_a_cuda_failure_during_the_run_moves_the_next_stage_to_directml(pc, monkeypatch):
    status = {"now": ("cuda", "NVIDIA GeForce RTX 3060")}
    pc(RTX3060, BASIC)
    monkeypatch.setattr(gpu, "gpu_status", lambda: status["now"])
    monkeypatch.setattr(gpu, "_PINNED_REASON", None)
    assert gpu.gpu_backend()[0] == "cuda"
    status["now"] = ("cpu", "the tracker's smoke test failed")
    monkeypatch.setattr(gpu, "_PINNED_REASON", "the tracker's smoke test failed")
    assert gpu.gpu_backend() == ("directml", "NVIDIA GeForce RTX 3060", 0)


# ---- forced ---------------------------------------------------------------------


def test_forcing_directml_runs_the_amd_intel_path_on_an_nvidia_card(pc, monkeypatch):
    pc(RTX3060, BASIC, status=("cuda", "NVIDIA GeForce RTX 3060"))
    monkeypatch.setenv(gpu.BACKEND_ENV, "directml")
    assert gpu.gpu_backend() == ("directml", "NVIDIA GeForce RTX 3060", 0)


def test_the_settings_key_forces_it_too_and_the_env_wins(pc, monkeypatch):
    pc(RTX3060, BASIC, status=("cuda", "NVIDIA GeForce RTX 3060"))
    config = {"gpu": {"inference_backend": "directml"}}
    assert gpu.gpu_backend(config)[0] == "directml"
    monkeypatch.setenv(gpu.BACKEND_ENV, "cpu")
    assert gpu.gpu_backend(config) == ("cpu", "forced to the CPU", None)


def test_forced_directml_without_the_provider_says_why(pc, monkeypatch):
    pc(RTX3060, provider=False, status=("cuda", "NVIDIA GeForce RTX 3060"))
    monkeypatch.setenv(gpu.BACKEND_ENV, "directml")
    kind, reason, _ = gpu.gpu_backend()
    assert kind == "cpu" and "no DirectML provider" in reason


def test_forced_cuda_without_cuda_is_the_cpu_not_directml(pc, monkeypatch):
    pc(RX9060)
    monkeypatch.setenv(gpu.BACKEND_ENV, "cuda")
    kind, reason, _ = gpu.gpu_backend()
    assert kind == "cpu" and reason.startswith("CUDA was asked for")


@pytest.mark.parametrize("raw, want", [
    (None, "auto"), ("", "auto"), ("auto", "auto"), ("DirectML", "directml"), (" cuda ", "cuda"),
    ("cpu", "cpu"), ("vulkan", "auto"), ("xpu", "auto"),
])
def test_preference_values(monkeypatch, raw, want):
    monkeypatch.delenv(gpu.BACKEND_ENV, raising=False)
    assert gpu.backend_preference({"gpu": {"inference_backend": raw}}) == want
    if raw is not None:
        monkeypatch.setenv(gpu.BACKEND_ENV, raw)
        assert gpu.backend_preference(None) == want


def test_describe_backend():
    assert gpu.describe_backend(("directml", "AMD Radeon RX 9060 XT", 0)) == "GPU (DirectML) on AMD Radeon RX 9060 XT"
    assert gpu.describe_backend(("cuda", "NVIDIA GeForce RTX 3060", 0)) == "GPU (CUDA) on NVIDIA GeForce RTX 3060"
    assert gpu.describe_backend(("cpu", "forced to the CPU", None)) == "CPU (forced to the CPU)"


def test_torch_device_is_not_touched_by_a_forced_backend(monkeypatch):
    """PyTorch models keep torch_device(); forcing DirectML is for ONNX stages."""
    monkeypatch.setattr(gpu, "gpu_status", lambda: ("cuda", "NVIDIA GeForce RTX 3060"))
    monkeypatch.setenv(gpu.BACKEND_ENV, "directml")
    assert gpu.torch_device() == "cuda"


# ---- core/dml.py ------------------------------------------------------------------


def test_sessions_follow_the_directml_rules():
    pytest.importorskip("onnxruntime")
    opts = dml.session_options()
    assert opts.enable_mem_pattern is False
    import onnxruntime as ort
    assert opts.execution_mode == ort.ExecutionMode.ORT_SEQUENTIAL
    assert dml.providers(2) == [("DmlExecutionProvider", {"device_id": 2}), "CPUExecutionProvider"]


def test_on_the_plain_onnxruntime_directml_is_simply_unavailable(monkeypatch):
    pytest.importorskip("onnxruntime")
    import onnxruntime as ort
    monkeypatch.setattr(ort, "get_available_providers", lambda: ["CPUExecutionProvider"])
    dml._reset()
    assert dml.available() is False
    ok, why = dml.smoke(0)
    assert not ok and "no DirectML provider" in why
    dml._reset()


def test_the_newest_session_is_held_until_a_newer_one_is_made(monkeypatch):
    """ONNX Runtime 1.24's DirectML provider breaks every other session when
    the newest one is freed; core.dml holds the newest so that never happens."""
    ort = pytest.importorskip("onnxruntime")
    made = []

    class Session:
        def __init__(self, model, sess_options=None, providers=None):
            made.append(self)

        def get_providers(self):
            return ["DmlExecutionProvider", "CPUExecutionProvider"]

    monkeypatch.setattr(ort, "InferenceSession", Session)
    monkeypatch.setattr(dml, "available", lambda: True)
    monkeypatch.setattr(dml, "_NEWEST", None)
    first = dml.session(b"model", 0)
    assert dml._NEWEST is made[0]
    second = dml.session(b"model", 0)
    assert dml._NEWEST is made[1] and len(made) == 2
    assert first.get_providers() == second.get_providers()  # a Session passes the rest on


def test_freeing_the_newest_real_session_leaves_the_others_working():
    """The crash itself, in a child process (it kills the process it happens
    in): two sessions on the card, the newer one dropped, the older one run.
    Needs a model with real DirectML work in it: the ONNX copy of yolov8n
    (scripts/export_vision_onnx.py); the tiny smoke model does not show it."""
    import subprocess
    import sys
    from pathlib import Path

    from core.binaries import onnx_weights

    if not dml.available():
        pytest.skip("this onnxruntime has no DirectML provider")
    model = onnx_weights("yolov8n.pt")
    if model is None:
        pytest.skip("yolov8n.onnx is not in this checkout")
    da._reset()
    card = da.best_adapter()
    if card is None or card.dxgi_index is None:
        pytest.skip("no DirectX 12 adapter with a DXGI index")
    root = Path(__file__).resolve().parent.parent
    code = (
        "import gc, sys, numpy as np\n"
        f"sys.path.insert(0, {str(root)!r})\n"
        "from core import dml\n"
        "x = np.zeros((1, 3, 64, 64), np.float32)\n"
        "run = lambda s: s.run(None, {s.get_inputs()[0].name: x})[0]\n"
        f"older = dml.session({model!r}, {card.dxgi_index})\n"
        "run(older)\n"
        f"newer = dml.session({model!r}, {card.dxgi_index})\n"
        "run(newer)\n"
        "del newer\n"
        "gc.collect()\n"
        "print(run(older).shape)\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=180)
    assert done.returncode == 0, done.stderr[-800:]
    assert "(1, 84, 84)" in done.stdout


def test_real_directml_when_this_python_has_it():
    """Runs on the build Python (onnxruntime-directml) on a PC with a DX12
    adapter; skipped on the plain onnxruntime and in CI without a card."""
    if not dml.available():
        pytest.skip("this onnxruntime has no DirectML provider")
    da._reset()
    listed = [a for a in da.display_adapters() if a.dxgi_index is not None]
    real = [a for a in listed if a.skipped is None]
    if not real:
        pytest.skip("no DXGI graphics card")
    dml._reset()
    for adapter in real:
        ok, why = dml.smoke(adapter.dxgi_index)
        assert ok, f"{adapter.name}: {why}"
    # ONNX Runtime refuses Windows' software adapter (Basic Render Driver) on
    # purpose ("CPU evaluations are much faster"), and says so instead of
    # quietly running on the CPU.
    for adapter in (a for a in listed if a.skipped == "software"):
        ok, _why = dml.smoke(adapter.dxgi_index)
        assert not ok
    dml._reset()
