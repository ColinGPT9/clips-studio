"""Watched folders: OBS or Streamlabs finishes a recording, Clips Kitty clips it.

A folder is a watch of its own kind (watches.platform = 'folder', its path as
the key), so its clip settings, publishing, schedule, retries and history are
the ones a watched channel has (server/automation.py). What lives here is only
what a folder needs instead of a channel's feed: listing it every 15 seconds,
telling a finished recording from one still being written, and bringing the
file in the way POST /videos/local does.

A recording is one watch_items row, known by its file name:

    baseline    was already there; clipped only when a person asks
    new         seen, still being written (or not readable yet)
    not_ready   finished, waiting for its turn
    waiting     our copy is whole; the channel watcher queues it from here on
    skipped     the other half of an MKV and MP4 pair, a "-vert" copy, ...
    error       can't be read; looked at again when the file changes

Each step is written down before the next one, so a restart at any point
carries on. How long a file has been quiet is not: after a restart it is
watched again from the start.

The folder is the person's. Nothing here writes, renames, moves, tags or
deletes in it: files are listed, asked about and opened for reading. And a
folder has nothing to do with campaigns: own_settings() and refuse_campaigns().
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import threading
import time
import traceback
import uuid
from dataclasses import dataclass
from pathlib import Path

from fastapi import HTTPException, Request
from pydantic import BaseModel, Field

from core import own_files, queue, storage_hold
from core.paths import cached_source, discard, local_video_id, picked_file

PLATFORM = "folder"
SUFFIXES = (".mkv", ".mp4", ".mov")
# Which half of a pair with the same name is clipped, best first.
_BEST_FIRST = (".mp4", ".mov", ".mkv")

LOOK_SECONDS = 15
# How long a file has to stay the same to be taken for finished: two looks in
# a row. Windows can say whether a program is still writing to it; elsewhere
# nothing can, so it has to stay the same for two looks more.
WINDOWS = os.name == "nt"
QUIET_SECONDS = LOOK_SECONDS - 1 if WINDOWS else 3 * LOOK_SECONDS - 1
# A quiet file that still can't be read after this long is listed as such.
GIVE_UP_SECONDS = 10 * 60
# How often a quiet file FFprobe could not read is tried again until then.
PROBE_AGAIN_SECONDS = 60
# Lengths this close, under the same name, are one recording saved twice.
SAME_LENGTH_SECONDS = 2.0
# Time one look may spend asking FFprobe. The rest is for the next look, so a
# hundred files copied in at once don't hold up the page.
PROBE_BUDGET_SECONDS = 3.0
# Room left free on the app's drive after a recording is brought in.
SPARE_BYTES = 2 * 1024**3
# How many of the newest files are checked for a recording that was already
# running when the folder was added, or when the app started.
NEWEST = 20

ALREADY = "Already clipped in Clips Kitty."
GONE = "It isn't in the folder any more."
OURS = "Made by Clips Kitty."
VERTICAL_COPY = "The vertical copy of a recording. Clip it yourself if you want this one."
NOT_VERTICAL = "Not a vertical recording (this folder is set to Vertical Live)."
STILL_OPEN = ("Another program has this file open and nothing is being added to it. It is taken up when the "
              "program lets go of it, or when a paused recording goes on.")
TOO_LONG = ("The folder and file name are too long for Windows together. Give the file a shorter name, or "
            "move it to a folder higher up.")
BROKEN = ("This file can't be opened as a video. The recording was probably cut off "
          "before it was finished.")
NO_PICTURE = "There is no picture in this file."
NO_LENGTH = ("This file doesn't say how long it is, so the recording was probably cut off. "
             "You can still try to clip it.")
CANT_BRING_IN = "This file can't be used. Save it as an MP4 (H.264) and try again."
HOLD = "Waiting until the recording that is running now is finished."
AFTER = "Waiting for the recording before it."
READYING = "Getting it ready."
NO_ROOM = ("Waiting for room on the drive where Clips Kitty keeps its files. It needs about "
           "{gb} GB free.")
FULL = f"Waiting for room in the queue ({queue.MAX_ACTIVE} videos at most)."

FOLDER_GONE = "This folder can't be found right now. Clips Kitty keeps looking for it."
FOLDER_CLOSED = "Clips Kitty isn't allowed to open this folder."
FOLDER_TROUBLE = "Something went wrong while looking into this folder. Clips Kitty keeps trying."

# Set while a recording is brought in: the data folder is not moved meanwhile
# (server/storage_api.py busy_list).
copying = threading.Event()

_NO_CAMPAIGNS = "Watched folders don't take part in campaigns."


# ---- what a folder watch is --------------------------------------------------


def is_folder(row) -> bool:
    """Whether a watch, or one of its items, belongs to a watched folder."""
    return row["platform"] == PLATFORM


def split(watches) -> tuple[list, list]:
    """(watched folders, watched channels)"""
    return [w for w in watches if is_folder(w)], [w for w in watches if not is_folder(w)]


def asked_for(item) -> bool:
    """A recording a person pressed Clip this on: clipped even while its
    folder is switched off."""
    return is_folder(item) and bool(item["requested"])


def own_settings(settings):
    """A folder's publish settings, with every way to a campaign left out,
    whatever is saved. The one place that decides it: automation.py reads
    settings through here and nowhere else."""
    return settings.model_copy(update={"discord_destination_id": None})


def refuse_campaigns(publish) -> None:
    if publish is not None and own_settings(publish) != publish:
        raise HTTPException(400, _NO_CAMPAIGNS)


def refuse_web_page(item, request: Request, session_secret: str) -> None:
    """A page in the person's browser can post here too, and must not get a
    private recording clipped or published. The app's own window calls itself
    "null", and so does a website's page in a sandbox: the window shows its
    session secret as well (plugins/session.py)."""
    from plugins import session
    from server.projects_api import local_origin

    if not is_folder(item):
        return
    origin = request.headers.get("origin")
    unnamed = (origin or "").strip().lower() in ("null", "file://")
    if (not local_origin(origin, request.headers.get("host"))
            or (unnamed and not session.matches(session_secret, request.headers.get(session.HEADER)))):
        raise HTTPException(403, "Only the app can do that with a recording.")


def footer_values(watch) -> dict:
    """What the caption placeholders say for a recording. Its path is never
    among them: it would put the person's folder names in a public post."""
    return {"{source_url}": "", "{source_channel}": watch["name"] or "", "{source_platform}": ""}


def creator_platform(d, name: str) -> str:
    """Where the creator of a folder is already known, so their recordings
    land on that profile. YouTube for a new one, as for an added file."""
    row = d.conn.execute(
        "SELECT platform FROM platform_accounts WHERE platform_account_id = ? COLLATE NOCASE "
        "ORDER BY platform = 'youtube' DESC, platform_account_id = ? DESC LIMIT 1",
        ((name or "").strip(), (name or "").strip()),
    ).fetchone()
    return row["platform"] if row else "youtube"


def view_recording(out: dict, item, *, held: bool) -> None:
    """What a recording says differently from a channel's video. `held`: its
    job is in the queue and may not start now."""
    if held:
        out["reason"] = HOLD
    out["file"] = item["file_name"]
    out["gone"] = bool(item["file_gone"])
    out["url"] = ""  # a file on this PC, not a link
    if item["state"] == "not_ready":
        out["status"] = "waiting_for_queue"
    out["publish_error"] = (out["publish_error"] or "").replace("this channel", "this folder")


def patched(body, watch) -> dict:
    """The fields of PATCH /automation/watches/{id} that work differently for
    a folder."""
    refuse_campaigns(body.publish)
    fields: dict = {}
    if body.name is not None and not body.name.strip():
        fields["name"] = ""  # the creator is optional
    if body.enabled and not watch["enabled"]:
        # Switched on again: what is there now was already there.
        fields["last_ok_poll_at"] = 0
    return fields


class FoldersOnly:
    """The database as the channel watcher's steps read it, holding nothing
    but watched folders. For when watching channels is off and a folder is
    not: each folder has its own On/Off."""

    def __init__(self, d):
        self._d = d

    def __getattr__(self, name):
        return getattr(self._d, name)

    def watch_items(self, **kwargs):
        if kwargs.get("folders") is False:
            return []
        return self._d.watch_items(**{**kwargs, "folders": True})

    def list_watches(self):
        return split(self._d.list_watches())[0]


def carry_on(watcher, d, now: float) -> None:
    """The steps after "our copy is whole", for folders alone."""
    only = FoldersOnly(d)
    if not only.list_watches():
        return
    watcher._queue_waiting(only)
    watcher._retry_failed_runs(only, now)
    watcher._retry_rejected_posts(only, now)
    watcher._pin_old_watches(only, now)
    watcher._decide_publishing(only)
    watcher._free_disk(only)
    watcher._notice_posts(only)


# ---- looking at files ---------------------------------------------------------


def listing(path: str) -> dict[str, tuple[int, int]]:
    """{file name: (size, modified time)} of the videos in the folder itself.
    Raises OSError when the folder can't be listed. A name that is no text
    (half an emoji, where a title was cut off) can't be written down: left out."""
    found = {}
    with os.scandir(path) as entries:
        for entry in entries:
            name = entry.name
            if name.startswith(".") or not name.lower().endswith(SUFFIXES):
                continue
            try:
                name.encode()
                if entry.is_file():
                    found[name] = _like(entry.stat())
            except (OSError, UnicodeEncodeError):
                continue  # gone between the two calls, or no text
    return found


def is_open(path: str) -> bool:
    """Whether a program has the file open for writing, or keeps it to itself.
    Asked the way Windows answers it: opening it for reading while allowing no
    writers is refused when there is one. The handle is closed at once, and
    nothing is read. Elsewhere there is no such answer, so False."""
    if not WINDOWS:
        return False
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateFileW.restype = wintypes.HANDLE
    kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                                     wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    full = os.path.abspath(path)
    if not full.startswith("\\\\"):
        full = "\\\\?\\" + full  # a path past 260 characters too
    generic_read, share_read, share_delete, open_existing = 0x80000000, 0x1, 0x4, 3
    handle = kernel32.CreateFileW(full, generic_read, share_read | share_delete, None, open_existing, 0, None)
    if handle not in (None, wintypes.HANDLE(-1).value):
        kernel32.CloseHandle(handle)
        return False
    return ctypes.get_last_error() in (32, 33)  # sharing violation, lock violation


def probe(path: str) -> dict:
    """{"codec", "width", "height", "seconds"} as FFprobe reads them, "codec"
    "" for a file with no picture, {} for one it can't open."""
    from core.binaries import ffprobe

    try:
        r = subprocess.run(
            [ffprobe(), "-v", "error", "-select_streams", "v:0", "-show_entries",
             "stream=codec_name,width,height:format=duration", "-of", "json", path],
            capture_output=True, encoding="utf-8", errors="replace", timeout=30,
        )
        if r.returncode != 0:
            return {}
        got = json.loads(r.stdout or "{}")
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}
    stream = (got.get("streams") or [{}])[0]
    try:
        seconds = float((got.get("format") or {}).get("duration") or 0)
    except ValueError:
        seconds = 0.0
    return {"codec": stream.get("codec_name") or "", "width": int(stream.get("width") or 0),
            "height": int(stream.get("height") or 0), "seconds": max(0.0, seconds)}


def _key(name: str) -> str:
    return os.path.normcase(name)


def _stem(name: str) -> str:
    return _key(os.path.splitext(name)[0])


def _rank(name: str) -> int:
    return _BEST_FIRST.index(os.path.splitext(name)[1].lower())


def _volume(path: str) -> str:
    """The disk a folder is on, so another one that got the same letter is not
    taken for it. Only Windows gives a number that stays the same."""
    if not WINDOWS:
        return ""
    try:
        return str(os.stat(path).st_dev)
    except OSError:
        return ""


# ---- which folders may be watched ----------------------------------------------


def _same(a: str, b: str) -> bool:
    try:
        return os.path.samefile(a, b)
    except OSError:
        return os.path.normcase(os.path.abspath(a)) == os.path.normcase(os.path.abspath(b))


def _within(path: str, parent: str) -> bool:
    try:
        one, other = os.path.normcase(os.path.realpath(path)), os.path.normcase(os.path.realpath(parent))
        return os.path.commonpath([one, other]) == other
    except (OSError, ValueError):  # ValueError: two drives
        return False


def allowed(raw: str, *, data_dir=None, export_folder: str = "") -> str:
    """The folder to watch, or a 400 with one sentence saying why not."""
    text = (raw or "").strip()
    if text.startswith(("\\\\", "//")):
        raise HTTPException(400, "Clips Kitty can't watch a network address. Give the network folder "
                                 "a drive letter in Windows first.")
    if not text or "\x00" in text or len(text) > 1000 or not os.path.isabs(text):
        raise HTTPException(400, "Pick a folder.")
    path = os.path.abspath(text)
    if not os.path.isdir(path):
        raise HTTPException(400, "That folder doesn't exist.")
    real = os.path.realpath(path)  # a link to a whole drive is one, too
    if any(os.path.ismount(p) or os.path.dirname(p) == p for p in (path, real)):
        raise HTTPException(400, "That's a whole drive. Pick the folder your recordings are saved in.")
    if data_dir is not None and _within(path, str(data_dir)):
        raise HTTPException(400, "That's where Clips Kitty keeps its own files. Pick the folder your "
                                 "recordings are saved in.")
    if export_folder and os.path.isabs(export_folder) and _same(path, export_folder):
        raise HTTPException(400, "That's the folder your finished clips are exported to, so they would be "
                                 "clipped again. Pick another folder for one of the two.")
    try:
        listing(path)
    except OSError as e:
        raise HTTPException(400, FOLDER_CLOSED) from e
    return path


# ---- the watcher ----------------------------------------------------------------


@dataclass
class _Seen:
    """What the last looks at an unfinished file found. In memory only."""

    size: int
    mtime: int
    since: float  # when it was first seen like this
    grew: bool = False  # it looked different before
    facts: dict | None = None
    probed_at: float = float("-inf")


class FolderWatcher(threading.Thread):
    """Looks into each watched folder every 15 seconds and takes finished
    recordings as far as `waiting`. The channel watcher does the rest."""

    def __init__(self, db, watcher, *, data_dir=None, broadcaster, clock=time.time, probe=probe,
                 is_open=is_open, in_background=True):
        super().__init__(daemon=True, name="folder-watcher")
        self._db = db
        self._watcher = watcher
        self._data_dir = Path(data_dir) if data_dir is not None else None
        self._broadcaster = broadcaster
        self._clock = clock
        self._probe = probe
        self._is_open = is_open
        self._in_background = in_background
        # Held by a look, and by whoever changes or removes a folder.
        self.lock = threading.RLock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._seen: dict[int, _Seen] = {}          # item id -> its last looks
        self._recording: dict[int, dict[str, _Seen | None]] = {}  # watch id -> known files a program has open
        self._busy: dict[int, bool] = {}           # watch id -> something is being written there
        self._last: dict[int, dict] = {}           # watch id -> what the last look found
        self._looked: dict[int, float] = {}        # watch id -> the last look that worked
        self._bringing_in = 0                      # the item whose copy is being made, 0 for none
        self._looked_once = False                  # every folder was looked at since the app started

    # -- the thread --

    def wake(self) -> None:
        self._wake.set()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def run(self) -> None:
        while not self._stop.is_set():
            busy = True
            try:
                busy = self.tick()
            except Exception:
                traceback.print_exc()  # must outlive any one failure
            # Asleep until something changes when there is no folder to look at.
            self._wake.wait(timeout=LOOK_SECONDS if busy else None)
            self._wake.clear()

    def tick(self) -> bool:
        """One look at every folder. False when there is nothing to look at."""
        if storage_hold.held() or self._data_dir is None:
            return True
        d = self._db()
        try:
            with self.lock:
                held = self.hold()
                watches = split(d.list_watches())[0]
                looked = [self._look(d, w) for w in watches]
                for gone in set(self._busy) - {w["id"] for w in watches}:
                    del self._busy[gone]  # removed while something was recorded there
                self._looked_once = True
                self._next(d)
            if held and not self.hold():
                self._watcher.wake()
            return any(looked)
        finally:
            d.close()

    # -- may a recording be clipped now? --
    #
    # Asked by everything that brings one closer to the graphics card: before
    # its copy (_next), before it is queued (may_queue) or queued again
    # (automation.py _retry_failed_runs), and before its job starts, whatever
    # put that in the queue (held_jobs, asked by server/jobs.py).

    def hold(self) -> str:
        """Why no recording may be clipped now, "" when one may: something is
        being recorded, or nobody has looked yet since the app started."""
        return HOLD if any(list(self._busy.values())) else "" if self._looked_once else READYING

    def may_queue(self, d, watch, item) -> bool:
        """Whether a `waiting` recording may go into the queue now."""
        if not (watch["last_ok_poll_at"] or item["requested"]):
            return False  # switched on again a moment ago: the first look decides about it
        now = d.get_watch_item(item["id"])  # that look may just have done so
        if now is None or now["state"] != "waiting":
            return False
        why = self.hold()
        if why and now["reason"] != why:
            self._set(d, item, reason=why)
            self._changed()
        return not why

    def held_jobs(self, d) -> tuple[int, ...]:
        """The queued jobs of recordings that may not start now."""
        if not self.hold():
            return ()
        return tuple(r["id"] for r in d.conn.execute(
            "SELECT j.id FROM jobs j JOIN watch_items i ON i.job_id = j.id "
            "WHERE i.platform = ? AND i.state = 'queued' AND j.status = 'queued'", (PLATFORM,)))

    # -- one folder --

    def _look(self, d, watch) -> bool:
        """False when the folder is off and nothing in it was asked for. What
        goes wrong in one folder never keeps the others from being looked at."""
        try:
            return self._look_into(d, watch)
        except Exception:
            traceback.print_exc()
            self._lost(d, watch, FOLDER_TROUBLE)
            return True

    def _look_into(self, d, watch) -> bool:
        watch_id, now = watch["id"], self._clock()
        if not watch["enabled"]:
            self._busy.pop(watch_id, None)
            if not d.conn.execute("SELECT 1 FROM watch_items WHERE watch_id = ? AND requested = 1 "
                                  "AND state IN ('new', 'not_ready') LIMIT 1", (watch_id,)).fetchone():
                return False
        path = watch["channel_key"]
        try:
            there = listing(path)
        except OSError as e:
            self._lost(d, watch, FOLDER_CLOSED if isinstance(e, PermissionError) else FOLDER_GONE)
            return True
        if watch["enabled"] and not self._same_as_before(d, watch, there):
            self._list(d, watch, there, now)
            self._last[watch_id] = there
        busy = self._files_in_use(d, watch, there)
        self._busy[watch_id] = self._finish(d, watch, now) or busy
        self._looked[watch_id] = now
        if watch["last_error"]:
            d.set_watch(watch_id, last_error="")
            self._changed()
        return True

    def _same_as_before(self, d, watch, there: dict) -> bool:
        """Nothing came, went or changed since the last look, which is nearly
        every look: a folder with thousands of recordings costs next to
        nothing while nobody is recording."""
        return bool(watch["last_ok_poll_at"]) and self._last.get(watch["id"]) == there and not d.conn.execute(
            "SELECT 1 FROM watch_items WHERE watch_id = ? AND state = 'error' LIMIT 1", (watch["id"],)).fetchone()

    def _lost(self, d, watch, why: str) -> None:
        """The folder can't be read: said once, and nothing it held is touched."""
        self._busy.pop(watch["id"], None)
        self._last.pop(watch["id"], None)  # it may be another disk that comes back
        if watch["last_error"] != why:
            d.set_watch(watch["id"], last_error=why)
            self._watcher._say(f"{_folder_name(watch)}: {why}", "error")
            self._changed()

    def _list(self, d, watch, there: dict, now: float) -> None:
        """Compare what is in the folder with what was known, in one write."""
        from server.automation import watch_options

        watch_id = watch["id"]
        if not watch["last_ok_poll_at"]:
            self._drop_waiting(d, watch_id)
        volume = _volume(watch["channel_key"])
        flag = f"folder_watch:{watch_id}"
        saved = d.get_flag(flag, "")
        first = not watch["last_ok_poll_at"] or bool(saved and volume and saved != volume)
        known = {_key(r["file_name"]): r for r in d.conn.execute(
            "SELECT id, file_name, file_size, file_mtime, file_gone, state, reason, requested FROM watch_items "
            "WHERE watch_id = ? AND file_name != ''", (watch_id,))}
        by_key = {_key(name): name for name in there}
        fresh = [by_key[k] for k in by_key if k not in known]
        missing = [r for k, r in known.items() if k not in by_key and r["id"] != self._bringing_in
                   and (not r["file_gone"] or r["state"] in ("new", "not_ready"))]
        changes = [(r, by_key[k]) for k, r in known.items() if k in by_key and (
            r["file_gone"] or r["state"] == "error" or (first and _undecided(r))
            or (r["state"] not in ("new", "not_ready") and there[by_key[k]] != (r["file_size"], r["file_mtime"])))]
        if not (first or fresh or missing or changes):
            return
        vertical = watch_options(watch).get("vertical_live")  # then the vertical copy is the one to clip
        added, touched = [], False
        with d.transaction():
            # A new name for a file already known: the size and time it had.
            if fresh:
                same = {}
                for r in known.values():
                    if r["file_size"] and r["file_mtime"]:
                        same.setdefault((r["file_size"], r["file_mtime"]), r)
            for name in sorted(fresh, key=lambda n: (there[n][1], n)):
                size, mtime = there[name]
                twin = same.get((size, mtime))
                if twin is not None and _key(twin["file_name"]) not in by_key:
                    if _undecided(twin) or (twin["state"] == "skipped" and twin["reason"] == GONE):
                        d._write("UPDATE watch_items SET state = ?, reason = '' WHERE id = ?",
                                 ("baseline" if first else "new", twin["id"]))
                    d._write("UPDATE watch_items SET file_name = ?, file_gone = 0, title = ? WHERE id = ?",
                             (name, _title(name), twin["id"]))
                    missing = [r for r in missing if r["id"] != twin["id"]]
                    same.pop((size, mtime))
                elif first:
                    self._add(d, watch, name, size, mtime, now, "baseline", "")
                elif twin is not None:
                    self._add(d, watch, name, size, mtime, now, "skipped", f"A copy of {twin['file_name']}.")
                elif own_files.is_own(os.path.join(watch["channel_key"], name)):
                    self._add(d, watch, name, size, mtime, now, "skipped", OURS)
                elif _stem(name).endswith("-vert") and not vertical:
                    self._add(d, watch, name, size, mtime, now, "skipped", VERTICAL_COPY)
                else:
                    self._add(d, watch, name, size, mtime, now, "new", "")
                    added.append(name)
                touched = True
            for r in missing:
                d._write("UPDATE watch_items SET file_gone = 1 WHERE id = ?", (r["id"],))
                if r["state"] in ("new", "not_ready"):
                    d._write("UPDATE watch_items SET state = 'skipped', reason = ? WHERE id = ?", (GONE, r["id"]))
                    self._seen.pop(r["id"], None)
                touched = True
            for r, name in changes:
                size, mtime = there[name]
                same_file = (size, mtime) == (r["file_size"], r["file_mtime"])
                if r["file_gone"]:
                    touched = True
                    if same_file:
                        d._write("UPDATE watch_items SET file_gone = 0 WHERE id = ?", (r["id"],))
                        if r["state"] == "skipped" and r["reason"] == GONE:
                            d._write("UPDATE watch_items SET state = ?, reason = '' WHERE id = ?",
                                     ("baseline" if first else "new", r["id"]))
                    else:  # another recording under a name that was free again
                        d._write("UPDATE watch_items SET file_name = '' WHERE id = ?", (r["id"],))
                        self._add(d, watch, name, size, mtime, now, "baseline" if first else "new", "")
                        if not first:
                            added.append(name)
                elif r["state"] == "error" and not first:
                    # Asked for itself: a listing is behind while a file is open.
                    full = os.path.join(watch["channel_key"], name)
                    now_like = _stat(full)
                    if now_like is None:
                        continue
                    if now_like != (r["file_size"], r["file_mtime"]) or (
                            r["reason"] == STILL_OPEN and not self._is_open(full)):
                        d._write("UPDATE watch_items SET state = 'new', reason = '' WHERE id = ?", (r["id"],))
                        touched = True
                elif _undecided(r):  # first look
                    d._write("UPDATE watch_items SET state = 'baseline', reason = '' WHERE id = ?", (r["id"],))
                    self._seen.pop(r["id"], None)
                    touched = True
                elif not same_file:
                    # Already dealt with, and still is: only what it looks like
                    # now is kept, so a new name is not taken for a new file.
                    d._write("UPDATE watch_items SET file_size = ?, file_mtime = ?, published_at = ? WHERE id = ?",
                             (size, mtime, mtime / 1e9, r["id"]))
                    if watch_id in self._recording:  # perhaps a recorder saving over it
                        self._recording[watch_id][name] = _Seen(size, mtime, since=now, grew=True)
            if first:
                d._write("UPDATE watches SET last_ok_poll_at = ? WHERE id = ?", (now, watch_id))
                if volume:
                    d._write("INSERT INTO app_state (key, value) VALUES (?, ?) "
                             "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (flag, volume))
        if first:
            self._recording.pop(watch_id, None)  # look again which of them is being written
            self._watcher._say(f"Now watching the folder {_folder_name(watch)}."
                               + (" What is in it already is only listed." if there else ""), "info")
        for name in added[:5]:
            self._watcher._say(f"New recording in {_folder_name(watch)}: {_quoted(name)}", "found")
        if first or touched:
            self._changed()

    def _drop_waiting(self, d, watch_id: int) -> None:
        """The folder was switched off while our copy of a recording waited for
        its turn, and is switched on again: that one was already there, too.
        Our copy goes, unless the video is used for something else."""
        for item in d.conn.execute("SELECT id, video_id FROM watch_items WHERE watch_id = ? AND state = 'waiting' "
                                   "AND requested = 0", (watch_id,)).fetchall():
            d.set_watch_item(item["id"], state="baseline", reason="")
            video_id = item["video_id"]
            if d.video_status(video_id) == "queued" and not d.conn.execute(
                    "SELECT 1 FROM jobs WHERE video_id = ? LIMIT 1", (video_id,)).fetchone():
                discard(cached_source(self._data_dir / "downloads", video_id))
                d.delete_video(video_id)

    def _add(self, d, watch, name: str, size: int, mtime: int, now: float, state: str, reason: str) -> None:
        from core.state import _now

        if state == "new":
            # As it is, not as listed: _finish tells by it whether it grew since.
            size, mtime = _stat(os.path.join(watch["channel_key"], name)) or (size, mtime)
        stamp = _now()
        # The id a file goes by in the app depends on its size and time, so it
        # gets that one when it is finished. Until then, one of its own.
        d._write(
            "INSERT INTO watch_items (watch_id, platform, video_id, title, published_at, detected_at, state, "
            "reason, file_name, file_size, file_mtime, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (watch["id"], PLATFORM, f"folder_{uuid.uuid4().hex}", _title(name), mtime / 1e9, now, state, reason,
             name, size, mtime, stamp, stamp))

    def _files_in_use(self, d, watch, there: dict) -> bool:
        """Whether a file that is already known is being written now: OBS was
        recording when the folder was added, or when the app started. One that
        a program only keeps open, and that never grows, holds the others for
        as long as a new one would (_finish)."""
        watch_id, path, now = watch["id"], watch["channel_key"], self._clock()
        known = self._recording.get(watch_id)
        if known is None:
            known = dict.fromkeys(sorted(there, key=lambda n: there[n][1], reverse=True)[:NEWEST])
        elif not known:
            return False
        still, busy = {}, False
        for name, seen in known.items():
            full = os.path.join(path, name)
            if name not in there or not self._written_now(full):
                continue
            like = _stat(full) or there[name]
            if seen is None or now < seen.since:  # the PC's clock was set back
                seen = _Seen(*like, since=now, grew=bool(seen and seen.grew))
            elif (seen.size, seen.mtime) != like:
                seen = _Seen(*like, since=now, grew=True)
            still[name] = seen
            busy = busy or seen.grew or now - seen.since < GIVE_UP_SECONDS
        self._recording[watch_id] = still
        return busy

    def _written_now(self, full: str) -> bool:
        if WINDOWS:
            return self._is_open(full)
        like = _stat(full)
        return like is not None and abs(time.time() - like[1] / 1e9) < QUIET_SECONDS

    # -- is it finished? --

    def _finish(self, d, watch, now: float) -> bool:
        """Look at each unfinished recording. True when one is being written."""
        writing = False
        until = time.monotonic() + PROBE_BUDGET_SECONDS
        for item in d.conn.execute(
            "SELECT * FROM watch_items WHERE watch_id = ? AND state IN ('new', 'not_ready') AND file_gone = 0 "
            "ORDER BY requested DESC, id", (watch["id"],),
        ).fetchall():
            if item["id"] == self._bringing_in or not (watch["enabled"] or item["requested"]):
                continue
            full = os.path.join(watch["channel_key"], item["file_name"])
            like = _stat(full)
            if like is None:
                if _too_long(full):  # it is there, and Windows doesn't let us at it
                    self._cant_read(d, item, (item["file_size"], item["file_mtime"]), TOO_LONG)
                continue  # the next listing says so
            seen = self._seen.get(item["id"])
            if seen is None and item["state"] == "not_ready" and like == (item["file_size"], item["file_mtime"]):
                continue  # finished before a restart, and the same file still
            if seen is None or (seen.size, seen.mtime) != like or now < seen.since:  # the PC's clock was set back
                seen = self._seen[item["id"]] = _Seen(*like, since=now)
            quiet = now - seen.since
            if quiet < QUIET_SECONDS:
                writing = True
                if item["state"] == "not_ready":  # a recorder came back to it
                    self._set(d, item, state="new", reason="")
                continue
            if item["state"] == "not_ready":
                continue
            if self._is_open(full):
                # One that grew since it was first listed is a paused recording,
                # however long the pause, and after a restart too.
                if quiet >= GIVE_UP_SECONDS and like == (item["file_size"], item["file_mtime"]):
                    self._cant_read(d, item, like, STILL_OPEN)
                else:
                    writing = True
                continue
            if seen.facts is None or (not _usable(seen.facts, item) and now - seen.probed_at >= PROBE_AGAIN_SECONDS):
                if time.monotonic() > until:
                    continue  # the next look goes on from here
                seen.facts, seen.probed_at = self._probe(full), now
            if _usable(seen.facts, item):
                self._finished(d, watch, item, like, seen.facts)
            elif quiet >= GIVE_UP_SECONDS or item["requested"]:
                self._cant_read(d, item, like, BROKEN if not seen.facts else
                                NO_PICTURE if not seen.facts["codec"] else NO_LENGTH)
        return writing

    def _cant_read(self, d, item, like: tuple[int, int], why: str) -> None:
        self._set(d, item, state="error", reason=why, file_size=like[0], file_mtime=like[1], requested=0)
        self._watcher._say(f"{_quoted(item['file_name'])} can't be clipped: {why}", "error")

    def _finished(self, d, watch, item, like: tuple[int, int], facts: dict) -> None:
        """It is whole. Clip it, unless it is one of ours, the wrong shape for
        this folder, or the other half of a pair."""
        from core import modes
        from server.automation import watch_options

        if d.get_watch_item(item["id"])["state"] != "new":
            return  # its other half was looked at a moment ago, and won
        shape = modes.orientation(facts["width"], facts["height"])
        same = {"file_size": like[0], "file_mtime": like[1], "published_at": like[1] / 1e9,
                "source_duration": facts["seconds"], "orientation": shape}
        same = {k: v for k, v in same.items() if item[k] != v}  # nothing to write again each look
        reason = ""
        if not item["requested"]:
            if own_files.is_own(os.path.join(watch["channel_key"], item["file_name"])):
                reason = OURS
            elif shape != "vertical" and watch_options(watch).get("vertical_live"):
                reason = NOT_VERTICAL
            else:
                reason = self._other_half(d, watch, item, facts["seconds"])
                if reason is None:
                    self._set(d, item, **same)
                    return  # the other half is still being written: decided when it is done
        if reason:
            self._set(d, item, state="skipped", reason=reason, **same)
            self._watcher._say(f"Not clipping {_quoted(item['file_name'])}: {reason}", "info")
        else:
            self._set(d, item, state="not_ready", reason="", **same)

    def _other_half(self, d, watch, item, seconds: float) -> str | None:
        """OBS and Streamlabs can save one recording as MKV and as MP4. ""
        when this one should be clipped, the reason when it should not, None
        when the other one isn't finished yet."""
        stem = _stem(item["file_name"])
        mine = (_rank(item["file_name"]), item["file_name"])
        others = [r for r in d.conn.execute(
            "SELECT * FROM watch_items WHERE watch_id = ? AND id != ? AND file_name != ''",
            (watch["id"], item["id"])) if _stem(r["file_name"]) == stem]
        for other in others:
            if other["state"] == "error" or (
                    other["state"] == "skipped" and other["reason"] in (GONE, OURS, _same_as(item))):
                continue  # not clipped, or left out because of this very one
            length = other["source_duration"]
            if other["state"] == "new":
                length = self._whole(other)
                if not length:
                    return None
            if not length and not other["file_gone"]:
                full = os.path.join(watch["channel_key"], other["file_name"])
                length = 0 if self._is_open(full) else self._probe(full).get("seconds") or 0
                if not length:
                    continue  # it can't be read, so it can't be the one that was clipped
                self._set(d, other, source_duration=length)
            # One that is gone and was never measured is taken for the same: a
            # recording that was already there is never made new by its name.
            if length and abs(length - seconds) > SAME_LENGTH_SECONDS:
                continue
            if (other["state"] in ("new", "not_ready") and not other["requested"]
                    and other["id"] != self._bringing_in and mine < (_rank(other["file_name"]), other["file_name"])):
                self._set(d, other, state="skipped", reason=_same_as(item))
                continue
            return _same_as(other)
        return ""

    def _whole(self, item) -> float:
        """The length of a recording that is finished but not decided about
        yet, 0 for one still being written."""
        seen = self._seen.get(item["id"])
        if seen is None or self._clock() - seen.since < QUIET_SECONDS or not _usable(seen.facts, item):
            return 0.0
        return seen.facts["seconds"]

    # -- one at a time --

    def _next(self, d) -> None:
        """Bring in the next finished recording, unless something is being
        recorded or the one before it isn't done. One at a time, so that a
        recording started in between is noticed before the next one."""
        rows = d.conn.execute(
            "SELECT i.*, w.channel_key, w.name FROM watch_items i JOIN watches w ON w.id = i.watch_id "
            "WHERE i.platform = ? AND i.state = 'not_ready' AND i.file_gone = 0 AND (w.enabled = 1 OR i.requested = 1) "
            "ORDER BY i.requested DESC, i.id", (PLATFORM,),
        ).fetchall()
        if not rows:
            return
        why = self.hold()
        if why:
            pass
        elif self._bringing_in or self._one_under_way(d):
            why = AFTER
        elif queue.capacity(d) <= 0:
            why = FULL
        for n, item in enumerate(rows):
            if item["id"] == self._bringing_in:
                continue
            reason = why or (self._no_room(item) if n == 0 else AFTER)
            if not reason:
                self._start_bringing_in(d, item)
            elif item["reason"] != reason:
                self._set(d, item, reason=reason)

    def _one_under_way(self, d) -> bool:
        """The recording before is not done. One of a folder that was switched
        on again and has not been found since doesn't count (may_queue)."""
        return d.conn.execute(
            "SELECT 1 FROM watch_items i JOIN watches w ON w.id = i.watch_id LEFT JOIN jobs j ON j.id = i.job_id "
            "WHERE i.platform = ? AND ((i.state = 'waiting' "
            "AND ((w.enabled = 1 AND w.last_ok_poll_at > 0) OR i.requested = 1)) "
            "OR (i.state = 'queued' AND j.status IN ('queued', 'running'))) LIMIT 1", (PLATFORM,),
        ).fetchone() is not None

    def _no_room(self, item) -> str:
        """Our copy needs as much room as the recording itself."""
        need = int(item["file_size"] * 1.02) + SPARE_BYTES
        try:
            free = shutil.disk_usage(self._data_dir).free
        except OSError:
            return ""
        return NO_ROOM.format(gb=max(1, round(need / 1024**3))) if free < need else ""

    def _start_bringing_in(self, d, item) -> None:
        self._bringing_in = item["id"]
        copying.set()
        self._set(d, item, reason=READYING)
        if self._in_background:
            threading.Thread(target=self._bring_in, args=(item,), daemon=True, name="folder-import").start()
        else:
            self._bring_in(item)

    def _bring_in(self, item) -> None:
        """Make our own whole copy, as POST /videos/local does: same id, same
        import, written under another name until it is complete."""
        from server import unfinished

        d = self._db()
        try:
            with unfinished.during("video", after="carries_on"):
                self._copy(d, item)
        except Exception as e:
            traceback.print_exc()
            self._still(d, item, state="error", reason=CANT_BRING_IN)
            self._watcher._say(f"{_quoted(item['file_name'])} couldn't be brought in: {str(e)[:200]}", "error")
        finally:
            d.close()
            self._bringing_in = 0
            copying.clear()
            self._changed()
            self._watcher.wake()
            self.wake()

    def _copy(self, d, item) -> None:
        from video.encoding import import_local_source

        full = os.path.join(item["channel_key"], item["file_name"])
        like = (item["file_size"], item["file_mtime"])
        picked = picked_file(full, SUFFIXES)
        if picked is None or _like(picked[2]) != like:
            self._still(d, item, state="new", reason="")  # changed or gone: looked at again
            return
        src, _suffix, st = picked
        video_id = local_video_id(src, st)
        if d.video_status(video_id) == "done":
            self._still(d, item, state="skipped", reason=ALREADY, requested=0)
            return
        ours_before = d.video_status(video_id) is not None
        dest = self._data_dir / "downloads" / f"{video_id}.mp4"
        dest.parent.mkdir(parents=True, exist_ok=True)
        facts = self._probe(str(src))
        made = import_local_source(src, dest, facts.get("codec") or "")
        if not made:
            if self._no_room(item):
                return  # stays in line: the next look says how much room it needs
            self._still(d, item, state="error", reason=CANT_BRING_IN, requested=0)
            self._watcher._say(f"{_quoted(item['file_name'])} can't be clipped: {CANT_BRING_IN}", "error")
            return
        row = d.get_watch_item(item["id"])
        if _stat(full) != like or row is None or row["state"] != "not_ready":
            # Written to while it was read, or skipped or removed meanwhile.
            if not ours_before:
                discard(dest)
            self._still(d, item, state="new", reason="")
            return
        d.upsert_video(video_id, title=item["title"], channel_name=(item["name"] or "").strip(),
                       duration=facts.get("seconds") or 0.0)
        try:
            d._write("UPDATE watch_items SET video_id = ?, url = ?, state = 'waiting', reason = '' "
                     "WHERE id = ? AND state = 'not_ready'", (video_id, f"local:{video_id}", item["id"]))
        except sqlite3.IntegrityError:  # the same file is on the list once more
            self._still(d, item, state="skipped", reason=ALREADY, requested=0)

    # -- what the page asks for --

    def changed(self, d, before, after) -> None:
        """A folder's settings were saved."""
        from server.automation import watch_creator

        if after["name"] and after["name"] != before["name"]:
            watch_creator(d, after, create=True)
        if after["enabled"] and not after["last_ok_poll_at"]:
            # Now, not at the next look: what is there at this moment was
            # already there, and anything after it is new.
            with self.lock:
                self._look(d, d.get_watch(after["id"]))
        self.wake()

    def clip_this(self, d, item) -> None:
        """Clip a recording that was already there, or one that was set aside."""
        watch = d.get_watch(item["watch_id"])
        full = os.path.join(watch["channel_key"], item["file_name"]) if watch and item["file_name"] else ""
        like = _stat(full) if full else None
        if like is None and full and _too_long(full):
            raise HTTPException(409, TOO_LONG)
        if like is None:
            raise HTTPException(409, "That recording isn't in the folder any more." if watch is None
                                or os.path.isdir(watch["channel_key"]) else FOLDER_GONE)
        with self.lock:
            self._set(d, item, state="new", reason="", requested=1, file_gone=0)
            quiet = time.time() - like[1] / 1e9 > 60  # an old file needs no watching first
            self._seen[item["id"]] = _Seen(*like, since=self._clock() - (QUIET_SECONDS if quiet else 0))
        self.wake()

    def looked_at(self, watch_id: int) -> float:
        return self._looked.get(watch_id, 0)

    # -- small things --

    def _set(self, d, item, **fields) -> None:
        d.set_watch_item(item["id"], **fields)
        if "state" in fields:
            if fields["state"] != "new":
                self._seen.pop(item["id"], None)
            self._changed()

    def _still(self, d, item, **fields) -> None:
        """Change a row only while it is where it was left: a person may have
        skipped it, or removed the folder, while its copy was made."""
        row = d.get_watch_item(item["id"])
        if row is not None and row["state"] == "not_ready":
            self._set(d, item, **fields)

    def _changed(self) -> None:
        self._broadcaster.publish({"type": "automation"})


def _like(st) -> tuple[int, int]:
    """(size, modified time in ns), the time held to what the database takes:
    a file can claim to be from the year 30000."""
    return st.st_size, max(-(1 << 63), min(st.st_mtime_ns, (1 << 63) - 1))


def _too_long(full: str) -> bool:
    return WINDOWS and len(os.path.abspath(full)) >= 260


def _stat(full: str) -> tuple[int, int] | None:
    """(size, modified time) from the file itself. A folder's listing can be
    hours behind for a file that is still open."""
    try:
        return _like(os.stat(full))
    except OSError:
        return None


def _undecided(row) -> bool:
    """Not clipped and not asked for: "already there" when its folder is
    switched on again."""
    return row["state"] in ("new", "not_ready", "error") and not row["requested"]


def _usable(facts: dict | None, item) -> bool:
    """A picture and a length. When a person asked for it, a picture will do:
    a recording cut off by a crash has no length, and often plays fine."""
    return bool(facts and facts["codec"] and (facts["seconds"] > 0 or item["requested"]))


def _title(name: str) -> str:
    return os.path.splitext(name)[0]


def _same_as(item) -> str:
    return f"The same recording as {item['file_name']}."


def _folder_name(watch) -> str:
    return os.path.basename(watch["channel_key"]) or watch["channel_key"]


def _quoted(name: str) -> str:
    from server.automation import _quoted as quoted

    return quoted(name)


# ---- routes ------------------------------------------------------------------------


class FolderIn(BaseModel):
    path: str = Field(min_length=1, max_length=1000)
    # Whose recordings they are, for the Creators page. Optional.
    creator: str = Field(default="", max_length=100)
    # The same as a watched channel's (POST /automation/watches).
    publish: dict | None = None
    options: dict | None = None
    preset: str | None = None
    # Where the app exports finished clips, refused as a folder to watch.
    export_folder: str = Field(default="", max_length=1000)


def install(app, *, db, watcher, broadcaster, worker, options_from, pinned, data_dir=None) -> None:
    from server.automation import PublishSettings, view_item, view_watch, watch_creator
    from server.integrations import PRESETS

    def view(d, watch) -> dict:
        shown = view_watch(d, watch)
        if shown["counts"].get("baseline"):
            shown["counts"]["baseline"] = d.conn.execute(
                "SELECT COUNT(*) FROM watch_items WHERE watch_id = ? AND state = 'baseline' AND file_gone = 0",
                (watch["id"],)).fetchone()[0]
        return {**shown, "path": watch["channel_key"], "folder": _folder_name(watch),
                "looked_at": watcher.folders.looked_at(watch["id"])}

    if worker is not None:
        worker.held_jobs = watcher.folders.held_jobs

    @app.get("/automation/folders")
    def list_folders():
        """The watched folders: each a watch like a channel's, with its path."""
        d = db()
        try:
            return [view(d, w) for w in split(d.list_watches())[0]]
        finally:
            d.close()

    @app.post("/automation/folders")
    def add_folder(body: FolderIn):
        """Watch a folder for finished recordings. What is in it now is
        listed, not clipped. PATCH, DELETE and check are the watch's own."""
        path = allowed(body.path, data_dir=data_dir, export_folder=body.export_folder)
        try:
            publish = PublishSettings(**(body.publish or {}))
        except ValueError as e:
            raise HTTPException(400, "Those publish settings are not valid.") from e
        refuse_campaigns(publish)
        options = options_from(body.options) if body.options else {}
        options["preset"] = body.preset or "standard"
        if options["preset"] not in PRESETS:
            raise HTTPException(400, f"unknown preset '{options['preset']}'")
        d = db()
        try:
            for watch in split(d.list_watches())[0]:
                if _same(watch["channel_key"], path):
                    return {"created": False, **view(d, watch)}
            settings = pinned(d, publish)
            with watcher.folders.lock:
                watch_id = d.insert_watch(
                    PLATFORM, path, name=body.creator.strip(), publish=settings.model_dump_json(),
                    options=json.dumps(options), min_minutes=0, backlog="all")
                watcher.folders._look(d, d.get_watch(watch_id))
            watch = d.get_watch(watch_id)
            if watch["name"]:
                watch_creator(d, watch, create=True)
            result = {"created": True, **view(d, watch)}
        finally:
            d.close()
        watcher.folders.wake()
        broadcaster.publish({"type": "automation"})
        return result

    @app.get("/automation/folders/{watch_id}/recordings")
    def recordings(watch_id: int, already_there: bool = False, limit: int = 50, offset: int = 0):
        """A folder's recordings, newest first: the ones it took up by itself
        or was asked to, or the ones that were already there."""
        d = db()
        try:
            watch = d.get_watch(watch_id)
            if watch is None or not is_folder(watch):
                raise HTTPException(404, "no such folder")
            which = "state = 'baseline' AND file_gone = 0" if already_there else "state != 'baseline'"
            total = d.conn.execute(
                f"SELECT COUNT(*) FROM watch_items WHERE watch_id = ? AND {which}", (watch_id,)).fetchone()[0]
            rows = d.conn.execute(
                f"SELECT * FROM watch_items WHERE watch_id = ? AND {which} "
                "ORDER BY published_at DESC, id DESC LIMIT ? OFFSET ?",
                (watch_id, max(1, min(200, limit)), max(0, offset))).fetchall()
            return {"total": total, "items": [view_item(d, r, worker) for r in rows]}
        finally:
            d.close()
