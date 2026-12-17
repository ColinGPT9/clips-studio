"""Which accelerator can actually run here, as opposed to merely being present.

`torch.cuda.is_available()` is the obvious check and it is not enough. It
answers "is there a driver and a device", not "was this build compiled for that
device". A GPU outside the shipped build's architecture list passes it, accepts
`.to("cuda")` without complaint — moving weights launches no kernel — and then
dies at the first inference with:

    CUDA error: no kernel image is available for execution on the device

That was issue #83: an RTX 5070 Ti (Blackwell, sm_120) against a CUDA 12.6
build whose newest architecture is sm_90.

This is a check rather than a one-off version bump because no build covers
every card, so the same failure arrives from the other end too: CUDA 13 gains
Blackwell and drops Maxwell, Pascal and Volta. Whatever we ship, somebody's GPU
is outside it, and the honest answer is to run on CPU and say so rather than to
crash halfway through their video.

Intel GPUs use PyTorch's separate XPU build (issue #227, an Arc B580). Same
rule: `torch.xpu.is_available()` says the driver sees a card, not that a
particular kernel will run. `xpu_usable()` runs a small convolution before
answering, so a broken XPU install falls back to the CPU at preflight rather
than at the first tracked frame.
"""

import subprocess

# The one reason callers need to tell apart from the rest: having no GPU and
# having one this build cannot use both mean "running on CPU", but the first is
# a hardware fact and the second is our problem to fix in a release. Compared
# by identity rather than by matching on prose, which would rot.
NO_GPU = "no CUDA GPU detected"
NO_XPU = "no Intel GPU (XPU) detected"

# A card is there but the installed driver is older than the CUDA this build
# of PyTorch was made with (issue #311: driver 566.36 against a CUDA 13 build).
# Neither "no GPU" nor anything a release fixes: the remedy is a driver update.
_DRIVER_TOO_OLD = "NVIDIA driver is too old"

# torch itself was built without CUDA: what a plain `pip install torch` gives
# on Windows (issue #281: an RTX 4070 with torch 2.15.0+cpu). The card and its
# driver are fine; only the PyTorch install is wrong.
CPU_ONLY = "CPU-only PyTorch build"

_DEVICE: str | None = None
_REASON: str | None = None
# The reason mark_gpu_unusable() pinned the process with, so preflight can
# tell "the card stopped working in this session" from a build that cannot
# use it. Compared with the current reason, so a reset cache is never pinned.
_PINNED_REASON: str | None = None

# torch shows its old-driver warning only once per process (c10 caches the
# failed device count), and its NVML fallback below is Linux-only. So the
# first verdict is remembered: the driver cannot change while we run, and
# without this every later check (Settings, feedback diagnostics) would say
# "no CUDA GPU detected" again.
_OLD_DRIVER_SEEN = False


def cpu_only_torch(reason: str) -> bool:
    """Whether `reason` says an NVIDIA card is there but PyTorch has no CUDA."""
    return CPU_ONLY in reason


def _nvidia_driver_present() -> bool:
    """Whether the NVIDIA driver's own tool is installed. It comes with every
    NVIDIA driver, on Windows and Linux, and needs nothing from torch."""
    import shutil

    return shutil.which("nvidia-smi") is not None


def driver_too_old(reason: str) -> bool:
    """Whether `reason` says the card is fine but its driver is too old."""
    return _DRIVER_TOO_OLD in reason


def _old_driver_warning(caught) -> bool:
    for w in caught:
        text = str(w.message).lower()
        if "driver" in text and ("too old" in text or "insufficient" in text):
            return True
    return False


def _card_present(torch) -> bool:
    """Whether NVML sees an NVIDIA card even though CUDA would not start.

    Only consulted after torch.cuda.is_available() said no, for when torch has
    already shown its old-driver warning once in this process. The probe is a
    private torch function, so anything odd about it means "no card": -1 is
    NVML missing, and a raise or a missing attribute is an older torch.
    """
    try:
        probe = getattr(torch.cuda, "_raw_device_count_nvml", None)
        return probe is not None and int(probe()) > 0
    except Exception:
        return False


def gpu_too_old(reason: str) -> bool:
    """Whether `reason` describes a card BELOW the build's oldest architecture.

    The two unusable cases need opposite advice. A card newer than the build is
    ours to fix in a release; a card older than it never will be, because the
    CUDA that gains new architectures is the same one that drops old ones.
    Telling a GTX 1060 owner to wait for a newer build is telling them to wait
    for the thing that would remove their card entirely.
    """
    return "older than" in reason


# How cuda_usable() begins its reason when `import torch` itself failed. That
# is not a GPU question at all: transcription and tracking need PyTorch too,
# so the app cannot fall back to the CPU, and "wait for a newer build" is the
# wrong advice. The copy on disk is incomplete or damaged (an interrupted
# install, or antivirus taking a DLL), and only a reinstall brings it back.
TORCH_NOT_LOADED = "PyTorch did not load"

REINSTALL_HINT = (
    "Clips Kitty's copy of PyTorch is damaged or incomplete on this PC, so "
    "transcription and tracking cannot run. Reinstall Clips Kitty with the "
    "latest installer, and if your antivirus removed or blocked a file, allow "
    "Clips Kitty's folder there first. Running from source: reinstall with "
    "pip install -r requirements.txt in a fresh virtual environment.")

# What a damaged PyTorch copy raises on Windows: a missing DLL ("DLL load
# failed", WinError 126) or a truncated one (WinError 193, "not a valid Win32
# application"). The text alone is not enough, since ctranslate2 or OpenCV can
# fail the same way, so damaged_torch() also needs PyTorch named somewhere.
_DLL_FAILURE_MARKERS = ("dll load failed", "winerror 126", "winerror 193",
                        "error loading", "not a valid win32 application")

# WinError 1455 ("The paging file is too small for this operation to
# complete. Error loading ...torch\lib\cudnn*.dll") reads like a damaged
# copy, but the files are fine: Windows ran short of memory while loading
# them, which is common on low-RAM laptops. A reinstall does not help.
_LOW_MEMORY_MARKERS = ("winerror 1455", "paging file")

LOW_MEMORY_HINT = (
    "Windows ran out of memory loading PyTorch. Close other apps or make "
    "the Windows page file bigger, then try again.")


def _chain(exc: BaseException | None):
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        seen.add(id(exc))
        yield exc
        exc = exc.__cause__ or exc.__context__


def _short_of_memory(exc: BaseException) -> bool:
    text = str(exc).lower()
    return any(m in text for m in _LOW_MEMORY_MARKERS)


def _names_torch(exc: BaseException) -> bool:
    text = str(exc).lower().replace("/", "\\")
    if "torch\\lib" in text or "torch._c" in text or "torch_python" in text:
        return True
    if (getattr(exc, "name", None) or "").split(".")[0] == "torch":
        return True
    # "DLL load failed while importing _C" names no package; the frame that
    # raised it does (...\torch\__init__.py).
    tb = exc.__traceback__
    while tb is not None:
        path = tb.tb_frame.f_code.co_filename.lower().replace("/", "\\")
        if "\\torch\\" in path:
            return True
        tb = tb.tb_next
    return False


def damaged_torch(exc: BaseException | None) -> bool:
    """Whether `exc` (or what caused it) is PyTorch failing to load its DLLs.

    Never raises: it runs inside a job's failure handler.
    """
    try:
        for e in _chain(exc):
            if (isinstance(e, (OSError, ImportError))
                    and any(m in str(e).lower() for m in _DLL_FAILURE_MARKERS)
                    and not _short_of_memory(e)
                    and _names_torch(e)):
                return True
    except Exception:
        return False
    return False


def torch_short_of_memory(exc: BaseException | None) -> bool:
    """Whether `exc` (or what caused it) is PyTorch failing to load because
    Windows ran out of memory (WinError 1455), not because a file is broken.

    Never raises: it runs inside a job's failure handler.
    """
    try:
        return any(isinstance(e, (OSError, ImportError)) and _short_of_memory(e)
                   and _names_torch(e) for e in _chain(exc))
    except Exception:
        return False


def _parse_arch(arch: str) -> tuple[int, int] | None:
    """`"sm_86"` -> `(8, 6)`. The last digit is the minor version and
    everything before it is the major, which is the only reading that gets
    both `sm_86` (8.6) and `sm_120` (12.0) right."""
    if not arch.startswith("sm_"):
        return None  # ignore "compute_*" PTX entries; see cuda_usable()
    digits = arch[3:]
    if not digits.isdigit() or len(digits) < 2:
        return None
    return int(digits[:-1]), int(digits[-1])


def _runs_on(arch: tuple[int, int], device: tuple[int, int]) -> bool:
    """Whether code compiled for `arch` runs on a device of capability
    `device`.

    Same major version, at or below the device's minor. CUDA is forward
    compatible within a major version but not across one: an RTX 4090 (sm_89)
    runs happily on sm_86 kernels, while an sm_120 card runs on nothing below
    sm_120. Testing for an exact match instead would quietly demote every 4090
    to CPU.
    """
    return arch[0] == device[0] and arch[1] <= device[1]


def cuda_usable() -> tuple[bool, str]:
    """`(usable, reason)` — whether CUDA work will actually run.

    The reason is always worth showing: "no CUDA GPU detected" and "your GPU is
    newer than this build" both mean "running on CPU" but have completely
    different fixes, and conflating them is how someone concludes their new
    graphics card is broken.
    """
    try:
        import torch
    except Exception as e:
        if torch_short_of_memory(e):
            return False, f"{TORCH_NOT_LOADED} (Windows ran out of memory)"
        return False, f"{TORCH_NOT_LOADED} ({type(e).__name__})"

    global _OLD_DRIVER_SEEN
    try:
        import warnings

        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            available = torch.cuda.is_available()
        if not available:
            # A build without CUDA cannot use any card, whatever the driver,
            # so this comes before the driver question. Without an NVIDIA
            # driver it is simply "no GPU", as before.
            if getattr(getattr(torch, "version", None), "cuda", None) is None:
                if _nvidia_driver_present():
                    return False, f"NVIDIA GPU found, but this is a {CPU_ONLY}"
                return False, NO_GPU
            if _old_driver_warning(caught) or _card_present(torch):
                _OLD_DRIVER_SEEN = True
            if _OLD_DRIVER_SEEN:
                cuda = getattr(getattr(torch, "version", None), "cuda", None) or "?"
                return False, (
                    f"NVIDIA GPU found, but the {_DRIVER_TOO_OLD} for this "
                    f"PyTorch build (CUDA {cuda})"
                )
            return False, NO_GPU

        name = torch.cuda.get_device_name(0)
        device = torch.cuda.get_device_capability(0)
        archs = [a for a in (_parse_arch(a) for a in torch.cuda.get_arch_list()) if a]

        # No architectures at all means a CPU-only build, which on Windows is
        # what a plain `pip install torch` gives you. Worth naming precisely,
        # because the GPU is real and the driver is fine.
        if not archs:
            return False, f"{name} found, but this is a {CPU_ONLY}"

        if any(_runs_on(a, device) for a in archs):
            return True, name

        # WHICH SIDE the card falls on decides what the user should do, so the
        # message has to say. Reporting only the ceiling reads as nonsense for
        # an old card — a GTX 1060 owner is told "sm_61, build goes up to
        # sm_120", concludes 61 < 120 so it should work, and reports a bug.
        # The number that excludes them is the FLOOR.
        here = f"sm_{device[0]}{device[1]}"
        if device < min(archs):
            oldest = min(archs)
            return False, (
                f"{name} is compute capability {here}, which is older than the "
                f"oldest this PyTorch build supports (sm_{oldest[0]}{oldest[1]})"
            )
        newest = max(archs)
        return False, (
            f"{name} is compute capability {here}, and this "
            f"PyTorch build only goes up to sm_{newest[0]}{newest[1]}"
        )
    except Exception as e:
        # Never let a diagnostic take the caller down: an unreadable GPU is a
        # reason to use the CPU, not a reason to fail.
        return False, f"could not check the GPU ({type(e).__name__})"


def _xpu_probe() -> None:
    """A convolution, because moving weights is not evidence a kernel exists.

    conv2d is the first real op in every detector this app runs, and it is the
    one bad XPU builds have historically failed on. One 8x8 input costs a few
    milliseconds once per process.
    """
    import torch

    x = torch.ones((1, 1, 8, 8), device="xpu")
    w = torch.ones((1, 1, 3, 3), device="xpu")
    torch.nn.functional.conv2d(x, w)
    torch.xpu.synchronize()


def xpu_usable() -> tuple[bool, str]:
    """`(usable, reason)` — whether Intel XPU inference will actually run."""
    try:
        import torch
    except Exception as e:
        return False, f"PyTorch did not load ({type(e).__name__})"

    try:
        if not hasattr(torch, "xpu") or not torch.xpu.is_available():
            return False, NO_XPU
        if torch.xpu.device_count() < 1:
            return False, NO_XPU

        name = torch.xpu.get_device_name(0)
        try:
            _xpu_probe()
        except Exception as e:
            # A card the driver lists but a kernel cannot use is exactly the
            # gap this check exists for. Say which card, not "no Intel GPU".
            return False, f"{name} found, but an XPU test inference failed ({type(e).__name__})"
        return True, name
    except Exception as e:
        return False, f"could not check the Intel GPU ({type(e).__name__})"


def gpu_status() -> tuple[str, str]:
    """`(device, reason)` where device is `"cuda"`, `"xpu"` or `"cpu"`.

    CUDA wins when both are visible: on the Windows builds this ships as, only
    one of the two torch variants can be installed anyway.
    """
    global _DEVICE, _REASON
    if _DEVICE is None:
        usable, cuda_reason = cuda_usable()
        if usable:
            _DEVICE, _REASON = "cuda", cuda_reason
        else:
            usable, xpu_reason = xpu_usable()
            if usable:
                _DEVICE, _REASON = "xpu", xpu_reason
            else:
                _DEVICE = "cpu"
                # Preserve the old sentinel when there is no accelerator at
                # all. A real Intel failure is more useful than "no CUDA".
                if cuda_reason == NO_GPU and xpu_reason == NO_XPU:
                    _REASON = NO_GPU
                else:
                    _REASON = xpu_reason if cuda_reason == NO_GPU else cuda_reason
    return _DEVICE, _REASON or ""


def torch_device() -> str:
    """`"cuda"`, `"xpu"` or `"cpu"` — the device every model must use.

    Exists because "don't move the model to CUDA" turned out not to be enough.
    Ultralytics rebuilds its predictor on each call with
    `select_device(self.args.device)`, and that default "auto-selects the first
    available GPU" — so a model deliberately left on the CPU was silently put
    back on a GPU this build has no kernels for, and died at the first frame.
    A GTX 1060 owner hit exactly that, at the reactions stage, after preflight
    had already told him he was running on CPU.

    Passing this explicitly at every call site removes the dependency on a
    third-party default that can change under us, which is the real lesson.

    Cached: the probes import torch and query the driver, and this is called
    per frame. The answer cannot change inside one process.
    """
    return gpu_status()[0]


def mark_gpu_unusable(reason: str) -> None:
    """Pin this process to the CPU after a model's own smoke test fails.

    A generic conv2d passing does not guarantee a particular Ultralytics model
    runs, and the first real prediction is the honest test. Without this the
    cache would keep handing `"cuda"`/`"xpu"` to the next frame and put the
    model back on the device that just failed.
    """
    global _DEVICE, _REASON, _PINNED_REASON
    _DEVICE, _REASON, _PINNED_REASON = "cpu", reason, reason


def gpu_pinned(reason: str) -> bool:
    """Whether `reason` is a mark_gpu_unusable() pin from earlier in this
    process: the GPU worked at start-up and then failed, so a restart is
    the remedy, not a different build."""
    return _PINNED_REASON is not None and reason == _PINNED_REASON


def total_vram_gb(device: str | None = None) -> float | None:
    """Video memory for the selected accelerator, or None if it cannot be read."""
    try:
        import torch

        device = device or torch_device()
        if device == "cuda":
            return torch.cuda.get_device_properties(0).total_memory / 1e9
        if device == "xpu":
            return torch.xpu.get_device_properties(0).total_memory / 1e9
        return None
    except Exception:
        return None


def xpu_class(adapter_name: str) -> bool:
    """Whether an Intel adapter name is a GPU that Intel's PyTorch (XPU) runs on.

    Arc cards and the Arc graphics in Core Ultra chips report "Arc" in the
    name Windows gives them. Older integrated graphics (UHD, Iris Xe) are not
    XPU devices, and telling their owners to install XPU PyTorch would send
    them after a speed-up they cannot get.
    """
    name = adapter_name.lower()
    return "intel" in name and ("arc" in name or "core ultra" in name)


def xpu_torch_installed() -> bool:
    """Whether the installed PyTorch is Intel's XPU build (cheap: no device query)."""
    try:
        import torch

        return bool(getattr(torch.version, "xpu", None))
    except Exception:
        return False


def intel_gpu_name() -> str | None:
    """The Intel display adapter Windows reports, or None.

    Used only to explain a CPU fallback: PyTorch cannot enumerate Intel
    hardware when it was built without XPU, and "no CUDA GPU detected" sends
    an Arc owner looking for a hardware fault that is not there.

    Returns None when an NVIDIA adapter is also present. Hybrid laptops put an
    Intel iGPU beside the NVIDIA card, and blaming the iGPU for a CUDA build
    that cannot run the NVIDIA card would point at the wrong device.
    """
    import platform

    if platform.system() != "Windows":
        return None
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command",
             "(Get-CimInstance Win32_VideoController).Name"],
            capture_output=True, text=True, timeout=5,
            encoding="utf-8", errors="replace",
        )
        names = [line.strip() for line in (out.stdout or "").splitlines() if line.strip()]
        if any("NVIDIA" in name for name in names):
            return None
        return next((name for name in names if "Intel" in name), None)
    except Exception:
        return None


# ---- the ONNX backend: CUDA, Intel XPU, DirectML, CPU (#227, #296) -----------
#
# torch_device() above is what every PyTorch model uses and stays exactly as it
# was. gpu_backend() is the separate answer for stages that run as ONNX
# models: like a game, one vendor-neutral path (DirectML) for any DirectX 12
# card, with NVIDIA keeping CUDA first because it is faster and proven.

BACKENDS = ("cuda", "xpu", "directml", "cpu")
# What can be forced. "xpu" is not offered: it exists only in source installs
# that put Intel's PyTorch in, and auto already picks it there.
FORCEABLE = ("auto", "cuda", "directml", "cpu")
BACKEND_ENV = "CLIPS_KITTY_GPU_BACKEND"

_BACKEND: tuple[str, str, int | None] | None = None
_BACKEND_KEY: tuple | None = None


def backend_preference(config: dict | None = None) -> str:
    """auto / cuda / directml / cpu: the env override first, then the hidden
    settings key `gpu.inference_backend`, else auto. Anything else is auto, so
    a typo never takes a working GPU away."""
    import os

    for raw in (os.environ.get(BACKEND_ENV), ((config or {}).get("gpu") or {}).get("inference_backend")):
        value = str(raw or "").strip().lower()
        if value in FORCEABLE and value != "auto":
            return value
    return "auto"


def _dml_card(any_vendor: bool):
    """The adapter DirectML should use, or None.

    Auto: the discrete AMD/Intel card (amd_intel_card), never built-in
    graphics. `any_vendor` (forced DirectML, or NVIDIA whose CUDA failed): the
    best real card of any make, discrete before built-in. Only adapters that
    came from DXGI, because only they have a DirectML device index."""
    from core import display_adapters as da

    card = da.best_adapter() if any_vendor else da.amd_intel_card()
    if card is None or card.dxgi_index is None:
        return None
    return card


def _nvidia_card_present() -> bool:
    """A real, discrete NVIDIA adapter in Windows' own list."""
    try:
        from core import display_adapters as da

        best = da.best_adapter()
        return best is not None and best.vendor == "nvidia" and not best.integrated
    except Exception:
        return False


def _try_directml(any_vendor: bool) -> tuple[str, str, int | None] | None:
    """("directml", card name, DXGI index) when DirectML runs on the chosen
    card, else None with nothing changed."""
    from core import dml

    if not dml.available():
        return None
    try:
        card = _dml_card(any_vendor)
    except Exception:
        card = None
    if card is None:
        return None
    ok, _why = dml.smoke(card.dxgi_index)
    return ("directml", card.name, card.dxgi_index) if ok else None


def _choose(preference: str) -> tuple[str, str, int | None]:
    if preference == "cpu":
        return "cpu", "forced to the CPU", None
    if preference == "directml":
        chosen = _try_directml(any_vendor=True)
        if chosen:
            return chosen
        from core import dml

        why = ("this ONNX Runtime has no DirectML provider" if not dml.available()
               else "DirectML found no usable graphics card")
        return "cpu", f"DirectML was asked for, but {why}", None
    device, reason = gpu_status()
    if preference == "cuda":
        return ("cuda", reason, 0) if device == "cuda" else ("cpu", f"CUDA was asked for, but {reason}", None)
    if device in ("cuda", "xpu"):
        return device, reason, 0
    # No usable CUDA/XPU. An AMD or Intel card takes DirectML; an NVIDIA card
    # whose CUDA cannot run (too new or too old for this build, an old driver,
    # a CPU-only PyTorch, or a CUDA failure earlier in this run) falls back to
    # DirectML on the same card rather than to the CPU.
    chosen = _try_directml(any_vendor=False)
    if chosen is None and _nvidia_card_present():
        chosen = _try_directml(any_vendor=True)
    if chosen:
        return chosen
    return "cpu", reason, None


def gpu_backend(config: dict | None = None) -> tuple[str, str, int | None]:
    """`(backend, reason, device index)` for ONNX stages.

    backend is "cuda", "xpu", "directml" or "cpu", in that order of
    preference. reason is the card's name when one is used, else why not.
    The index is the DirectML device_id (DXGI order) for "directml", 0 for
    CUDA/XPU, None for the CPU.

    Cached per preference and per GPU pin, so a CUDA failure later in the run
    (mark_gpu_unusable) moves the next stage to DirectML.
    """
    global _BACKEND, _BACKEND_KEY
    preference = backend_preference(config)
    key = (preference, _PINNED_REASON)
    if _BACKEND is None or _BACKEND_KEY != key:
        _BACKEND, _BACKEND_KEY = _choose(preference), key
    return _BACKEND


def describe_backend(backend: tuple[str, str, int | None]) -> str:
    """The log line's words: "GPU (DirectML) on AMD Radeon RX 9060 XT"."""
    kind, reason, _index = backend
    if kind == "cpu":
        return f"CPU ({reason})" if reason else "CPU"
    label = {"cuda": "CUDA", "xpu": "Intel XPU", "directml": "DirectML"}[kind]
    return f"GPU ({label}) on {reason}"


def _reset_backend() -> None:
    """Forget the cached backend (tests)."""
    global _BACKEND, _BACKEND_KEY
    _BACKEND = _BACKEND_KEY = None
