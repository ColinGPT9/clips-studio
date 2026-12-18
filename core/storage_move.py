"""Moving the data folder to another drive or folder (#313).

Settings > "Where Clips Kitty keeps its files". The desktop app stops the
engine and Ollama, then runs this as a one-shot (`api.exe move-storage`,
`python main.py move-storage` in a checkout) and relays its progress. Stdlib
only, like core/paths.py: it runs before anything heavy is imported.

What it promises, because people must never lose their videos:

* The old folder is never modified or deleted by the move. The copy is
  checked (sizes, SHA-256, the library's clip count, every database's
  integrity) before anything switches.
* The switch is one write, the very last one: storage.json (the pointer) via
  a temp file and os.replace. Stopped, crashed or failed before it, the app
  starts from the old folder as if nothing happened.
* settings.yaml is the live file, not a copy: its rewritten version waits as
  settings.yaml.after-move and replaces it only right after the pointer.
* Removing the old copy is a separate step the person asks for, after the app
  has started from the new folder. It deletes only files the move copied and
  verified that have not changed since; anything changed is kept and listed.

Phases: measure, copy, database, paths, verify, switch. A journal
(<home>/storage-move.json) says where a move got to, so "Carry on" resumes it
(files already copied with the same size and time are skipped) and "Remove
the partial copy" deletes only what the mover wrote (listed, before each file
is written, in <target>/.clips-kitty-move-written.jsonl).
"""

from __future__ import annotations

import datetime
import errno
import hashlib
import json
import os
import shutil
import sqlite3
import stat
import sys
import time
import uuid
from pathlib import Path

from core import paths

CHUNK = 8 * 1024 * 1024
HASH_ALL_UNDER = 64 * 1024 * 1024
SAMPLE = 1024 * 1024
REWRITE_MAX = 20 * 1024 * 1024
REWRITE_SUFFIXES = (".json", ".concat", ".yaml", ".yml")
SQLITE_HEADER = b"SQLite format 3\x00"

MANIFEST_NAME = ".clips-kitty-move-manifest.json"
WRITTEN_NAME = ".clips-kitty-move-written.jsonl"
CANCEL_NAME = "storage-move.cancel"
POINTER_BEFORE = "storage.json.before-move"
SETTINGS_AFTER = ".after-move"
SETTINGS_BEFORE = ".before-move"
OWN_FILES = {MANIFEST_NAME, WRITTEN_NAME, paths.MARKER_NAME}

# Top-level folders that are rebuilt, never copied (core/apptemp.py).
SKIP_TOP = {"tmp", "cache"}
# Never copied anywhere: a stale editor lock would make a project look held,
# and SQLite's side files are folded in by the backup API.
SKIP_NAMES = {"concat.lock"}
SKIP_SUFFIXES = ("-wal", "-shm", "-journal")

RETRIES = 3
RETRY_WAIT = (0.0, 3.0, 6.0)  # about 10 seconds over three tries


class MoveStopped(Exception):
    """The move stopped before the switch: cancelled, or a copy error. The
    pointer and settings.yaml are untouched; `reason` says why in a code the
    app turns into one plain sentence."""

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.detail = detail


def _now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def _norm(p) -> str:
    return os.path.normcase(os.path.abspath(str(p))).rstrip("\\/")


def same_folder(a, b) -> bool:
    return _norm(a) == _norm(b)


def is_inside(child, parent) -> bool:
    c, p = _norm(child), _norm(parent)
    return c != p and c.startswith(p + os.sep)


def _long(path) -> str:
    """An extended-length path on Windows, so deep editor projects copy."""
    text = os.path.abspath(str(path))
    if os.name == "nt" and not text.startswith("\\\\?\\") and len(text) > 240:
        return "\\\\?\\" + text
    return text


# ---------------------------------------------------------------------------
# The journal
# ---------------------------------------------------------------------------

def journal_path(home) -> Path:
    return Path(home) / paths.JOURNAL_NAME


def read_journal(home) -> dict | None:
    return paths.read_json(journal_path(home))


def _write_journal(home, journal: dict) -> None:
    journal["updated"] = _now()
    paths.write_json_atomic(journal_path(home), journal)


# ---------------------------------------------------------------------------
# Checking a target (section 4 of the design)
# ---------------------------------------------------------------------------

def _drive_type(path: str) -> int | None:  # pragma: no cover - Windows only
    if os.name != "nt":
        return None
    try:
        import ctypes

        root = os.path.splitdrive(os.path.abspath(path))[0] + "\\"
        return int(ctypes.windll.kernel32.GetDriveTypeW(root))
    except Exception:
        return None


def _filesystem(path: str) -> str | None:  # pragma: no cover - Windows only
    if os.name != "nt":
        return None
    try:
        import ctypes

        root = os.path.splitdrive(os.path.abspath(path))[0] + "\\"
        name = ctypes.create_unicode_buffer(64)
        ok = ctypes.windll.kernel32.GetVolumeInformationW(root, None, 0, None, None, None, name, 64)
        return name.value.upper() if ok else None
    except Exception:
        return None


def volume_serial(path: str) -> str | None:  # pragma: no cover - Windows only
    if os.name != "nt":
        return None
    try:
        import ctypes

        root = os.path.splitdrive(os.path.abspath(path))[0] + "\\"
        serial = ctypes.c_uint32(0)
        ok = ctypes.windll.kernel32.GetVolumeInformationW(root, None, 0, ctypes.byref(serial), None, None, None, 0)
        if not ok:
            return None
        v = serial.value
        return f"{v >> 16:04X}-{v & 0xFFFF:04X}"
    except Exception:
        return None


def _cloud_attributes(path: str) -> bool:  # pragma: no cover - Windows only
    """True when the folder or one above it carries Windows' cloud-file
    attributes (OneDrive, Dropbox and the like: offline or pinned)."""
    if os.name != "nt":
        return False
    flags = 0x00400000 | 0x00080000 | 0x00100000  # RECALL_ON_DATA_ACCESS | PINNED | UNPINNED
    p = Path(os.path.abspath(path))
    for folder in [p, *p.parents]:
        try:
            attrs = getattr(os.stat(folder), "st_file_attributes", 0)
        except OSError:
            continue
        if attrs & flags:
            return True
    return False


# Probes, replaceable in tests (the Windows answers can't be had on CI).
PROBES = {
    "drive_type": _drive_type,
    "filesystem": _filesystem,
    "cloud": _cloud_attributes,
    "disk_free": lambda p: shutil.disk_usage(p).free,
}

DRIVE_REMOVABLE, DRIVE_FIXED, DRIVE_REMOTE = 2, 3, 4


def _existing_parent(path: Path) -> Path | None:
    for candidate in [path, *path.parents]:
        try:
            if candidate.is_dir():
                return candidate
        except OSError:
            continue
    return None


def _windows_folders(env) -> list[str]:
    out = []
    for name in ("SystemRoot", "windir", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "ProgramData",
                 "TEMP", "TMP"):
        if env.get(name):
            out.append(env[name])
    return out


def _listing(folder: Path) -> list[str]:
    try:
        return sorted(os.listdir(folder))
    except OSError:
        return []


class _ReadOnly:
    """A database opened without writing anything beside it. SQLite makes a
    -shm file next to a WAL database even for a read-only connection, so a
    database with a -wal is read from a private copy (main file and WAL);
    one without is opened immutable, which writes nothing at all."""

    def __init__(self, db, scratch=None):
        self.db = Path(db)
        self.scratch = scratch
        self.tmp = None

    def __enter__(self) -> sqlite3.Connection:
        wal = Path(str(self.db) + "-wal")
        if wal.exists() and wal.stat().st_size > 0:
            import tempfile

            self.tmp = Path(tempfile.mkdtemp(prefix="ckmove-db-", dir=self.scratch))
            copy = self.tmp / self.db.name
            shutil.copyfile(self.db, copy)
            shutil.copyfile(wal, str(copy) + "-wal")
            self.con = sqlite3.connect(str(copy))
        else:
            self.con = sqlite3.connect(f"{self.db.as_uri()}?mode=ro&immutable=1", uri=True)
        return self.con

    def __exit__(self, *exc) -> None:
        self.con.close()
        if self.tmp is not None:
            shutil.rmtree(self.tmp, ignore_errors=True)


def library_info(folder) -> dict | None:
    """What a folder holding a Clips Kitty library says about itself (its
    marker, and its state.db opens), or None when it isn't one."""
    folder = Path(folder)
    marker = paths.read_marker(folder)
    if marker is None or not marker.get("data_id"):
        return None
    db = folder / "state.db"
    clips = None
    if db.is_file():
        try:
            with _ReadOnly(db) as con:
                clips = int(con.execute("SELECT COUNT(*) FROM clips").fetchone()[0])
        except (sqlite3.Error, OSError):
            return None
    return {"data_id": marker.get("data_id"), "created": marker.get("created"),
            "generation": paths.marker_generation(marker), "clips": clips}


def folder_bytes(root, skip_top=SKIP_TOP) -> int:
    total = 0
    for f in _walk(Path(root), skip_top):
        if f["kind"] == "file":
            total += f["size"]
    return total


def install_dirs() -> tuple[str, ...]:
    """The installed app's own folders (resources), never a target."""
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        return (str(exe.parent), str(exe.parent.parent))
    return ()


def check_target(picked, *, data_dir, home=None, source_bytes: int | None = None,
                 install_dirs: tuple = (), env=None, resume: bool = False, estimate: bool = True) -> dict:
    """Whether `picked` can take the library, as {"kind": ...}:

    * "fine": {final, bytes, need_bytes, free_bytes, removable, default}
    * "library": a valid library is already there (use it, copy nothing)
    * "older_copy": an older copy of THIS library (only a move back may copy
      over it, and only into the default folder)
    * "refused": {reason, ...}, reason one of same, nested, install, windows,
      appdata, cloud, network, fat32, not_writable, no_space, not_empty

    Checked on the FINAL path: an empty picked folder is used as it is; a
    drive root or a folder with other files in it gets a "Clips Kitty" folder
    inside."""
    env = os.environ if env is None else env
    home = paths.storage_home() if home is None else Path(home)
    default = paths.default_data_dir()
    picked = Path(os.path.abspath(str(picked)))
    is_default = same_folder(picked, default)

    def refused(reason, **extra):
        return {"kind": "refused", "reason": reason, "final": str(final), **extra}

    final = picked
    # Who is in it decides the final folder.
    if not is_default and picked.is_dir():
        info = library_info(picked)
        if info is not None:
            return _library_answer(picked, info, data_dir)
        names = [n for n in _listing(picked) if n not in OWN_FILES]
        is_root = picked.parent == picked
        if names or is_root:
            final = picked / "Clips Kitty"
            if final.is_dir():
                info = library_info(final)
                if info is not None:
                    return _library_answer(final, info, data_dir)

    # Where it is.
    for candidate in {str(final), os.path.realpath(str(final))}:
        if same_folder(candidate, data_dir):
            return refused("same")
        if is_inside(candidate, data_dir) or is_inside(data_dir, candidate):
            return refused("nested")
        parts = [p.lower() for p in Path(candidate).parts]
        if "windowsapps" in parts or any(d and (same_folder(candidate, d) or is_inside(candidate, d))
                                         for d in install_dirs):
            return refused("install")
        low = [p.lower() for p in Path(candidate).parts]
        if "system volume information" in low or "$recycle.bin" in low:
            return refused("windows")
        for w in _windows_folders(env):
            if same_folder(candidate, w) or is_inside(candidate, w):
                return refused("windows")
        if not is_default:
            for name in ("LOCALAPPDATA", "APPDATA"):
                base = env.get(name)
                if base and (same_folder(candidate, base) or is_inside(candidate, base)):
                    return refused("appdata")
            if home is not None and (same_folder(candidate, home) or is_inside(candidate, home)):
                return refused("appdata")
        for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
            base = env.get(name)
            if base and (same_folder(candidate, base) or is_inside(candidate, base)):
                return refused("cloud")
    text = str(final)
    if text.startswith("\\\\") and not text.startswith("\\\\?\\"):
        return refused("network")
    if PROBES["drive_type"](text) == DRIVE_REMOTE:
        return refused("network")
    if PROBES["cloud"](text):
        return refused("cloud")
    fs = PROBES["filesystem"](text)
    if fs in ("FAT32", "FAT"):
        return refused("fat32")

    # What is in the final folder.
    over_older = False
    if final.is_dir():
        left = [n for n in _listing(final) if n not in OWN_FILES]
        if is_default:
            left = [n for n in left if n.lower() != "logs"]
            info = library_info(final)
            if info is not None and left:
                answer = _library_answer(final, info, data_dir)
                if answer["kind"] == "older_copy":
                    over_older, left = True, []  # a move back copies the live library over it
        if left and not resume:
            journal = read_journal(home) if home is not None else None
            resumable = journal is not None and same_folder(journal.get("target", ""), final)
            if not resumable:
                return refused("not_empty")

    # Can it be written?
    parent = _existing_parent(final)
    if parent is None:
        return refused("not_writable")
    probe = parent / f".clips-kitty-write-test-{uuid.uuid4().hex[:8]}"
    try:
        probe.write_bytes(b"x")
        probe.unlink()
    except OSError:
        return refused("not_writable")

    # Is there room?
    size = folder_bytes(data_dir) if source_bytes is None else int(source_bytes)
    need = size + max(2 * 1024 ** 3, size // 20)
    try:
        free = int(PROBES["disk_free"](str(parent)))
    except OSError:
        free = 0
    drive = os.path.splitdrive(str(final))[0] or str(parent)
    if free < need:
        return refused("no_space", drive=drive, need_bytes=need, free_bytes=free)
    return {
        "kind": "fine", "final": str(final), "bytes": size, "need_bytes": need, "free_bytes": free,
        "drive": drive, "removable": PROBES["drive_type"](text) == DRIVE_REMOVABLE, "default": is_default,
        "seconds": estimate_seconds(parent, size) if estimate else None, "over_older_copy": over_older,
    }


def _library_answer(folder: Path, info: dict, data_dir) -> dict:
    live = paths.read_marker(data_dir) or {}
    if live.get("data_id") and info["data_id"] == live.get("data_id"):
        if info["generation"] < paths.marker_generation(live):
            return {"kind": "older_copy", "final": str(folder), "library": info}
        return {"kind": "refused", "reason": "same", "final": str(folder)}
    return {"kind": "library", "final": str(folder), "library": info}


def estimate_seconds(folder: Path, size: int) -> list[int] | None:
    """[low, high] seconds to copy `size` bytes, from writing up to 64 MB to
    `folder` for at most about a second. None when that can't be measured."""
    probe = folder / f".clips-kitty-speed-{uuid.uuid4().hex[:8]}"
    block = os.urandom(4 * 1024 * 1024)
    written, start = 0, time.monotonic()
    try:
        with open(probe, "wb") as f:
            while written < 64 * 1024 * 1024 and time.monotonic() - start < 1.0:
                f.write(block)
                written += len(block)
            f.flush()
            os.fsync(f.fileno())
        took = max(time.monotonic() - start, 1e-3)
    except OSError:
        return None
    finally:
        try:
            probe.unlink()
        except OSError:
            pass
    rate = written / took  # bytes a second, writes only: reading halves it at worst
    low = int(size / rate) + 5
    return [low, low * 2 + 10]


# ---------------------------------------------------------------------------
# Walking the source
# ---------------------------------------------------------------------------

def _is_junction(path: str) -> bool:
    fn = getattr(os.path, "isjunction", None)
    try:
        return bool(fn(path)) if fn else False
    except OSError:
        return False


def _readlink(path: str) -> str:
    try:
        text = os.readlink(path)
    except OSError:
        return ""
    return text[4:] if text.startswith("\\\\?\\") else text


def _walk(root: Path, skip_top=SKIP_TOP, rel_prefix: str = ""):
    """Every entry under `root` as a dict: kind file | link | junction, the
    path relative to root (forward slashes), size, mtime_ns, (dev, ino, nlink)
    for hard links. Never follows links or junctions."""
    root = Path(root)
    if not root.is_dir():
        return
    stack = [(str(root), "")]
    while stack:
        folder, rel = stack.pop()
        try:
            entries = list(os.scandir(_long(folder)))
        except OSError:
            continue
        for e in entries:
            name = e.name
            r = f"{rel}/{name}" if rel else name
            if not rel and name in SKIP_TOP and skip_top:
                continue
            if not rel and name in OWN_FILES:
                continue
            full = os.path.join(folder, name)
            if e.is_symlink():
                yield {"kind": "link", "rel": rel_prefix + r, "src": full, "target": _readlink(full)}
                continue
            if _is_junction(full):
                target = _readlink(full)
                yield {"kind": "junction", "rel": rel_prefix + r, "src": full, "target": target}
                continue
            if e.is_dir(follow_symlinks=False):
                yield {"kind": "dir", "rel": rel_prefix + r, "src": full}
                stack.append((full, r))
                continue
            if name in SKIP_NAMES or name.endswith(SKIP_SUFFIXES):
                continue
            try:
                # On Windows a scandir entry has no inode or link count, and
                # hard links are told apart by those.
                st = os.lstat(_long(full)) if os.name == "nt" else e.stat(follow_symlinks=False)
            except OSError:
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            yield {"kind": "file", "rel": rel_prefix + r, "src": full, "size": st.st_size,
                   "mtime_ns": st.st_mtime_ns, "link_key": (st.st_dev, st.st_ino) if st.st_nlink > 1 and st.st_ino
                   else None}


def _is_sqlite(path: str) -> bool:
    try:
        with open(_long(path), "rb") as f:
            return f.read(16) == SQLITE_HEADER
    except OSError:
        return False


def legacy_models_dir(home) -> Path | None:
    """%LOCALAPPDATA%\\Clips Kitty\\data\\models when Electron would hand it to
    Ollama today (1.1.3/1.1.4 installs): only while it holds manifests.

    Found beside the home (%LOCALAPPDATA%\\Clips Studio), never from
    LOCALAPPDATA itself: a home set by CLIPS_KITTY_STORAGE_HOME (a checkout,
    a test) must never reach the real install's folders, which a later
    "Remove old copy" would then delete."""
    if home is None:
        return None
    folder = Path(home).parent / "Clips Kitty" / "data" / "models"
    return folder if (folder / "manifests").is_dir() else None


def extras_for(source: Path, home: Path | None, pointer: dict | None) -> list[tuple[Path, str]]:
    """Folders outside the data folder that move with it: (folder, where it
    goes in the target). The HyperFrames cache sits in the home until the
    first move, and the old models folder only matters without a pointer."""
    out = []
    if home is not None and pointer is None:
        hf = Path(home) / "hyperframes-cache"
        if hf.is_dir() and not is_inside(hf, source):
            out.append((hf, "hyperframes-cache"))
        legacy = legacy_models_dir(home)
        if legacy is not None and not is_inside(legacy, source):
            out.append((legacy, "models"))
    return out


# ---------------------------------------------------------------------------
# The move
# ---------------------------------------------------------------------------

class _Progress:
    def __init__(self, emit, total: int):
        self.emit = emit or (lambda _e: None)
        self.total = max(total, 1)
        self.done = 0
        self.started = time.monotonic()
        self.last = 0.0

    def step(self, phase: str, file: str = "", force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self.last < 0.5:
            return
        self.last = now
        took = now - self.started
        rate = self.done / took if took > 0 and self.done else 0
        eta = int((self.total - self.done) / rate) if rate else None
        self.emit({"phase": phase, "done_bytes": self.done, "total_bytes": self.total,
                   "file": file, "eta_s": eta})


def _retry(fn, what: str, target_root: Path, waits=None):
    waits = RETRY_WAIT if waits is None else waits
    last = None
    for attempt in range(RETRIES):
        if waits[attempt]:
            time.sleep(waits[attempt])
        try:
            return fn()
        except OSError as e:
            last = e
            if e.errno == errno.ENOSPC or getattr(e, "winerror", None) == 112:
                raise MoveStopped("no_space", what) from e
    if not Path(target_root.anchor or os.sep).exists() or not target_root.exists():
        raise MoveStopped("unplugged", what) from last
    if isinstance(last, PermissionError):
        raise MoveStopped("in_use", what) from last
    raise MoveStopped("copy_error", f"{what}: {last}") from last


def _copy_file(src: str, dst: str, prog: _Progress, cancel: Path, rel: str) -> None:
    os.makedirs(os.path.dirname(_long(dst)), exist_ok=True)
    tmp = dst + ".ckmove"
    copied = 0
    try:
        with open(_long(src), "rb") as fi, open(_long(tmp), "wb") as fo:
            while True:
                if cancel.exists():
                    raise MoveStopped("cancelled")
                block = fi.read(CHUNK)
                if not block:
                    break
                fo.write(block)
                copied += len(block)
                prog.done += len(block)
                prog.step("copy", rel)
        shutil.copystat(_long(src), _long(tmp), follow_symlinks=False)
        os.replace(_long(tmp), _long(dst))
    except BaseException:
        prog.done -= copied
        try:
            os.unlink(_long(tmp))
        except OSError:
            pass
        raise


def _fat_like(target: Path) -> bool:
    fs = PROBES["filesystem"](str(target))
    return fs in ("EXFAT", "FAT32", "FAT")


def _same_file(src: dict, dst: str, loose_time: bool) -> bool:
    try:
        st = os.stat(_long(dst))
    except OSError:
        return False
    if st.st_size != src["size"]:
        return False
    if loose_time:
        return abs(st.st_mtime_ns - src["mtime_ns"]) <= 2_000_000_000
    return st.st_mtime_ns == src["mtime_ns"]


def _sha(path: str, size: int | None = None) -> str:
    """SHA-256 of the whole file up to 64 MB, else of three 1 MB samples
    (start, middle, end) and the size."""
    h = hashlib.sha256()
    if size is None:
        size = os.stat(_long(path)).st_size
    with open(_long(path), "rb") as f:
        if size <= HASH_ALL_UNDER:
            for block in iter(lambda: f.read(CHUNK), b""):
                h.update(block)
        else:
            for offset in (0, size // 2 - SAMPLE // 2, size - SAMPLE):
                f.seek(max(offset, 0))
                h.update(f.read(SAMPLE))
            h.update(str(size).encode())
    return h.hexdigest()


def _sqlite_backup(src: str, dst: str) -> None:
    os.makedirs(os.path.dirname(_long(dst)), exist_ok=True)
    tmp = dst + ".ckmove"
    try:
        os.unlink(_long(tmp))
    except OSError:
        pass
    with _ReadOnly(src, scratch=os.path.dirname(_long(dst))) as source:
        target = sqlite3.connect(_long(tmp))
        try:
            source.backup(target)
            target.execute("PRAGMA journal_mode=DELETE")
            ok = target.execute("PRAGMA integrity_check").fetchone()[0]
            if ok != "ok":
                raise MoveStopped("copy_error", f"{os.path.basename(src)} failed its check: {ok}")
            target.commit()
        finally:
            target.close()
    os.replace(_long(tmp), _long(dst))
    for side in ("-wal", "-shm", "-journal"):
        try:
            os.unlink(_long(dst + side))
        except OSError:
            pass


def rewrite_database(db_file: str, olds: list[str], new: str) -> int:
    """Move every old-root path in every TEXT value of every table onto
    `new`. Returns how many values changed."""
    con = sqlite3.connect(_long(db_file))
    changed = 0
    try:
        tables = [r[0] for r in con.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' "
            "AND sql NOT LIKE 'CREATE VIRTUAL%'")]
        probes = sorted({form.lower() for old in olds for form, _ in paths._forms(old)}, key=len)
        for table in tables:
            q = table.replace('"', '""')
            cols = [r[1] for r in con.execute(f'PRAGMA table_info("{q}")')]
            for col in cols:
                c = col.replace('"', '""')
                where = " OR ".join([f'instr(lower("{c}"), ?) > 0'] * len(probes))
                rows = con.execute(
                    f'SELECT DISTINCT "{c}" FROM "{q}" WHERE typeof("{c}") = \'text\' AND ({where})', probes
                ).fetchall()
                for (value,) in rows:
                    moved = value
                    for old in olds:
                        moved = paths.rewrite_prefix(moved, old, new)
                    if moved != value:
                        cur = con.execute(f'UPDATE "{q}" SET "{c}" = ? WHERE "{c}" = ?', (moved, value))
                        changed += cur.rowcount
        con.commit()
    finally:
        con.close()
    return changed


def _restamp(value, stamps: dict):
    """Editor stamps [size, mtime_ns] equal to a source file's, swapped for
    the copy's (only differ where the target keeps coarser times: exFAT)."""
    if isinstance(value, list):
        if len(value) == 2 and all(isinstance(v, int) and not isinstance(v, bool) for v in value):
            hit = stamps.get((value[0], value[1]))
            if hit is not None:
                return [hit[0], hit[1]]
        return [_restamp(v, stamps) for v in value]
    if isinstance(value, dict):
        return {k: _restamp(v, stamps) for k, v in value.items()}
    return value


def _rewrite_text_file(path: str, olds: list[str], new: str, stamps: dict) -> bool:
    """Rewrite one JSON / .concat / YAML copy. True when it changed. Raises
    MoveStopped when a JSON file no longer parses after the rewrite."""
    try:
        raw = open(_long(path), "rb").read()
        text = raw.decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    moved = text
    for old in olds:
        moved = paths.rewrite_prefix(moved, old, new)
    is_json = path.lower().endswith((".json", ".concat"))
    if stamps and is_json:
        try:
            parsed = json.loads(moved)
            restamped = _restamp(parsed, stamps)
            if restamped != parsed:
                moved = json.dumps(restamped, indent=1)
        except ValueError:
            pass
    if moved == text:
        return False
    if is_json:
        try:
            json.loads(text)
            was_json = True
        except ValueError:
            was_json = False
        if was_json:
            try:
                json.loads(moved)
            except ValueError as e:
                raise MoveStopped("copy_error", f"{os.path.basename(path)} broke when its paths were updated") from e
    st = os.stat(_long(path))
    tmp = path + ".ckmove"
    with open(_long(tmp), "wb") as f:
        f.write(moved.encode("utf-8"))
    os.replace(_long(tmp), _long(path))
    os.utime(_long(path), ns=(st.st_atime_ns, st.st_mtime_ns))
    return True


def _make_link(entry: dict, dst: str, source: Path, target: Path) -> bool:
    """Re-make a symbolic link in the copy. Relative links keep their text,
    absolute ones into the data folder point at the new root, ones leading
    outside keep pointing where they did. False when it can't be made."""
    link = entry["target"]
    if os.path.isabs(link):
        for old in paths.root_aliases(source):
            moved = paths.rewrite_prefix(link, old, str(target))
            if moved != link:
                link = moved
                break
    try:
        os.makedirs(os.path.dirname(_long(dst)), exist_ok=True)
        if os.path.lexists(dst):
            os.unlink(dst)
        is_dir = os.path.isdir(entry["src"])
        os.symlink(link, dst, target_is_directory=is_dir)
        return True
    except (OSError, NotImplementedError):
        return False


def _make_junction(entry: dict, dst: str) -> bool:  # pragma: no cover - Windows only
    try:
        import _winapi

        os.makedirs(os.path.dirname(dst), exist_ok=True)
        _winapi.CreateJunction(entry["target"].replace("\\\\?\\", ""), dst)
        return True
    except Exception:
        return False


def run_move(source, target, *, home=None, settings=None, emit=None, extras=None, waits=None,
             pointer=None) -> dict:
    """Copy the data folder `source` to `target`, check it and switch.

    Returns {"result": "switched", "clips": n, ...}. Raises MoveStopped when
    it stopped before the switch (cancelled or a copy error): then nothing
    the app reads has changed. The old folder is never modified."""
    source, target = Path(os.path.abspath(str(source))), Path(os.path.abspath(str(target)))
    home = paths.storage_home() if home is None else Path(home)
    if home is None:
        raise MoveStopped("unavailable")
    emit = emit or (lambda _e: None)
    cancel = Path(home) / CANCEL_NAME
    try:
        cancel.unlink()
    except OSError:
        pass
    pointer = paths.read_pointer(home) if pointer is None else pointer
    extras = extras_for(source, home, pointer) if extras is None else extras
    default = paths.default_data_dir()
    to_default = same_folder(target, default)

    from core import apptemp

    if apptemp.others_running(source):
        raise MoveStopped("in_use_elsewhere")

    marker = paths.read_marker(source) or {}
    data_id = marker.get("data_id") or (pointer or {}).get("data_id") or str(uuid.uuid4())
    generation = paths.marker_generation(marker) + 1

    journal = read_journal(home)
    resuming = journal is not None and same_folder(journal.get("target", ""), target) and \
        same_folder(journal.get("source", ""), source)
    if not resuming:
        journal = {"version": 1, "source": str(source), "target": str(target), "data_id": data_id,
                   "generation": generation, "started": _now(), "extras": [[str(p), r] for p, r in extras]}
    journal["state"] = "copying"
    journal.pop("reason", None)
    _write_journal(home, journal)

    try:
        result = _move(source, target, home, settings, emit, extras, cancel, journal, data_id, generation,
                       pointer, to_default, waits)
    except MoveStopped as stop:
        journal["state"] = "stopped"
        journal["reason"] = stop.reason
        journal["detail"] = stop.detail
        _write_journal(home, journal)
        emit({"result": "stopped", "reason": stop.reason, "detail": stop.detail,
              "percent": journal.get("percent", 0)})
        raise
    emit({"result": "switched", **result})
    return result


def _move(source, target, home, settings, emit, extras, cancel, journal, data_id, generation, pointer,
          to_default, waits) -> dict:
    # measure
    emit({"phase": "measure"})
    entries = [(source, "", e) for e in _walk(source)]
    for folder, rel in extras:
        entries += [(folder, rel, e) for e in _walk(folder, skip_top=set(), rel_prefix=rel + "/")]
    files = [(root, e) for root, _rel, e in entries if e["kind"] == "file"]
    total = sum(e["size"] for _r, e in files)
    prog = _Progress(emit, total)
    loose = _fat_like(target)

    target.mkdir(parents=True, exist_ok=True)
    written_log = target / WRITTEN_NAME
    written = _read_written(written_log)

    # A resumed move: the mover's own copies of files the source no longer
    # has (deleted in between from the old folder's app) go, so no ghost
    # files reach the new library. Never the source.
    present = {e["rel"] for _r, _x, e in entries}
    for rel in sorted(written - present):
        dst = target / rel
        try:
            if dst.is_file() and not dst.is_symlink():
                dst.unlink()
        except OSError:
            pass

    def note_written(rel):
        if rel not in written:
            written.add(rel)
            with open(written_log, "a", encoding="utf-8") as f:
                f.write(json.dumps(rel) + "\n")

    # copy
    sqlite_files, links_made, not_moved, copied_instead = [], {}, [], []
    stamps = {}
    for root, e in files:
        rel = e["rel"]
        dst = str(target / rel)
        if e["size"] >= 16 and _is_sqlite(e["src"]):
            sqlite_files.append((root, e))
            continue
        if to_default and rel.lower().startswith("logs/") and os.path.exists(dst) and rel not in written:
            prog.done += e["size"]
            continue  # the app's own log beside it wins; never overwritten
        if cancel.exists():
            raise MoveStopped("cancelled")
        if _same_file(e, dst, loose):
            prog.done += e["size"]
            if e["link_key"] is not None:
                links_made.setdefault(e["link_key"], dst)
        else:
            key = e["link_key"]
            note_written(rel)
            if key is not None and key in links_made and not loose:
                try:
                    if os.path.lexists(dst):
                        os.unlink(dst)
                    os.makedirs(os.path.dirname(dst), exist_ok=True)
                    os.link(links_made[key], dst)
                    prog.done += e["size"]
                    continue
                except OSError:
                    pass
            _retry(lambda e=e, dst=dst, rel=rel: _copy_file(e["src"], dst, prog, cancel, rel), rel, target, waits)
            if key is not None:
                links_made.setdefault(key, dst)
        try:
            st = os.stat(_long(dst))
            if st.st_mtime_ns != e["mtime_ns"] or st.st_size != e["size"]:
                stamps[(e["size"], e["mtime_ns"])] = (st.st_size, st.st_mtime_ns)
        except OSError:
            pass
        done = int(100 * prog.done / prog.total)
        if done != journal.get("percent"):
            journal["percent"] = done
        prog.step("copy", rel)
    for root, _rel, e in entries:
        if e["kind"] == "link":
            dst = str(target / e["rel"])
            note_written(e["rel"])
            if not _make_link(e, dst, source, target):
                real = os.path.realpath(e["src"])
                if os.path.isfile(real) and (is_inside(real, source) or is_inside(real, root)):
                    shutil.copy2(real, dst)
                    copied_instead.append(e["rel"])
                else:
                    not_moved.append(e["rel"])
        elif e["kind"] == "junction":
            dst = str(target / e["rel"])
            if not _make_junction(e, dst):
                not_moved.append(e["rel"])
            else:
                note_written(e["rel"])
        elif e["kind"] == "dir":
            os.makedirs(_long(target / e["rel"]), exist_ok=True)
    _write_journal(home, journal)

    # database: always again on a resume, so a library used from the old
    # folder in between is copied as it is now
    emit({"phase": "database"})
    olds = []
    for alias in paths.root_aliases(source):
        olds.append(alias)
    for p, _r in extras:
        olds += paths.root_aliases(p)
    for root, e in sqlite_files:
        if cancel.exists():
            raise MoveStopped("cancelled")
        dst = str(target / e["rel"])
        note_written(e["rel"])
        _retry(lambda e=e, dst=dst: _sqlite_backup(e["src"], dst), e["rel"], target, waits)
        prog.done += e["size"]
        # each extra's paths go to its own place in the target
        rewrite_database(dst, paths.root_aliases(source), str(target))
        for folder, rel in extras:
            rewrite_database(dst, paths.root_aliases(folder), str(target / rel))
    prog.step("database", force=True)

    # paths (in the copy only), each file checked against its source first
    emit({"phase": "paths"})
    rewritten = set()
    for root, e in files:
        rel = e["rel"]
        if not rel.lower().endswith(REWRITE_SUFFIXES) or e["size"] > REWRITE_MAX:
            continue
        if any(rel == s["rel"] for _r, s in sqlite_files):
            continue
        dst = str(target / rel)
        if to_default and rel.lower().startswith("logs/") and rel not in written:
            continue
        if not os.path.isfile(dst):
            continue
        if _sha(e["src"], e["size"]) != _sha(dst):
            raise MoveStopped("verify_failed", rel)
        changed = _rewrite_text_file(dst, paths.root_aliases(source), str(target), stamps)
        for folder, xrel in extras:
            changed = _rewrite_text_file(dst, paths.root_aliases(folder), str(target / xrel), {}) or changed
        if changed:
            rewritten.add(rel)
    if copied_instead:
        _mark_index_copies(target, copied_instead)
    # settings.yaml: the live file waits; only its rewritten copy is written
    settings_after = None
    if settings is not None and Path(settings).is_file():
        text = Path(settings).read_bytes().decode("utf-8", errors="surrogateescape")
        moved = text
        for old in paths.root_aliases(source):
            moved = paths.rewrite_prefix(moved, old, str(target))
        for folder, xrel in extras:
            for old in paths.root_aliases(folder):
                moved = paths.rewrite_prefix(moved, old, str(target / xrel))
        after = Path(str(settings) + SETTINGS_AFTER)
        if moved != text:
            after.write_bytes(moved.encode("utf-8", errors="surrogateescape"))
            settings_after = str(after)
        else:
            try:
                after.unlink()
            except OSError:
                pass

    # verify
    emit({"phase": "verify"})
    manifest = []
    for root, e in files:
        rel = e["rel"]
        if to_default and rel.lower().startswith("logs/") and rel not in written:
            continue
        if cancel.exists():
            raise MoveStopped("cancelled")
        dst = str(target / rel)
        is_db = any(rel == s["rel"] for _r, s in sqlite_files)
        try:
            st = os.stat(_long(e["src"]))
        except OSError:
            continue  # gone from the source since measure: nothing to keep track of
        entry = {"src": e["src"], "rel": rel, "size": st.st_size, "mtime_ns": st.st_mtime_ns}
        if is_db:
            entry["sides"] = _side_stamps(e["src"])
        if st.st_size <= HASH_ALL_UNDER:
            entry["sha256"] = _sha(e["src"], st.st_size)
        if not is_db and rel not in rewritten:
            try:
                dst_size = os.stat(_long(dst)).st_size
            except OSError:
                raise MoveStopped("verify_failed", rel) from None
            if dst_size != st.st_size:
                raise MoveStopped("verify_failed", rel)
            src_hash = entry.get("sha256") or _sha(e["src"], st.st_size)
            if _sha(dst, dst_size) != src_hash:
                raise MoveStopped("verify_failed", rel)
        manifest.append(entry)
    src_clips = _count_clips(source / "state.db")
    dst_clips = _count_clips(target / "state.db")
    if src_clips != dst_clips:
        raise MoveStopped("verify_failed", f"state.db has {dst_clips} clips, not {src_clips}")
    new_marker = {"data_id": data_id, "created": (paths.read_marker(source) or {}).get("created") or _now(),
                  "app_version": (paths.read_marker(source) or {}).get("app_version", ""),
                  "generation": generation, "moved_from": str(source), "moved_at": _now()}
    paths.write_json_atomic(target / paths.MARKER_NAME, new_marker)
    paths.write_json_atomic(target / MANIFEST_NAME, {
        "version": 1, "source": str(source), "target": str(target), "data_id": data_id,
        "generation": generation, "files": manifest, "not_moved": not_moved, "verified": _now(),
    })

    # switch: the pointer is the last write
    if cancel.exists():
        raise MoveStopped("cancelled")
    emit({"phase": "switch"})
    previous = list(dict.fromkeys(olds + list((pointer or {}).get("previous") or [])))
    previous = [p for p in previous if not same_folder(p, target)]
    pointer_file = Path(home) / paths.POINTER_NAME
    before = Path(home) / POINTER_BEFORE
    if pointer_file.exists():
        shutil.copyfile(pointer_file, before)
    else:
        paths.write_json_atomic(before, {"none": True})
    new_pointer = {"version": 1, "path": str(target), "data_id": data_id, "generation": generation,
                   "volume_serial": volume_serial(str(target)), "previous": previous,
                   "aliases": paths.root_aliases(target), "moved_at": _now()}
    paths.write_json_atomic(pointer_file, new_pointer)
    journal["state"] = "switched"
    journal["percent"] = 100
    journal["clips"] = dst_clips
    journal["settings"] = str(settings) if settings else None
    journal["settings_after"] = settings_after
    journal["bytes"] = total
    journal["not_moved"] = not_moved
    _write_journal(home, journal)
    apply_settings(home)
    return {"clips": dst_clips, "bytes": total, "target": str(target), "not_moved": not_moved}


def _side_stamps(db: str) -> dict:
    """[size, mtime_ns] of a database's -wal and -shm files, the ones there."""
    out = {}
    for side in ("-wal", "-shm"):
        try:
            st = os.stat(_long(db + side))
            out[side] = [st.st_size, st.st_mtime_ns]
        except OSError:
            continue
    return out


def _read_written(log: Path) -> set[str]:
    out = set()
    try:
        for line in log.read_text(encoding="utf-8").splitlines():
            try:
                out.add(json.loads(line))
            except ValueError:
                continue
    except OSError:
        pass
    return out


def _count_clips(db: Path) -> int | None:
    if not db.is_file():
        return None
    try:
        with _ReadOnly(db) as con:
            return int(con.execute("SELECT COUNT(*) FROM clips").fetchone()[0])
    except (sqlite3.Error, OSError):
        return None


def _mark_index_copies(target: Path, rels: list[str]) -> None:
    """plugin-models/index.json says "copy" for a model file that had to be
    copied because the target can't hold links (exFAT, no Developer Mode)."""
    index = target / "plugin-models" / "index.json"
    data = paths.read_json(index)
    if not data or not isinstance(data.get("files"), dict):
        return
    wanted = {os.path.normcase(str(target / r)) for r in rels}
    changed = False
    for item in data["files"].values():
        if isinstance(item, dict) and os.path.normcase(str(item.get("path", ""))) in wanted:
            item["link"] = "copy"
            changed = True
    if changed:
        paths.write_json_atomic(index, data)


# ---------------------------------------------------------------------------
# After the switch
# ---------------------------------------------------------------------------

def apply_settings(home) -> bool:
    """Put settings.yaml.after-move in place once the pointer is written,
    keeping the old file as settings.yaml.before-move. Runs right after the
    switch and again at the next start when a crash came in between. True
    when it applied something now."""
    journal = read_journal(home)
    if not journal or journal.get("state") != "switched":
        return False
    after, settings = journal.get("settings_after"), journal.get("settings")
    applied = False
    if after and settings and Path(after).is_file():
        shutil.copyfile(settings, settings + SETTINGS_BEFORE)
        os.replace(after, settings)
        applied = True
    journal["state"] = "settings_applied"
    _write_journal(home, journal)
    return applied


def finish_pending(home) -> None:
    """At any start: a move that switched but never applied settings.yaml
    (crash in between) gets it applied now."""
    if home is None:
        return
    try:
        apply_settings(home)
    except OSError:
        pass


def mark_done(home) -> bool:
    journal = read_journal(home)
    if not journal or journal.get("state") not in ("switched", "settings_applied"):
        return False
    journal["state"] = "done"
    _write_journal(home, journal)
    try:
        (Path(home) / POINTER_BEFORE).unlink()
    except OSError:
        pass
    return True


def undo_switch(home) -> bool:
    """The app couldn't start from the new folder: put the previous pointer
    and settings.yaml back. The copy stays, for Carry on or Remove the
    partial copy; nothing in it is deleted."""
    home = Path(home)
    journal = read_journal(home)
    if not journal or journal.get("state") not in ("switched", "settings_applied"):
        return False
    before = home / POINTER_BEFORE
    pointer = home / paths.POINTER_NAME
    saved = paths.read_json(before)
    if saved is not None and not saved.get("none"):
        os.replace(before, pointer)
    else:
        try:
            pointer.unlink()
        except OSError:
            pass
        try:
            before.unlink()
        except OSError:
            pass
    settings = journal.get("settings")
    if journal.get("state") == "settings_applied" and settings and Path(settings + SETTINGS_BEFORE).is_file():
        os.replace(settings + SETTINGS_BEFORE, settings)
    journal["state"] = "start_failed"
    _write_journal(home, journal)
    return True


def remove_old(home, emit=None) -> dict:
    """Delete the old copy after a finished move: only files the manifest
    lists as copied and verified, and only while their size, time and (up to
    64 MB) SHA-256 still match what was verified. Never through a link, never
    the home's own files or <home>/data/logs. Returns {freed_bytes, removed,
    kept: [rel...]}."""
    home = Path(home)
    journal = read_journal(home)
    if not journal or journal.get("state") != "done":
        raise MoveStopped("not_ready")
    target = Path(journal["target"])
    manifest = paths.read_json(target / MANIFEST_NAME)
    if not manifest:
        raise MoveStopped("not_ready", "the move's list of files is missing")
    source = Path(journal["source"])
    protected = [home / "data" / "logs", home / paths.POINTER_NAME, home / paths.JOURNAL_NAME]
    freed, removed, kept = 0, 0, []
    roots = {str(source)} | {p for p, _r in journal.get("extras") or []}
    for entry in manifest.get("files") or []:
        src = entry.get("src")
        if not src or not any(is_inside(src, r) for r in roots):
            continue
        if any(same_folder(src, p) or is_inside(src, p) for p in protected):
            continue
        if any(same_folder(src, r) or is_inside(src, r) for r in (target,)):
            continue
        try:
            st = os.lstat(_long(src))
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode) or _through_link(src, roots):
            continue
        sides = entry.get("sides")
        if st.st_size != entry.get("size") or st.st_mtime_ns != entry.get("mtime_ns") or \
                ("sha256" in entry and _sha(src, st.st_size) != entry["sha256"]) or \
                (sides is not None and _side_stamps(src) != sides):
            kept.append(entry.get("rel") or os.path.basename(src))
            continue
        try:
            os.unlink(_long(src))
            freed += st.st_size
            removed += 1
        except OSError:
            kept.append(entry.get("rel") or os.path.basename(src))
            continue
        for side in (sides or {}):
            try:
                freed += os.stat(_long(src + side)).st_size
                os.unlink(_long(src + side))
            except OSError:
                pass
        if emit:
            emit({"phase": "remove", "removed": removed, "freed_bytes": freed})
    for r in roots:
        _remove_empty_dirs(Path(r), keep=[home / "data" / "logs"])
    for name in (MANIFEST_NAME, WRITTEN_NAME):
        try:
            (target / name).unlink()
        except OSError:
            pass
    try:
        journal_path(home).unlink()
    except OSError:
        pass
    return {"freed_bytes": freed, "removed": removed, "kept": kept}


def _through_link(path: str, roots) -> bool:
    """True when any folder between a root and `path` is a link or junction."""
    p = Path(path).parent
    for _ in range(256):
        if any(same_folder(p, r) for r in roots):
            return False
        if os.path.islink(p) or _is_junction(str(p)):
            return True
        if p.parent == p:
            return False
        p = p.parent
    return True


def _remove_empty_dirs(root: Path, keep=()) -> None:
    if not root.is_dir() or os.path.islink(root) or _is_junction(str(root)):
        return
    for folder, dirs, _files in os.walk(root, topdown=False, followlinks=False):
        if any(same_folder(folder, k) or is_inside(folder, k) or is_inside(k, folder) for k in keep):
            continue
        if os.path.islink(folder) or _is_junction(folder):
            continue
        try:
            os.rmdir(folder)
        except OSError:
            pass


def forget_partial(home) -> dict:
    """Remove a stopped or failed move's partial copy: only files the mover
    wrote (its written list), then its own lists and the journal. Never the
    source, never anything the person put in the target."""
    home = Path(home)
    journal = read_journal(home)
    if not journal or journal.get("state") not in ("copying", "stopped", "start_failed", "failed"):
        raise MoveStopped("not_ready")
    target = Path(journal["target"])
    pointer = paths.read_pointer(home)
    if pointer is not None and same_folder(pointer["path"], target):
        raise MoveStopped("not_ready", "Clips Kitty is using that folder")
    removed = 0
    for rel in _read_written(target / WRITTEN_NAME):
        dst = target / rel
        try:
            if os.path.islink(dst) or dst.is_file():
                os.unlink(dst)
                removed += 1
            elif _is_junction(str(dst)):
                os.rmdir(dst)
        except OSError:
            pass
    for name in (MANIFEST_NAME, WRITTEN_NAME, paths.MARKER_NAME):
        try:
            (target / name).unlink()
        except OSError:
            pass
    _remove_empty_dirs(target)
    settings = journal.get("settings_after")
    if settings:
        try:
            Path(settings).unlink()
        except OSError:
            pass
    try:
        journal_path(home).unlink()
    except OSError:
        pass
    return {"removed": removed}


def use_existing(home, folder, *, current_data_dir) -> dict:
    """Switch to a library already in `folder` (a reinstall, or a library
    from another PC). Copies nothing; only the pointer changes. An older copy
    of the live library is never accepted."""
    home = Path(home)
    info = library_info(folder)
    if info is None:
        raise MoveStopped("not_library")
    live = paths.read_marker(current_data_dir) or {}
    pointer = paths.read_pointer(home)
    live_id = live.get("data_id") or (pointer or {}).get("data_id")
    live_gen = max(paths.marker_generation(live), int((pointer or {}).get("generation") or 0))
    if live_id and info["data_id"] == live_id and info["generation"] < live_gen:
        raise MoveStopped("older_copy")
    previous = paths.root_aliases(current_data_dir) + list((pointer or {}).get("previous") or [])
    previous = [p for p in dict.fromkeys(previous) if not same_folder(p, folder)]
    new_pointer = {"version": 1, "path": str(Path(os.path.abspath(str(folder)))), "data_id": info["data_id"],
                   "generation": info["generation"], "volume_serial": volume_serial(str(folder)),
                   "previous": previous, "aliases": paths.root_aliases(folder), "moved_at": _now()}
    paths.write_json_atomic(home / paths.POINTER_NAME, new_pointer)
    return {"path": new_pointer["path"], "clips": info["clips"]}


# ---------------------------------------------------------------------------
# The command (main.py move-storage)
# ---------------------------------------------------------------------------

def cli(argv: list[str]) -> int:
    """`move-storage --to FOLDER [--settings FILE] [--source FOLDER]`, and the
    one-word steps `--undo-switch`, `--mark-done`. Progress is one JSON object
    a line on stdout. Exit 0 when switched (or the step worked), 2 when it
    stopped, 1 on a usage error."""
    import argparse

    p = argparse.ArgumentParser(prog="move-storage")
    p.add_argument("--to")
    p.add_argument("--source")
    p.add_argument("--settings")
    p.add_argument("--undo-switch", action="store_true")
    p.add_argument("--mark-done", action="store_true")
    a = p.parse_args(argv)
    home = paths.storage_home()
    if home is None:
        print(json.dumps({"result": "stopped", "reason": "unavailable"}), flush=True)
        return 1

    def emit(event):
        print(json.dumps(event), flush=True)

    if a.undo_switch:
        return 0 if undo_switch(home) else 2
    if a.mark_done:
        return 0 if mark_done(home) else 2
    if not a.to:
        p.error("--to is required")
    source = Path(a.source) if a.source else _current_source(home)
    # Checked again here, not only by the engine before it stopped: the
    # mover acts on nothing the checks would refuse, whoever started it.
    answer = check_target(a.to, data_dir=source, home=home, install_dirs=install_dirs(), estimate=False)
    if answer["kind"] != "fine":
        emit({"result": "stopped", "reason": "refused", "detail": answer.get("reason") or answer["kind"]})
        return 2
    try:
        run_move(source, answer["final"], home=home, settings=a.settings, emit=emit)
    except MoveStopped:
        return 2
    except Exception as e:  # a bug: the pointer was not written, say what happened
        journal = read_journal(home) or {}
        if journal.get("state") == "copying":
            journal["state"] = "stopped"
            journal["reason"] = "copy_error"
            journal["detail"] = str(e)
            _write_journal(home, journal)
        emit({"result": "stopped", "reason": "copy_error", "detail": str(e)})
        return 2
    return 0


def _current_source(home) -> Path:
    pointer = paths.read_pointer(home)
    if pointer is not None:
        return Path(pointer["path"])
    return paths.default_data_dir()


if __name__ == "__main__":  # pragma: no cover
    sys.exit(cli(sys.argv[1:]))
