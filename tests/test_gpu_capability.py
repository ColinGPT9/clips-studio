"""A GPU that CUDA can see is not the same as a GPU this build can run on.

`torch.cuda.is_available()` answers "is there a driver and a device". It says
nothing about whether the wheel was compiled for that device, and the gap
between those two questions is issue #83: an RTX 5070 Ti (Blackwell, sm_120)
against a CUDA 12.6 build topping out at sm_90 passed every check, accepted
`.to("cuda")`, and then killed the job at the first inference with "no kernel
image is available for execution on the device".

The cases below are the ones that actually matter, and two of them are traps:

  * an RTX 4090 is sm_89 while the newest Ada entry a wheel ships is sm_86, so
    testing for an exact match would silently demote every 4090 to CPU
  * sm_120 must parse as major 12, not major 1 or 120, or Blackwell compares
    against the wrong architectures entirely

There is no wheel that covers every card, so this is permanent: CUDA 13 buys
Blackwell and gives up Maxwell, Pascal and Volta. Whatever ships, somebody is
outside it, and they must land on the CPU with an explanation instead of a
crash.
"""

import pytest

from core.gpu import NO_GPU, _parse_arch, _runs_on, cuda_usable

# Real architecture lists, measured from the wheels themselves rather than
# written from memory.
CU126 = ["sm_50", "sm_60", "sm_61", "sm_70", "sm_75", "sm_80", "sm_86", "sm_90"]
CU130 = ["sm_75", "sm_80", "sm_86", "sm_90", "sm_100", "sm_120"]


def _usable(archs: list[str], device: tuple[int, int]) -> bool:
    parsed = [a for a in (_parse_arch(s) for s in archs) if a]
    return any(_runs_on(a, device) for a in parsed)


@pytest.mark.parametrize(
    "archs, device, expected, why",
    [
        (CU126, (12, 0), False, "the bug: RTX 50-series on the CUDA 12.6 build"),
        (CU130, (12, 0), True, "the fix: the same card on CUDA 13"),
        (CU126, (8, 6), True, "RTX 3060, the machine this was developed on"),
        (CU130, (8, 6), True, "and it must keep working after the upgrade"),
        (CU126, (8, 9), True, "RTX 4090: sm_89 runs on sm_86 kernels"),
        (CU130, (7, 5), True, "GTX 1660: Turing survives CUDA 13"),
        (CU126, (6, 1), True, "GTX 1080 works today"),
        (CU130, (6, 1), False, "and is the accepted cost of CUDA 13"),
        (CU130, (5, 0), False, "Maxwell, dropped by CUDA 13"),
    ],
)
def test_capability_rule(archs, device, expected, why):
    assert _usable(archs, device) is expected, why


def test_sm_120_parses_as_major_12():
    """The digits are not fixed-width: sm_86 is 8.6 but sm_120 is 12.0.

    Read the wrong way, Blackwell either becomes major 1 or major 120 and gets
    compared against a set of architectures it has nothing to do with.
    """
    assert _parse_arch("sm_120") == (12, 0)
    assert _parse_arch("sm_100") == (10, 0)
    assert _parse_arch("sm_86") == (8, 6)
    assert _parse_arch("sm_90") == (9, 0)


def test_ptx_entries_are_ignored():
    """`compute_*` entries are PTX, not compiled code. Treating them as
    architectures would claim support this build cannot guarantee."""
    assert _parse_arch("compute_90") is None
    assert _parse_arch("") is None
    assert _parse_arch("sm_") is None


def test_forward_compatible_only_within_a_major_version():
    """sm_86 code runs on sm_89; nothing below sm_120 runs on sm_120."""
    assert _runs_on((8, 6), (8, 9)) is True
    assert _runs_on((8, 9), (8, 6)) is False, "a newer minor cannot run on an older device"
    assert _runs_on((9, 0), (12, 0)) is False, "majors are not forward compatible"


class _FakeCuda:
    def __init__(self, available, archs=(), capability=(12, 0)):
        self._available, self._archs, self._cap = available, list(archs), capability

    def is_available(self):
        return self._available

    def get_arch_list(self):
        return self._archs

    def get_device_capability(self, _i=0):
        return self._cap

    def get_device_name(self, _i=0):
        return "NVIDIA GeForce RTX 5070 Ti"


def _patch(monkeypatch, fake):
    torch = pytest.importorskip("torch", reason="torch is not installed on CI")

    monkeypatch.setattr(torch, "cuda", fake)
    from core import gpu

    monkeypatch.setattr(gpu, "_OLD_DRIVER_SEEN", False)


def test_reports_no_gpu_distinctly(monkeypatch):
    """"No GPU" and "GPU we cannot use" both mean CPU but share no remedy, so
    preflight has to tell them apart without matching on prose."""
    _patch(monkeypatch, _FakeCuda(available=False))
    usable, reason = cuda_usable()
    assert usable is False
    assert reason == NO_GPU


def test_names_both_architectures_when_the_card_is_too_new(monkeypatch):
    """The message has to carry the card's capability and the build's ceiling.

    Diagnosing #83 needed exactly those two numbers side by side; a bare
    "GPU unsupported" would have sent the next report round the same loop.
    """
    _patch(monkeypatch, _FakeCuda(available=True, archs=CU126, capability=(12, 0)))
    usable, reason = cuda_usable()
    assert usable is False
    assert "sm_120" in reason
    assert "sm_90" in reason


def test_cpu_only_build_is_named_as_such(monkeypatch):
    """An empty arch list is the CPU-only wheel, which on Windows is what a
    plain `pip install torch` gives. The GPU is real; the build is the problem,
    and saying "no GPU detected" would send someone to check their hardware."""
    _patch(monkeypatch, _FakeCuda(available=True, archs=[], capability=(8, 6)))
    usable, reason = cuda_usable()
    assert usable is False
    assert "CPU-only" in reason


def test_never_raises(monkeypatch):
    """A broken GPU probe is a reason to use the CPU, never a reason to take
    the caller down — this runs inside preflight and the tracker."""

    class _Exploding:
        def is_available(self):
            raise RuntimeError("driver on fire")

    _patch(monkeypatch, _Exploding())
    usable, reason = cuda_usable()
    assert usable is False
    assert "could not check" in reason


def test_real_machine_agrees_with_torch():
    """Whatever this machine has, the verdict must match what torch reports.

    Guards the upgrade itself: after moving to cu130 a working GPU must still
    come back usable, so a silent demotion to CPU cannot pass as success.
    """
    torch = pytest.importorskip("torch")
    if not torch.cuda.is_available():
        pytest.skip("no CUDA GPU on this machine")

    usable, reason = cuda_usable()
    device = torch.cuda.get_device_capability(0)
    expected = _usable(torch.cuda.get_arch_list(), device)
    assert usable is expected, (
        f"sm_{device[0]}{device[1]} against {torch.cuda.get_arch_list()}: {reason}"
    )


# ---------------------------------------------------------------------------
# A GPU that is too OLD. Everything above was written for the too-new case
# (issue #83, an RTX 5070 Ti). The other end arrived as a GTX 1060 crashing at
# the reactions stage, after preflight had already told its owner he was on CPU.
# ---------------------------------------------------------------------------
SHIPPED = ["sm_75", "sm_80", "sm_86", "sm_90", "sm_100", "sm_120"]


def test_an_old_card_is_told_about_the_floor_not_the_ceiling(monkeypatch):
    """Reporting only the ceiling reads as nonsense to a GTX 10-series owner.

    He was told "sm_61, and this build only goes up to sm_120", reasonably
    concluded 61 < 120 so it should work, and opened a bug quoting the README.
    The number that excludes him is the FLOOR.
    """
    fake = _FakeCuda(available=True, archs=SHIPPED, capability=(6, 1))
    fake.get_device_name = lambda _i=0: "NVIDIA GeForce GTX 1060 6GB"
    _patch(monkeypatch, fake)

    usable, reason = cuda_usable()
    assert usable is False
    assert "sm_61" in reason
    assert "older than" in reason and "sm_75" in reason
    assert "only goes up to" not in reason, "that wording is for the too-NEW case"


def test_too_old_and_too_new_are_told_apart(monkeypatch):
    """They need opposite advice: one is fixed by a future release, the other
    is made worse by it — the CUDA that adds Blackwell dropped Pascal."""
    from core.gpu import gpu_too_old

    old = _FakeCuda(available=True, archs=SHIPPED, capability=(6, 1))
    _patch(monkeypatch, old)
    assert gpu_too_old(cuda_usable()[1]) is True

    new = _FakeCuda(available=True, archs=["sm_75", "sm_90"], capability=(12, 0))
    _patch(monkeypatch, new)
    assert gpu_too_old(cuda_usable()[1]) is False


def test_torch_device_follows_usability(monkeypatch):
    from core import gpu

    monkeypatch.setattr(gpu, "_DEVICE", None)
    _patch(monkeypatch, _FakeCuda(available=True, archs=SHIPPED, capability=(6, 1)))
    assert gpu.torch_device() == "cpu"

    monkeypatch.setattr(gpu, "_DEVICE", None)
    _patch(monkeypatch, _FakeCuda(available=True, archs=SHIPPED, capability=(8, 6)))
    assert gpu.torch_device() == "cuda"


# ---------------------------------------------------------------------------
# The two guards that would have caught the crash. Both defects were a single
# missing argument, invisible to every other test in the suite.
# ---------------------------------------------------------------------------
def _engine_sources():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    for pkg in ("core", "video", "analysis", "longform", "server", "transcription"):
        for path in (root / pkg).rglob("*.py"):
            if "third_party" not in path.parts:
                yield path


def test_no_inference_call_lets_ultralytics_pick_the_device():
    """`predict()` without `device=` calls `select_device("")`, which
    "auto-selects the first available GPU" — silently undoing a deliberate CPU
    decision and killing the job on the first frame. That is the GTX 1060 bug.
    """
    import re

    offenders = []
    for path in _engine_sources():
        text = path.read_text(encoding="utf-8", errors="replace")
        for m in re.finditer(r"\.predict\(", text):
            # Scan from the opening bracket, not from the dot: starting at "."
            # the depth counter is already balanced and the scan stops on the
            # second character, before it has seen any arguments.
            start = m.end() - 1
            depth, end = 0, len(text)
            for i in range(start, min(start + 600, len(text))):
                depth += text[i] == "("
                depth -= text[i] == ")"
                if depth == 0:
                    end = i
                    break
            if "device=" not in text[start:end]:
                line = text[:m.start()].count("\n") + 1
                offenders.append(f"{path.name}:{line}")
    assert not offenders, (
        "these let ultralytics choose the device, which overrides the CPU "
        f"fallback and crashes unsupported GPUs: {offenders}")


def test_device_choice_goes_through_core_gpu():
    """`torch.cuda.is_available()` answers "is a driver and card present", not
    "can this build run on it". core/gpu.py exists to replace it; video/asd.py
    still used it and would have crashed the same cards one stage later."""
    offenders = []
    for path in _engine_sources():
        if path.name in ("gpu.py", "feedback.py"):
            # gpu.py is the one place allowed to ask torch directly, and
            # feedback.py only REPORTS what torch sees for a bug report -- it
            # never picks a device from the answer.
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        for i, line in enumerate(text.splitlines(), 1):
            if "torch.cuda.is_available()" in line and not line.lstrip().startswith("#"):
                offenders.append(f"{path.name}:{i}")
    assert not offenders, (
        "use core.gpu.torch_device() instead — is_available() is true for a "
        f"card this build has no kernels for: {offenders}")


# ---------------------------------------------------------------------------
# Issue #311: an RTX 3050 laptop on driver 566.36 against the CUDA 13 build.
# torch says "not available" and warns that the driver is too old; the user was
# told "no CUDA GPU detected" and that an NVIDIA GPU would help.
# ---------------------------------------------------------------------------
class _OldDriverCuda(_FakeCuda):
    def __init__(self, warn=True, nvml=None):
        super().__init__(available=False)
        self._warn = warn
        if nvml is not None:
            self._raw_device_count_nvml = nvml

    def is_available(self):
        if self._warn:
            import warnings

            warnings.warn(
                "CUDA initialization: The NVIDIA driver on your system is too "
                "old (found version 12070). Please update your GPU driver.",
                UserWarning,
                stacklevel=2,
            )
        return False


def test_an_old_driver_is_not_reported_as_no_gpu(monkeypatch):
    from core import preflight
    from core.gpu import driver_too_old

    _patch(monkeypatch, _OldDriverCuda())
    usable, reason = cuda_usable()
    assert usable is False
    assert reason != NO_GPU
    assert driver_too_old(reason)

    check = preflight.check_gpu()
    assert check.ok is False and check.blocking is False
    assert "driver" in check.fix and "580" in check.fix
    assert "An NVIDIA GPU gives" not in check.fix


def test_old_driver_seen_by_nvml_when_the_warning_already_fired(monkeypatch):
    """torch shows its warning once per process; NVML still sees the card."""
    from core.gpu import driver_too_old

    _patch(monkeypatch, _OldDriverCuda(warn=False, nvml=lambda: 1))
    assert driver_too_old(cuda_usable()[1])

    # NVML missing (-1), or the private probe failing, stays "no GPU".
    _patch(monkeypatch, _OldDriverCuda(warn=False, nvml=lambda: -1))
    assert cuda_usable() == (False, NO_GPU)

    def _boom():
        raise RuntimeError("nvml")

    _patch(monkeypatch, _OldDriverCuda(warn=False, nvml=_boom))
    assert cuda_usable() == (False, NO_GPU)


def test_old_driver_verdict_survives_the_warning_firing_only_once(monkeypatch):
    """The review's case: torch warns on the first is_available() only, and on
    Windows its NVML probe raises (it loads libnvidia-ml.so.1). Settings and
    feedback diagnostics call cuda_usable() again later in the same process."""
    from core import preflight
    from core.gpu import driver_too_old

    def _linux_only_nvml():
        raise FileNotFoundError("libnvidia-ml.so.1")

    fake = _OldDriverCuda(nvml=_linux_only_nvml)
    calls = {"n": 0}
    first = fake.is_available

    def once():
        calls["n"] += 1
        if calls["n"] == 1:
            return first()
        return False

    fake.is_available = once
    _patch(monkeypatch, fake)

    assert driver_too_old(cuda_usable()[1])
    assert driver_too_old(cuda_usable()[1])
    assert "An NVIDIA GPU gives" not in preflight.check_gpu().fix
    assert calls["n"] == 3


# --- a CPU-only PyTorch on an NVIDIA PC (#281) ----------------------------------


def _cpu_only_torch(monkeypatch, nvidia_smi):
    _patch(monkeypatch, _FakeCuda(available=False))
    import torch

    from core import gpu

    monkeypatch.setattr(torch.version, "cuda", None)
    monkeypatch.setattr(gpu, "_nvidia_driver_present", lambda: nvidia_smi)


def test_a_cpu_only_torch_on_an_nvidia_pc_says_so(monkeypatch):
    from core import preflight
    from core.gpu import cpu_only_torch, driver_too_old

    _cpu_only_torch(monkeypatch, nvidia_smi=True)
    usable, reason = cuda_usable()
    assert usable is False and reason != NO_GPU
    assert cpu_only_torch(reason) and not driver_too_old(reason)

    monkeypatch.delattr(preflight.sys, "frozen", raising=False)
    check = preflight.check_gpu()
    assert check.ok is False and check.blocking is False
    assert "CPU-only PyTorch build" in check.detail
    assert "--index-url https://download.pytorch.org/whl/cu130" in check.fix
    assert "pip uninstall -y torch torchvision" in check.fix
    assert "An NVIDIA GPU gives" not in check.fix


def test_a_cpu_only_torch_without_nvidia_keeps_todays_text(monkeypatch):
    from core import preflight

    _cpu_only_torch(monkeypatch, nvidia_smi=False)
    assert cuda_usable() == (False, NO_GPU)
    monkeypatch.delattr(preflight.sys, "frozen", raising=False)
    check = preflight.check_gpu()
    assert check.detail == f"{NO_GPU} — running on CPU"
    assert "An NVIDIA GPU gives" in check.fix


def test_a_cpu_only_torch_is_never_called_an_old_driver(monkeypatch):
    """NVML can see the card on Linux even with a CPU build; the build is the
    problem, not the driver."""
    from core.gpu import cpu_only_torch, driver_too_old

    _cpu_only_torch(monkeypatch, nvidia_smi=True)
    import torch

    monkeypatch.setattr(torch.cuda, "_raw_device_count_nvml", lambda: 1, raising=False)
    reason = cuda_usable()[1]
    assert cpu_only_torch(reason) and not driver_too_old(reason)


def test_the_installed_app_is_not_sent_to_pip_for_a_cpu_only_build(monkeypatch):
    from core import preflight

    _cpu_only_torch(monkeypatch, nvidia_smi=True)
    monkeypatch.setattr(preflight.sys, "frozen", True, raising=False)
    assert "pip" not in preflight.check_gpu().fix
