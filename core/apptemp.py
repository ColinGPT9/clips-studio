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
- The run folders of engines that are no longer running are removed, and so
  is anything else left loose in <data>/tmp. Nothing outside <data>/tmp is
  ever touched: not the rest of %TEMP%, not clips, downloads or projects.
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
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

FOLDER = "tmp"
CACHE = "cache"
_RUN = re.compile(r"^run-(?P<pid>\d+)-(?P<started>\d+)$")
_VARS = ("TMP", "TEMP", "TMPDIR")
# Caches that would otherwise be made in the temp folder, each given a fixed
# folder under <data>/cache so it is built once, not on every start:
# matplotlib's font list (ultralytics imports matplotlib), and PyTorch's
# compiled-kernel cache (torchinductor_<user>, made as torch loads).
_CACHES = {"MPLCONFIGDIR": "matplotlib", "TORCHINDUCTOR_CACHE_DIR": "torchinductor"}

_system_temp: str | None = None
_mine: Path | None = None


def root(data_dir) -> Path:
    """<data>/tmp: the only folder sweep() ever removes anything from."""
    return Path(data_dir) / FOLDER


def system_temp() -> str:
    """The temp folder the engine was started with (%TEMP%), for the rare
    thing that must outlive a run there (voice/espeak_data.py)."""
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


def _alive(pid: int, started: int) -> bool:
    """Is the engine that made run-<pid>-<started> still running? A process
    with the same id that started at another time is a different program
    (Windows hands ids out again), so its folder is stale."""
    now = _started(pid)
    if now is None:
        return False
    return now == -1 or abs(now - started) <= 2


def _remove(path: Path) -> bool:
    try:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink()
        return True
    except OSError:
        return False  # still held open by something: the next start tries again


def sweep(data_dir, keep: Path | None = None) -> int:
    """Remove what earlier engines left in <data>/tmp. A run folder whose
    engine is still running stays (a second engine, the render worker's job
    child), and so does `keep`. Returns how many entries went."""
    base = root(data_dir)
    try:
        entries = list(base.iterdir())
    except OSError:
        return 0
    removed = 0
    for entry in entries:
        if keep is not None and entry == keep:
            continue
        m = _RUN.match(entry.name)
        if m and entry.is_dir() and _alive(int(m["pid"]), int(m["started"])):
            continue
        removed += _remove(entry)
    return removed


def _pyinstaller_mpl_dir() -> Path | None:
    """The folder PyInstaller's matplotlib hook (pyi_rth_mplconfig) made in
    %TEMP% as this frozen engine started, or None. It is removed only at a
    clean exit, and the desktop app never stops the engine cleanly."""
    if not getattr(sys, "frozen", False):
        return None
    configured = os.environ.get("MPLCONFIGDIR")
    if not configured:
        return None
    folder = Path(configured)
    try:
        if folder.parent.resolve() == Path(system_temp()).resolve() and folder.name.startswith("tmp"):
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
    _system_temp = tempfile.gettempdir()
    base = root(data_dir)
    try:
        import time

        started = _started(os.getpid())
        stamp = started if started is not None and started > 0 else int(time.time())
        mine = base / f"run-{os.getpid()}-{stamp}"
        mine.mkdir(parents=True, exist_ok=True)
    except OSError:
        return None
    sweep(data_dir, keep=mine)

    for name in _VARS:
        os.environ[name] = str(mine)
    tempfile.tempdir = str(mine)
    _mine = mine

    hook_dir = _pyinstaller_mpl_dir()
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
