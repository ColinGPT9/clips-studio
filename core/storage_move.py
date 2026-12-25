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
is written, in <target>/.clips-kitty-move-written.jsonl). A file of a kept
older copy that a move back replaces is set aside first and put back then.
Neither deletes what may be the last copy: a file the library in use reaches
stays, and a copied file whose original is gone (or the whole folder it was
in) is kept beside the library (KEPT_NAME).

Clips Kitty Editor's own large files (its models, voices and sounds, in
%LOCALAPPDATA%\\com.clipskitty.editor) move too, into <new>\\editor-data, and
back again with a move into the default folder (_place).
"""

from __future__ import annotations

import contextlib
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
from urllib.parse import quote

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
# Files of an older copy that this move replaced, until the move is done.
ASIDE_NAME = ".clips-kitty-move-aside"
# What Carry on and Remove the partial copy keep, in a folder people can open.
KEPT_NAME = "Saved from a stopped move"
OWN_FILES = {MANIFEST_NAME, WRITTEN_NAME, ASIDE_NAME, paths.MARKER_NAME}

# Top-level folders that are rebuilt, never copied (core/apptemp.py).
SKIP_TOP = {"tmp", "cache"}
# Never copied anywhere: a stale editor lock would make a project look held,
# and SQLite's side files are folded in by the backup API.
SKIP_NAMES = {"concat.lock"}
SKIP_SUFFIXES = ("-wal", "-shm", "-journal")
# Pictures the editor draws again by itself (its fork's PATCHES.md, section 24).
SKIP_FOLDERS = {f"{paths.EDITOR_DATA}/caption-previews"}

# Journal states of a move that stopped before it finished: its partial copy
# is offered for Carry on and Remove the partial copy.
PARTIAL_STATES = ("copying", "stopped", "start_failed", "failed")
LOCK_NAME = "storage-move.lock"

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


def _plain(path: str) -> str:
    """A path without Windows' \\\\?\\ prefix, which the comparisons here and
    SQLite's own file names don't understand."""
    if path.startswith("\\\\?\\UNC\\"):
        return "\\\\" + path[8:]
    return path[4:] if path.startswith("\\\\?\\") else path


def _long(path) -> str:
    """An extended-length path on Windows, so deep editor projects copy."""
    text = os.path.abspath(str(path))
    if os.name == "nt" and not text.startswith("\\\\?\\") and len(text) > 240:
        return "\\\\?\\" + text
    return text


def _isfile(path) -> bool:
    """os.path.isfile, also for a path Windows' plain calls can't reach."""
    return os.path.isfile(_long(path))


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


def switched_to(home, journal: dict | None) -> bool:
    """Whether storage.json already names this move's copy: the switch
    happened, whatever the journal had time to say."""
    pointer = paths.read_pointer(Path(home)) if journal else None
    if pointer is None or not same_folder(pointer["path"], journal.get("target") or ""):
        return False
    return pointer.get("data_id") == journal.get("data_id") and \
        pointer["generation"] == int(journal.get("generation") or -1)


def _settled_journal(home) -> dict | None:
    """The journal, after putting right one that stopped between the pointer
    and the journal's own "switched" (a kill, antivirus holding the file)."""
    journal = read_journal(home)
    if journal and journal.get("state") in ("copying", "stopped") and switched_to(home, journal):
        journal["state"] = "switched"
        for key in ("reason", "detail"):
            journal.pop(key, None)
        _write_journal(home, journal)
    return journal


def _partial_journal(home) -> dict | None:
    """The journal of a move that stopped part way, or None. Not one whose
    target the app runs from (_target_in_use): that is no partial copy any
    more."""
    journal = read_journal(home) if home is not None else None
    if journal is None or journal.get("state") not in PARTIAL_STATES or _target_in_use(home, journal):
        return None
    return journal


def _target_in_use(home, journal: dict) -> bool:
    """Whether a stopped move's target became a library people work in: its
    drive went away during a move back and the app was started from the
    default folder. Carrying on would copy over it, and removing the partial
    copy would take files from it."""
    target = journal.get("target") or ""
    pointer = paths.read_pointer(home)
    if pointer is not None and same_folder(pointer["path"], target):
        return not switched_to(home, journal)
    if "target_id" not in journal:
        return False
    found = (paths.read_marker(target) or {}).get("data_id")
    return bool(found) and found not in (journal.get("data_id"), journal["target_id"])


def drop_abandoned(home) -> bool:
    """Forget a stopped move whose target is a library of its own now. No
    file is touched. Without this, the folder it came from could not be
    picked again, and nothing could be moved."""
    journal = read_journal(home) if home is not None else None
    if journal is None or journal.get("state") not in PARTIAL_STATES or not _target_in_use(home, journal):
        return False
    if journal.get("settings_after"):
        with contextlib.suppress(OSError):
            Path(journal["settings_after"]).unlink()
    with contextlib.suppress(OSError):
        journal_path(home).unlink()
    return True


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
    database with a -wal (or a hot -journal, which an immutable open would
    ignore) is read from a private copy; one without is opened immutable,
    which writes nothing at all.

    The private copy goes to `scratch` (the mover passes the target, so a
    nearly full C: is never needed), else the system temp folder."""

    def __init__(self, db, scratch=None):
        self.db = Path(db)
        self.scratch = scratch
        self.tmp = None

    def _private_dir(self) -> Path:
        import tempfile

        last = None
        for where in ([self.scratch] if self.scratch else []) + [None]:
            try:
                return Path(tempfile.mkdtemp(prefix="ckmove-db-", dir=where))
            except OSError as e:
                last = e
        raise last or OSError("no scratch folder")

    def __enter__(self) -> sqlite3.Connection:
        sides = [s for s in ("-wal", "-journal")
                 if _isfile(f"{self.db}{s}") and os.path.getsize(_long(f"{self.db}{s}")) > 0]
        if sides:
            self.tmp = self._private_dir()
            copy = self.tmp / self.db.name
            try:
                shutil.copyfile(_long(self.db), _long(copy))
                for side in sides:
                    shutil.copyfile(_long(f"{self.db}{side}"), _long(f"{copy}{side}"))
            except OSError:
                shutil.rmtree(self.tmp, ignore_errors=True)
                self.tmp = None
                raise
            self.con = sqlite3.connect(_long(copy))
        else:
            name = _long(self.db)
            uri = f"file:{quote(name)}" if name.startswith("\\\\?\\") else Path(os.path.abspath(self.db)).as_uri()
            self.con = sqlite3.connect(f"{uri}?mode=ro&immutable=1", uri=True)
        return self.con

    def __exit__(self, *exc) -> None:
        self.con.close()
        if self.tmp is not None:
            shutil.rmtree(self.tmp, ignore_errors=True)


def library_info(folder, scratch=None) -> dict | None:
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
            with _ReadOnly(db, scratch) as con:
                clips = int(con.execute("SELECT COUNT(*) FROM clips").fetchone()[0])
        except (sqlite3.Error, OSError):
            return None
    return {"data_id": marker.get("data_id"), "created": marker.get("created"),
            "generation": paths.marker_generation(marker), "clips": clips}


def folder_bytes(root, skip_top=SKIP_TOP) -> int:
    return folder_stats(root, skip_top=skip_top)["bytes"]


def folder_stats(root, skip_top=SKIP_TOP, compare_to=None) -> dict:
    """{bytes, files} of what a move copies from `root`, and {copy_bytes,
    copy_files}: the part that still has to be copied when `compare_to`
    already holds some of it unchanged (a stopped move's partial copy, or a
    move back into the default folder over the old copy it kept). Without
    `compare_to` the copy figures are the whole."""
    out = {"bytes": 0, "files": 0, "copy_bytes": 0, "copy_files": 0}
    there = Path(compare_to) if compare_to is not None and Path(compare_to).is_dir() else None
    loose = _fat_like(there) if there is not None else False
    for f in _walk(Path(root), skip_top):
        if f["kind"] != "file":
            continue
        out["bytes"] += f["size"]
        out["files"] += 1
        if there is not None and _same_file(f, str(there / f["rel"]), loose):
            continue
        out["copy_bytes"] += f["size"]
        out["copy_files"] += 1
    return out


def move_stats(source, home, target=None, compare: bool = True) -> dict:
    """folder_stats of everything a move of `source` takes along, also what
    lies outside it (the editor's own files, extras_for): what the card and
    the room check count. Raises MoveStopped("unreadable") like the move."""
    source = Path(source)
    out = {"bytes": 0, "files": 0, "copy_bytes": 0, "copy_files": 0}
    there = compare and target is not None and Path(target).is_dir()
    loose = _fat_like(Path(target)) if there else False
    pointer = paths.read_pointer(home) if home is not None else None
    extras = _extras_moving(extras_for(source, home, pointer), target, home)
    for _root, _rel, f in _entries(source, extras):
        if f["kind"] != "file":
            continue
        out["bytes"] += f["size"]
        out["files"] += 1
        if there and _same_file(f, str(_place(target, f["rel"], home)), loose):
            continue
        out["copy_bytes"] += f["size"]
        out["copy_files"] += 1
    return out


def install_dirs() -> tuple[str, ...]:
    """The installed app's own folders, never a target: resources\\backend,
    resources and the install folder itself (<install>\\resources\\backend\\
    api.exe). The installer lets people pick the install folder, and an
    update or an uninstall empties all of it."""
    if getattr(sys, "frozen", False):
        exe = Path(sys.executable).resolve()
        return tuple(str(p) for p in (exe.parent, exe.parent.parent, exe.parents[2]))
    return ()


def check_target(picked, *, data_dir, home=None, source_bytes: int | None = None,
                 install_dirs: tuple = (), env=None, resume: bool = False, estimate: bool = True) -> dict:
    """Whether `picked` can take the library, as {"kind": ...}:

    * "fine": {final, bytes, need_bytes, free_bytes, removable, default}
    * "library": a valid library is already there (use it, copy nothing)
    * "older_copy": an older copy of THIS library (only a move back may copy
      over it, and only into the default folder)
    * "refused": {reason, ...}, reason one of same, nested, install, windows,
      appdata, home, cloud, network, fat32, not_writable, no_space, not_empty,
      unreadable (a folder of the library itself: `detail` names it)

    Checked on the FINAL path: an empty picked folder is used as it is; a
    drive root or a folder with other files in it gets a "Clips Kitty" folder
    inside."""
    env = os.environ if env is None else env
    home = paths.storage_home() if home is None else Path(home)
    default = paths.default_data_dir()
    picked = Path(os.path.abspath(_plain(str(picked))))
    is_default = same_folder(picked, default)

    def refused(reason, **extra):
        return {"kind": "refused", "reason": reason, "final": str(final), **extra}

    final = picked
    # A stopped move's own target (Carry on): used exactly as it is. Its
    # partial copy has files and maybe the mover's marker, which would
    # otherwise send the copy into a "Clips Kitty" folder inside it, or call
    # it the library itself.
    partial = _partial_journal(home)
    carry_on = partial is not None and same_folder(partial.get("target", ""), picked) and \
        same_folder(partial.get("source", ""), data_dir)
    if partial is not None and not carry_on:
        # The library it was copying, while an older copy of it is in use:
        # that one can always be used again.
        for folder in (picked, picked / "Clips Kitty"):
            if same_folder(folder, partial.get("source", "")) and not same_folder(folder, data_dir):
                info = library_info(folder)
                if info is not None:
                    return _library_answer(folder, info, data_dir)
        # Starting elsewhere would leave that partial copy where the app can
        # no longer offer to remove it.
        return refused("partial_left", partial=str(partial.get("target", "")))
    # Who is in it decides the final folder.
    if not is_default and not carry_on and picked.is_dir():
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

    # Where it is: checked on the path as picked and on where it really
    # leads (a link or junction), against the data folder as named and as
    # it really is.
    real_final = os.path.realpath(str(final))
    data_forms = {str(data_dir), os.path.realpath(str(data_dir))}
    # Folders outside it that move along (the editor's own), which a link can
    # put anywhere: a copy inside one would be copied into itself.
    along = {form for folder, _rel in extras_for(Path(data_dir), home, paths.read_pointer(home) if home else None)
             for form in (str(folder), os.path.realpath(str(folder)))}

    def under(candidate, base) -> bool:
        return bool(base) and (same_folder(candidate, base) or is_inside(candidate, base))

    for candidate in {str(final), real_final}:
        for data in data_forms:
            if same_folder(candidate, data):
                return refused("same")
            if is_inside(candidate, data) or is_inside(data, candidate):
                return refused("nested")
        if any(under(candidate, folder) for folder in along):
            return refused("nested")
        parts = [p.lower() for p in Path(candidate).parts]
        if "windowsapps" in parts or any(under(candidate, d) for d in install_dirs):
            return refused("install")
        if "system volume information" in parts or "$recycle.bin" in parts:
            return refused("windows")
        # Folders Windows itself owns or empties: Windows.old (removed by
        # Disk Cleanup and by Storage Sense), and $-folders at a drive root
        # ($WINDOWS.~BT, $SysReset, $Recycle.Bin and the like).
        if len(parts) > 1 and (parts[1] == "windows.old" or parts[1].startswith("$")):
            return refused("windows")
        for w in _windows_folders(env):
            if under(candidate, w):
                return refused("windows")
        if not is_default:
            for name in ("LOCALAPPDATA", "APPDATA"):
                base = env.get(name)
                if under(candidate, base):
                    return refused("appdata")
                # The whole AppData folder (LocalLow, or AppData itself):
                # the Store build has Windows redirect new files anywhere
                # under it into the package's own folder, which uninstalling
                # deletes.
                above = os.path.dirname(os.path.normpath(base)) if base else ""
                if above and os.path.basename(above).lower() == "appdata" and under(candidate, above):
                    return refused("appdata")
            if home is not None and under(candidate, home):
                # The folder Clips Kitty keeps its settings and pointer in
                # (in AppData on an installed build, so refused just above
                # there; a checkout's or a test's own home lands here).
                return refused("home")
        for name in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial"):
            if under(candidate, env.get(name)):
                return refused("cloud")
        # Downloads: Storage Sense can delete files there that have not been
        # opened for a while.
        profile = env.get("USERPROFILE")
        if profile and under(candidate, os.path.join(profile, "Downloads")):
            return refused("downloads")
    text = str(final)
    for spelled in (text, real_final):
        if spelled.startswith("\\\\") and not spelled.startswith("\\\\?\\"):
            return refused("network")
        if spelled.startswith("\\\\?\\UNC\\"):
            return refused("network")
        if PROBES["drive_type"](spelled) == DRIVE_REMOTE:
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
                elif not carry_on:
                    return answer  # a library of its own: used as it is, never copied over
        if left and not resume and not carry_on:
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
    if source_bytes is None:
        try:
            stats = move_stats(data_dir, home, final, compare=estimate)
        except MoveStopped as stop:
            return refused(stop.reason, detail=stop.detail)
    else:
        stats = {"bytes": int(source_bytes), "files": 0, "copy_bytes": int(source_bytes), "copy_files": 0}
    size = stats["bytes"]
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
        "files": stats["files"], "copy_bytes": stats["copy_bytes"], "copy_files": stats["copy_files"],
        "seconds": estimate_seconds(parent, stats["copy_bytes"], files=stats["copy_files"],
                                    check_bytes=size, check_files=stats["files"]) if estimate else None,
        "over_older_copy": over_older,
    }


def _library_answer(folder: Path, info: dict, data_dir) -> dict:
    """A folder with a library in it: the one in use ("same"), an older copy
    of it, or a library that may be used as it is. A newer copy of this
    library in another folder counts as one to use: someone who went back to
    an older copy while their drive was away gets their newer files back
    this way."""
    if same_folder(folder, data_dir) or same_folder(os.path.realpath(str(folder)),
                                                    os.path.realpath(str(data_dir))):
        return {"kind": "refused", "reason": "same", "final": str(folder)}
    live = paths.read_marker(data_dir) or {}
    if live.get("data_id") and info["data_id"] == live.get("data_id") and \
            info["generation"] < paths.marker_generation(live):
        return {"kind": "older_copy", "final": str(folder), "library": info}
    return {"kind": "library", "final": str(folder), "library": info}


# What one file costs on top of its bytes, in seconds: opening, closing,
# copying its times and Windows' virus check of a new file. Thousands of small
# files (animation previews, logs, thumbnails) take far longer than their
# size says. The high end is what a library of 12,000 small files took.
FILE_SECONDS = (0.006, 0.03)
# A file counts as this many bytes in the progress screen's time left.
FILE_COST_BYTES = 1024 * 1024
# Checking the copy (reads of both sides) takes about this share of the copy.
CHECK_SHARE = 0.5


def estimate_seconds(folder: Path, size: int, files: int = 0, check_bytes: int | None = None,
                     check_files: int | None = None) -> list[int] | None:
    """[low, high] seconds for the whole move: copying `size` bytes in
    `files` files, then checking the copy (`check_bytes` in `check_files`,
    the whole library, reads only). The byte speed comes from writing up to
    64 MB to `folder` for at most about a second. None when that can't be
    measured."""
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
    check_bytes = size if check_bytes is None else check_bytes
    check_files = files if check_files is None else check_files
    copy_low = size / rate + files * FILE_SECONDS[0]
    check_low = check_bytes / (2 * rate) + check_files * FILE_SECONDS[0] / 3
    low = int(copy_low + check_low) + 5
    copy_high = 2 * size / rate + files * FILE_SECONDS[1]
    check_high = check_bytes / rate + check_files * FILE_SECONDS[1] / 3
    return [low, max(low * 2, int(copy_high + check_high)) + 10]


# ---------------------------------------------------------------------------
# Walking the source
# ---------------------------------------------------------------------------

FILE_ATTRIBUTE_REPARSE_POINT = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


def _is_junction(path: str) -> bool:
    """A folder that is a junction (or another Windows reparse point that is
    not a symbolic link): never walked into, never deleted through. Read from
    the file attributes, because os.path.isjunction only exists from Python
    3.12 and the builds run 3.11."""
    try:
        st = os.lstat(_long(path))
    except (OSError, ValueError):
        return False
    if stat.S_ISLNK(st.st_mode):
        return False
    return bool(getattr(st, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT)


def _is_link_or_junction(path) -> bool:
    return os.path.islink(_long(path)) or _is_junction(str(path))


def _readlink(path: str) -> str:
    try:
        text = os.readlink(_long(path))
    except OSError:
        return ""
    return text[4:] if text.startswith("\\\\?\\") else text


def _unreadable(rel: str, error: OSError) -> None:
    """A folder or file a move can't read stops it: skipped without a word,
    it would be missing from the new folder. One that went away meanwhile is
    no loss."""
    if not isinstance(error, FileNotFoundError):
        raise MoveStopped("unreadable", rel) from error


def _walk(root: Path, skip_top=SKIP_TOP, rel_prefix: str = "", on_error=None):
    """Every entry under `root` as a dict: kind file | link | junction, the
    path relative to root (forward slashes), size, mtime_ns, (dev, ino, nlink)
    for hard links. Never follows links or junctions. What can't be read is
    told to `on_error` (rel, error), or skipped without one."""
    root = Path(root)
    tell = on_error or (lambda _rel, _error: None)
    if not root.is_dir():
        return
    stack = [(str(root), "")]
    while stack:
        folder, rel = stack.pop()
        try:
            entries = list(os.scandir(_long(folder)))
        except OSError as error:
            tell(rel_prefix + rel or str(root), error)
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
                if (rel_prefix + r).lower() in SKIP_FOLDERS:
                    continue
                yield {"kind": "dir", "rel": rel_prefix + r, "src": full}
                stack.append((full, r))
                continue
            if name in SKIP_NAMES or name.endswith(SKIP_SUFFIXES):
                continue
            try:
                # On Windows a scandir entry has no inode or link count, and
                # hard links are told apart by those.
                st = os.lstat(_long(full)) if os.name == "nt" else e.stat(follow_symlinks=False)
            except OSError as error:
                tell(rel_prefix + r, error)
                continue
            if not stat.S_ISREG(st.st_mode):
                continue
            yield {"kind": "file", "rel": rel_prefix + r, "src": full, "size": st.st_size,
                   "mtime_ns": st.st_mtime_ns, "link_key": (st.st_dev, st.st_ino) if st.st_nlink > 1 and st.st_ino
                   else None}


def _entries(source: Path, extras) -> list[tuple[Path, str, dict]]:
    """Everything a move copies, as (its root, "", entry): the data folder and
    the extras. Raises MoveStopped("unreadable") for what can't be read.

    The same file in the data folder and in an extra (an Ollama manifest in
    both data\\models and the 1.1.3/1.1.4 models folder): the extra's wins,
    because it is the one in use (Electron hands that folder to Ollama). The
    data folder's file is then not copied, not in the manifest, and never
    removed by Remove old copy."""
    if not Path(source).is_dir():
        raise MoveStopped("unreadable", str(source))
    entries = [(source, "", e) for e in _walk(source, on_error=_unreadable)]
    extra_entries = []
    for folder, rel in extras:
        extra_entries += [(folder, "", e) for e in _walk(folder, skip_top=set(), rel_prefix=rel + "/",
                                                          on_error=_unreadable)]
    taken = {os.path.normcase(e["rel"]) for _f, _r, e in extra_entries if e["kind"] != "dir"}
    return [x for x in entries if x[2]["kind"] == "dir" or os.path.normcase(x[2]["rel"]) not in taken] + extra_entries


def _is_sqlite(path: str) -> bool:
    try:
        with open(_long(path), "rb") as f:
            return f.read(16) == SQLITE_HEADER
    except OSError:
        return False


def _is_database(path: str) -> bool:
    """_is_sqlite for the mover: a file that can't be read just now is tried
    again, never taken for a plain file (a library copied without its -wal
    and with its old paths)."""
    with open(_long(path), "rb") as f:
        return f.read(16) == SQLITE_HEADER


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
    first move, and the old models folder only matters without a pointer. The
    editor's own files are outside while it uses its usual folder."""
    out = []
    editor = paths.default_editor_data(home)
    if editor is not None and editor.is_dir() and paths.moved_editor_data(source) is None and \
            not is_inside(editor, source):
        out.append((editor, paths.EDITOR_DATA))
    if home is not None and pointer is None:
        hf = Path(home) / "hyperframes-cache"
        if hf.is_dir() and not is_inside(hf, source):
            out.append((hf, "hyperframes-cache"))
        legacy = legacy_models_dir(home)
        if legacy is not None and not is_inside(legacy, source):
            out.append((legacy, "models"))
    return out


def _place(target, rel: str, home) -> Path:
    """Where the library's `rel` goes. The editor's files belong in
    <data>/editor-data, except in the default folder: there the editor looks
    in its usual folder, beside the home."""
    editor = paths.default_editor_data(home)
    if editor is not None and same_folder(target, paths.default_data_dir()):
        low = rel.lower()
        if low == paths.EDITOR_DATA:
            return editor
        if low.startswith(paths.EDITOR_DATA + "/"):
            return editor / rel[len(paths.EDITOR_DATA) + 1:]
    return Path(target) / rel


def _extras_moving(extras, target, home) -> list[tuple[Path, str]]:
    """`extras` without one that is already where it would go."""
    if target is None:
        return list(extras)
    return [(p, r) for p, r in extras if not same_folder(p, _place(target, r, home))]


def _renames(source: Path, target: Path, extras, home) -> list[tuple[list[str], str]]:
    """What a move renames, as (every spelling of an old folder, the new one),
    in the order to apply it: the editor's folder before the one around it."""
    out = []
    editor = _place(target, paths.EDITOR_DATA, home)
    if not same_folder(editor, target / paths.EDITOR_DATA):
        out.append((paths.root_aliases(source / paths.EDITOR_DATA), str(editor)))
    out.append((paths.root_aliases(source), str(target)))
    for folder, rel in extras:
        out.append((paths.root_aliases(folder), str(_place(target, rel, home))))
    return out


def _renamed(text: str, renames) -> str:
    for olds, new in renames:
        for old in olds:
            text = paths.rewrite_prefix(text, old, new)
    return text


def editor_folder_in_use(data_dir, home) -> Path | None:
    """The folder the editor keeps its large files in while the library is in
    `data_dir`."""
    return paths.moved_editor_data(data_dir) or paths.default_editor_data(home)


def links_from(data_dir, home) -> list[str]:
    """Where links in the folders in use lead, outside them: the app shows
    what is there as its own. A link in a linked folder counts too."""
    folders = [os.path.realpath(p) for p in (data_dir, editor_folder_in_use(data_dir, home)) if p is not None]
    own = len(folders)
    for folder in folders:  # grows while it is walked
        for e in _walk(Path(folder), skip_top=set()):
            if e["kind"] in ("link", "junction"):
                to = os.path.realpath(e["src"])
                if not any(same_folder(to, f) or is_inside(to, f) for f in folders):
                    folders.append(to)
    return folders[own:]


def links_not_moved(journal) -> list[str]:
    """Where the links lead that a move could not make in the new folder (an
    exFAT drive, a folder in their place): what is there was not copied, so an
    old copy's files there may be the only ones."""
    out = []
    for copy in (journal, *(journal.get("earlier") or [])):
        manifest = paths.read_json(Path(copy.get("target") or "") / MANIFEST_NAME) or {}
        for rel in manifest.get("not_moved") or []:
            places = [Path(copy.get("source") or "") / rel]
            places += [Path(p) / rel[len(r) + 1:] for p, r in copy.get("extras") or [] if rel.startswith(r + "/")]
            for at in filter(_is_link_or_junction, places):
                to = os.path.realpath(at)
                out += [to, *links_from(to, None)]
    return out


def in_use(path, data_dir, home, linked=()) -> bool:
    """Whether `path` is in the folder the app uses now, or in the editor's,
    or in one of `linked` (links_from): never removed with an old copy (a move
    back over an earlier copy)."""
    real = os.path.realpath(path)
    for live in (Path(data_dir), editor_folder_in_use(data_dir, home), *linked):
        for p, folder in ((path, live), (real, os.path.realpath(live))) if live is not None else ():
            if same_folder(p, folder) or is_inside(p, folder):
                return True
    return False


def _reached_from(folders, home):
    """Answers for a file whether a library in one of `folders` uses it: the
    person linked a folder to what a move had copied, or deleted the drive's
    editor-data, so the editor is back in its usual folder."""
    linked = [(folder, links_from(folder, home)) for folder in folders]
    return lambda path: _isfile(path) and not _is_link_or_junction(path) and \
        any(in_use(path, folder, home, to) for folder, to in linked)


# ---------------------------------------------------------------------------
# The move
# ---------------------------------------------------------------------------

# Says whether the app that started this mover is gone (the command sets it).
_app_gone = None
# The cancel file of the move that runs now (one at a time: _MoverLock).
_cancel_now: Path | None = None


class _Watch:
    """Whether the process `pid` still runs. The handle is taken once, so a
    later process with the same number is never mistaken for it."""

    def __init__(self, pid: int):
        self.pid, self.handle, self.gone_already = pid, None, False
        if os.name == "nt":
            import ctypes

            k = ctypes.WinDLL("kernel32", use_last_error=True)
            k.OpenProcess.restype = ctypes.c_void_p
            k.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
            self.k = k
            self.handle = k.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
            # 87: no such process. Anything else: it can't be told, so it runs.
            self.gone_already = not self.handle and ctypes.get_last_error() == 87

    def gone(self) -> bool:
        if os.name == "nt":
            return self.gone_already or bool(self.handle and self.k.WaitForSingleObject(self.handle, 0) == 0)
        try:  # pragma: no cover - CI on Linux
            os.kill(self.pid, 0)
        except ProcessLookupError:
            return True
        except OSError:
            pass
        return False


def _stop_if_asked(cancel: Path | None) -> None:
    """Stop here when the person pressed Stop, or when the app is gone: a
    move nobody watches must never switch (the app may be open again, on the
    old folder)."""
    if cancel is not None and cancel.exists():
        raise _cancelled(cancel)
    if _app_gone is not None and _app_gone():
        raise MoveStopped("app_closed")

class _Progress:
    """Progress of one stage (copy, paths, verify) for the full-window screen.

    The time left counts files as well as bytes (FILE_COST_BYTES each), so a
    run of small files does not make it climb. It is only given once the
    stage has run for a few seconds, so the first guesses don't jump about.
    `after` is how much longer the stages still to come take, as a share of
    this one (the copy is followed by its check)."""

    SETTLE_S = 4.0

    def __init__(self, emit, total: int, files: int = 0, after: float = 0.0):
        self.emit = emit or (lambda _e: None)
        self.total = max(total, 1)
        self.done = 0
        self.files_total = files
        self.files_done = 0
        self.after = after
        self.started = time.monotonic()
        self.last = 0.0

    def eta(self, now: float) -> int | None:
        took = now - self.started
        done = self.done + self.files_done * FILE_COST_BYTES
        total = self.total + self.files_total * FILE_COST_BYTES
        if took < self.SETTLE_S or done <= 0:
            return None
        rate = done / took
        left = max(total - done, 0) / rate + self.after * total / rate
        return int(left)

    def step(self, phase: str, file: str = "", force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self.last < 0.5:
            return
        self.last = now
        self.emit({"phase": phase, "done_bytes": self.done, "total_bytes": self.total,
                   "done_files": self.files_done, "total_files": self.files_total,
                   "file": file, "eta_s": self.eta(now)})


def _cancelled(cancel: Path) -> MoveStopped:
    """The stop the cancel file asks for: the person pressed Stop
    ("cancelled"), or the app went away while the move ran ("app_closed",
    written by the command when it can no longer report progress)."""
    try:
        why = cancel.read_text(encoding="utf-8").strip()
    except OSError:
        why = ""
    return MoveStopped("app_closed" if why == "app_closed" else "cancelled")


class _MoverLock:
    """One mover at a time for a home: an exclusive lock on a small file,
    held for as long as the move runs and released by Windows when the
    process ends, however it ends."""

    def __init__(self, home: Path):
        self.file = Path(home) / LOCK_NAME
        self.fd = None

    def __enter__(self):
        self.file.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.file, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            if os.name == "nt":
                import msvcrt

                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:  # pragma: no cover - CI on Linux
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            os.close(fd)
            raise MoveStopped("busy") from None
        self.fd = fd
        return self

    def __exit__(self, *exc) -> None:
        if self.fd is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                os.lseek(self.fd, 0, 0)
                msvcrt.locking(self.fd, msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        os.close(self.fd)
        self.fd = None


def _no_space(e: BaseException) -> bool:
    """The drive is full: errno ENOSPC, or Windows' ERROR_DISK_FULL (112) /
    ERROR_HANDLE_DISK_FULL (39), or SQLite's own words for it."""
    if isinstance(e, sqlite3.Error):
        return "disk is full" in str(e)
    return isinstance(e, OSError) and (e.errno == errno.ENOSPC or getattr(e, "winerror", None) in (39, 112))


def _there(folder: Path) -> bool:
    return Path(folder.anchor or os.sep).exists() and folder.exists()


def _retry(fn, what: str, source_root: Path, target_root: Path, waits=None):
    waits = RETRY_WAIT if waits is None else waits
    last = None
    for attempt in range(RETRIES):
        if waits[attempt]:
            time.sleep(waits[attempt])
        try:
            return fn()
        except OSError as e:
            last = e
            if _no_space(e):
                raise MoveStopped("no_space", what) from e
    if not _there(target_root):
        raise MoveStopped("unplugged", what) from last
    if not _there(source_root):
        raise MoveStopped("source_unplugged", str(source_root)) from last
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
                _stop_if_asked(cancel)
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
    try:
        with _ReadOnly(src, scratch=os.path.dirname(_long(dst))) as source:
            target = sqlite3.connect(_long(tmp))
            try:
                # In parts, so Stop works while a big library is copied.
                source.backup(target, pages=4096, progress=lambda *_a: _stop_if_asked(_cancel_now))
                target.execute("PRAGMA journal_mode=DELETE")
                ok = target.execute("PRAGMA integrity_check").fetchone()[0]
                if ok != "ok":
                    raise MoveStopped("copy_error", f"{os.path.basename(src)} failed its check: {ok}")
                target.commit()
            finally:
                target.close()
        os.replace(_long(tmp), _long(dst))
    except BaseException:
        # Nothing half-made is left behind (state.db.ckmove and its journal).
        for leftover in (tmp, tmp + "-journal", tmp + "-wal", tmp + "-shm"):
            try:
                os.unlink(_long(leftover))
            except OSError:
                pass
        raise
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
        if os.path.lexists(_long(dst)):
            os.unlink(_long(dst))
        is_dir = os.path.isdir(_long(entry["src"]))
        os.symlink(link, _long(dst), target_is_directory=is_dir)
        return True
    except (OSError, NotImplementedError):
        return False


def junction_target(entry: dict, source: Path, target: Path) -> str:
    """Where a junction in the copy points: one into the data folder points
    at the same place in the new folder (or the copy would still use, and a
    later Remove old copy would empty, the old one); one leading outside keeps
    pointing where it did."""
    link = entry["target"]
    if link.startswith("\\\\?\\"):
        link = link[4:]
    for old in paths.root_aliases(source):
        moved = paths.rewrite_prefix(link, old, str(target))
        if moved != link:
            return moved
    return link


def _make_junction(entry: dict, dst: str, source: Path, target: Path) -> bool:  # pragma: no cover - Windows
    try:
        import _winapi

        os.makedirs(os.path.dirname(dst), exist_ok=True)
        if _is_junction(dst):
            os.rmdir(dst)
        _winapi.CreateJunction(junction_target(entry, source, target), dst)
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
    with _MoverLock(home):
        return _run_locked(source, target, home, settings, emit, extras, waits, pointer)


def _run_locked(source, target, home, settings, emit, extras, waits, pointer) -> dict:
    global _cancel_now
    cancel = _cancel_now = Path(home) / CANCEL_NAME
    try:
        cancel.unlink()
    except OSError:
        pass
    pointer = paths.read_pointer(home) if pointer is None else pointer
    extras = _extras_moving(extras_for(source, home, pointer) if extras is None else extras, target, home)
    default = paths.default_data_dir()
    to_default = same_folder(target, default)

    from core import apptemp

    if apptemp.others_running(source):
        raise MoveStopped("in_use_elsewhere")

    marker = paths.read_marker(source) or {}
    data_id = marker.get("data_id") or (pointer or {}).get("data_id") or str(uuid.uuid4())
    generation = paths.marker_generation(marker) + 1

    drop_abandoned(home)
    journal = read_journal(home)
    if journal is not None and journal.get("state") in PARTIAL_STATES and not (
            same_folder(journal.get("target", ""), target) and same_folder(journal.get("source", ""), source)):
        # Another move's partial copy: Carry on or remove it first, or its
        # space could never be given back from the app.
        raise MoveStopped("partial_left", str(journal.get("target", "")))
    resuming = journal is not None and journal.get("state") in PARTIAL_STATES and \
        same_folder(journal.get("target", ""), target) and same_folder(journal.get("source", ""), source)
    if not resuming:
        earlier = []
        if journal is not None and journal.get("state") == "done":
            # A kept old copy of an earlier move stays offered for Remove.
            earlier = [*(journal.get("earlier") or []),
                       {k: journal.get(k) for k in ("source", "target", "extras")}]
        journal = {"version": 1, "source": str(source), "target": str(target), "data_id": data_id,
                   "generation": generation, "started": _now(),
                   # The person's own folder stays when a partial copy is removed.
                   "target_existed": target.is_dir(),
                   "target_id": (paths.read_marker(target) or {}).get("data_id")}
        if earlier:
            journal["earlier"] = earlier
        # What an earlier, finished move into this folder left there says
        # nothing about this one: its list would name files this move never
        # wrote, and Remove the partial copy would take them.
        with contextlib.suppress(OSError):
            (target / WRITTEN_NAME).unlink()
        _remove_tree_no_links(target / ASIDE_NAME)
    journal["extras"] = [[str(p), r] for p, r in extras]
    journal["state"] = "copying"
    journal.pop("reason", None)
    journal.pop("detail", None)
    _write_journal(home, journal)

    try:
        try:
            result = _move(source, target, home, settings, emit, extras, cancel, journal, data_id, generation,
                           pointer, to_default, waits)
        except (OSError, sqlite3.Error) as e:
            # A full drive outside a file copy (the marker, the manifest, a
            # rewritten path file while checking) says so like one during it.
            if _no_space(e):
                raise MoveStopped("no_space", str(e)) from e
            # So does a drive that went away outside one.
            if not _there(target):
                raise MoveStopped("unplugged", str(e)) from e
            if not _there(source):
                raise MoveStopped("source_unplugged", str(source)) from e
            raise
    except MoveStopped as stop:
        journal["state"] = "stopped"
        journal["reason"] = stop.reason
        journal["detail"] = stop.detail
        _write_journal(home, journal)
        try:
            emit({"result": "stopped", "reason": stop.reason, "detail": stop.detail,
                  "percent": journal.get("percent", 0)})
        except Exception:
            pass  # nobody left to tell: the journal says it
        raise
    emit({"result": "switched", **result})
    return result


def _move(source, target, home, settings, emit, extras, cancel, journal, data_id, generation, pointer,
          to_default, waits) -> dict:
    # measure
    emit({"phase": "measure"})
    renames = _renames(source, target, extras, home)

    def place(rel) -> Path:
        return _place(target, rel, home)

    entries = _entries(source, extras)
    files = [(root, e) for root, _rel, e in entries if e["kind"] == "file"]
    total = sum(e["size"] for _r, e in files)
    # The copy is followed by checking it, which reads every file again.
    prog = _Progress(emit, total, files=len(files), after=CHECK_SHARE)
    loose = _fat_like(target)

    target.mkdir(parents=True, exist_ok=True)
    written_log = target / WRITTEN_NAME
    written = _read_written(written_log)
    _drop_scratch(target)
    # A resumed move: the mover's own copies of files the source no longer
    # has are set aside in a folder of their own, so no ghost files reach the
    # new library. Never deleted: somebody short of space may have removed
    # what "was copied already". Never the source, or what it uses there.
    # Nothing else goes: a file the usual folder still has and the drive has
    # not (a voice deleted there) stays, and can show up again after a move
    # back, because "not on the drive" never proves the person deleted it.
    present = {e["rel"] for _r, _x, e in entries}
    gone = sorted(set(written) - present)
    reached = _reached_from([source] if gone else [], home)
    gone = [rel for rel in gone if not reached(place(rel))]
    if gone:
        keep = _keep_folder(target, source, journal.get("kept"),
                            [rel for rel in gone if _movers_own(target, place(rel), rel, written[rel])])
        journal["kept"] = str(keep)  # first, so a stop from here on can't lose where they are
        _write_journal(home, journal)
        for rel in gone:
            _take_back(target, place(rel), rel, written[rel], keep)

    def note_written(rel):
        """Before `rel` is written: list it, and set the file an older copy
        has there aside, so Remove the partial copy can put it back."""
        dst = place(rel)
        if rel not in written:
            written[rel] = _isfile(dst) and not _is_link_or_junction(dst)
            with open(written_log, "a", encoding="utf-8") as f:
                f.write(json.dumps({"rel": rel, "replaced": True} if written[rel] else rel) + "\n")
        aside = target / ASIDE_NAME / rel
        if written[rel] and not _isfile(aside):
            _shift_whole(dst, aside)

    def unchanged(e, dst) -> bool:
        """Already copied. A text file whose paths are rewritten keeps its
        time and can keep its size, so for those the words are compared."""
        if not _same_file(e, dst, loose):
            return False
        return not _rewritable(e) or _sha(e["src"], e["size"]) == _sha(dst)

    # copy
    sqlite_files, links_made, not_moved, copied_instead = [], {}, [], []
    stamps = {}
    for index, (root, e) in enumerate(files):
        prog.files_done = index
        rel = e["rel"]
        dst = str(place(rel))
        if e["size"] >= 16 and _retry(lambda e=e: _is_database(e["src"]), rel, root, target, waits):
            sqlite_files.append((root, e))
            continue
        if to_default and rel.lower().startswith("logs/") and _isfile(dst) and rel not in written:
            prog.done += e["size"]
            continue  # the app's own log beside it wins; never overwritten
        _stop_if_asked(cancel)
        if unchanged(e, dst):
            prog.done += e["size"]
            if e["link_key"] is not None:
                links_made.setdefault(e["link_key"], dst)
        else:
            key = e["link_key"]
            note_written(rel)
            if key is not None and key in links_made and not loose:
                try:
                    if os.path.lexists(_long(dst)):
                        os.unlink(_long(dst))
                    os.makedirs(os.path.dirname(_long(dst)), exist_ok=True)
                    os.link(_long(links_made[key]), _long(dst))
                    prog.done += e["size"]
                    continue
                except OSError:
                    pass
            _retry(lambda e=e, dst=dst, rel=rel: _copy_file(e["src"], dst, prog, cancel, rel), rel, root,
                   target, waits)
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
            dst = str(place(e["rel"]))
            if _leads_to(e, dst):
                continue  # what it leads to is there already
            note_written(e["rel"])
            if not _make_link(e, dst, source, target):
                real = os.path.realpath(e["src"])
                if _isfile(real) and (is_inside(real, source) or is_inside(real, root)):
                    shutil.copy2(_long(real), _long(dst))
                    copied_instead.append(e["rel"])
                else:
                    not_moved.append(e["rel"])
                    _take_back(target, Path(dst), e["rel"], written[e["rel"]])
        elif e["kind"] == "junction":
            dst = str(place(e["rel"]))
            if _leads_to(e, dst) or \
                    (_is_junction(dst) and same_folder(_readlink(dst), junction_target(e, source, target))):
                continue  # there already
            note_written(e["rel"])  # before it exists, so Remove the partial copy finds it
            if not _make_junction(e, dst, source, target):
                not_moved.append(e["rel"])
        elif e["kind"] == "dir":
            os.makedirs(_long(place(e["rel"])), exist_ok=True)
    if not to_default and paths.EDITOR_DATA not in not_moved:
        # The editor's files from now on, also when it has none yet. After the
        # links: a linked editor-data can't be made over a folder.
        (target / paths.EDITOR_DATA).mkdir(exist_ok=True)
    _write_journal(home, journal)

    # database: always again on a resume, so a library used from the old
    # folder in between is copied as it is now
    emit({"phase": "database"})
    olds = paths.root_aliases(source)
    for p, rel in extras:
        if rel != paths.EDITOR_DATA:
            olds += paths.root_aliases(p)
    for root, e in sqlite_files:
        _stop_if_asked(cancel)
        dst = str(place(e["rel"]))
        note_written(e["rel"])
        _retry(lambda e=e, dst=dst: _sqlite_backup(e["src"], dst), e["rel"], root, target, waits)
        prog.done += e["size"]
        # the editor's folder and each extra have a place of their own
        for old_forms, new in renames:
            rewrite_database(dst, old_forms, new)
    prog.step("database", force=True)

    # paths (in the copy only), each file checked against its source first
    to_rewrite = [(root, e) for root, e in files if _rewritable(e)]
    emit({"phase": "paths", "done_files": 0, "total_files": len(to_rewrite)})
    fixing = _Progress(emit, sum(e["size"] for _r, e in to_rewrite), files=len(to_rewrite))
    rewritten = set()
    for index, (root, e) in enumerate(to_rewrite):
        rel = e["rel"]
        fixing.files_done = index + 1
        fixing.done += e["size"]
        fixing.step("paths", rel)
        _stop_if_asked(cancel)
        if any(rel == s["rel"] for _r, s in sqlite_files):
            continue
        dst = str(place(rel))
        if to_default and rel.lower().startswith("logs/") and rel not in written:
            continue
        if not _isfile(dst):
            continue
        if _sha(e["src"], e["size"]) != _sha(dst):
            raise MoveStopped("verify_failed", rel)
        changed = False
        for old_forms, new in renames:
            changed = _rewrite_text_file(dst, old_forms, new, stamps) or changed
        if changed:
            rewritten.add(rel)
    if copied_instead:
        _mark_index_copies(target, copied_instead)
    # settings.yaml: the live file waits; only its rewritten copy is written
    settings_after = None
    if settings is not None and Path(settings).is_file():
        text = Path(settings).read_bytes().decode("utf-8", errors="surrogateescape")
        moved = _renamed(text, renames)
        after = Path(str(settings) + SETTINGS_AFTER)
        if moved != text:
            after.write_bytes(moved.encode("utf-8", errors="surrogateescape"))
            settings_after = str(after)
        else:
            try:
                after.unlink()
            except OSError:
                pass

    # verify: its own progress, so the bar moves while the copy is checked
    emit({"phase": "verify", "done_bytes": 0, "total_bytes": max(total, 1), "done_files": 0,
          "total_files": len(files)})
    checking = _Progress(emit, total, files=len(files))
    manifest = []
    for index, (root, e) in enumerate(files):
        rel = e["rel"]
        checking.files_done = index + 1
        if to_default and rel.lower().startswith("logs/") and rel not in written:
            continue
        _stop_if_asked(cancel)
        checking.done += e["size"]
        checking.step("verify", rel)
        dst = str(place(rel))
        is_db = any(rel == s["rel"] for _r, s in sqlite_files)
        try:
            st = os.stat(_long(e["src"]))
        except OSError:
            if not _there(root):
                raise MoveStopped("source_unplugged", str(root)) from None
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
    src_clips = _count_clips(source / "state.db", scratch=target)
    dst_clips = _count_clips(target / "state.db", scratch=target)
    if src_clips != dst_clips:
        raise MoveStopped("verify_failed", f"state.db has {dst_clips} clips, not {src_clips}")
    new_marker = {"data_id": data_id, "created": (paths.read_marker(source) or {}).get("created") or _now(),
                  "app_version": (paths.read_marker(source) or {}).get("app_version", ""),
                  "generation": generation, "moved_from": str(source), "moved_at": _now()}
    prior = paths.read_marker(target)
    if prior is not None and "target_marker_before" not in journal and \
            not (prior.get("data_id") == data_id and paths.marker_generation(prior) == generation):
        # An older copy's marker (a move back into the default folder):
        # put back by Remove the partial copy if this move never finishes.
        journal["target_marker_before"] = prior
        _write_journal(home, journal)
    paths.write_json_atomic(target / paths.MARKER_NAME, new_marker)
    paths.write_json_atomic(target / MANIFEST_NAME, {
        "version": 1, "source": str(source), "target": str(target), "data_id": data_id,
        "generation": generation, "files": manifest, "not_moved": not_moved, "verified": _now(),
    })

    # switch: the pointer is the last write. Everything the journal says of a
    # finished copy is in it before, so a stop right after the pointer loses
    # nothing (_settled_journal).
    emit({"phase": "switch"})
    previous = list(dict.fromkeys(olds + list((pointer or {}).get("previous") or [])))
    previous = [p for p in previous if not same_folder(p, target)]
    journal["percent"] = 100
    journal["clips"] = dst_clips
    journal["settings"] = str(settings) if settings else None
    journal["settings_after"] = settings_after
    journal["bytes"] = total
    journal["not_moved"] = not_moved
    journal["kept"] = kept = _kept(journal)
    _write_journal(home, journal)
    if settings:  # an earlier move's: undo would put it back
        with contextlib.suppress(OSError):
            Path(str(settings) + SETTINGS_BEFORE).unlink()
    pointer_file = Path(home) / paths.POINTER_NAME
    before = Path(home) / POINTER_BEFORE
    if pointer_file.exists():
        shutil.copyfile(pointer_file, before)
    else:
        paths.write_json_atomic(before, {"none": True})
    new_pointer = {"version": 1, "path": str(target), "data_id": data_id, "generation": generation,
                   "volume_serial": volume_serial(str(target)), "previous": previous,
                   "aliases": paths.root_aliases(target), "moved_at": _now()}
    _stop_if_asked(cancel)
    paths.write_json_atomic(pointer_file, new_pointer)
    _finish_switch(home, journal, waits)
    return {"clips": dst_clips, "bytes": total, "target": str(target), "not_moved": not_moved, "kept": kept}


def _leads_to(e: dict, dst: str) -> bool:
    """Whether a link leads to the very place it would go to (a folder the
    person linked back to the usual one)."""
    return same_folder(os.path.realpath(e["src"]), os.path.realpath(dst))


def _rewritable(e: dict) -> bool:
    return e["rel"].lower().endswith(REWRITE_SUFFIXES) and e["size"] <= REWRITE_MAX


def _finish_switch(home, journal: dict, waits=None) -> None:
    """After the pointer: the app runs from the new folder now, whatever
    fails here. What can't be written is put right at the next start
    (finish_pending), never reported as a move that stopped."""
    journal["state"] = "switched"
    for wait in RETRY_WAIT if waits is None else waits:
        if wait:
            time.sleep(wait)
        try:
            _write_journal(home, journal)
            break
        except OSError:
            continue
    with contextlib.suppress(OSError):
        apply_settings(home)


def _shift(src: str, dst: str) -> None:
    """Move one file, also to another drive (a linked editor folder)."""
    os.makedirs(os.path.dirname(_long(dst)), exist_ok=True)
    try:
        os.replace(_long(src), _long(dst))
    except OSError:
        shutil.copy2(_long(src), _long(dst) + ".ckmove")
        os.replace(_long(dst) + ".ckmove", _long(dst))
        os.unlink(_long(src))


def _shift_whole(src, dst) -> None:
    """_shift with what a database has beside it. The file itself goes last:
    it says all are there."""
    for side in ("-wal", "-shm", "-journal", ""):
        if _isfile(f"{src}{side}"):
            _shift(f"{src}{side}", f"{dst}{side}")


def _take_back(target: Path, dst: Path, rel: str, replaced: bool, keep: Path | None = None) -> bool:
    """Undo one file of the written list: the mover's copy goes (into `keep`
    when given), with what a hard kill left of it half written, and a file it
    had replaced comes back. True when something of the mover's was removed."""
    aside = f"{target / ASIDE_NAME / rel}"
    for half in ("", "-journal", "-wal", "-shm"):
        with contextlib.suppress(OSError):
            os.unlink(_long(f"{dst}.ckmove{half}"))
    if replaced and not _isfile(aside):
        return False  # never got as far as replacing it: still the older copy's own
    removed = False
    try:
        if keep is not None and _isfile(dst) and not _is_link_or_junction(dst):
            _shift_whole(dst, keep / rel)
        elif os.path.islink(_long(dst)) or _isfile(dst):
            if replaced:  # what an engine wrote beside the copy must not meet the older database
                for side in ("-wal", "-shm", "-journal"):
                    with contextlib.suppress(FileNotFoundError):
                        os.unlink(_long(f"{dst}{side}"))
            os.unlink(_long(dst))
            removed = True
        elif _is_junction(str(dst)):
            os.rmdir(_long(dst))
    except OSError:
        return removed  # still held: the older copy's file stays set aside, whole
    if replaced:
        with contextlib.suppress(OSError):
            _shift_whole(aside, dst)
    return removed


def _drop_scratch(folder: Path) -> None:
    """Private copies of a database (_ReadOnly) that a hard kill left."""
    for left in _listing(folder):
        if left.startswith("ckmove-db-"):
            _remove_tree_no_links(folder / left)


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


def _read_written(log: Path) -> dict[str, bool]:
    """{what the mover wrote: whether a file of an older copy was there}."""
    out = {}
    try:
        for line in log.read_text(encoding="utf-8").splitlines():
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if isinstance(value, dict) and isinstance(value.get("rel"), str):
                out[value["rel"]] = bool(value.get("replaced"))
            elif isinstance(value, str):
                out[value] = False
    except OSError:
        pass
    return out


def _count_clips(db: Path, scratch=None) -> int | None:
    if not db.is_file():
        return None
    try:
        with _ReadOnly(db, scratch) as con:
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
    journal = _settled_journal(home)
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
    (crash in between) gets it applied now, and a stopped move whose target
    the app was started from is forgotten (drop_abandoned)."""
    if home is None:
        return
    with contextlib.suppress(OSError):
        apply_settings(home)
    with contextlib.suppress(OSError):
        drop_abandoned(home)


def mark_done(home) -> bool:
    try:
        apply_settings(home)  # if it could not be put in place before
    except OSError:
        return False  # still to do: tried again at the next start
    journal = _settled_journal(home)
    if not journal or journal.get("state") not in ("switched", "settings_applied"):
        return False
    journal["state"] = "done"
    _write_journal(home, journal)
    # The older copy's files that this move replaced (a move back).
    _remove_tree_no_links(Path(journal["target"]) / ASIDE_NAME)
    # Both only ever served going back after a failed start test.
    leftovers = [Path(home) / POINTER_BEFORE]
    if journal.get("settings"):
        leftovers.append(Path(str(journal["settings"]) + SETTINGS_BEFORE))
    for leftover in leftovers:
        try:
            leftover.unlink()
        except OSError:
            pass
    return True


def undo_switch(home) -> bool:
    """The app couldn't start from the new folder: put the previous pointer
    and settings.yaml back. The copy stays, for Carry on or Remove the
    partial copy; nothing in it is deleted.

    Safe to run again when it was cut off: the pointer is only touched while
    it still names the new folder, and what it needs is removed last."""
    home = Path(home)
    journal = _settled_journal(home)
    if not journal or journal.get("state") not in ("switched", "settings_applied"):
        return False
    before = home / POINTER_BEFORE
    pointer = home / paths.POINTER_NAME
    if switched_to(home, journal):
        saved = paths.read_json(before)
        source = Path(journal["source"])
        if saved is not None and not saved.get("none"):
            paths.write_json_atomic(pointer, saved)
        elif saved is not None or same_folder(source, paths.default_data_dir()):
            with contextlib.suppress(FileNotFoundError):
                pointer.unlink()
        else:  # its record is gone: the journal still knows the old folder
            marker = paths.read_marker(source) or {}
            paths.write_json_atomic(pointer, {
                "version": 1, "path": str(source), "data_id": marker.get("data_id"),
                "generation": paths.marker_generation(marker), "previous": [],
                "aliases": paths.root_aliases(source), "moved_at": _now()})
    leftovers = [before]
    settings = journal.get("settings")
    if settings and Path(settings + SETTINGS_BEFORE).is_file():
        shutil.copyfile(settings + SETTINGS_BEFORE, settings + ".tmp")
        os.replace(settings + ".tmp", settings)
        leftovers.append(Path(settings + SETTINGS_BEFORE))
    journal["state"] = "start_failed"
    _write_journal(home, journal)
    for leftover in leftovers:
        with contextlib.suppress(OSError):
            leftover.unlink()
    return True


def remove_old(home, emit=None) -> dict:
    """Delete the old copy after a finished move: only files the manifest
    lists as copied and verified, and only while their size, time and (up to
    64 MB) SHA-256 still match what was verified. Never through a link, never
    what a link in the folder in use leads to (kept, and named), never
    the home's own files or <home>/data/logs. Old copies kept from earlier
    moves (journal "earlier") go too. Returns {freed_bytes, removed,
    kept: [rel...]}.

    Afterwards the old folder loses what the app rebuilds by itself (cache,
    tmp) and its marker, so it is no longer offered as a copy of the library,
    and goes away when nothing else is left in it."""
    home = Path(home)
    journal = read_journal(home)
    if not journal or journal.get("state") != "done":
        raise MoveStopped("not_ready")
    live = Path(journal["target"])
    if not paths.read_json(live / MANIFEST_NAME):
        raise MoveStopped("not_ready", "the move's list of files is missing")
    total = {"freed_bytes": 0, "removed": 0, "kept": []}
    copies = [c for c in (journal, *reversed(journal.get("earlier") or [])) if not own_library(c)]
    stays = shared_editor_folder(home, copies)
    linked = links_from(live, home) + links_not_moved(journal)
    for copy in copies:
        _remove_copy(home, copy, live, emit, total, stays, linked)
    for copy in copies:
        manifest_at = Path(copy.get("target") or "")
        for name in (MANIFEST_NAME, WRITTEN_NAME):
            try:
                (manifest_at / name).unlink()
            except OSError:
                pass
    for copy in copies:
        _tidy_old_folder(home, copy, live, stays, linked)
    try:
        journal_path(home).unlink()
    except OSError:
        pass
    return total


def own_library(copy: dict) -> bool:
    """Whether the old folder of a move became a library of its own since
    ("Use the older copy", fork_library): it may have clips no other folder
    has, so it is no old copy to remove."""
    if not copy.get("source") or not copy.get("target"):
        return False
    marker = paths.read_marker(copy["source"]) or {}
    manifest = paths.read_json(Path(copy["target"]) / MANIFEST_NAME) or {}
    return bool(marker.get("data_id") and manifest.get("data_id")) and marker["data_id"] != manifest["data_id"]


def shared_editor_folder(home, copies) -> Path | None:
    """The editor's usual folder when the library in the default folder still
    needs it: that library is not one of the old `copies` being removed, so
    its projects use the models, sounds and voices there."""
    default = paths.default_data_dir()
    if not (default / "state.db").is_file() or any(same_folder(c.get("source") or "", default) for c in copies):
        return None
    return paths.default_editor_data(home)


def _remove_copy(home: Path, copy: dict, live: Path, emit, total: dict, stays=None, linked=()) -> dict | None:
    """One old copy's verified, unchanged files (remove_old)."""
    if not copy.get("source") or not copy.get("target"):
        return None
    manifest = paths.read_json(Path(copy["target"]) / MANIFEST_NAME)
    if not manifest:
        return None
    source = Path(copy["source"])
    protected = [home / "data" / "logs", home / paths.POINTER_NAME, home / paths.JOURNAL_NAME]
    roots = {str(source)} | {p for p, _r in copy.get("extras") or []}
    for entry in manifest.get("files") or []:
        src = entry.get("src")
        if not src or not any(is_inside(src, r) for r in roots):
            continue
        if any(same_folder(src, p) or is_inside(src, p) for p in protected):
            continue
        if in_use(src, live, home) or (stays is not None and is_inside(src, stays)):
            continue
        try:
            st = os.lstat(_long(src))
        except OSError:
            continue
        if not stat.S_ISREG(st.st_mode) or _through_link(src, roots):
            continue
        sides = entry.get("sides")
        if in_use(src, live, home, linked) or \
                st.st_size != entry.get("size") or st.st_mtime_ns != entry.get("mtime_ns") or \
                ("sha256" in entry and _sha(src, st.st_size) != entry["sha256"]) or \
                (sides is not None and _side_stamps(src) != sides):
            total["kept"].append(entry.get("rel") or os.path.basename(src))
            continue
        try:
            os.unlink(_long(src))
            total["freed_bytes"] += st.st_size
            total["removed"] += 1
        except OSError:
            total["kept"].append(entry.get("rel") or os.path.basename(src))
            continue
        for side in (sides or {}):
            try:
                total["freed_bytes"] += os.stat(_long(src + side)).st_size
                os.unlink(_long(src + side))
            except OSError:
                pass
        if emit:
            emit({"phase": "remove", "removed": total["removed"], "freed_bytes": total["freed_bytes"]})
    return total


def _tidy_old_folder(home: Path, copy: dict, live: Path, stays=None, linked=()) -> None:
    """What is left of an old copy after its files went: the folders the app
    rebuilds (cache, tmp; never while an engine still runs there), its marker
    and its empty folders. Logs in <home>/data/logs stay (Electron writes
    them there whatever folder the library is in), and so does what the
    folder in use has a link to."""
    if not copy.get("source"):
        return
    source = Path(copy["source"])
    if same_folder(source, live) or is_inside(live, source) or not source.is_dir() or \
            _is_link_or_junction(source):
        return
    from core import apptemp

    if not apptemp.others_running(source):
        for name in sorted(SKIP_TOP):
            if not in_use(source / name, live, home, linked):
                _remove_tree_no_links(source / name)
    # Without its library database it is no longer a copy of the library.
    marker = paths.read_marker(source)
    if marker is not None and not (source / "state.db").exists() and \
            marker.get("data_id") == (paths.read_marker(live) or {}).get("data_id"):
        try:
            (source / paths.MARKER_NAME).unlink()
        except OSError:
            pass
    # Its logs: a move into the default folder keeps the app's own logs there
    # and skips these, so they are never in the manifest. They are only old
    # logs, and left behind they would make the folder look in use ("other
    # files") the next time someone picks it. Never <home>/data/logs, which
    # Electron writes whatever folder the library is in.
    logs = source / "logs"
    app_logs = home / "data" / "logs"
    if logs.is_dir() and not _is_link_or_junction(logs) and not same_folder(logs, app_logs) and \
            not is_inside(app_logs, logs) and not in_use(logs, live, home, linked) and \
            not is_inside(live, logs) and not apptemp.others_running(source):
        _remove_tree_no_links(logs)
    roots = [source] + [Path(p) for p, _r in copy.get("extras") or []]
    for folder in {str(source / paths.EDITOR_DATA)} | {p for p, r in copy.get("extras") or []
                                                       if r == paths.EDITOR_DATA}:
        if not in_use(folder, live, home, linked) and not (stays is not None and same_folder(folder, stays)):
            _remove_tree_no_links(Path(folder) / "caption-previews")
    for r in roots:
        if in_use(r, live, home) or (stays is not None and same_folder(r, stays)):
            continue
        _remove_empty_dirs(r, keep=[home / "data" / "logs", *linked], lone=SKIP_NAMES)


def _through_link(path: str, roots) -> bool:
    """True when any folder between a root and `path` is a link or junction."""
    p = Path(path).parent
    for _ in range(256):
        if any(same_folder(p, r) for r in roots):
            return False
        if _is_link_or_junction(p):
            return True
        if p.parent == p:
            return False
        p = p.parent
    return True


def _remove_empty_dirs(root: Path, keep=(), lone=()) -> None:
    """Remove the empty folders under `root` (and root itself when empty).
    Never walks into a link or junction (os.walk does on Python 3.11 when
    the junction is not a symlink), never removes one. A file named in
    `lone` (a stale editor lock) goes too when it is all a folder has left."""
    if not os.path.isdir(_long(root)) or _is_link_or_junction(root):
        return

    def visit(folder: str) -> None:
        try:
            entries = list(os.scandir(_long(folder)))
        except OSError:
            return
        for e in entries:
            full = os.path.join(folder, e.name)
            if e.is_symlink() or _is_junction(full):
                continue
            if e.is_dir(follow_symlinks=False):
                visit(full)
        if any(same_folder(folder, k) or is_inside(folder, k) or is_inside(k, folder) for k in keep):
            return
        if lone:
            try:
                left = list(os.scandir(_long(folder)))
            except OSError:
                return
            if left and all(e.name in lone and e.is_file(follow_symlinks=False) for e in left):
                for e in left:
                    try:
                        os.unlink(_long(os.path.join(folder, e.name)))
                    except OSError:
                        pass
        try:
            os.rmdir(_long(folder))
        except OSError:
            pass

    visit(str(root))


def _remove_tree_no_links(root: Path) -> None:
    """Delete a folder the app rebuilds by itself (cache, tmp) from an old
    copy. A link or junction inside is removed as a link; what it points at
    is never touched."""
    if not os.path.isdir(_long(root)) or _is_link_or_junction(root):
        return
    try:
        entries = list(os.scandir(_long(root)))
    except OSError:
        return
    for e in entries:
        full = Path(root) / e.name
        try:
            if e.is_symlink():
                os.unlink(_long(full)) if not e.is_dir() else os.rmdir(_long(full))
            elif _is_junction(str(full)):
                os.rmdir(_long(full))
            elif e.is_dir(follow_symlinks=False):
                _remove_tree_no_links(full)
            else:
                os.unlink(_long(full))
        except OSError:
            pass
    try:
        os.rmdir(_long(root))
    except OSError:
        pass


def _keep_folder(target: Path, source: Path, earlier=None, rels=()) -> Path:
    """The folder in the target for what may be the last copy: the one this
    move made at an earlier Carry on, unless it has one of `rels` already, or
    a new one (also not named like one the library brings along)."""
    if earlier and Path(earlier).is_dir() and not any(os.path.lexists(_long(Path(earlier) / r)) for r in rels):
        return Path(earlier)
    name, n = KEPT_NAME, 1
    while os.path.lexists(target / name) or os.path.lexists(source / name):
        n += 1
        name = f"{KEPT_NAME} {n}"
    return target / name


def _movers_own(target: Path, dst: Path, rel: str, replaced: bool) -> bool:
    """Whether a file at `dst` is the mover's copy, not an older copy's own
    file that it never got to, or has put back."""
    return _isfile(dst) and not _is_link_or_junction(dst) and \
        (not replaced or _isfile(target / ASIDE_NAME / rel))


def _kept(journal) -> str:
    """The folder a move put files in that were gone from the library, or ""."""
    kept = journal.get("kept") or ""
    return kept if kept and Path(kept).is_dir() else ""


def forget_partial(home) -> dict:
    """Remove a stopped or failed move's partial copy: only files the mover
    wrote (its written list), then its own lists and the journal. Never the
    source, never anything the person put in the target, never a file the
    library in use reaches. A copy whose original is gone (deleted since, or
    its drive died) may be all that is left, so it is kept in a folder of its
    own in the target. Returns {removed, kept: that folder or ""}."""
    home = Path(home)
    journal = read_journal(home)
    if not journal or journal.get("state") not in PARTIAL_STATES:
        raise MoveStopped("not_ready")
    target = Path(journal["target"])
    pointer = paths.read_pointer(home)
    if (pointer is not None and same_folder(pointer["path"], target)) or _target_in_use(home, journal):
        raise MoveStopped("not_ready", "Clips Kitty is using that folder")
    source = Path(journal["source"])
    source_there = (paths.read_marker(source) or {}).get("data_id") == journal.get("data_id")
    live = [source] if source_there else []
    if pointer is not None and not same_folder(pointer["path"], source) and paths.read_marker(pointer["path"]):
        live.append(Path(pointer["path"]))
    reached = _reached_from(live, home)
    has = set()  # what the source still has: only then is the copy not the last one
    if source_there:
        with contextlib.suppress(MoveStopped, OSError):
            extras = [(Path(p), r) for p, r in journal.get("extras") or [] if Path(p).is_dir()]
            has = {e["rel"] for _r, _x, e in _entries(source, extras)}
    written = _read_written(target / WRITTEN_NAME)
    keep = _keep_folder(target, source, journal.get("kept"), [
        rel for rel, replaced in written.items()
        if rel not in has and _movers_own(target, _place(target, rel, home), rel, replaced)])
    removed = 0
    for rel, replaced in written.items():
        dst = _place(target, rel, home)
        if reached(dst):
            if replaced:  # the older version it replaced has no place to go back to
                with contextlib.suppress(OSError):
                    _shift_whole(target / ASIDE_NAME / rel, keep / rel)
            continue
        removed += _take_back(target, dst, rel, replaced, None if rel in has else keep)
    _drop_scratch(target)
    own = [MANIFEST_NAME, WRITTEN_NAME]
    # The marker only when the mover wrote it: a move back into the default
    # folder copies over an older copy, whose own marker stays.
    marker = paths.read_marker(target) or {}
    if marker.get("data_id") == journal.get("data_id") and \
            paths.marker_generation(marker) == int(journal.get("generation") or -1):
        own.append(paths.MARKER_NAME)
    for name in own:
        for left in (name, name + ".tmp"):
            with contextlib.suppress(OSError):
                (target / left).unlink()
    # Empty by now; a file that could not be put back stays in it.
    _remove_empty_dirs(target / ASIDE_NAME)
    editor = _place(target, paths.EDITOR_DATA, home)
    if not is_inside(editor, target) and not same_folder(editor, target):
        _remove_empty_dirs(editor)
    before = journal.get("target_marker_before")
    if isinstance(before, dict) and paths.MARKER_NAME in own:
        try:
            paths.write_json_atomic(target / paths.MARKER_NAME, before)
        except OSError:
            pass
    if journal.get("target_existed"):
        # A folder the person picked that was already there stays (emptied
        # of only what the mover wrote); folders the mover made inside go.
        try:
            inside = [e.path for e in os.scandir(_long(str(target))) if e.is_dir(follow_symlinks=False)]
        except OSError:
            inside = []
        for sub in inside:
            _remove_empty_dirs(Path(sub))
    else:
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
    return {"removed": removed, "kept": str(keep) if keep.is_dir() else _kept(journal)}


def forget_partial_in(home, folder, emit=None) -> bool:
    """Before the app starts from `folder` because its drive is missing
    ("Use the older copy", "Start with an empty library"): when a move that
    stopped was copying into it, that partial copy goes first, so the older
    copy is as it was and no half-moved file ends up in the library. The
    pointer still names the missing folder here; forget_partial refuses the
    folder in use. False when it could not be done."""
    journal = _partial_journal(home)
    if journal is None or not same_folder(journal.get("target") or "", folder):
        return True
    try:
        with _MoverLock(Path(home)):
            kept = forget_partial(home)["kept"]
    except (MoveStopped, OSError):
        return False
    if emit and kept:
        emit({"kept": kept})
    return True


RELOCATED_KEY = "relocated_from"


def settle_relocated(home, data_dir, settings=None) -> dict | None:
    """After "Find my files..." or "Use them" (the same library found under
    another path: a renamed folder, a drive back under another letter), the
    pointer names where the library is now and, in `relocated_from`, where
    it was. What the library stores still names that old place: the library
    database's paths, the editor projects' records and project files, a kept
    old copy's journal, settings.yaml values. Put right once, here, at the
    engine's start before anything opens them, exactly as a move rewrites
    its copy. Only paths inside the old place change; the files themselves
    are never moved or deleted.

    Returns {"rewritten": n} when it ran, None when there was nothing to do.
    A failure leaves `relocated_from` in the pointer, so the next start tries
    again (core.paths.rebase covers anything in between)."""
    if home is None:
        return None
    home = Path(home)
    pointer = paths.read_pointer(home)
    if pointer is None or not pointer.get(RELOCATED_KEY):
        return None
    live = Path(str(data_dir))
    if not same_folder(pointer["path"], live) or not live.is_dir():
        return None
    olds = []
    for old in pointer.get(RELOCATED_KEY) or []:
        if isinstance(old, str) and old and not same_folder(old, live) and not is_inside(live, old):
            olds += paths.root_aliases(old)
    olds = list(dict.fromkeys(olds))
    changed = 0
    if olds:
        for e in _walk(live):
            if e["kind"] != "file":
                continue
            src = e["src"]
            try:
                if _is_sqlite(src):
                    changed += rewrite_database(src, olds, str(live))
                elif e["rel"].lower().endswith(REWRITE_SUFFIXES) and e["size"] <= REWRITE_MAX:
                    if _rewrite_text_file(src, olds, str(live), {}):
                        changed += 1
            except (MoveStopped, OSError, sqlite3.Error):
                continue  # left as it was: rebase still finds it
        if settings is not None and Path(settings).is_file():
            try:
                if _rewrite_text_file(str(settings), olds, str(live), {}):
                    changed += 1
            except (MoveStopped, OSError):
                pass
        journal = read_journal(home)
        if journal:
            moved_journal = False
            for copy in [journal, *(journal.get("earlier") or [])]:
                if isinstance(copy, dict) and copy.get("target") and \
                        any(same_folder(copy["target"], o) for o in olds):
                    copy["target"] = str(live)
                    moved_journal = True
            if moved_journal:
                _write_journal(home, journal)
    pointer.pop(RELOCATED_KEY, None)
    paths.write_json_atomic(home / paths.POINTER_NAME, pointer)
    return {"rewritten": changed}


def fork_library(folder) -> dict | None:
    """Make the library in `folder` one of its own. For an older copy that was
    used while the newer folder was away: from then on each has clips the
    other lacks, so neither is an "older copy" that may be copied over,
    removed or refused. Both can be picked in Settings. The desktop app does
    the same when "Use the older copy" is pressed (storageLocation.ts fork)."""
    marker = paths.read_marker(folder)
    if marker is None or not marker.get("data_id"):
        return None
    marker["forked_from"] = {"data_id": marker["data_id"], "generation": paths.marker_generation(marker)}
    marker["data_id"], marker["generation"] = str(uuid.uuid4()), 0
    paths.write_json_atomic(Path(folder) / paths.MARKER_NAME, marker)
    return marker


def related(a: dict | None, b: dict | None) -> bool:
    """Whether two markers are of one library, or one became its own from it."""
    ids = [{m.get("data_id"), (m.get("forked_from") or {}).get("data_id")} - {None} for m in (a or {}, b or {})]
    return bool(ids[0] & ids[1])


def clips_only_in(con: sqlite3.Connection, folder, other) -> int | None:
    """How many clips of the library `con` is open on, in `folder`, the
    library in `other` does not have. None when that can't be read."""
    def rels(c, root) -> set[str]:
        roots = [os.path.normcase(r) + os.sep for r in paths.root_aliases(root)]
        out = set()
        for (path,) in c.execute("SELECT path FROM clips WHERE path IS NOT NULL"):
            text = os.path.normcase(str(path))
            hit = next((r for r in roots if text.startswith(r)), "")
            out.add(text[len(hit):])
        return out

    try:
        with _ReadOnly(Path(other) / "state.db") as theirs:
            return len(rels(con, folder) - rels(theirs, other))
    except (sqlite3.Error, OSError):
        return None


def use_existing(home, folder, *, current_data_dir) -> dict:
    """Switch to a library already in `folder` (a reinstall, or a library
    from another PC). Copies nothing; only the pointer changes. An older copy
    of the live library is never accepted. Leaving an older copy that was in
    use for the newer folder makes that copy a library of its own first, so
    the clips made in it can still be opened and are never removed."""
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
    drop_abandoned(home)  # while the pointer still says which folder was in use
    if live.get("data_id") == info["data_id"] and not same_folder(folder, current_data_dir):
        fork_library(current_data_dir)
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
    steps `--undo-switch`, `--mark-done` and `--forget-partial FOLDER`. Progress is one JSON object
    a line on stdout. Exit 0 when switched (or the step worked), 2 when it
    stopped, 1 on a usage error."""
    import argparse

    p = argparse.ArgumentParser(prog="move-storage")
    p.add_argument("--to")
    p.add_argument("--source")
    p.add_argument("--settings")
    p.add_argument("--undo-switch", action="store_true")
    p.add_argument("--mark-done", action="store_true")
    p.add_argument("--forget-partial", metavar="FOLDER",
                   help="remove a stopped move's partial copy, when FOLDER is where it went")
    p.add_argument("--parent", type=int, help="the app's process: the move stops when it ends")
    a = p.parse_args(argv)
    home = paths.storage_home()
    if home is None:
        print(json.dumps({"result": "stopped", "reason": "unavailable"}), flush=True)
        return 1

    told = {"result": False, "gone": False}

    def emit(event):
        if told["gone"]:
            return
        try:
            print(json.dumps(event), flush=True)
            if "result" in event:
                told["result"] = True
        except (OSError, ValueError):
            # The app that started this is gone (closed or ended while the
            # move ran): stop at the next check, saying so, never half way
            # through a file.
            told["gone"] = True
            try:
                (Path(home) / CANCEL_NAME).write_text("app_closed", encoding="utf-8")
            except OSError:
                pass

    if a.undo_switch:
        return 0 if undo_switch(home) else 2
    if a.mark_done:
        return 0 if mark_done(home) else 2
    if a.forget_partial:
        return 0 if forget_partial_in(home, a.forget_partial, emit) else 2
    if not a.to:
        p.error("--to is required")
    global _app_gone
    watch = _Watch(a.parent) if a.parent else None
    _app_gone = lambda: told["gone"] or (watch is not None and watch.gone())  # noqa: E731
    try:
        return _cli_move(a, home, emit, told)
    finally:
        _app_gone = None


def _cli_move(a, home, emit, told) -> int:
    source = Path(a.source) if a.source else _current_source(home)
    # Checked again here, not only by the engine before it stopped: the
    # mover acts on nothing the checks would refuse, whoever started it.
    answer = check_target(a.to, data_dir=source, home=home, install_dirs=install_dirs(), estimate=False)
    if answer.get("reason") == "unreadable":
        emit({"result": "stopped", "reason": "unreadable", "detail": answer.get("detail", "")})
        return 2
    if answer["kind"] != "fine":
        emit({"result": "stopped", "reason": "refused", "detail": answer.get("reason") or answer["kind"]})
        return 2
    try:
        run_move(source, answer["final"], home=home, settings=a.settings, emit=emit)
    except MoveStopped as e:
        if not told["result"]:  # stopped before it began (another move running, a partial copy left)
            emit({"result": "stopped", "reason": e.reason, "detail": e.detail})
        return 2
    except Exception as e:
        journal = read_journal(home) or {}
        if switched_to(home, journal):
            # It failed after the switch: the app runs from the new folder.
            with contextlib.suppress(OSError):
                apply_settings(home)
            emit({"result": "switched", "clips": journal.get("clips"), "bytes": journal.get("bytes"),
                  "target": journal.get("target"), "not_moved": journal.get("not_moved") or [],
                  "kept": journal.get("kept") or ""})
            return 0
        reason = "no_space" if _no_space(e) else "copy_error"
        if journal.get("state") == "copying":
            journal["state"] = "stopped"
            journal["reason"] = reason
            journal["detail"] = str(e)
            _write_journal(home, journal)
        emit({"result": "stopped", "reason": reason, "detail": str(e)})
        return 2
    return 0


def _current_source(home) -> Path:
    pointer = paths.read_pointer(home)
    if pointer is not None:
        return Path(pointer["path"])
    return paths.default_data_dir()


if __name__ == "__main__":  # pragma: no cover
    sys.exit(cli(sys.argv[1:]))
