"""The engine's own temp folder, inside the app's data folder.

People found Clips Kitty leaving folders behind in %TEMP%. The engine is
stopped by the desktop app with taskkill /F, so nothing that cleans up "at
exit" ever runs: every start of the installed engine left a tmpXXXXXXXX
folder (PyInstaller's matplotlib hook makes one for the font cache, and only
removes it at a clean exit), and anything else in flight when the engine was
closed (an animation's scratch folder, its headless Chrome profile, a
FFmpeg two-pass log) stayed too.

adopt() runs once, before the engine does any work:

- Each engine process gets <data>/tmp/run-<pid>-<start time>, and TMP, TEMP,
  TMPDIR and Python's tempfile point there, so every child it starts (FFmpeg,
  yt-dlp, Whisper, Node, HyperFrames and its Chrome) writes there too.
- The run folders of engines that are no longer running are removed, on a
  background thread so the engine answers at once. Only folders this app
  made are ever removed: a run-<pid>-<start> folder holding the marker file
  written when it was made, made on this machine (another PC or container
  sharing the data folder keeps its folders), and never a link or junction.
  Loose files and any other folder in <data>/tmp stay (the data folder may
  be a whole drive, so <data>/tmp may be someone else's folder). Nothing
  outside <data>/tmp is ever touched: not %TEMP%, clips, downloads or projects.
- matplotlib's font cache and PyTorch's kernel cache get fixed folders under
  <data>/cache, so they are built once instead of on every start. The empty
  folder PyInstaller's hook made in %TEMP% a moment earlier is removed
  straight away.
- At a clean exit the run folder is removed; after a forced stop, the next
  start removes it.

The data folder is resolved before this runs (core/paths.resolve_data_dir),
so an installed copy, a moved data folder (CLIPS_STUDIO_DATA_DIR) and the
Store build's virtualised AppData all get the folder next to their own data.
"""

from __future__ import annotations

import atexit
import json
import os
import re
import shutil
import socket
import stat
import sys
import tempfile
import threading
from pathlib import Path

FOLDER = "tmp"
CACHE = "cache"
_RUN = re.compile(r"^run-(?P<pid>\d+)-(?P<started>\d+)$")
_VARS = ("TMP", "TEMP", "TMPDIR")
# Written in each run folder as it is made; the sweep removes nothing without it.
MARKER = ".clips-kitty-run"
_APP = "clips-kitty"
# The temp folder the first engine was started with, handed to the engines it
# starts (the render worker's --run-job child), whose own TMP is its parent's
# run folder.
SYSTEM_TEMP_VAR = "CLIPS_KITTY_SYSTEM_TEMP"
# Caches that would otherwise be made in the temp folder, each given a fixed
# folder under <data>/cache so it is built once, not on every start:
# matplotlib's font list (ultralytics imports matplotlib), and PyTorch's
# compiled-kernel cache (torchinductor_<user>, made as torch loads).
_CACHES = {"MPLCONFIGDIR": "matplotlib", "TORCHINDUCTOR_CACHE_DIR": "torchinductor"}

_system_temp: str | None = None
_mine: Path | None = None
_sweeper: threading.Thread | None = None


def root(data_dir) -> Path:
    """<data>/tmp: the only folder sweep() ever removes anything from."""
    return Path(data_dir) / FOLDER


def system_temp() -> str:
    """The temp folder the first engine was started with (%TEMP%; a child
    engine gets it through CLIPS_KITTY_SYSTEM_TEMP), for the rare thing that
    must outlive a run there (voice/espeak_data.py)."""
    return _system_temp or tempfile.gettempdir()


def current() -> Path | None:
    """This process's run folder, once adopt() has made it."""
    return _mine


def _started(pid: int) -> int | None:
    """When process `pid` started (whole seconds), or None when there is no
    such process. With no psutil, every process counts as running, so the
    sweep keeps every run folder rather than guess."""
    try:
        import psutil
    except ImportError:
        return -1
    try:
        return int(psutil.Process(pid).create_time())
    except (psutil.NoSuchProcess, psutil.AccessDenied, ValueError, OSError):
        try:
            return -1 if psutil.pid_exists(pid) else None
        except Exception:
            return -1


def _ticks(pid: int) -> int | None:
    """On Linux, when process `pid` started, in clock ticks since boot
    (/proc/<pid>/stat field 22), or None (another system, or no such
    process). Unlike psutil's create_time, which adds it to a boot time
    worked out from the current clock, it never moves when the clock is
    stepped (an NTP fix, a WSL2 VM waking from sleep)."""
    if not sys.platform.startswith("linux"):
        return None
    try:
        text = Path(f"/proc/{int(pid)}/stat").read_text(encoding="utf-8", errors="replace")
        # The name in (...) may hold spaces and brackets: count from the last ")".
        return int(text[text.rindex(")") + 2:].split()[19])
    except (OSError, ValueError, IndexError):
        return None


def machine() -> str:
    """Who this machine is, for the marker: its name, and on Linux its process
    namespace too, so two containers on one volume (even sharing the host's
    name) never count each other's engines as dead."""
    name = socket.gethostname().lower()
    try:
        name += "/" + os.readlink("/proc/self/ns/pid")
    except (OSError, AttributeError, NotImplementedError):
        pass
    return name


def _linked(path: Path) -> bool:
    """A symlink, a junction or any other Windows reparse point (or gone)."""
    try:
        st = os.lstat(path)
    except OSError:
        return True
    if stat.S_ISLNK(st.st_mode):
        return True
    return bool(getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def _ours(entry: Path) -> tuple[int, int, int | None] | None:
    """(pid, start, start ticks or None) when `entry` is a run folder this app made on this
    machine, else None. It must be a real folder (not a link or junction)
    named run-<pid>-<start>, holding a real marker file that names the same
    pid, start and machine."""
    m = _RUN.match(entry.name)
    if not m or _linked(entry):
        return None
    try:
        if not stat.S_ISDIR(os.lstat(entry).st_mode):
            return None
        marker = entry / MARKER
        if _linked(marker) or not stat.S_ISREG(os.lstat(marker).st_mode):
            return None
        info = json.loads(marker.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    pid, started = int(m["pid"]), int(m["started"])
    if (not isinstance(info, dict) or info.get("app") != _APP or info.get("pid") != pid
            or info.get("started") != started or info.get("machine") != machine()):
        return None
    ticks = info.get("ticks")
    return pid, started, ticks if isinstance(ticks, int) and not isinstance(ticks, bool) else None


def _alive(pid: int, started: int, ticks: int | None = None) -> bool:
    """Is the engine that made run-<pid>-<started> still running? A process
    with the same id that started at another time is a different program
    (Windows hands ids out again), so its folder is stale. On Linux the
    marker also holds the start in ticks since boot (see _ticks), compared
    exactly, so a clock step never makes a live engine look like another."""
    if ticks is not None:
        now_ticks = _ticks(pid)
        if now_ticks is not None:
            return now_ticks == ticks
    now = _started(pid)
    if now is None:
        return False
    return now == -1 or abs(now - started) <= 2


def _remove(path: Path) -> bool:
    """Remove one of our run folders. shutil.rmtree unlinks a link or
    junction met inside it without going into it."""
    try:
        shutil.rmtree(path)
        return True
    except OSError:
        return False  # still held open by something: the next start tries again


def sweep(data_dir, keep: Path | None = None) -> int:
    """Remove the run folders earlier engines on this machine left in
    <data>/tmp (see _ours). A run folder whose engine is still running stays
    (a second engine, the render worker's job child), and so does `keep`.
    Nothing else is touched. Returns how many folders went."""
    base = root(data_dir)
    try:
        entries = list(base.iterdir())
    except OSError:
        return 0
    removed = 0
    for entry in entries:
        if keep is not None and entry == keep:
            continue
        run = _ours(entry)
        if run is None or _alive(*run):
            continue
        removed += _remove(entry)
    return removed


def started_at() -> float | None:
    """When this engine process started (seconds since the epoch), or None
    when that can't be told (no psutil)."""
    try:
        import psutil

        return float(psutil.Process(os.getpid()).create_time())
    except Exception:
        return None


def others_running(data_dir) -> bool:
    """Might another engine be using this data folder right now? True when
    <data>/tmp holds a run folder that is not this engine's and is not one
    this machine's engines left behind when they stopped: a live engine, or
    one on another PC sharing the folder. False when there is none."""
    try:
        entries = list(root(data_dir).iterdir())
    except OSError:
        return False
    for entry in entries:
        if not _RUN.match(entry.name) or (_mine is not None and entry == _mine):
            continue
        run = _ours(entry)
        if run is None or _alive(*run):
            return True
    return False


def wait_for_sweep(timeout: float | None = None) -> bool:
    """Wait for adopt()'s background sweep; True once it has finished."""
    worker = _sweeper
    if worker is not None:
        worker.join(timeout)
        return not worker.is_alive()
    return True


def _start_sweep(data_dir, keep: Path) -> None:
    global _sweeper

    def run():
        try:
            sweep(data_dir, keep=keep)
        except Exception:  # never take the engine down over old temp folders
            pass

    _sweeper = threading.Thread(target=run, name="apptemp-sweep", daemon=True)
    _sweeper.start()


def _pyinstaller_mpl_dir(start_temp: str) -> Path | None:
    """The folder PyInstaller's matplotlib hook (pyi_rth_mplconfig) made in
    the temp folder this frozen engine started with, or None. It is removed only at a
    clean exit, and the desktop app never stops the engine cleanly."""
    if not getattr(sys, "frozen", False):
        return None
    configured = os.environ.get("MPLCONFIGDIR")
    if not configured:
        return None
    folder = Path(configured)
    try:
        if folder.parent.resolve() == Path(start_temp).resolve() and folder.name.startswith("tmp"):
            return folder
    except OSError:
        pass
    return None


def adopt(data_dir) -> Path | None:
    """Give this engine process its temp folder (see the module docstring).
    Safe to call more than once; returns the run folder, or None when the
    data folder can't be written (then nothing changes)."""
    global _system_temp, _mine
    if _mine is not None:
        return _mine
    start_temp = tempfile.gettempdir()
    base = root(data_dir)
    try:
        import time

        started = _started(os.getpid())
        stamp = started if started is not None and started > 0 else int(time.time())
        mine = base / f"run-{os.getpid()}-{stamp}"
        mine.mkdir(parents=True, exist_ok=True)
        info = {"app": _APP, "pid": os.getpid(), "started": stamp, "machine": machine()}
        ticks = _ticks(os.getpid())
        if ticks is not None:
            info["ticks"] = ticks
        (mine / MARKER).write_text(json.dumps(info), encoding="utf-8")
    except OSError:
        return None
    _start_sweep(data_dir, mine)

    _system_temp = os.environ.get(SYSTEM_TEMP_VAR) or start_temp
    os.environ[SYSTEM_TEMP_VAR] = _system_temp
    for name in _VARS:
        os.environ[name] = str(mine)
    tempfile.tempdir = str(mine)
    _mine = mine

    hook_dir = _pyinstaller_mpl_dir(start_temp)
    for name, folder in _CACHES.items():
        if os.environ.get(name) and not (name == "MPLCONFIGDIR" and hook_dir is not None):
            continue  # set by the person running it: theirs to keep
        cache = Path(data_dir) / CACHE / folder
        try:
            cache.mkdir(parents=True, exist_ok=True)
        except OSError:
            continue
        os.environ[name] = str(cache)
    if hook_dir is not None and os.environ.get("MPLCONFIGDIR") != str(hook_dir):
        shutil.rmtree(hook_dir, ignore_errors=True)

    atexit.register(shutil.rmtree, mine, ignore_errors=True)
    return mine
