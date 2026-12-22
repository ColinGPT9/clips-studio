"""Build the Windows installer, end to end.

    python scripts/build_installer.py

Runs the whole chain in order and stops at the first failure with an
explanation rather than a stack trace:

    0. check the build Python and its packages against requirements.txt
       (scripts/check_release_deps.py; writes build/BUILD-VERSIONS.txt)
    1. check the build tools are present
    2. fetch FFmpeg, Ollama and the Whisper weights if they aren't vendored yet
    3. freeze the Python engine to build/dist/backend/api.exe
    4. build the Electron front end (npm ci, then the renderer)
    5. wrap both in an NSIS installer -> release/, then check that the
       licence files are in it (scripts/release_legal.py) and that the
       bundled programs arrived intact (scripts/release_bundles.py). Clips
       Kitty Editor must be staged first: scripts/fetch_editor.py. Node.js
       and HyperFrames (the animations) are fetched in step 2 and staged into
       build/ just before packing (fetch_node.py and fetch_hyperframes.py
       with --stage), each checked against its pin.

The result is release/ClipsStudio-Setup-<version>.exe, which installs the app,
the Python engine, FFmpeg, the Ollama runtime, and the YOLO, TalkNet and
Whisper weights together. A creator installs nothing else: the one remaining
download is the language model, which the app pulls itself on first launch
behind a progress bar, because it is 5 GB and the right one depends on their
GPU.

Flags:
    --skip-backend    reuse the frozen backend from a previous run
    --skip-ui         reuse the previously built renderer
    --backend-only    stop after freezing the engine (fast iteration)
"""

import argparse
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UI = ROOT / "ui"
BACKEND_OUT = ROOT / "build" / "dist" / "backend"
SDK = ROOT / "sdk" / "python"

sys.path.insert(0, str(ROOT / "scripts"))
import check_release_deps  # noqa: E402
import release_bundles  # noqa: E402
import release_legal  # noqa: E402

# The YOLO weights have no fetch script: they sit in the repo root on the build
# PC. Without them an installed copy downloads them at its first clip.
YOLO_WEIGHTS = ("yolov8n.pt", "yolov8n-pose.pt")


def say(step: str, message: str) -> None:
    print(f"\n=== {step}: {message}", flush=True)


def run(cmd: list[str], cwd: Path, what: str) -> None:
    # npm and npx are .CMD batch files on Windows, and CreateProcess cannot
    # run those by bare name — it needs the resolved path. Resolving here
    # (rather than using shell=True) keeps arguments from being re-parsed by
    # cmd.exe, which matters for paths with spaces.
    exe = shutil.which(str(cmd[0]))
    if exe is None:
        sys.exit(f"\n{what} failed: '{cmd[0]}' is not on PATH.")
    resolved = [exe, *[str(c) for c in cmd[1:]]]

    print(f"    $ {' '.join(resolved)}", flush=True)
    started = time.time()
    try:
        result = subprocess.run(resolved, cwd=cwd, shell=False)
    except OSError as e:
        sys.exit(f"\n{what} failed to start: {e}")
    if result.returncode != 0:
        sys.exit(f"\n{what} failed (exit {result.returncode}). Nothing was packaged.")
    print(f"    done in {time.time() - started:.0f}s", flush=True)


def app_python() -> tuple[int, int]:
    """The Python Clips Kitty's plugins are promised: APP_PYTHON in
    sdk/python/clipskitty_sdk/host.py, the one place it is written."""
    if str(SDK) not in sys.path:
        sys.path.insert(0, str(SDK))
    from clipskitty_sdk.host import APP_PYTHON

    return tuple(APP_PYTHON)


def python_problem(version_info) -> str | None:
    """Why this Python can't build Clips Kitty, or None. Plugins run on the
    Python frozen into the app, and the docs and the SDK's checks promise
    them APP_PYTHON, so a build on another minor version would break that
    promise without anyone noticing."""
    have, promised = tuple(version_info[:2]), app_python()
    if have == promised:
        return None
    return (f"This build uses Python {have[0]}.{have[1]}, but Clips Kitty's plugins are promised Python "
            f"{promised[0]}.{promised[1]} (APP_PYTHON in sdk/python/clipskitty_sdk/host.py). Build with "
            f"{promised[0]}.{promised[1]}, or change APP_PYTHON and the docs that name it.")


def check_release_python() -> None:
    """The build Python and its packages against requirements.txt and
    requirements-build.txt (scripts/check_release_deps.py). Writes
    build/BUILD-VERSIONS.txt either way."""
    say("0/5", "checking the build Python against the requirements")
    failure = check_release_deps.run()
    print(f"    wrote {check_release_deps.VERSIONS_FILE.relative_to(ROOT)}")
    if failure:
        sys.exit(f"\n{failure}")
    print("    every package meets the requirements")


def missing_yolo_weights(root: Path = ROOT) -> list[str]:
    return [name for name in YOLO_WEIGHTS if not (root / name).is_file()]


# The animations' HyperFrames needs it (video/hyperframes.py, NODE_MIN).
NODE_MIN = (22, 19)


def node_problem(version: str) -> str | None:
    """Why this `node --version` can't build Clips Kitty, or None."""
    match = re.match(r"\s*v?(\d+)\.(\d+)", version)
    if match and (int(match.group(1)), int(match.group(2))) >= NODE_MIN:
        return None
    shown = version.strip().lstrip("v") or "unknown"
    return (f"Node.js {NODE_MIN[0]}.{NODE_MIN[1]} or newer is needed to build Clips Kitty, and this PC has "
            f"{shown}. Install the current Node.js 22 LTS from https://nodejs.org, then build again.")


def installed_node_version() -> str | None:
    """What the Node.js on PATH answers to --version; None when there is none."""
    node = shutil.which("node")
    if node is None:
        return None
    try:
        return subprocess.run([node, "--version"], capture_output=True, text=True, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def check_tools(skip_ui: bool) -> None:
    say("1/5", "checking build tools")
    missing = []

    try:
        import PyInstaller  # noqa: F401

        print("    PyInstaller: ok")
    except ImportError:
        missing.append("PyInstaller — run: pip install -r requirements-build.txt")

    # Which CUDA architectures ship is decided by the index this machine
    # installed torch from, and it cannot be expressed in requirements.txt: the
    # Windows PyPI wheel is CPU-only. Get it wrong and the build succeeds, the
    # installer works, and it silently has no GPU support at all — found by
    # users rather than here, two and a half hours too late.
    try:
        import torch

        archs = torch.cuda.get_arch_list()
        if not archs:
            missing.append(
                "CUDA PyTorch — this environment has the CPU-only build, so "
                "the installer would ship with no GPU support. Run: pip "
                "uninstall -y torch torchvision, then pip install "
                "torch==2.13.0 torchvision==0.28.0 --index-url "
                "https://download.pytorch.org/whl/cu130"
            )
        else:
            print(f"    PyTorch: {torch.__version__} ({archs[0]} to {archs[-1]})")
            if "sm_120" not in archs:
                print("    WARNING: built without sm_120 — RTX 50-series cards "
                      "will fall back to CPU. Install from the cu130 index to "
                      "include them.")
    except ImportError:
        missing.append("PyTorch — run: pip install -r requirements.txt")

    # Checked with --skip-ui too: packing and the animations run on it.
    node = installed_node_version()
    if node is not None:
        problem = node_problem(node)
        print(f"    Node.js: {node.strip() or 'unknown'}")
        if problem:
            missing.append(problem)

    if not skip_ui:
        npm = shutil.which("npm")
        print(f"    npm: {npm or 'NOT FOUND'}")
        if not npm:
            missing.append("npm — install Node.js 22.19+ from https://nodejs.org")

    if missing:
        sys.exit("\nMissing build tools:\n  - " + "\n  - ".join(missing))


def _vendored_size(folder: Path) -> float:
    return sum(f.stat().st_size for f in folder.rglob("*") if f.is_file()) / 1e6


def ensure_vendored() -> None:
    """Fetch everything the installer carries but the repo doesn't store.

    These are the difference between a one-click install and a scavenger hunt.
    Each fetch script is idempotent and prints what it already has, so a
    rebuild costs a few seconds rather than re-downloading gigabytes.
    """
    say("2/5", "checking bundled dependencies")

    missing = missing_yolo_weights()
    if missing:
        sys.exit(f"\n{' and '.join(missing)} missing from {ROOT}. Every installer carries both YOLO "
                 "weights, or an installed copy downloads them at its first clip. Put them back, "
                 "then build again.")

    # (label, marker that proves it is already there, fetch script)
    wanted = [
        ("FFmpeg", ROOT / "vendor" / "ffmpeg" / "ffprobe.exe", "fetch_ffmpeg.py"),
        ("QuickJS", ROOT / "vendor" / "quickjs" / "qjs.exe", "fetch_quickjs.py"),
        ("Ollama", ROOT / "vendor" / "ollama" / "ollama.exe", "fetch_ollama.py"),
        ("Whisper weights", ROOT / "vendor" / "whisper", "fetch_whisper.py"),
        ("Game-sound model", ROOT / "models" / "panns_mobilenetv1.pth", "fetch_panns.py"),
        ("Basketball detector", ROOT / "models" / "BODD_yolov8n_0001.pt", "fetch_basketball_model.py"),
        # The marker is the second of the two it fetches: there when both are.
        ("Voice models", ROOT / "models" / "pyannote_segmentation_3.onnx", "fetch_voice_model.py"),
        # The built-in voice (voice/engines/kokoro.py). The marker is the
        # second of the two files it fetches: there when both are.
        ("Built-in voice", ROOT / "models" / "kokoro" / "voices-v1.0.bin", "fetch_kokoro.py"),
        # The animations: the pinned Node 22 that runs HyperFrames, and
        # HyperFrames with its pinned headless Chrome (stage_animations()).
        ("Node.js", ROOT / "vendor" / "node" / "node.exe", "fetch_node.py"),
        ("HyperFrames", ROOT / "vendor" / "hyperframes" / "node_modules" / "hyperframes" / "bin" / "hyperframes.mjs",
         "fetch_hyperframes.py"),
    ]
    for label, marker, script in wanted:
        if marker.exists():
            print(f"    {label}: present ({_vendored_size(marker if marker.is_dir() else marker.parent):.0f} MB)")
            continue
        print(f"    {label}: not vendored yet — fetching")
        run([sys.executable, str(ROOT / "scripts" / script)], ROOT, f"{label} download")



def export_vision_onnx() -> None:
    """The ONNX copies of the YOLO weights, for AMD and Intel cards (DirectML).

    Made here from the .pt files rather than committed, like every other model
    file. scripts/export_vision_onnx.py exports them and stops the build when
    a file differs from config/vision-onnx.json (the hashes the app checks
    before it loads one). Needs onnx and onnxslim in the build Python
    (requirements-export.txt); the spec keeps both out of the installer."""
    print("    ONNX copies of the YOLO weights: exporting and checking against config/vision-onnx.json")
    run([sys.executable, str(ROOT / "scripts" / "export_vision_onnx.py")], ROOT, "YOLO ONNX export")
    # Speaker detection's copy (video/asd.py), the same way; the script skips
    # it when the TalkNet weights are not here (an optional download).
    print("    ONNX copy of the speaker-detection model: exporting and checking against config/talknet-onnx.json")
    run([sys.executable, str(ROOT / "scripts" / "export_talknet_onnx.py")], ROOT, "TalkNet ONNX export")
    # Game sounds' copy (analysis/panns.py), the same again.
    print("    ONNX copy of the game-sound model: exporting and checking against config/panns-onnx.json")
    run([sys.executable, str(ROOT / "scripts" / "export_panns_onnx.py")], ROOT, "PANNs ONNX export")

# The animations' folders, copied from vendor/ into build/ in the installed
# layout and checked against their pins; release_bundles then refuses to pack
# without them. (label, fetch script run with --stage)
ANIMATION_STAGES = [
    ("Node.js", "fetch_node.py"),
    ("HyperFrames", "fetch_hyperframes.py"),
]


def stage_animations() -> None:
    """vendor/node and vendor/hyperframes -> build/node and build/hyperframes.

    Each script checks its copy against its pin and stops with a plain message
    on any difference, so nothing unchecked reaches the installer."""
    for label, script in ANIMATION_STAGES:
        run([sys.executable, str(ROOT / "scripts" / script), "--stage"], ROOT, f"{label} staging")


def freeze_backend() -> None:
    say("3/5", "freezing the Python engine (several minutes, PyTorch is large)")
    run(
        [sys.executable, "-m", "PyInstaller", str(ROOT / "clips-studio.spec"),
         "--noconfirm", "--distpath", str(ROOT / "build" / "dist"),
         "--workpath", str(ROOT / "build" / "work"), "--log-level", "WARN"],
        ROOT,
        "Freezing the backend",
    )
    exe = BACKEND_OUT / "api.exe"
    if not exe.exists():
        sys.exit(f"\nExpected {exe} but it wasn't produced.")
    missing = missing_vision_onnx(BACKEND_OUT)
    if missing:
        sys.exit(f"\nThe frozen engine has no {', '.join(missing)}: AMD and Intel cards would run tracking, "
                 "speaker detection or game sounds on the processor. Check the ONNX copies section of clips-studio.spec.")
    total = sum(f.stat().st_size for f in BACKEND_OUT.rglob("*") if f.is_file())
    print(f"    backend: {exe} ({total / 1e9:.2f} GB unpacked)")


def missing_vision_onnx(dist: Path) -> list[str]:
    """The ONNX copies of the YOLO weights (and the manifest the app checks
    them against) that a frozen engine in `dist` lacks. E-BARD's copy only
    when its .pt went in too, and TalkNet's and PANNs' only when their weights did.
    PyInstaller puts data files in _internal/."""
    import json

    record = json.loads((ROOT / "config" / "vision-onnx.json").read_text(encoding="utf-8"))["models"]

    def has(rel: str) -> bool:
        return (dist / rel).is_file() or (dist / "_internal" / rel).is_file()

    wanted = [name for name, entry in record.items() if entry.get("required") or has(entry["source"])]
    wanted.append("config/vision-onnx.json")
    # Speaker detection's and game sounds' copies and manifests, when their weights went in.
    for manifest in ("talknet-onnx.json", "panns-onnx.json"):
        models = json.loads((ROOT / "config" / manifest).read_text(encoding="utf-8"))["models"]
        for name, entry in models.items():
            if has(entry["source"]):
                wanted += [name, f"config/{manifest}"]
    return [rel for rel in dict.fromkeys(wanted) if not has(rel)]


def smoke_test_backend() -> None:
    """A frozen build that can't import its own dependencies is the classic
    PyInstaller failure, and it only shows up at runtime. Catch it here
    rather than in an installer someone already downloaded."""
    say("3b/5", "smoke-testing the frozen engine")
    exe = BACKEND_OUT / "api.exe"
    result = subprocess.run([str(exe), "status"], capture_output=True, text=True,
                            timeout=300, cwd=ROOT)
    output = (result.stdout or "") + (result.stderr or "")
    if result.returncode != 0:
        print(output[-2000:])
        sys.exit("\nThe frozen engine failed to run. Fix the spec before packaging.")
    print(f"    engine runs (exit 0, {len(output)} bytes of output)")
    smoke_test_script_mode(exe)


# Run by the frozen engine in script mode: the standard library, the SDK and
# a process pool, then a deliberate exit code. Heavy engine packages must not
# be loaded just to run a pipeline, and the frozen Python must be the one
# plugins are promised (APP_PYTHON).
SCRIPT_MODE_CHECK = """
import concurrent.futures, csv, email.mime.text, json, sqlite3, statistics, sys, xml.etree.ElementTree
from multiprocessing import Pool
import clipskitty_sdk
from clipskitty_sdk.host import APP_PYTHON

assert tuple(sys.version_info[:2]) == tuple(APP_PYTHON), (sys.version_info[:2], APP_PYTHON)

def square(n):
    return n * n

if __name__ == "__main__":
    with Pool(2) as pool:
        assert pool.map(square, [1, 2, 3]) == [1, 4, 9]
    heavy = sorted(m for m in ("numpy", "torch", "yaml", "cv2", "core") if m in sys.modules)
    assert not heavy, heavy
    print("script mode ok", sys.version.split()[0])
    sys.exit(3)
"""


def smoke_test_script_mode(exe: Path) -> None:
    """Pipelines run on this same frozen Python (_clipskitty_script_host.py).
    Prove it before packaging: a script runs with the whole standard library
    and the SDK, a multiprocessing pool works, its exit code survives, and
    it starts without loading the engine."""
    import os
    import tempfile

    with tempfile.TemporaryDirectory(prefix="clipskitty-script-mode-") as tmp:
        script = Path(tmp) / "check.py"
        script.write_text(SCRIPT_MODE_CHECK, encoding="utf-8")
        # What plugin_env (sdk/python/clipskitty_sdk/host.py) gives a pipeline.
        env = {**os.environ, "CLIPSKITTY_SCRIPT_HOST": "1",
               "PYTHONPATH": str(BACKEND_OUT / "_internal" / "sdk" / "python")}
        started = time.monotonic()
        result = subprocess.run([str(exe), str(script)], capture_output=True, text=True, timeout=300,
                                cwd=tmp, env=env)
        took = time.monotonic() - started
    output = (result.stdout or "") + (result.stderr or "")
    if result.returncode != 3 or "script mode ok" not in output:
        print(output[-2000:])
        sys.exit(f"\nThe frozen engine couldn't run a pipeline script (exit {result.returncode}). "
                 "Fix the spec or _clipskitty_script_host.py before packaging.")
    print(f"    pipelines run on the bundled Python ({took:.1f} s to run the check)")


def is_link(path: Path) -> bool:
    """A symlink or a Windows junction. Python 3.11's Path has no
    is_junction(), so the reparse-point attribute is read directly."""
    try:
        info = os.lstat(path)
    except OSError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    return bool(getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def build_ui() -> None:
    say("4/5", "building the desktop front end")
    # npm ci, not npm install: it installs exactly what package-lock.json
    # says and fails if package.json and the lock disagree, so a release
    # never ships whatever versions were newest on the day.
    if is_link(UI / "node_modules"):
        # npm ci empties node_modules first. Through a link that would empty
        # the folder it points at, which other checkouts share.
        sys.exit("\nui/node_modules is a link to a shared folder, and npm ci would empty it. "
                 "Build the release from a checkout with its own ui/node_modules.")
    run(["npm", "ci"], UI, "npm ci")
    run(["npm", "run", "build"], UI, "Renderer build")


def stage_legal() -> None:
    """LICENSE, NOTICE and licences/ into build/legal, which the extraResources
    entry in ui/electron-builder.yml packs as resources/legal."""
    written = release_legal.stage_legal()
    print(f"    licence files staged: {len(written)} in {release_legal.STAGE.relative_to(ROOT)}")


def check_staged_bundles() -> None:
    """Before packing: Clips Kitty Editor (and every other bundled program)
    is staged in build/ and still matches its pin."""
    problem = release_bundles.staged_problems()
    if problem:
        sys.exit(f"\n{problem}")
    print("    bundled programs: staged and checked")


def check_packed_bundles(where: str, problems: list[str]) -> None:
    """After packing: the bundled programs arrived file for file."""
    problem = release_bundles.problem_text(where, problems)
    if problem:
        sys.exit(f"\n{problem}")
    print(f"    bundled programs: intact in {where}")


def check_packed_legal(release: Path) -> None:
    """After packing: the licence files are really in win-unpacked."""
    unpacked = release / "win-unpacked"
    problem = release_legal.problem_text("release/win-unpacked", release_legal.check_unpacked(unpacked))
    if problem:
        sys.exit(f"\n{problem}")
    print("    licence files: present in win-unpacked")


def _refresh_sandbox_test(release: Path) -> None:
    """Put the setup that was just built where scripts/test-install.wsb maps.

    The folder is emptied first, never added to, and that is deliberate twice
    over:

    * A leftover setup from the previous version means the sandbox installs the
      OLD build. That happened, cost a full install cycle, and looked like a
      broken release rather than a stale file.
    * The payload must stay out. An installer that finds
      clips-studio-<v>-x64.nsis.7z sitting next to it has no reason to download
      one, and the download is the thing the sandbox run exists to prove.

    So: exactly one file in here, always the current one.
    """
    setups = list(release.glob("nsis-web/ClipsKitty-Web-Setup-*.exe"))
    if not setups:
        return  # nsis-web target disabled; nothing to stage

    dest = release / "sandbox-test"
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    dest.mkdir(parents=True, exist_ok=True)

    newest = max(setups, key=lambda p: p.stat().st_mtime)
    shutil.copy2(newest, dest / newest.name)
    print(f"\n    Sandbox test ready: {newest.name} -> release/sandbox-test/")


def package_installer() -> None:
    say("5/5", "packaging the installer")
    stage_legal()
    check_staged_bundles()
    run(["npx", "electron-builder", "--win", "--config", "electron-builder.yml"],
        UI, "electron-builder")
    release = ROOT / "release"
    if not release.exists():
        sys.exit("\nelectron-builder reported success but produced no release/ folder")
    check_packed_legal(release)
    check_packed_bundles("release/win-unpacked", release_bundles.check_unpacked(release / "win-unpacked"))
    if check_release_deps.VERSIONS_FILE.is_file():
        shutil.copy2(check_release_deps.VERSIONS_FILE, release / check_release_deps.VERSIONS_FILE.name)

    # The web setup is small on purpose: it fetches the .7z payload from the
    # url in electron-builder.yml's publish block at install time. Both have to
    # be published together or the installer has nothing to download.
    artifacts = [p for p in sorted(release.iterdir())
                 if p.is_file() and p.suffix.lower() in (".exe", ".zip", ".7z")
                 and not p.name.startswith("__")]
    if not artifacts:
        sys.exit("\nelectron-builder reported success but produced no installer")

    # A GitHub release asset is capped at 2 GiB, and both large artifacts are
    # well past it. Saying which file goes where — and flagging anything that
    # would simply be rejected — is more use than a list of sizes.
    github_cap = 2 * 1024**3

    print()
    for path in artifacts:
        size = path.stat().st_size
        unit = f"{size / 1e9:.2f} GB" if size >= 1e9 else f"{size / 1e6:.0f} MB"
        where = "GitHub release" if size <= github_cap else "Hugging Face (over GitHub's 2 GiB cap)"
        print(f"    ARTIFACT: {path.name}  ({unit})  ->  {where}")
    _refresh_sandbox_test(release)

    print(
        "\n    Publishing (see docs/RELEASING.md):\n"
        "      Hugging Face   the .7z payload, the .zip, the Web Setup .exe,\n"
        "                     and latest.yml LAST — it is the trigger, and an\n"
        "                     install that reads it starts downloading at once.\n"
        "      GitHub release the Web Setup .exe and the notes. Nothing else\n"
        "                     fits; the payload upload is rejected outright.\n"
        "    The .zip is the offline alternative: unzip and run Clips Kitty.exe."
    )


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--skip-backend", action="store_true",
                    help="reuse the frozen backend from a previous run")
    ap.add_argument("--skip-ui", action="store_true",
                    help="reuse the previously built renderer")
    ap.add_argument("--backend-only", action="store_true",
                    help="stop after freezing the engine")
    args = ap.parse_args()

    started = time.time()
    if not args.skip_backend:
        # Checked before anything is fetched or frozen.
        problem = python_problem(sys.version_info)
        if problem:
            sys.exit(f"\n{problem}")
        check_release_python()
    check_tools(args.skip_ui)
    ensure_vendored()
    if not args.skip_backend:
        export_vision_onnx()

    if args.skip_backend:
        print("\n=== 3/5: skipped (reusing existing backend)")
        if not (BACKEND_OUT / "api.exe").exists():
            sys.exit("--skip-backend given but no frozen backend exists yet.")
    else:
        freeze_backend()
        smoke_test_backend()

    if args.backend_only:
        print(f"\nBackend only — stopped after freezing. {time.time() - started:.0f}s")
        return

    if args.skip_ui:
        print("\n=== 4/5: skipped (reusing existing renderer build)")
    else:
        build_ui()

    stage_animations()
    package_installer()
    print(f"\nBuild finished in {(time.time() - started) / 60:.1f} minutes.")


if __name__ == "__main__":
    main()
