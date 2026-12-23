# PyInstaller spec — freezes the Python engine into resources/backend/api.exe
#
# Build with:  python scripts/build_installer.py     (don't call this directly)
#
# One-DIR, not one-file. One-file unpacks the whole payload to a temp folder
# on every launch, and with PyTorch in the bundle that is gigabytes of copying
# before the app answers its first request — slow and fragile. One-dir starts
# instantly and lets the installer share files properly.
#
# Console app on purpose: the backend prints its progress, and Electron reads
# or discards that. A windowed build sets sys.stdout to None, which turns
# every print() in the pipeline into a crash. Electron passes windowsHide so
# no console window is ever shown to the user.

import importlib.util
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules, copy_metadata

ROOT = Path(SPECPATH)

datas = []
binaries = []
hiddenimports = []

# Packages that resolve things at runtime rather than by import statement, so
# PyInstaller's static analysis cannot see them:
#   yt_dlp       — one extractor module per site, imported by name
#   ultralytics  — model/task registry, plus its config yaml
#   faster_whisper / ctranslate2 — native libs + tokenizer assets
#   curl_cffi    — bundled libcurl binaries
#   piper        — espeak-ng phoneme data (19 MB) resolved from its own
#                  package directory at runtime, plus the espeak bridge
#   onnxruntime  — native inference libs Piper loads by name. On Windows it
#                  is onnxruntime-directml (requirements-directml.txt), whose
#                  capi/DirectML.dll is the graphics path for AMD, Intel and
#                  NVIDIA cards alike (core/dml.py); checked below
#   rapidocr_onnxruntime — its OCR models (15 MB) and config.yaml, read from
#                  its own package directory (on-screen text in a gaming stream)
#   shapely / pyclipper — native libs RapidOCR's text detector needs
#   nvidia.cublas — cuBLAS 12 (cublas64_12.dll), loaded by name by
#                  CTranslate2 at its first GPU run; PyTorch's CUDA 13 build
#                  only has cuBLAS 13 (transcription/transcriber.py, #111)
#   kokoro_onnx  — the built-in voice's runtime (voice/engines/kokoro.py),
#                  imported only when something speaks; its config.json is
#                  read from its own package directory
#   espeakng_loader — the espeak-ng library and its phoneme data (18 MB),
#                  found by kokoro_onnx through this package's own directory
#   phonemizer   — the espeak bridge kokoro_onnx calls, imported by name
#   khatt        - Arabic thumbnail titles (video/thumbnail.py); its fonts
#                  are package data, read from its own directory
for package in ("yt_dlp", "yt_dlp_ejs", "ultralytics", "faster_whisper", "ctranslate2",
                "curl_cffi", "piper", "onnxruntime", "rapidocr_onnxruntime",
                "shapely", "pyclipper", "nvidia.cublas",
                "kokoro_onnx", "espeakng_loader", "phonemizer", "khatt"):
    pkg_datas, pkg_binaries, pkg_hidden = collect_all(package)
    datas += pkg_datas
    binaries += pkg_binaries
    hiddenimports += pkg_hidden

# DirectML.dll must ship inside onnxruntime's capi folder, where ONNX Runtime
# loads it from. scripts/check_release_deps.py stops a build Python without
# it; this stops a freeze that would leave it behind anyway.
if sys.platform == "win32" and not any(
        Path(_src).name.lower() == "directml.dll" and Path(_dest).as_posix().lower() == "onnxruntime/capi"
        for _src, _dest in binaries):
    raise SystemExit("onnxruntime/capi/DirectML.dll is not in the bundle. Install onnxruntime-directml "
                     "as requirements-directml.txt says, then build again.")

# kokoro_onnx asks for its own version number when it starts
# (importlib.metadata.version("kokoro-onnx")), which fails in a frozen build
# unless the package's metadata ships: the built-in voice would work on a
# development machine and in no installed copy.
try:
    datas += copy_metadata("kokoro-onnx")
except Exception:
    # A build machine without kokoro-onnx: the voice layer then reports the
    # built-in voice as not installed and dubbing keeps Piper.
    pass

# uvicorn picks its event loop, HTTP parser and websocket implementation at
# startup by importing strings, so every backend has to be pulled in.
hiddenimports += collect_submodules("uvicorn")
# Sports (sports/): each sport's package is imported by name from the registry
# (sports/__init__.py SPORTS), which the analyser can't follow.
hiddenimports += collect_submodules("sports")
# Plugins (plugins/): imported inside functions only when a job names a
# pipeline plugin, so name them all rather than rely on the analyser.
hiddenimports += collect_submodules("plugins")
# Reusable account providers and their desktop EventSub WebSocket client.
hiddenimports += collect_submodules("connected_accounts")
hiddenimports += collect_submodules("stream_workflows")
hiddenimports += collect_submodules("websockets")
# Clipping campaigns (campaigns/): every import of it sits inside a function.
hiddenimports += collect_submodules("campaigns")
# The voice layer (voice/): every import of it sits inside a function, and
# its engines are imported only when something speaks.
hiddenimports += collect_submodules("voice")
# Clips Kitty Editor's projects and exports (kitty_editor/): the app asks it
# things inside functions (server/api.py, server/jobs.py). The editor's own
# program is not part of this build: bundling it is a later step.
hiddenimports += collect_submodules("kitty_editor")
# Cloud AI adapters (llm/providers/adapters/): adapter_for imports each by the
# name its provider spec gives, which the analyser can't follow. 2.0.0 shipped
# without them and saving any cloud key failed with a 500 (#135).
hiddenimports += collect_submodules("llm.providers.adapters")
hiddenimports += [
    "uvicorn.logging",
    "uvicorn.loops.auto",
    "uvicorn.protocols.http.auto",
    "uvicorn.protocols.websockets.auto",
    "uvicorn.lifespan.on",
]

# Imported lazily inside functions, so they are invisible to the analyser.
hiddenimports += [
    "torch",
    "torchvision",
    "cv2",
    "psutil",
    "pynvml",
    "google.auth",
    "google_auth_oauthlib",
    "googleapiclient",
    "googleapiclient.discovery",
    # Gaming / Reaction: imported only when the switch is on (core/pipeline.py).
    "gaming.run",
    "gaming.detect",
    "gaming.layout",
    "gaming.framing",
    "gaming.compose",
    "gaming.panels",
    # Scoring a gaming stream (imported only when it is asked for).
    "analysis.gaming",
    "analysis.chat_moments",
    "analysis.game_audio",
    "analysis.panns",
    "analysis.game_text",
    "analysis.game_vision",
    # The second speaker's caption colour (imported only when it is ticked).
    "analysis.voice_turns",
    # Remote rendering (imported only when it is switched on).
    "remote_render",
    "remote_render.protocol",
    "remote_render.settings",
    "remote_render.tls",
    "remote_render.queue",
    "remote_render.gateway",
    "remote_render.piece",
    "remote_render.worker",
    "remote_render.dispatch",
    "remote_render.service",
    "cryptography.x509",
    "cryptography.hazmat.primitives.asymmetric.ec",
    "sources.preview_frames",
    # Runs a pipeline's Python script when main.py is started with the
    # plugin marker (_clipskitty_script_host.py).
    "_clipskitty_script_host",
]

# The whole standard library, for pipelines. They run on this Python
# (_clipskitty_script_host.py), and PyInstaller otherwise packs only the
# modules the engine itself happens to import, so an ordinary `import csv` or
# `import statistics` in a pipeline could fail in the installed app alone.
# The list comes from the Python doing the freezing, so it always matches it.
# Left out: GUI toolkits (tkinter is excluded below), the test suite, and
# tools for building or installing Python. tests/test_packaging.py guards it.
STDLIB_SKIP = {
    "tkinter", "_tkinter", "turtle", "turtledemo", "idlelib", "test", "ensurepip", "venv", "lib2to3",
    "distutils", "pydoc_data", "antigravity", "this",
}
for _name in sorted(sys.stdlib_module_names - STDLIB_SKIP):
    if _name.startswith("__"):
        continue
    try:
        _spec = importlib.util.find_spec(_name)
    except (ImportError, ValueError):
        _spec = None
    if _spec is None:  # not on this platform (POSIX-only modules on Windows, and so on)
        continue
    hiddenimports.append(_name)
    if _spec.submodule_search_locations:
        hiddenimports += collect_submodules(
            _name, filter=lambda n: ".test" not in n and ".idle_test" not in n, on_error="ignore")

# Config the app reads from disk at runtime. Prompts especially: they are
# plain text on purpose so they can be tuned without touching code, and that
# only holds if they ship as files.
datas += [
    (str(ROOT / "config" / "settings.yaml"), "config"),
    (str(ROOT / "config" / "prompts"), "config/prompts"),
    # What a gaming highlight looks like per kind of game, and chat's emote
    # classes (analysis/gaming.py), for scoring a gaming stream.
    (str(ROOT / "config" / "gaming.yaml"), "config"),
    # Each sport's moments, their worth and windows, and the commentary words
    # that mark them (sports/, the Sports toggle).
    (str(ROOT / "config" / "sports.yaml"), "config"),
    # The plugin SDK as plain files: plugins/_sdk.py imports it from here, and
    # every plugin process gets this folder on its PYTHONPATH (plugins/runner.py).
    (str(ROOT / "sdk" / "python" / "clipskitty_sdk"), "sdk/python/clipskitty_sdk"),
    # The SDK is MIT, unlike the rest of the app: its licence travels with it.
    (str(ROOT / "sdk" / "python" / "LICENSE"), "sdk/python"),
    # The official modes' manifests (plugins/builtin/), listed beside plugins.
    (str(ROOT / "plugins" / "builtin"), "plugins/builtin"),
    # The copy of Awesome Clips Kitty's index that ships with the app
    # (plugins/registry.py bundled_path): the Marketplace's listings and the
    # block list before the app has been online, and the copy it trusts.
    (str(ROOT / "plugins" / "catalog_index.json"), "plugins"),
    # The in-app animation templates (rain on the lens, falling rain) and their
    # posters (video/hyperframes.py TEMPLATE_DIR): AI Chat picks them by name.
    (str(ROOT / "video" / "hf_templates"), "video/hf_templates"),
    # The sound tagger's 527 class names, in its output order (analysis/panns.py).
    (str(ROOT / "config" / "audioset_labels.txt"), "config"),
    # The three-second clip a voice model is checked with before it is used
    # for online transcription (transcription/cloud.check_model).
    (str(ROOT / "transcription" / "assets"), "transcription/assets"),
    # The app version, for bug reports. ui/package.json is the only place the
    # version is written, and in a frozen build it is not on disk beside the
    # code — so every report from an installed copy said "app": "?" and could
    # not be dated. Three reports arrived that way before anyone noticed.
    # Bundling the file keeps one source of truth rather than stamping the
    # version into a generated module that could drift from it.
    (str(ROOT / "ui" / "package.json"), "."),
    # Prebuilt end cards, one per clip format the pipeline actually emits
    # (two canvases x 30/60fps). video/outro.py falls back to rendering one,
    # which takes ~20s — bundling these means the common paths never wait,
    # and video/mascot_art.py is imported rather than scripts/, which is not
    # packaged at all.
    (str(ROOT / "assets" / "outro"), "assets/outro"),
    # The caption fonts that ship with the app: twelve static TTFs, each with
    # its OFL.txt, and manifest.json with their sha256 (video/fonts.py finds
    # the folder the same way as the end cards). The engine serves them to
    # the caption preview too (GET /fonts), so electron-builder needs nothing.
    (str(ROOT / "assets" / "fonts"), "assets/fonts"),
    # The free sound effects (CC0): the audio files, each with its licence
    # file, and manifest.json with their sha256 (video/audio_library.py finds
    # the folder the same way). The engine serves them to the editor too
    # (GET /assets/library). The app ships no music.
    (str(ROOT / "assets" / "library"), "assets/library"),
    # The caption presets the caption controls offer (GET /caption-presets).
    (str(ROOT / "config" / "caption_presets.json"), "config"),
    # Gaming / Reaction's layouts and platform safe zones, read beside
    # gaming/framing.py at runtime (the editor has its own checked copy).
    (str(ROOT / "gaming" / "layouts.json"), "gaming"),
]

# OpenCV Haar cascades. cv2 is a hidden import above, which ships the MODULE
# and not its data directory -- so cv2.data.haarcascades resolves to a path
# that does not exist in an installed build. CascadeClassifier does not raise
# on a missing file; it returns an empty classifier and detectMultiScale then
# fails with "(-215:Assertion failed) !empty()", which reads as a rendering
# bug. That was issue #86: a job analysed a video, chose a clip, and produced
# zero clips because the crop needed the face fallback.
#
# Only the two files video/tracker.py actually loads. collect_all("cv2") would
# bring the whole data directory -- cascades for eyes, plates, bodies and the
# rest -- none of which this app ever opens, in an installer already near 7 GB.
try:
    import cv2 as _cv2

    _cascade_dir = Path(_cv2.data.haarcascades)
    for _cascade in ("haarcascade_frontalface_default.xml",
                     "haarcascade_profileface.xml"):
        _src = _cascade_dir / _cascade
        if _src.is_file():
            datas += [(str(_src), "cascades")]
except Exception:
    # A build machine without cv2 cannot produce a working app anyway, and the
    # runtime now degrades to pose-only cropping rather than crashing.
    pass

# YOLO weights. Ultralytics would otherwise download them on first use, which
# means a creator's first video stalls on a silent network fetch.
# Required: a build without them stops here (build_installer.py checks first).
for weights in ("yolov8n-pose.pt", "yolov8n.pt"):
    if not (ROOT / weights).is_file():
        raise SystemExit(f"{weights} is missing from {ROOT}. Every installer must carry it, "
                         "or the first clip waits on a download. Put it back, then build again.")
    datas += [(str(ROOT / weights), ".")]

# Their ONNX copies, for AMD and Intel cards (core/yolo.py runs them on
# DirectML). scripts/export_vision_onnx.py makes them before this freeze
# (build_installer.py runs it); each must be the file config/vision-onnx.json
# records, which is also what the app checks before it loads one. Without a
# right copy those cards would track on the processor, so a build stops here.
# E-BARD's copy goes in when its .pt does (below), checked the same way.
import hashlib as _hashlib
import json as _json

_vision = _json.loads((ROOT / "config" / "vision-onnx.json").read_text(encoding="utf-8"))["models"]


def _onnx_copy(name: str) -> Path:
    path = ROOT / name
    want = _vision[name]
    if not path.is_file():
        raise SystemExit(f"{name} is missing from {ROOT}. Run: python scripts/export_vision_onnx.py")
    digest = _hashlib.sha256(path.read_bytes()).hexdigest()
    if path.stat().st_size != want["size"] or digest != want["sha256"]:
        raise SystemExit(f"{name} is not the file config/vision-onnx.json records. "
                         "Run: python scripts/export_vision_onnx.py, and read what it says.")
    return path


for _name, _want in _vision.items():
    if _want.get("required"):
        datas += [(str(_onnx_copy(_name)), ".")]
datas += [(str(ROOT / "config" / "vision-onnx.json"), "config")]

# Active-speaker weights (TalkNet). Same reasoning as the YOLO ones: bundled
# so an installed copy never fetches anything at runtime. Absent from a fresh
# checkout until scripts/fetch_asd_model.py runs; the build carries on without
# it and the tracker falls back to mouth-motion.
_asd = ROOT / "models" / "pretrain_TalkSet.model"


def _recorded_copy(name, manifest, script):
    """The datas lines for an ONNX copy and its manifest; stops the freeze
    when the copy is missing or not the recorded file."""
    want = _json.loads((ROOT / "config" / manifest).read_text(encoding="utf-8"))["models"][name]
    copy = ROOT / name
    if not copy.is_file():
        raise SystemExit(f"{name} is missing from {ROOT}. Run: python scripts/{script}")
    if copy.stat().st_size != want["size"] or _hashlib.sha256(copy.read_bytes()).hexdigest() != want["sha256"]:
        raise SystemExit(f"{name} is not the file config/{manifest} records. "
                         f"Run: python scripts/{script}, and read what it says.")
    return [(str(copy), "."), (str(ROOT / "config" / manifest), "config")]


if _asd.exists():
    datas += [(str(_asd), ".")]
    # Its ONNX copy for AMD and Intel cards (video/asd.py runs it on
    # DirectML), made by scripts/export_talknet_onnx.py before this freeze and
    # checked against config/talknet-onnx.json like the YOLO copies.
    datas += _recorded_copy("talknet.onnx", "talknet-onnx.json", "export_talknet_onnx.py")

# The basketball detector (E-BARD's YOLOv8n, 6 MB), fetched by
# scripts/fetch_basketball_model.py, for sports/basketball/crop. Without it a
# basketball clip is framed with the COCO model and the rim finder.
_bball = ROOT / "models" / "BODD_yolov8n_0001.pt"
if _bball.exists():
    datas += [(str(_bball), ".")]
    datas += [(str(_onnx_copy("BODD_yolov8n_0001.onnx")), ".")]

# Game-sound weights (PANNs MobileNetV1, 24 MB), fetched by
# scripts/fetch_panns.py. Without them a gaming stream is scored on chat and
# the streamer's voice only.
_panns = ROOT / "models" / "panns_mobilenetv1.pth"
if _panns.exists():
    datas += [(str(_panns), ".")]
    # Its ONNX copy for AMD and Intel cards (analysis/panns.py).
    datas += _recorded_copy("panns.onnx", "panns-onnx.json", "export_panns_onnx.py")

# Voice models (pyannote segmentation 6 MB, WeSpeaker ResNet34-LM 27 MB),
# fetched by scripts/fetch_voice_model.py, for analysis/voice_turns.py. Without
# both, captions stay one colour whoever is talking.
for _voice in ("pyannote_segmentation_3.onnx", "wespeaker_resnet34_lm.onnx"):
    if (ROOT / "models" / _voice).exists():
        datas += [(str(ROOT / "models" / _voice), ".")]

# The built-in voice's two files (Kokoro-82M for ONNX Runtime, 310 MB, and
# its voice pack, 27 MB), fetched by scripts/fetch_kokoro.py, for
# voice/engines/kokoro.py. core.binaries.kokoro_dir() looks for a kokoro/
# folder next to the executable. Without both, an installed copy says the
# voice files are missing and dubbing keeps Piper; nothing is ever downloaded
# while the app runs.
_kokoro = ROOT / "models" / "kokoro"
for _file in ("kokoro-v1.0.onnx", "voices-v1.0.bin"):
    if (_kokoro / _file).exists():
        datas += [(str(_kokoro / _file), "kokoro")]

# FFmpeg, fetched by scripts/fetch_ffmpeg.py. core.binaries looks for an
# ffmpeg/ folder next to the executable.
vendor_ffmpeg = ROOT / "vendor" / "ffmpeg"
if vendor_ffmpeg.exists():
    for binary in vendor_ffmpeg.iterdir():
        if binary.is_file():
            datas += [(str(binary), "ffmpeg")]

# QuickJS-ng, fetched by scripts/fetch_quickjs.py: runs YouTube's player
# JavaScript for the YouTube cookies fallback only. core.binaries.quickjs looks
# for a quickjs/ folder next to the executable.
vendor_quickjs = ROOT / "vendor" / "quickjs"
if vendor_quickjs.exists():
    for binary in vendor_quickjs.iterdir():
        if binary.is_file():
            datas += [(str(binary), "quickjs")]

# The Ollama runtime, fetched by scripts/fetch_ollama.py. Bundled so a creator
# never has to install a second program before they can make a clip.
#
# Walked recursively, unlike FFmpeg's two flat binaries: ollama.exe is useless
# without the GPU runners and CUDA libraries under lib/, and those have to keep
# their layout relative to the executable or it falls back to CPU inference.
vendor_ollama = ROOT / "vendor" / "ollama"
if vendor_ollama.exists():
    for item in vendor_ollama.rglob("*"):
        if item.is_file():
            datas += [(str(item), str(Path("ollama") / item.relative_to(vendor_ollama).parent))]

# Whisper weights, fetched by scripts/fetch_whisper.py. The quietest of the
# bundled dependencies and the one that most needed bundling: faster-whisper
# reads a bare size name as "download it from Hugging Face", so without these
# a creator's first video stalls on a silent multi-gigabyte fetch that is
# indistinguishable from a hang. core.binaries.whisper_model() finds them.
vendor_whisper = ROOT / "vendor" / "whisper"
if vendor_whisper.exists():
    for item in vendor_whisper.rglob("*"):
        if item.is_file():
            datas += [(str(item), str(Path("whisper") / item.relative_to(vendor_whisper).parent))]

# Things that bloat the bundle without being used. Matplotlib and friends
# arrive as transitive dependencies of ultralytics but nothing here plots.
#
# polars is 175 MB of that, and ultralytics declares it as a hard dependency,
# so dropping it is only safe because it is never actually imported on the
# paths this app uses. Verified rather than assumed: with polars blocked at
# import time, both YOLO models load and predict, and polars never appears in
# sys.modules. Re-check after an ultralytics upgrade — a detect/pose run that
# starts wanting a dataframe would fail at runtime, not at build time.
#
# matplotlib is NOT here, and must not be added back. Ultralytics imports it
# on the path video/tracker.py loads the model through, so excluding it made
# every clip job die at the reactions stage with "No module named
# 'matplotlib'" — in installed copies only, because a development machine has
# it sitting in site-packages. It cost a release to find. tests/test_packaging
# guards it.
excludes = [
    "polars",
    "tkinter",
    "PyQt5",
    "PySide2",
    "IPython",
    "jupyter",
    "notebook",
    "pandas",
    "sklearn",
    "scikeras",
    "tensorflow",
    "keras",
    # Build tools only: scripts/export_vision_onnx.py uses them to make the
    # ONNX copies of the YOLO weights before this freeze. The app reads those
    # files with ONNX Runtime alone, and ultralytics imports onnx inside its
    # exporter, which the analyser would otherwise follow into the bundle.
    "onnx",
    "onnxslim",
]
# keyring keeps Connected Accounts tokens outside Windows only; on Windows they
# go through core/secrets (DPAPI). requirements.txt doesn't install it there,
# and connected_accounts/store.py imports it only off Windows, so make sure
# the analyser never follows that import into the Windows build.
if sys.platform == "win32":
    excludes.append("keyring")

a = Analysis(
    [str(ROOT / "main.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excludes,
    noarchive=False,
)

# THIRD-PARTY-LICENSES.txt: every bundled Python package's licence, read from
# the packages themselves (scripts/third_party_licenses.py, standard library
# only). Written once the analysis knows what is bundled, and shipped at the
# top of _internal/. resources/legal/ holds the rest of the licence texts.
sys.path.insert(0, str(ROOT / "scripts"))
from third_party_licenses import write_for_analysis  # noqa: E402

_licences = Path(workpath) / "THIRD-PARTY-LICENSES.txt"
_without = write_for_analysis(_licences, a.pure, a.binaries, a.datas)
if _without:
    print("THIRD-PARTY-LICENSES.txt: no licence text in " + ", ".join(sorted(_without)))
a.datas += [("THIRD-PARTY-LICENSES.txt", str(_licences), "DATA")]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="api",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    # UPX corrupts some CUDA and OpenCV DLLs and saves little on a bundle
    # this size — the risk is not worth it.
    upx=False,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="backend",
)
