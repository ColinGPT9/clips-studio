"""Hardware-accelerated encoding selection — NVIDIA, AMD, Intel, and Apple Silicon.

Hardware encoders render H.264 many times faster than libx264 on CPU and
leave the CPU free for detection/analysis. Preference order:

  NVENC (NVIDIA) -> AMF (AMD) -> QSV (Intel) -> VideoToolbox (Apple Silicon/macOS) -> libx264 (CPU)

Detection is done once per process by actually test-encoding a frame WITH
THE EXACT ARGUMENTS we render with — an encoder can be listed by FFmpeg but
still fail at runtime (missing hardware, driver/session limits, unsupported
flags on older drivers). A failed probe just means the next candidate is
tried, so a wrong flag on some AMD driver degrades to CPU encoding instead
of breaking renders.

Config: video.encoder in settings.yaml — "auto" (default) or force one of
"nvenc" / "amf" / "qsv" / "videotoolbox" / "cpu". configure() applies it
once, at engine start, to every render in the process.

Exports in other sizes and codecs (video/export_presets.py) pick their encoder
with encoder_for(), which has probes and a cache of its own: an export can
never change the encoder the renders use.
"""

import contextlib
import contextvars
import subprocess
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass

from core.binaries import ffmpeg, ffprobe
from core.paths import discard

CPU_ARGS = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20"]

# Bitrate-led settings for the hardware encoders: constant-quality flags
# vary wildly between driver generations (especially AMF), while plain
# bitrate control works everywhere. 8 Mbps looks clean for 1080x1920 Shorts.
_CANDIDATES: dict[str, list[str]] = {
    "nvenc": ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "23", "-b:v", "0"],
    "amf": ["-c:v", "h264_amf", "-quality", "quality", "-b:v", "8M", "-maxrate", "12M"],
    "qsv": ["-c:v", "h264_qsv", "-global_quality", "23", "-preset", "medium"],
    "videotoolbox": ["-c:v", "h264_videotoolbox", "-b:v", "8M", "-maxrate", "12M"],
}

_selected: tuple[str, list[str]] | None = None  # cached (name, args)

# The encoder settings asked for (video.encoder), set by configure() when the
# engine starts. Every render without a config of its own uses it. Only two of
# the fifteen or so places that encode passed the config, so a forced encoder
# used to reach those two and, through them, whatever rendered after them.
_mode = "auto"

# Forced encoders whose probe failed. The render falls back to the CPU and
# the probe is not run again before every encode: with the setting reaching
# every encode, that would be a failing FFmpeg start for each one.
_refused: set[str] = set()


def _normalise_mode(value) -> str:
    """A video.encoder value as the code reads it: "auto", "cpu" or one of
    _CANDIDATES. Anything else counts as "auto", as it always has."""
    mode = str(value).strip().lower()
    return mode if mode in ("auto", "cpu") or mode in _CANDIDATES else "auto"


def _mode_of(config, default: str) -> str:
    """The encoder a config names, or `default` when it names none."""
    video = config.get("video") if isinstance(config, dict) else None
    value = video.get("encoder") if isinstance(video, dict) else None
    return default if value is None else _normalise_mode(value)


def configure(config: dict | None) -> str:
    """Use the settings' video.encoder for every render in this process.

    Called once when the engine starts (server/api.py create_app, and main.py
    for the command line). Nothing is probed here: the first encode probes, as
    it always has, so "auto" runs exactly the probes it ran before, in the
    same order and at the same moment. Returns the mode now in use."""
    global _mode, _selected
    mode = _mode_of(config, "auto")
    if mode != _mode:
        _mode = mode
        _selected = None
        _refused.clear()
    return _mode


def _probe(args: list[str]) -> bool:
    """Encode a tiny test clip with the candidate's real argument set."""
    try:
        result = subprocess.run(
            [
                ffmpeg(), "-v", "error",
                "-f", "lavfi", "-i", "color=black:s=256x256:d=0.1",
                *args,
                "-f", "null", "-",
            ],
            capture_output=True,
            timeout=30,
        )
        return result.returncode == 0
    except Exception:
        return False


def _select(mode: str) -> tuple[str, list[str]]:
    if mode == "cpu":
        return "cpu", CPU_ARGS
    if mode in _CANDIDATES:  # user forced a specific hardware encoder
        if _probe(_CANDIDATES[mode]):
            return mode, _CANDIDATES[mode]
        print(f"  Encoder: forced '{mode}' failed its probe — falling back to CPU")
        return "cpu", CPU_ARGS

    # auto: first hardware encoder that actually works on this machine
    for name, args in _CANDIDATES.items():
        if _probe(args):
            vendor = {
                "nvenc": "NVIDIA NVENC",
                "amf": "AMD AMF",
                "qsv": "Intel QSV",
                "videotoolbox": "Apple VideoToolbox",
            }[name]
            print(f"  Encoder: {vendor} (GPU) available — using hardware encoding")
            return name, args
    return "cpu", CPU_ARGS


# Every platform loudness-normalises uploads to roughly -14 LUFS. Clips cut
# from different sources arrive all over the place — measured across this
# app's own output, a 13.5 dB spread from a quiet reaction VOD (-25 LUFS) to
# a loud vlog (-12) — so the quiet ones were being pushed up by the platform
# along with their noise floor, and the loud ones pulled down. Normalising
# here means a viewer scrolling between two clips doesn't reach for the
# volume, and nothing is left clipping (one clip peaked at +0.8 dBFS).
LOUDNESS_LUFS = -14.0
LOUDNESS_PEAK = -1.5   # dBTP of headroom, so lossy encoders don't clip
LOUDNORM = f"loudnorm=I={LOUDNESS_LUFS:g}:TP={LOUDNESS_PEAK:g}:LRA=11"
_SYNC = "aresample=async=1"  # keep audio aligned to a rewritten timeline
# The levelling of a finished clip. loudnorm holds about 3 seconds back, and
# what is left when the clip ends comes with the wrong time: up to 0.1 s late,
# by the clip's length, so every clip had a short hole there and its last
# words behind the picture. So the times are counted from the samples again:
# _SYNC has filled every gap of 0.1 s or more, and a sound that starts late still
# does. loudnorm also hands over 192 kHz, which the AAC encoder takes as 96:
# at the same bitrate that is 3-6 dB further from the source where voices are
# than the 48 kHz every platform plays.
LEVELLED = f"{_SYNC},{LOUDNORM},asetpts=STARTPTS+N/SR/TB,aresample=48000"


def audio_filter_args(normalize: bool = True) -> list[str]:
    """The `-af` block for a clip's FINAL audio encode.

    Single-pass loudnorm: a second analysis pass is more exact, but it
    doubles the work for a 30-second clip and the difference lands well
    inside what streaming normalisation would absorb anyway.

    normalize=False for intermediate files — normalising a staging file and
    then normalising the result again is wasted work, and stacking the
    dynamic pass twice can audibly pump.
    """
    if not normalize:
        return ["-af", _SYNC]
    return ["-af", LEVELLED]


def hwaccel_input_args() -> list[str]:
    """Hardware DECODE flags, placed before -i. 'auto' picks NVDEC/D3D11VA/
    QSV when the input codec supports it and silently falls back to software
    when it doesn't — so this is safe on every input we feed FFmpeg."""
    return ["-hwaccel", "auto"]


def sampled_frames(clip_path, every: int, width: int, height: int, hwaccel: bool = True):
    """Yield every Nth frame as a BGR array, decoded on the GPU.

    A generator over `(frame_index, frame)`, where frame_index counts SOURCE
    frames — so `every=8` yields indices 0, 8, 16, ... exactly like the
    `frame_idx % step == 0` loops it replaces.

    This exists because decoding is what pins the CPU. cv2.VideoCapture has no
    CUDA in any pip wheel, and its decoder runs a thread pool that ignores
    cv2.setNumThreads, CAP_PROP_N_THREADS and OPENCV_FFMPEG_CAPTURE_OPTIONS —
    all three were measured and none had any effect. Decoding a 23s 1080p60
    clip that way cost 10.16 CPU-seconds spread over 6.2 CORES; with three
    clips rendering at once that is most of a 12-core machine, which is why
    the desktop became unusable during a job.

    Handing the same work to FFmpeg with -hwaccel costs 0.94 CPU-seconds on
    0.3 cores — 20x less — because NVDEC does the decode and only the frames
    actually wanted ever cross into Python. It is slightly slower in
    wall-clock, which is the intended trade: the GPU sits idle otherwise.

    `select` does the subsampling inside FFmpeg, so the frames that are
    skipped are never converted to BGR or copied.

    hwaccel=False forces software decode — the fallback for machines without
    NVDEC, and the switch to flip when checking whether a difference came from
    the decoder.
    """
    import subprocess

    import numpy as np

    from core.binaries import ffmpeg

    step = max(1, int(every))
    cmd = [ffmpeg(), "-v", "error"]
    if hwaccel:
        cmd += hwaccel_input_args()
    cmd += [
        "-i", str(clip_path),
        # Escape the comma: it separates filter arguments otherwise.
        "-vf", f"select='not(mod(n\\,{step}))'",
        # Keep the selected frames, do not resample. -fps_mode passthrough
        # is what -vsync 0 meant; FFmpeg 9 removed -vsync (#281).
        "-fps_mode", "passthrough",
        "-pix_fmt", "bgr24",        # what OpenCV and the models expect
        "-f", "rawvideo", "-",
    ]
    size = width * height * 3
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE)
    try:
        idx = 0
        while True:
            buf = proc.stdout.read(size)
            if len(buf) < size:     # short read: end of stream
                break
            yield idx * step, np.frombuffer(buf, np.uint8).reshape(height, width, 3)
            idx += 1
    finally:
        # A consumer that stops early (a cancel, an exception) must not leave
        # FFmpeg writing into a pipe nobody reads.
        if proc.poll() is None:
            proc.kill()
        if proc.stdout is not None:
            proc.stdout.close()
        proc.wait()


def video_encoder_args(config: dict | None = None) -> list[str]:
    """The `-c:v ...` argument block for FFmpeg output encoding.

    The encoder is the one configure() set from the settings. A config passed
    here that names an encoder still chooses it for the whole process, as it
    always has: the golden-render and benchmark scripts force the CPU encoder
    that way. A config that names none leaves the settings' choice alone.
    """
    global _selected
    mode = _mode_of(config, _mode)
    if _selected is None or (mode != "auto" and _selected[0] != mode and mode not in _refused):
        _selected = _select(mode)
        if mode != "auto" and _selected[0] != mode:
            _refused.add(mode)
    here = _cpu_args_here.get()
    if here is not None and _selected[0] == "cpu":
        return here
    return _selected[1]


# The CPU encoder's settings for the renders of one block of code, and only
# there: a context variable, so another thread's render never sees them.
# None unless cpu_encoder_args() set it, so every other render encodes
# exactly as configured. A hardware encoder in use is never replaced.
_cpu_args_here: contextvars.ContextVar = contextvars.ContextVar("cpu_encoder_args", default=None)


@contextlib.contextmanager
def cpu_encoder_args(args: list[str]):
    """Inside this block, renders that would encode on the CPU use `args`
    instead of CPU_ARGS. For a file that is encoded again before anyone
    sees it, such as the editor's caption-free base video (kitty_editor),
    where a faster preset costs nothing visible. Local to the thread."""
    token = _cpu_args_here.set(list(args))
    try:
        yield
    finally:
        _cpu_args_here.reset(token)


def using_hardware_encoder() -> bool:
    """Whether the selected encoder is a GPU one, so a caller can retry on CPU.

    `_probe()` encodes a synthetic 256x256 black frame, which proves the
    encoder loads — not that it accepts the footage in hand. h264_nvenc
    refuses 10-bit input, for one, so the probe can pass and every real encode
    still fail. A caller that knows it asked for hardware can fall back;
    without this it cannot tell whether falling back would change anything.
    """
    return _selected is not None and _selected[0] != "cpu"


# ---- Encoders for exports (video/export_presets.py) --------------------------
#
# An export can ask for H.264, HEVC or AV1, on the CPU or the graphics card.
# Which of those this PC can encode is found the same way as for renders, by
# encoding a test frame, but with probes and a cache of their own. That is the
# point: asking for an export on a particular encoder must never change the
# encoder every later render uses (_selected).


@dataclass(frozen=True)
class Encoder:
    """One FFmpeg video encoder an export can use."""

    codec: str    # h264 | hevc | av1
    family: str   # cpu | nvenc | amf | qsv | videotoolbox
    name: str     # FFmpeg's name for it: libx264, h264_nvenc, ...

    @property
    def hardware(self) -> bool:
        return self.family != "cpu"


# By codec, then family. AV1 has no CPU entry: the CPU AV1 encoders are far
# too slow for a creator waiting on an export, so AV1 is offered only where a
# graphics card encodes it (an RTX 40-series, a recent Radeon or Intel Arc).
EXPORT_ENCODERS: dict[str, dict[str, str]] = {
    "h264": {"nvenc": "h264_nvenc", "amf": "h264_amf", "qsv": "h264_qsv",
             "videotoolbox": "h264_videotoolbox", "cpu": "libx264"},
    "hevc": {"nvenc": "hevc_nvenc", "amf": "hevc_amf", "qsv": "hevc_qsv",
             "videotoolbox": "hevc_videotoolbox", "cpu": "libx265"},
    "av1": {"nvenc": "av1_nvenc", "amf": "av1_amf", "qsv": "av1_qsv"},
}
HARDWARE_FAMILIES = ("nvenc", "amf", "qsv", "videotoolbox")  # the order "auto" tries them in

# The flags an export runs each encoder with, before its rate control
# (video/export_presets.py adds that). The probe encodes with these plus a
# bitrate, which every encoder here takes.
EXPORT_BASE_ARGS: dict[str, list[str]] = {
    "libx264": ["-c:v", "libx264", "-preset", "medium"],
    "libx265": ["-c:v", "libx265", "-preset", "fast", "-x265-params", "log-level=error"],
    **{f"{codec}_nvenc": ["-c:v", f"{codec}_nvenc", "-preset", "p5"] for codec in ("h264", "hevc", "av1")},
    **{f"{codec}_amf": ["-c:v", f"{codec}_amf", "-quality", "quality"] for codec in ("h264", "hevc", "av1")},
    **{f"{codec}_qsv": ["-c:v", f"{codec}_qsv", "-preset", "medium"] for codec in ("h264", "hevc", "av1")},
    "h264_videotoolbox": ["-c:v", "h264_videotoolbox"],
    "hevc_videotoolbox": ["-c:v", "hevc_videotoolbox"],
}
_EXPORT_PROBE_RATE = ["-b:v", "2M", "-maxrate", "3M", "-bufsize", "4M"]

# A probe that failed is tried again after this long. A graphics card that is
# busy can refuse one more encoding session (consumer cards allow only a few
# at once, and a render may be using them), and that must not hide the card
# from exports until the app restarts. One that worked stays known.
EXPORT_RECHECK_SECONDS = 300.0

_export_probes: dict[str, tuple[bool, float]] = {}  # encoder name -> (works, when probed)
_export_lock = threading.Lock()  # one probe at a time: each opens an encoding session


def export_probe_args(name: str) -> list[str]:
    """What encoder `name`'s export probe encodes its test frame with."""
    return [*EXPORT_BASE_ARGS[name], *_EXPORT_PROBE_RATE]


def export_encoder_works(name: str) -> bool:
    """Whether this PC can encode with `name` for an export. Probed once and
    remembered (a failure only for EXPORT_RECHECK_SECONDS). Never reads or
    changes the render encoder (_selected)."""
    if name not in EXPORT_BASE_ARGS:
        return False
    with _export_lock:
        known = _export_probes.get(name)
        if known is not None and (known[0] or time.monotonic() - known[1] < EXPORT_RECHECK_SECONDS):
            return known[0]
        works = _probe(export_probe_args(name))
        _export_probes[name] = (works, time.monotonic())
        return works


def encoder_for(codec: str, pref: str = "auto") -> Encoder | None:
    """The encoder an export of `codec` uses, or None when this PC has none.

    `pref` is "cpu", "gpu" (the first graphics-card encoder that works) or
    "auto": the encoder the settings forced first (video.encoder, read and
    never changed), then the graphics card, then the CPU. AV1 is GPU only.
    """
    families = EXPORT_ENCODERS.get(codec)
    if not families:
        return None
    if pref == "cpu":
        order = ["cpu"]
    elif pref == "gpu":
        order = list(HARDWARE_FAMILIES)
    elif _mode == "cpu":
        order = ["cpu", *HARDWARE_FAMILIES]
    elif _mode in HARDWARE_FAMILIES:
        order = [_mode, *(f for f in HARDWARE_FAMILIES if f != _mode), "cpu"]
    else:
        order = [*HARDWARE_FAMILIES, "cpu"]
    for family in order:
        name = families.get(family)
        if name and export_encoder_works(name):
            return Encoder(codec, family, name)
    return None


def export_codecs() -> dict[str, dict[str, str | None]]:
    """What this PC can encode an export as: for each codec with at least one
    working encoder, its CPU encoder and its graphics-card encoder (None for
    neither). Probes on first use; see export_encoder_works."""
    out: dict[str, dict[str, str | None]] = {}
    for codec, families in EXPORT_ENCODERS.items():
        cpu = families.get("cpu")
        gpu = next((families[f] for f in HARDWARE_FAMILIES if f in families and export_encoder_works(families[f])),
                   None)
        cpu = cpu if cpu and export_encoder_works(cpu) else None
        if cpu or gpu:
            out[codec] = {"cpu": cpu, "gpu": gpu}
    return out


# Codecs that software-decode slowly enough to drag the whole pipeline
# (tracking + every clip render re-reads the source). H.264 stays the one
# codec everything downstream is fast and predictable with.
SLOW_SOURCE_CODECS = ("av1", "vp9", "hevc")


def source_codec(path) -> str:
    """codec_name of the first video stream ('' when unprobeable)."""
    try:
        r = subprocess.run(
            [ffprobe(), "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=codec_name", "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, timeout=30,
        )
        return r.stdout.strip()
    except Exception:
        return ""


def source_probe(path) -> dict:
    """Codec and pixel format of a source, for bug reports.

    Both, because either alone misleads. "h264" says nothing about whether
    h264_nvenc will take it — a 10-bit H.264 file is rejected while an 8-bit
    one encodes fine — and ensure_h264_source() only normalises to 8-bit for
    codecs in SLOW_SOURCE_CODECS, so a 10-bit H.264 reaches the encoder as it
    arrived. Reported together, "every clip failed to cut" becomes a one-line
    diagnosis instead of a round trip.
    """
    try:
        r = subprocess.run(
            [ffprobe(), "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=codec_name,pix_fmt,width,height",
             "-of", "default=nw=1:nk=0", str(path)],
            capture_output=True, text=True, timeout=30,
        )
        out = {}
        for line in r.stdout.splitlines():
            key, _, value = line.partition("=")
            if value.strip():
                out[f"source_{key.strip()}"] = value.strip()
        return out
    except Exception:
        return {}


def media_duration(path) -> float:
    """Length of a media file in seconds, 0.0 when FFprobe can't tell."""
    try:
        r = subprocess.run(
            [ffprobe(), "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, timeout=60,
        )
        seconds = float(r.stdout.strip())
        return seconds if seconds > 0 and seconds != float("inf") else 0.0
    except Exception:
        return 0.0


def ensure_h264_source(path, config: dict | None = None,
                       on_progress: Callable[[float], None] | None = None) -> bool:
    """Transcode an AV1/VP9 source to H.264 IN PLACE (same filename) before
    the pipeline touches it. One decode + hardware-encode pass (a few
    minutes) beats software-decoding the same file dozens of times — the
    tracking pass plus EVERY clip render decode the source, which is how an
    AV1 25-min video once processed slower than a 2-hour H.264 VOD.
    Downloads prefer H.264 now, but local uploads and format fallbacks can
    still arrive in any codec, so every source is guarded here.
    Returns True if a transcode happened. Failure-safe: the original file
    is kept untouched unless the new one fully succeeds.

    `on_progress(fraction)`, about once a second, with how much of the video
    is converted (0..1): on a laptop this pass can take an hour, and the bar
    used to sit at 15% with a time left that only grew (#309)."""
    from pathlib import Path

    p = Path(path)
    codec = source_codec(p)
    if codec not in SLOW_SOURCE_CODECS:
        return False
    print(f"      Source is {codec} (slow to decode) — converting to H.264 once up front...")
    tmp = p.with_name(p.stem + ".h264.tmp.mp4")
    duration = media_duration(p)
    hwaccel = hwaccel_input_args()
    encoder = video_encoder_args(config)
    # -pix_fmt yuv420p: 10-bit sources (HEVC main10, HDR phone video) are
    # not accepted by h264_nvenc — normalize to 8-bit while we're here.
    # -progress pipe:1: how far it has got, read by run_until_done (#309).
    base = [ffmpeg(), "-y", "-nostdin", "-v", "error", "-progress", "pipe:1", "-nostats",
            *hwaccel, "-i", str(p), *encoder, "-pix_fmt", "yuv420p"]
    # Copy audio when the container allows it; re-encode as the fallback.
    # Cancel stops FFmpeg and unwinds the job (#309, #314, #332); the
    # original is kept, so the next run converts it again.
    from core.cancel import CancelledError, run_until_done

    told = [0.0]

    def written(seconds: float) -> None:
        # Once a second is plenty for a bar, and keeps the event stream quiet.
        now = time.monotonic()
        if on_progress is None or duration <= 0 or now - told[0] < 1.0:
            return
        told[0] = now
        on_progress(min(1.0, max(0.0, seconds / duration)))

    encoder_name = encoder[encoder.index("-c:v") + 1] if "-c:v" in encoder else "default"
    for audio in (["-c:a", "copy"], ["-c:a", "aac", "-b:a", "192k"]):
        started = time.monotonic()
        try:
            r = run_until_done([*base, *audio, "-movflags", "+faststart", str(tmp)],
                               on_progress=written)
            if r.returncode == 0 and tmp.exists() and tmp.stat().st_size > 0:
                tmp.replace(p)
                took = time.monotonic() - started
                speed = f", {duration / took:.1f}x realtime" if duration > 0 and took > 0 else ""
                # For engine.log: which encoder and decoder a slow conversion
                # used, and how fast it ran, answer "why did this take an hour?"
                print(f"      Converted to H.264 in {took:.0f}s ({encoder_name}, "
                      f"hwaccel {' '.join(hwaccel[1:2]) or 'none'}{speed}) — "
                      "all later stages decode at full speed")
                return True
            print(f"      (H.264 conversion with audio {audio[1]} ended with code {r.returncode}: "
                  f"{(r.stderr or '').strip()[-300:]})")
        except CancelledError:
            discard(tmp)
            raise
        except Exception as e:
            # Not fatal: the source is still usable, just slow to decode.
            # But silence here is how "why does this video take twice as
            # long?" becomes unanswerable.
            print(f"      (H.264 conversion failed, using the original: {e})")
    discard(tmp)
    print("      (conversion failed — continuing with the original file)")
    return False


def readable_video(path) -> bool:
    """Whether FFprobe can open the file and find how long it is.

    False for a half-written MP4. The index is written last, so a copy whose
    FFmpeg was stopped part-way has media data and nothing to read it with:
    every decoder answers "Invalid data found when processing input" (#122).
    """
    try:
        r = subprocess.run(
            [ffprobe(), "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", str(path)],
            capture_output=True, text=True, timeout=60,
        )
        return r.returncode == 0 and bool(r.stdout.strip())
    except Exception:
        return False


# One lock per imported file, so a second request for the same file waits for
# the first instead of starting a second FFmpeg beside it.
_import_locks: dict[str, threading.Lock] = {}
_import_locks_guard = threading.Lock()


def import_local_source(src, dest, codec: str) -> bool:
    """Bring a video file from the user's disk into downloads/ as `dest`.

    Two rules, both from #122, where an H.265 recording failed at
    transcription with InvalidDataError and the codec had nothing to do with it.

    **Nothing is ever half there.** This used to write straight to `dest`, and
    anything already at `dest` counted as imported. An import that was stopped
    part-way (the app closed, Generate pressed again from another page) left a
    half-written file that the next import skipped past and the job then
    opened. So it is written under a temporary name and renamed only when
    FFmpeg finished and the result can be read, and a `dest` that cannot be
    read is redone rather than trusted.

    **Nothing slow happens here.** This runs inside the request that adds the
    file, where all the window can show is "Starting…". H.264 was always
    stream-copied, which takes seconds. H.265, AV1 and VP9 used to be
    re-encoded on the spot, which takes minutes for a long recording and is
    what people gave up on. They are copied in too now: the job converts them
    (convert_slow_source in core/pipeline.py), with a stage the window shows.
    When the sound cannot go into an MP4 as it is (a DaVinci Resolve .mov
    carries PCM), only the sound is re-encoded. Anything the job would not
    convert (ProRes, old AVI codecs) is still re-encoded here.

    Returns False when nothing could be made of the file.
    """
    from pathlib import Path

    dest = Path(dest)
    with _import_locks_guard:
        lock = _import_locks.setdefault(str(dest), threading.Lock())
    with lock:
        if dest.exists():
            if readable_video(dest):
                return True
            discard(dest)  # left half-written by an import that never finished
        # Leftovers of imports that were stopped. One still being written by a
        # process that outlived its engine is locked, and discard() leaves it.
        for stale in dest.parent.glob(f"{dest.stem}.importing-*.mp4"):
            discard(stale)

        tmp = dest.with_name(f"{dest.stem}.importing-{uuid.uuid4().hex[:8]}.mp4")
        copy = [ffmpeg(), "-y", "-v", "error", "-i", str(src)]
        commands = []
        if codec == "h264" or codec in SLOW_SOURCE_CODECS:
            commands.append([*copy, "-c", "copy"])
            commands.append([*copy, "-c:v", "copy", "-c:a", "aac", "-b:a", "160k"])
        # -pix_fmt yuv420p: 10-bit sources (phone HDR, HEVC main10) aren't
        # accepted by h264_nvenc, so normalize to 8-bit.
        commands.append([ffmpeg(), "-y", "-v", "error", *hwaccel_input_args(), "-i", str(src),
                         *video_encoder_args(), "-pix_fmt", "yuv420p",
                         "-c:a", "aac", "-b:a", "160k"])
        try:
            for command in commands:
                r = subprocess.run([*command, "-movflags", "+faststart", str(tmp)],
                                   capture_output=True, text=True)
                if r.returncode == 0 and readable_video(tmp):
                    tmp.replace(dest)
                    return True
            return False
        finally:
            discard(tmp)


# The MP4 muxer's flags for a file someone posts: a finished clip (with or
# without the end card), a story reel, a Longform video.
#
# +faststart puts the index at the front, so a player starts before the whole
# file has arrived.
#
# +negative_cts_offsets puts the first frame at 0 in the file itself. The
# H.264 encoders use B-frames: some frames are decoded before frames shown
# ahead of them, so decoding starts a few frames before the first is shown.
# Without this flag the MP4 says the first frame is shown two or three
# frames in (0.07-0.1 s) and leans on an edit list to pull it back to 0.
# Phones and browsers read edit lists; an app or upload step that ignores
# them shows black for those frames while the sound starts at 0. With it, the
# order of the frames is written with offsets that may go below zero (the
# standard's version 1 "ctts"), the edit list starts at 0, and the first
# frame is at 0 whether the edit list is read or not. The coded video is the
# same, frame for frame.
FINAL_MOVFLAGS = "+faststart+negative_cts_offsets"


def final_movflags() -> list[str]:
    """`-movflags` for an MP4 that is posted as it is: every FINAL write.

    Staging files (the cut a vertical render crops from, a converted source)
    keep plain +faststart: they are read only by this app, which follows edit
    lists, and nothing about them should change for this.
    """
    return ["-movflags", FINAL_MOVFLAGS]


# ---- Joining finished video without re-encoding ------------------------------
#
# Here, not in video/outro.py, which draws the end card with numpy and Pillow:
# Longform's assembly and the story reels join with this too, and need
# neither to do it.

# How late a first frame may be and still count as at 0: rounding, not a gap.
LATE_TOLERANCE = 0.002


def concat_entry(path: str) -> str:
    """One `file` line of a listing for concat(), its path quoted.

    A quote inside the path is closed, escaped and reopened ('\\''), which is
    how FFmpeg's quoting spells one. Clip folders are named after the video's
    title, so a title like "I'll be fine" put one there, and FFmpeg read the
    path only up to it: Longform failed and every clip lost its end card
    (#197). A path without a quote is written exactly as before."""
    return "file '" + path.replace("'", "'\\''") + "'"


def concat(listing, dst) -> subprocess.CompletedProcess:
    """Join the files in a concat `listing` into `dst`, without re-encoding.

    Every stream-copy join of finished video goes through here: the end card
    in video/outro.py's append() and finish(), Longform's parts
    (longform/assemble.py) and the story reels (sports/core/reels.py).

    Two things put the first video frame at 0, in every app:

    - `-copyts`. A clip's audio opens with the AAC encoder's priming, 1024
      samples the file keeps BEFORE 0 behind an edit so that nothing plays
      them. Without the flag FFmpeg moves the whole join until that priming
      starts at 0, which pushed the first video frame 10.7, 21.3 or 23.2 ms
      late (96, 48 or 44.1 kHz) behind an empty edit -- a black first frame
      on phones and on the platforms, measured in 985 of 1,064 clips -- and
      the priming was played. With it the timestamps stay where the clip had
      them: the video starts at 0, the priming stays an edit, every packet of
      the clip keeps the exact timestamp it had, and in each stream the card
      follows the clip exactly as it did before.
    - final_movflags(). The clip's B-frames otherwise leave its first frame
      two or three frames in, pulled back to 0 only by the edit list, so an
      app that ignores edit lists opens on black.

    If the video still starts late, as the edit list shows it or as an app
    that ignores it does, a part already did (a clip made before this, one
    whose own video starts late). Joining it as before -copyts can then be
    later still: it moves the clip's audio priming to 0 as well (a clip
    whose video starts 33 ms late came out 54 ms late). So that join is made
    beside this one and kept only when its video starts sooner; otherwise
    this one stays. If this join fails, it is made as before instead, and
    should that fail too, exactly as before, flags and all. A join is always
    made: one not made at all would cost the clip its card. Returns FFmpeg's
    run for the caller to check, as before.
    """
    from pathlib import Path

    dst = Path(dst)

    def join(to: Path, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([
            ffmpeg(), "-y", "-v", "error", "-f", "concat", "-safe", "0",
            "-i", str(listing), *args, str(to),
        ], capture_output=True, text=True)

    def made(r: subprocess.CompletedProcess, to: Path) -> bool:
        return r.returncode == 0 and to.exists() and to.stat().st_size > 0

    final = ["-c", "copy", *final_movflags()]
    r = join(dst, "-copyts", *final)
    if not made(r, dst):
        # Whatever made it fail, the join as it was made before is the one to
        # fall back on: a join not made at all is worse than one that starts late.
        print(f"      Join: {dst.name} failed with its timestamps kept "
              f"({' '.join((r.stderr or '').split())[-120:] or 'no output'}); "
              f"joined as before instead")
        r = join(dst, *final)
        return r if made(r, dst) else join(dst, "-c", "copy", "-movflags", "+faststart")

    late = _video_starts_late(dst)
    if late is None:
        return r
    before = dst.with_name(f".{dst.stem}.before{dst.suffix}")
    try:
        other = join(before, *final)
        start = _video_start(before) if made(other, before) else None
        # Sooner by more than rounding, or this join stays.
        if start is None:
            print(f"      Join: {dst.name} starts its video {late * 1000:.0f} ms late, as a "
                  f"part does; the join as before could not be made or read, so it is kept")
            return r
        if start > late - LATE_TOLERANCE:
            print(f"      Join: {dst.name} starts its video {late * 1000:.0f} ms late, as a "
                  f"part does; joined as before it would be no sooner, so it is kept")
            return r
        print(f"      Join: {dst.name} would start its video {late * 1000:.0f} ms late; "
              f"joined as before instead ({start * 1000:.0f} ms)")
        try:
            before.replace(dst)
            return other
        except OSError:
            # `dst` is open in a reader that lets it be written but not
            # replaced (a clip previewed in the app, video/outro.py finish()):
            # FFmpeg writes it, and if that fails, writes this join back.
            r = join(dst, *final)
            return r if made(r, dst) else join(dst, "-copyts", *final)
    finally:
        discard(before)


def _video_starts_late(path, tolerance: float = LATE_TOLERANCE) -> float | None:
    """How late the video's first frame is, in seconds, or None.

    A finished clip shows its first frame at 0, read either way an app reads
    an MP4: following its edit list, as phones and browsers do, or ignoring
    it, as some apps and upload steps do. One that starts later in either
    view opens on black there, the blink at the start of a posted clip:

    - behind an empty edit (the old join): late as the edit list shows it;
    - at 0 only because the edit list pulls it back (B-frames written without
      final_movflags()): late as an app that ignores it shows it.

    So both are read and the later one counts (_video_start). Only the first
    few packets are read, so this costs two quick ffprobes, not a pass over
    the clip.

    Returns None when it cannot tell (a view that cannot be read says
    nothing). Like video/outro.py's _video_falls_short, it must never be the
    reason a clip is thrown away: all it decides is whether concat() tries
    the join as it was made before.
    """
    first = _video_start(path)
    return first if first is not None and first > tolerance else None


def _video_start(path) -> float | None:
    """When the video's first frame is shown, in seconds: the later of the
    two views (with and without the edit list). None when neither can be read."""
    try:
        firsts = [first for first in (_first_video_frame(path, edit_list=True),
                                      _first_video_frame(path, edit_list=False))
                  if first is not None]
    except Exception:
        return None
    return max(firsts) if firsts else None


def _first_video_frame(path, edit_list: bool = True) -> float | None:
    """When the video's first frame is shown, in seconds, or None when that
    cannot be read. edit_list=False reads the file as an app that ignores
    the MP4's edit list does (`ffprobe -ignore_editlist 1`)."""
    r = subprocess.run(
        [ffprobe(), "-v", "error", *([] if edit_list else ["-ignore_editlist", "1"]),
         "-select_streams", "v:0", "-read_intervals", "%+#5",
         "-show_entries", "frame=pts_time", "-of", "csv=p=0", str(path)],
        capture_output=True, text=True)
    stamps = []
    for line in r.stdout.splitlines():
        try:
            stamps.append(float(line.split(",")[0].strip()))
        except ValueError:
            continue  # "N/A", a blank or a warning: says nothing
    # Frames come out in the order they are shown, so this is the first
    # one; the smallest is taken in case a decoder ever disagrees.
    return min(stamps) if stamps else None
