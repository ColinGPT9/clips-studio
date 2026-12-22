"""Is this install actually able to make a clip?

An installed copy has more ways to be half-ready than a dev checkout: FFmpeg
might not have shipped, the AI runtime might not have started, the model might
not be pulled, the transcription weights might be absent, the disk might be
full. Each of those used to surface as a stack trace somewhere deep in a
pipeline stage, twenty minutes into a video.

This checks them up front and says which one is wrong in words a creator can
act on. The setup wizard runs it on first launch; the app can run it any time
something looks broken.

Nothing here raises — a check that itself fails is reported as a failed check.
"""

import math
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

from core.binaries import bundled_whisper_sizes, ffmpeg, ffprobe, has_bundled_ollama

# Below this a single long video can fill the disk part-way through rendering.
MIN_FREE_GB = 20

# What the README asks for. A PC sold with 16 GB often reports less as usable,
# because graphics inside the processor keep a part of it for themselves, so
# where only the usable figure is known this much is allowed for that.
MIN_MEMORY_GB = 16
SHARED_MEMORY_GB = 2

# Where local AI cannot run, the recommended cloud path, on the user's own key.
_CLOUD_HINT = "Or, if this PC can't run AI, use your own OpenRouter key in Settings → AI."


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""
    fix: str = ""          # what the user should do; empty when ok
    blocking: bool = True  # False = degraded but still usable


@dataclass
class Preflight:
    checks: list[Check] = field(default_factory=list)

    @property
    def ready(self) -> bool:
        """True when nothing BLOCKING is wrong. Degraded checks (no GPU, low
        disk) don't stop a creator from making a clip."""
        return all(c.ok or not c.blocking for c in self.checks)

    def as_dict(self) -> dict:
        return {
            "ready": self.ready,
            "checks": [
                {"name": c.name, "ok": c.ok, "detail": c.detail,
                 "fix": c.fix, "blocking": c.blocking}
                for c in self.checks
            ],
        }


def _binary_version(path: str, label: str) -> str:
    """First line of `<binary> -version`, or "" if it won't run."""
    try:
        out = subprocess.run([path, "-version"], capture_output=True, text=True,
                             timeout=30, encoding="utf-8", errors="replace")
        first = (out.stdout or "").splitlines()
        return first[0].replace(f"{label} version ", "") if first else ""
    except Exception:
        return ""


# The oldest FFmpeg the pipeline runs on: it passes -fps_mode, which FFmpeg
# 5.1 added (#286). An older one passes -version, so without this the setup
# screen said "ready" and every clip then failed. The installed app ships
# 8.1.2, so only a run from source can meet an older one.
FFMPEG_MIN = (5, 1)
FETCH_FFMPEG = "python scripts/fetch_ffmpeg.py"

# "4.4.2-0ubuntu0.22.04.1", "n5.0.1-...", "8.1.2-essentials_build-...". A git
# build ("N-124941-g54749da98a-20260610") has no release number and matches
# nothing, which is right: it is newer than any release.
_FFMPEG_RELEASE = re.compile(r"^n?(\d+)\.(\d+)((?:\.\d+)*)")


def ffmpeg_release(version: str) -> tuple[tuple[int, int], str] | None:
    """`((major, minor), "4.4.2")` from a `-version` line, or None when it
    names no release (a git build, or something unexpected)."""
    m = _FFMPEG_RELEASE.match((version or "").strip())
    if not m:
        return None
    return (int(m.group(1)), int(m.group(2))), f"{m.group(1)}.{m.group(2)}{m.group(3)}"


def check_ffmpeg() -> list[Check]:
    # A run from source finds whatever FFmpeg is on PATH, and has a command
    # line to fetch the tested one. The installed app carries its own, so it
    # is never sent to a command line and never stopped for a version.
    source = not getattr(sys, "frozen", False)
    minimum = ".".join(map(str, FFMPEG_MIN))
    checks = []
    for label, path in (("ffmpeg", ffmpeg()), ("ffprobe", ffprobe())):
        # A bare name means nothing resolved it — not bundled, not on PATH.
        resolved = path != label or shutil.which(label) is not None
        version = _binary_version(path, label) if resolved else ""
        if not version:
            checks.append(Check(
                name=label, ok=False, detail="not found",
                fix=f"Run {FETCH_FFMPEG}, or install FFmpeg {minimum} or newer "
                    "with libx264 and libass and put it on your PATH." if source else
                    "This should ship with Clips Kitty. Reinstall the app, or "
                    "install FFmpeg and put it on your PATH.",
            ))
            continue
        release = ffmpeg_release(version)
        if source and release is not None and release[0] < FFMPEG_MIN:
            name = "FFmpeg" if label == "ffmpeg" else "FFprobe"
            checks.append(Check(
                name=label, ok=False, detail=version,
                fix=f"This {name} ({release[1]}) is too old: Clips Kitty needs FFmpeg "
                    f"{minimum} or newer. Run {FETCH_FFMPEG} to get the tested version, "
                    f"or install FFmpeg {minimum} or newer with libx264 and libass.",
            ))
            continue
        checks.append(Check(name=label, ok=True, detail=version))
    return checks


def _ollama_unreachable(host: str, e: Exception) -> list[Check]:
    return [Check(
        name="ollama",
        ok=False,
        detail=f"not reachable at {host} ({type(e).__name__})",
        fix="The AI runtime that ships with Clips Kitty did not start. "
            "Restarting the app usually fixes it. If it keeps happening, "
            f"please report it — this one is not your fault. {_CLOUD_HINT}"
            if has_bundled_ollama() else
            "Install Ollama from https://ollama.com and let it run in the "
            "background. Clips Kitty uses it for the AI that picks and "
            f"titles clips. {_CLOUD_HINT}",
    )]


def check_ollama(host: str, model: str) -> list[Check]:
    """Ollama serves the LLM.

    Installed copies ship their own and Electron starts it, so this failing is
    a bug rather than an errand. A checkout borrows whatever Ollama the
    developer runs, where it means the familiar thing — so the advice given
    depends on which of the two this is.
    """
    try:
        # Inside the try: a copy whose requests will not import is a failed
        # check like any other, not a crashed setup screen.
        import requests

        r = requests.get(f"{host.rstrip('/')}/api/tags", timeout=5)
        r.raise_for_status()
        installed = [m.get("name", "") for m in (r.json().get("models") or [])]
    except Exception as e:
        if type(e).__name__ != "ReadTimeout":
            return _ollama_unreachable(host, e)
        # requests' ReadTimeout, matched by name: requests itself may be the
        # import that failed, so its exception classes can't be named here.
        # The connection was accepted, so the runtime is running but not
        # answering yet. The bundled one spends its first seconds looking at
        # the graphics card before it serves anything (longer after a driver
        # update); the setup window checks again by itself (#280).
        bundled = has_bundled_ollama()
        return [Check(
            name="ollama",
            ok=False,
            detail="starting up" if bundled else f"not answering at {host} ({type(e).__name__})",
            fix="The AI runtime is still starting: it checks your graphics card first, "
                "which can take a minute. This page checks again by itself."
                if bundled else
                "Ollama is running but did not answer in time. Give it a moment and "
                f"check again. {_CLOUD_HINT}",
        )]

    checks = [Check(name="ollama", ok=True,
                    detail=f"running, {len(installed)} model(s) installed")]

    # Ask whether a model can be used, NOT whether one particular model is
    # present. Demanding the configured tag failed Store certification: setup
    # downloads the model it recommends for your hardware, which on a machine
    # with no graphics card is not the one settings.yaml ships with, so a
    # reviewer watched gemma3:4b reach 100% and still be told gemma:7b was
    # missing. "The recommended model is absent" and "there is no AI at all"
    # are completely different situations and only the second is a failure.
    #
    # The name shown is the one a job will load, from the list just fetched:
    # with "gemma3" in settings and gemma3:12b pulled, that is gemma3:12b, not
    # the bare family, which Ollama would read as gemma3:latest (#149).
    from llm.manager import usable_model_in

    usable = usable_model_in(model, installed)
    checks.append(Check(
        name="model",
        ok=bool(usable),
        detail=f"{usable} installed" if usable else "no AI model installed",
        # No `ollama pull` hint for an installed copy: the bundled runtime has
        # its own port and its own model folder, so a command typed into a
        # terminal would download into a store this app never reads.
        fix="" if usable else
            f"Download a model from the Models page. {_CLOUD_HINT}" if has_bundled_ollama() else
            f"Download one from the Models page, or run: ollama pull gemma3:4b. {_CLOUD_HINT}",
    ))
    return checks


def check_cloud_ai(provider: str, model: str, data_dir) -> Check:
    """A cloud model on the user's own key: is one chosen, and is the key saved?

    No network call. Whether the key still works is what Test connection in
    Settings → AI answers; a check that ran on every page load would spend the
    user's rate limit to repeat it.
    """
    from llm.providers.catalog import get
    from llm.providers.keys import has_key
    from llm.signin import catalog as signin

    if signin.is_signin(provider):
        # A plan signed in to instead of a key: asks only what it already knows.
        plan = signin.get(provider, data_dir)
        if plan is None or not plan.available():
            return Check(name="ai", ok=False, detail="ChatGPT plan: not installed in this version",
                         fix="Choose another AI in Settings → AI.")
        if not model:
            return Check(name="ai", ok=False, detail=f"{plan.label}: no model chosen",
                         fix=f"Choose a {plan.label} model in Settings → AI.")
        if not plan.status().get("signed_in"):
            return Check(name="ai", ok=False, detail=f"{plan.label}: not signed in",
                         fix="Sign in with ChatGPT in Settings → AI.")
        return Check(name="ai", ok=True, detail=f"{plan.label} · {model} (signed in)")

    spec = get(provider)
    if spec is None:
        return Check(name="ai", ok=False, detail=f"unknown AI provider '{provider}'",
                     fix="Choose an AI model in Settings → AI.")
    if not model:
        return Check(name="ai", ok=False, detail=f"{spec.label}: no model chosen",
                     fix=f"Choose a {spec.label} model in Settings → AI.")
    if not has_key(data_dir, provider):
        return Check(name="ai", ok=False, detail=f"{spec.label}: no API key saved",
                     fix=f"Add your own {spec.key_label} in Settings → AI.")
    return Check(name="ai", ok=True, detail=f"{spec.label} · {model} (your API key)")


def check_local_server(model: str, data_dir) -> Check:
    """The person's own local server (Settings > Advanced settings): is the
    address allowed, a model chosen, and does something answer there? A
    half-second connect, no request: a check on every page load must not
    make the server load a model."""
    from llm.providers import local_server as ls

    fix = "Start your local server, or turn it off in Settings > Advanced settings."
    try:
        target = ls.target_in_use(data_dir)
    except ls.NotAllowed as e:
        return Check(name="ai", ok=False, detail=str(e), fix=fix)
    if not model:
        return Check(name="ai", ok=False, detail=ls.PICK_MODEL, fix=fix)
    if not ls.reachable(target, 0.5):
        from llm.providers.http import NOT_RUNNING

        return Check(name="ai", ok=False, detail=NOT_RUNNING, fix=fix)
    return Check(name="ai", ok=True, detail=f"Local server · {model}")


def check_cloud_transcription(provider: str, data_dir) -> Check:
    """Online transcription on the user's own key: is the key saved?"""
    from llm.providers.catalog import get
    from llm.providers.keys import has_key

    spec = get(provider)
    if spec is None or not spec.stt:
        return Check(name="transcription", ok=False, detail=f"'{provider}' can't transcribe",
                     fix="Choose where transcription runs in Settings → AI.")
    if not has_key(data_dir, provider):
        return Check(name="transcription", ok=False, detail=f"{spec.label}: no API key saved",
                     fix=f"Add your own {spec.key_label} in Settings → AI.")
    return Check(name="transcription", ok=True, detail=f"online with {spec.label} (your API key)")


def check_whisper(configured: str) -> Check:
    """Transcription weights.

    Not blocking, because faster-whisper can still fetch them from Hugging
    Face and produce a correct transcript. But that fetch happens with no
    progress and no explanation, several minutes into a job, and looks exactly
    like a hang — so it is worth saying up front that it is going to happen.
    """
    have = bundled_whisper_sizes()
    if not have:
        return Check(
            name="whisper",
            ok=False,
            blocking=False,
            detail="no transcription weights bundled",
            fix="The first video will pause to download them (1-2 GB). That "
                "is a one-off, and it works — it just looks like nothing is "
                "happening while it runs.",
        )

    # "auto" resolves at load time by device, so both sizes have to be there
    # for it to be satisfied whichever machine this turns out to be.
    wanted = ("large-v3-turbo", "small") if configured == "auto" else (configured,)
    absent = [size for size in wanted if size not in have]
    return Check(
        name="whisper",
        ok=not absent,
        blocking=False,
        detail=f"{', '.join(have)} bundled",
        fix="" if not absent else
            f"{' and '.join(absent)} will be downloaded on first use, which "
            f"pauses that video for a few minutes.",
    )


def _left_text(info: dict) -> str:
    """The download's size, or what is left of it after a cut or cancelled one."""
    left = int(info.get("missing_bytes") or 0)
    if 0 < left < int(info.get("size_bytes") or 0):
        return f"{info.get('missing_text')} left of {info['size_text']}"
    return str(info["size_text"])


def check_gpu_speech(config: dict) -> Check | None:
    """The speech model for AMD and Intel cards (Whisper on DirectML), or None
    where it isn't used: NVIDIA and CPU-only PCs never get this row. Not
    blocking: until it is downloaded, speech-to-text runs on the processor."""
    try:
        from transcription import dml_whisper_download as dl

        info = dl.status(config)
    except Exception:
        return None
    if not info["offered"]:
        return None
    if info["installed"]:
        return Check(name="gpu_speech", ok=True, blocking=False,
                     detail=f"Speech-to-text runs on {info['card']}")
    return Check(name="gpu_speech", ok=False, blocking=False,
                 detail=("Speech-to-text runs on the processor until its graphics-card model is downloaded "
                         f"({_left_text(info)})"),
                 fix=("Download it in Settings, under Setup: the same speech model NVIDIA cards use, and much faster "
                      "than the processor."))


def check_voice() -> Check:
    """The built-in voice (voice/engines/kokoro.py): are its two files here?

    Never blocking: clipping needs no voice, and dubbing keeps its other
    voices without it. Only looks at the files' names and sizes, which is
    instant; the SHA-256 check that decides whether they are loaded happens
    when something first speaks (voice/kokoro_files.py), and what it found
    is used here from then on. Voice apps the
    person may have chosen in Settings → Voice are not contacted here.
    """
    from voice import kokoro_files
    from voice.engines import kokoro

    # An installed copy has no command line to send anyone to.
    frozen = getattr(sys, "frozen", False)
    carry_on = "Nothing to do for clipping. Dubbing uses its other voices."
    fix = carry_on if frozen else f"Run: {kokoro_files.FETCH_COMMAND}"
    if not kokoro.installed():
        return Check(name="voice", ok=False, blocking=False,
                     detail="The built-in voice is not installed in this copy.",
                     fix=carry_on if frozen else "Run: pip install -r requirements.txt")
    folder = kokoro_files.find()
    if folder is None:
        return Check(name="voice", ok=False, blocking=False, detail="Voice files missing.", fix=fix)
    for name, _label, _url, _sha, size in kokoro_files.FILES:
        try:
            found = (Path(folder) / name).stat().st_size
        except OSError:
            found = -1
        if found != size:
            return Check(name="voice", ok=False, blocking=False,
                         detail=f"The voice file {name} is not the one this version expects.", fix=fix)
    # A file of the right size that the SHA-256 check has since refused to
    # load (once something tried to speak) is not "ready" either. Reads
    # nothing: only what that check already found.
    wrong = kokoro_files.known_wrong(Path(folder))
    if wrong:
        return Check(name="voice", ok=False, blocking=False,
                     detail=f"The voice file {wrong} is not the one this version expects.", fix=fix)
    return Check(name="voice", ok=True, detail="Built-in voice ready")


# For a run from source on an NVIDIA PC with the CPU-only PyTorch: the CUDA 13
# build the installed app ships. Uninstalled first, because pip takes the
# CPU build as already satisfying "torch" and would change nothing.
TORCH_CUDA_COMMAND = ("pip uninstall -y torch torchvision, then pip install "
                      "torch==2.13.0 torchvision==0.28.0 --index-url https://download.pytorch.org/whl/cu130")
TORCH_FROM_SOURCE = ("PyTorch did not load, so transcription and tracking cannot run. "
                     "Run: pip install -r requirements.txt")


def _amd_intel_card():
    """The AMD/Intel card Windows lists, or None (never an NVIDIA PC)."""
    try:
        from core.display_adapters import amd_intel_card

        return amd_intel_card()
    except Exception:
        return None


def _built_in_graphics():
    try:
        from core.display_adapters import built_in_graphics

        return built_in_graphics()
    except Exception:
        return None


def _gpu_speech_state(config: dict | None) -> str | None:
    """Whether speech-to-text runs on an AMD/Intel card: "ready" (its model
    is downloaded), "offered" (it can be downloaded), or None (not used on
    this PC, or no settings given)."""
    if config is None:
        return None
    try:
        from transcription import dml_whisper_download as dl

        info = dl.status(config)
    except Exception:
        return None
    if not info["offered"]:
        return None
    return "ready" if info["installed"] else "offered"


def _gpu_tracking_state(config: dict | None) -> str | None:
    """Whether tracking runs on an AMD/Intel card (core/yolo.py): "ready",
    "missing" (its ONNX copy is not here), "failed" (DirectML failed earlier
    in this run), "unsupported" (the DirectML backend cannot be set up in this
    ultralytics), or None (not the DirectML path on this PC). Anything but
    "ready" means tracking runs on the processor."""
    try:
        from core import yolo

        detector = ((config or {}).get("tracking") or {}).get("detector") or "yolov8n-pose.pt"
        return yolo.tracking_state(detector)
    except Exception:
        return None


def _gpu_model_state(module: str) -> str | None:
    """Whether speaker detection ("video.asd") or game sounds
    ("analysis.panns") run on an AMD/Intel card: "ready", "missing", "failed",
    or None (not the DirectML path on this PC). Loads no model."""
    try:
        from importlib import import_module

        return import_module(module).card_state()
    except Exception:
        return None


def _and(names: list[str]) -> str:
    """"a", "a and b", "a, b and c"."""
    return " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)


def _runs(names: list[str]) -> str:
    return "runs" if len(names) == 1 and not names[0].endswith("sounds") else "run"


def check_gpu(config: dict | None = None) -> Check:
    """Not blocking: the app works on CPU, just slowly. Worth saying so
    plainly rather than letting someone conclude it's broken. `config` (the
    app's settings) lets the AMD/Intel text say whether speech-to-text runs
    on the card yet."""
    from core.gpu import (
        LOW_MEMORY_HINT,
        NO_GPU,
        REINSTALL_HINT,
        TORCH_NOT_LOADED,
        cpu_only_torch,
        driver_too_old,
        gpu_pinned,
        gpu_status,
        gpu_too_old,
        intel_gpu_name,
        total_vram_gb,
        xpu_class,
        xpu_torch_installed,
    )

    device, reason = gpu_status()
    source = not getattr(sys, "frozen", False)
    speech = None if device != "cpu" else _gpu_speech_state(config)

    # PyTorch not loading is not a GPU problem and has no CPU fallback:
    # transcription and tracking need it too. Telling someone to wait for a
    # newer CUDA build (issue #223) leaves them waiting on a damaged install.
    if device == "cpu" and reason.startswith(TORCH_NOT_LOADED):
        if "out of memory" in reason:
            return Check(name="gpu", ok=False, blocking=False,
                         detail=reason, fix=LOW_MEMORY_HINT)
        return Check(name="gpu", ok=False, blocking=False,
                     detail=f"{reason}, so the install is incomplete",
                     fix=TORCH_FROM_SOURCE if source else REINSTALL_HINT)

    if device != "cpu":
        vram = total_vram_gb(device)
        detail = f"{reason} ({vram:.0f} GB)" if vram else reason
        return Check(name="gpu", ok=True, detail=detail, blocking=False)

    if gpu_pinned(reason):
        # The card passed at start-up and a model then failed on it, so the
        # rest of this session runs on the CPU. Nothing about the build or
        # the card is known to be wrong, so the advice is only to restart.
        return Check(name="gpu", ok=False, blocking=False,
                     detail=f"{reason} — running on CPU",
                     fix=("The graphics card stopped working during this "
                          "session, so Clips Kitty switched to the CPU, which "
                          "works but is slower. Restart Clips Kitty to use "
                          "the graphics card again."))

    # A GPU that is present but unusable used to be reported here as ok=True,
    # so someone with a card newer than the bundled PyTorch was told their GPU
    # was fine right up until the job crashed on it. It is still not blocking —
    # CPU genuinely works — but it is not "fine", and the two cases share no
    # remedy at all.
    # The Intel explanation is for someone who can act on it: running from
    # source, where installing Intel's PyTorch (XPU) is the remedy. The
    # installed and Store apps ship CUDA or CPU PyTorch, so there it would
    # point at a build that does not exist, and an ordinary Intel iGPU (UHD
    # 630 and the like) is not an XPU device at all. Those keep the plain
    # no-GPU text. Checking frozen first also keeps PowerShell out of the
    # installed app's preflight.
    intel = None
    if not getattr(sys, "frozen", False):
        if "Intel" in reason or "XPU" in reason or reason == NO_GPU:
            name = intel_gpu_name()
            if name and (xpu_class(name) or xpu_torch_installed()):
                intel = name
    if source and cpu_only_torch(reason):
        # From source, `pip install -r requirements.txt` takes the CPU-only
        # torch on Windows (#281). The card is fine; the install says why not.
        fix = ("Processing will run on the CPU, which works but is slower. This "
               f"PyTorch was installed without CUDA. To use the GPU, run: {TORCH_CUDA_COMMAND}")
        detail = f"{reason} — running on CPU"
    elif intel:
        fix = ("Tracking, reactions and pose detection can use this Intel GPU "
               "when Clips Kitty runs from source with Intel's PyTorch (XPU) "
               "build installed (see the README). "
               + ("Speech-to-text runs on this card through DirectML." if speech == "ready" else
                  "Transcription stays on the CPU because its engine (CTranslate2) has no Intel GPU path."))
        detail = (f"{reason} — running on CPU" if intel.lower() in reason.lower()
                  else f"{intel} found, but {reason} — running on CPU")
    elif reason == NO_GPU and (card := _amd_intel_card()) is not None:
        # An AMD or Intel card PyTorch cannot see (#296, #227): it is there,
        # and the AI model uses it through Ollama's Vulkan backend.
        make, encoder = ("AMD", "AMD AMF") if card.vendor == "amd" else ("Intel", "Intel Quick Sync")
        tested = (f"The developer owns no {make} graphics card, so this has not been "
                  "tested on one: please send a report from the app saying how it went.")
        # What runs on the card is asked of each part, so this text follows
        # what is installed instead of naming a stage of the work.
        states = {"speech-to-text": speech, "tracking": _gpu_tracking_state(config),
                  "speaker detection": _gpu_model_state("video.asd"),
                  "game sounds": _gpu_model_state("analysis.panns")}
        here = [name for name, state in states.items() if state == "ready"]
        rest = [name for name in states if name not in here]
        fix = "The AI model that picks and titles clips runs on this card through Vulkan"
        if here:
            fix += f", and {_and(here)} {_runs(here)} on it through DirectML"
        fix += f". Video encoding uses {encoder}."
        if rest:
            words = _and(rest)
            fix += f" {words[0].upper()}{words[1:]} {_runs(rest)} on the processor, which works but is slower"
            if speech == "offered":
                fix += (f"; {'it' if rest == ['speech-to-text'] else 'speech-to-text'} moves to this card "
                        "once its model is downloaded (Settings, under Setup)")
            fix += "."
            if "speech-to-text" in rest:
                fix += " OpenRouter or cloud transcription (Settings, AI) speed that up."
        fix += f" {tested}"
        found = f"{card.name} ({card.vram_gb:.0f} GB) found"
        if here:
            detail = f"{found} — {_and(['the AI model', *here])} use it"
        else:
            detail = f"{found} — the AI model can use it"
        if rest:
            detail += "; the rest runs on the processor"
        if source:
            # A source install makes the ONNX copies itself; an installer carries them.
            from analysis.panns import EXPORT_COMMAND as SOUNDS_COMMAND
            from core.yolo import EXPORT_COMMAND as TRACKING_COMMAND
            from video.asd import EXPORT_COMMAND as SPEAKERS_COMMAND

            commands = {"tracking": TRACKING_COMMAND, "speaker detection": SPEAKERS_COMMAND,
                        "game sounds": SOUNDS_COMMAND}
            missing = [name for name in commands if states[name] == "missing"]
            if missing:
                fix += (f" To move {_and(missing)} to this card, run: "
                        f"{_and([commands[name] for name in missing])}")
    elif reason == NO_GPU and (built := _built_in_graphics()) is not None:
        fix = ("Clips Kitty works on the processor, more slowly. OpenRouter or "
               "cloud transcription (Settings, AI) are the faster option on this PC.")
        detail = f"{built.name} (built into the processor) — running on CPU"
    elif reason == NO_GPU:
        fix = ("Clips Kitty works without a GPU, but processing is much "
               "slower. An NVIDIA GPU gives the biggest speed-up.")
        detail = f"{reason} — running on CPU"
    elif driver_too_old(reason):
        fix = ("Processing will run on the CPU, which works but is slower. "
               "Update your NVIDIA graphics driver (580 or newer) and restart "
               "Clips Kitty to use the GPU.")
        detail = f"{reason} — running on CPU"
    elif gpu_too_old(reason):
        # Told to wait for a newer build, a GTX 10-series owner would be
        # waiting for the release that removes their card: the CUDA that adds
        # Blackwell is the same one that dropped Maxwell, Pascal and Volta.
        # Saying "permanent" is kinder than an upgrade that never arrives.
        fix = ("Processing will run on the CPU, which works but is slower. "
               "This is permanent for this graphics card — the CUDA versions "
               "that support newer cards dropped support for this one, so a "
               "future release will not change it.")
        detail = f"{reason} — running on CPU"
    elif "Intel" in reason or "XPU" in reason:
        fix = ("The Intel card is present, so this is a driver or PyTorch "
               "build issue rather than missing hardware. Update the Intel "
               "graphics driver and reinstall Intel's PyTorch (XPU) build. "
               + ("Speech-to-text runs on the card through DirectML either way." if speech == "ready" else
                  "Transcription remains on the CPU either way."))
        detail = f"{reason} — running on CPU"
    else:
        fix = ("Processing will run on the CPU, which works but is slower. "
               "Nothing to do on your end: this needs a Clips Kitty build "
               "made against a newer CUDA, which a future release will carry.")
        detail = f"{reason} — running on CPU"

    return Check(name="gpu", ok=False, blocking=False, detail=detail, fix=fix)


def check_disk(data_dir: Path) -> Check:
    try:
        target = data_dir if data_dir.exists() else data_dir.parent
        free_gb = shutil.disk_usage(target).free / 1e9
        ok = free_gb >= MIN_FREE_GB
        return Check(
            name="disk",
            ok=ok,
            blocking=False,
            detail=f"{free_gb:.0f} GB free",
            fix="" if ok else
                f"Under {MIN_FREE_GB} GB free. Source videos and clips are "
                f"large — clear space, or use Storage cleanup in Settings.",
        )
    except Exception as e:
        return Check(name="disk", ok=False, blocking=False,
                     detail=f"could not check ({type(e).__name__})")


def installed_memory_gb() -> float | None:
    """The memory fitted in this PC, or None where it can't be read (not
    Windows, or a PC whose firmware doesn't say)."""
    try:
        import ctypes

        kilobytes = ctypes.c_ulonglong(0)
        if not ctypes.windll.kernel32.GetPhysicallyInstalledSystemMemory(ctypes.byref(kilobytes)):
            return None
        return kilobytes.value / 1024 ** 2 or None
    except Exception:
        return None


def usable_memory_gb() -> float | None:
    """What Windows can hand out: the installed memory less what graphics and
    the firmware keep."""
    try:
        import psutil

        return psutil.virtual_memory().total / 1024 ** 3 or None
    except Exception:
        return None


def check_memory() -> Check | None:
    """A warning on a PC with less than 16 GB, and otherwise no row at all:
    not on a PC with enough, nor on one that doesn't say. Never blocking.
    The setup wizard reads the number at the start of `detail`."""
    installed = installed_memory_gb()
    memory, enough = installed, MIN_MEMORY_GB
    if installed is None:
        memory, enough = usable_memory_gb(), MIN_MEMORY_GB - SHARED_MEMORY_GB
    if memory is None or memory >= enough:
        return None
    size = math.ceil(memory)   # 7.3 usable is a PC with 8
    return Check(name="memory", ok=False, blocking=False,
                 detail=f"{size} GB of memory",
                 fix=(f"This PC has {size} GB of memory, and Clips Kitty is made for "
                      f"{MIN_MEMORY_GB} GB. It can still work, but AI on this PC may be very slow or stop partway. "
                      "The easy way is OpenRouter: the AI runs online, with your own key, in Settings → AI."))


def run(config: dict) -> Preflight:
    """Every check, in the order a creator would care about them."""
    pf = Preflight()
    pf.checks += check_ffmpeg()

    llm = config.get("llm") or {}
    host = llm.get("ollama_host") or "http://localhost:11434"
    from llm.spec import parse_spec

    provider, cloud_model = parse_spec(llm.get("backend") or config.get("model") or "")
    if provider == "ollama":
        # `llm.backend` is what the pipeline actually loads (llm/registry.py), and
        # load_config derives it from the flat `model:` key. Reading that key here
        # instead was a second source of truth, and defaulting it to a hard-coded
        # gemma:7b made the check demand a model nobody had chosen.
        model = (llm.get("backend") or config.get("model") or "").split("/")[-1]
        pf.checks += check_ollama(host, model)
        # Only where the AI runs on this PC: a cloud model is the way out.
        memory = check_memory()
        if memory is not None:
            pf.checks.append(memory)
    elif provider == "local_server":
        data_dir = llm.get("data_dir") or config.get("paths", {}).get("data_dir", "data")
        pf.checks.append(check_local_server(cloud_model, data_dir))
    else:
        # A cloud model on the user's own key needs neither Ollama nor a
        # download, so neither is checked: only that the key and model are set.
        data_dir = llm.get("data_dir") or config.get("paths", {}).get("data_dir", "data")
        pf.checks.append(check_cloud_ai(provider, cloud_model, data_dir))

    online = config.get("transcription") or {}
    if str(online.get("backend") or "local") == "local":
        whisper = (config.get("whisper") or {}).get("model") or "auto"
        pf.checks.append(check_whisper(str(whisper)))
        speech = check_gpu_speech(config)
        if speech is not None:
            pf.checks.append(speech)
    else:
        data_dir = llm.get("data_dir") or config.get("paths", {}).get("data_dir", "data")
        pf.checks.append(check_cloud_transcription(str(online.get("backend")), data_dir))

    pf.checks.append(check_gpu(config))
    try:
        pf.checks.append(check_voice())
    except Exception:  # a voice check must never take the other checks down with it
        pass
    pf.checks.append(check_disk(Path(config.get("paths", {}).get("data_dir", "data"))))
    return pf
