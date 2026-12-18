"""Where Clips Kitty keeps its files (#313): the engine's side of Settings'
"Where Clips Kitty keeps its files" card. core/storage_move.py does the work.

    GET    /storage/location                 the folder now, what decided it, the drive's free space,
                                             a stopped move or a kept old copy (?measure=1 adds sizes)
    POST   /storage/location/check           can this folder take the library? {path}
    POST   /storage/location/prepare         start nothing new and say what is still running
    POST   /storage/location/resume          the move was called off: carry on as before
    POST   /storage/location/use             switch to a library already in a folder {path}
    POST   /storage/location/remove-old      delete the old copy after a finished move
    POST   /storage/location/forget-partial  delete a stopped move's partial copy

The move itself runs with the engine stopped (main.py move-storage), started
by the desktop app. Every POST needs the desktop app's session header: these
change where the library is, or delete the old copy of it.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

from fastapi import Depends, HTTPException, Query
from pydantic import BaseModel

from core import paths, storage_hold, storage_move


class FolderIn(BaseModel):
    path: str


def busy_list(db, *, data_dir, editor_lane=None) -> list[dict]:
    """What stopping the engine now would cut short, as [{"what", "count"}]:
    jobs (running, or queued while the queue runs), uploads, model_download,
    speech_download, exports, elsewhere (another engine on this folder).
    Empty when it is safe to stop. Posts scheduled for later are not here:
    the engine picks them up again when it starts."""
    from core import apptemp, queue

    out = []
    d = db()
    try:
        con = d.conn
        running = con.execute("SELECT COUNT(*) FROM jobs WHERE status = 'running'").fetchone()[0]
        waiting = 0
        if not queue.is_paused(d):
            waiting = con.execute("SELECT COUNT(*) FROM jobs WHERE status = 'queued'").fetchone()[0]
        uploads = con.execute(
            "SELECT COUNT(*) FROM publish_jobs WHERE status IN ('queued', 'running')").fetchone()[0]
    finally:
        d.close()
    if running + waiting:
        out.append({"what": "jobs", "count": int(running + waiting)})
    if uploads:
        out.append({"what": "uploads", "count": int(uploads)})
    try:
        from llm import pulls

        n = len(pulls.running())
        if n:
            out.append({"what": "model_download", "count": n})
    except Exception:
        pass
    try:
        from transcription import dml_whisper_download

        if dml_whisper_download.JOB.running():
            out.append({"what": "speech_download", "count": 1})
    except Exception:
        pass
    if editor_lane is not None:
        n = sum(1 for j in editor_lane.jobs() if j.get("status") in ("queued", "running"))
        if n:
            out.append({"what": "exports", "count": n})
    if apptemp.others_running(data_dir):
        out.append({"what": "elsewhere", "count": 1})
    return out


def _folder(body: FolderIn) -> str:
    raw = (body.path or "").strip()
    if not raw or "\x00" in raw or len(raw) > 1000 or not os.path.isabs(raw):
        raise HTTPException(400, "Pick a folder.")
    return raw


def install(app, *, db, data_dir, require_session, editor_lane=None, app_version: str = "") -> None:
    data_path = Path(data_dir)
    # The folder's marker, on the first start of any data folder without one.
    marker = paths.ensure_marker(data_path, app_version)
    # "Start with an empty library" points at a new folder with no id yet:
    # it gets this folder's, so the folder can be told apart from now on.
    home = paths.storage_home()
    pointer = paths.read_pointer(home) if home is not None else None
    if pointer is not None and marker and not pointer.get("data_id") and \
            storage_move.same_folder(pointer["path"], data_path):
        pointer["data_id"] = marker["data_id"]
        pointer["generation"] = paths.marker_generation(marker)
        try:
            paths.write_json_atomic(home / paths.POINTER_NAME, pointer)
        except OSError:
            pass

    def _home() -> Path:
        home = paths.storage_home()
        if home is None:
            raise HTTPException(409, "unavailable")
        return home

    @app.get("/storage/location")
    def storage_location(measure: bool = Query(False)):
        home = paths.storage_home()
        source = paths.ACTIVE_SOURCE or "default"
        try:
            free = shutil.disk_usage(data_path).free
        except OSError:
            free = None
        out = {
            "path": str(data_path),
            "source": source,
            "pinned": source in ("env", "settings"),
            "available": home is not None,
            "default": storage_move.same_folder(data_path, paths.default_data_dir()),
            "default_path": str(paths.default_data_dir()),
            "status": paths.storage_status(data_path, paths.read_pointer()),
            "drive": os.path.splitdrive(str(data_path))[0],
            "free_bytes": free,
            "clips": storage_move._count_clips(data_path / "state.db"),
            "move": None,
        }
        if measure:
            out["bytes"] = storage_move.folder_bytes(data_path)
        journal = storage_move.read_journal(home) if home is not None else None
        if journal:
            move = {k: journal.get(k) for k in ("state", "source", "target", "percent", "reason", "detail",
                                                 "bytes", "clips", "not_moved")}
            if journal.get("state") == "done" and measure:
                move["old_bytes"] = _old_copy_bytes(journal)
            out["move"] = move
        return out

    @app.post("/storage/location/check", dependencies=[Depends(require_session)])
    def storage_check(body: FolderIn):
        raw = _folder(body)
        home = _home()
        answer = storage_move.check_target(raw, data_dir=data_path, home=home, install_dirs=storage_move.install_dirs())
        answer["busy"] = busy_list(db, data_dir=data_path, editor_lane=editor_lane) \
            if answer["kind"] == "fine" else []
        return answer

    @app.post("/storage/location/prepare", dependencies=[Depends(require_session)])
    def storage_prepare():
        _home()
        storage_hold.hold()
        busy = busy_list(db, data_dir=data_path, editor_lane=editor_lane)
        if busy:
            # Not now: let the queue carry on rather than leave it held while
            # nobody presses "Check again".
            storage_hold.release()
        return {"ready": not busy, "busy": busy}

    @app.post("/storage/location/resume", dependencies=[Depends(require_session)])
    def storage_resume():
        storage_hold.release()
        return {"ok": True}

    @app.post("/storage/location/use", dependencies=[Depends(require_session)])
    def storage_use(body: FolderIn):
        raw = _folder(body)
        home = _home()
        answer = storage_move.check_target(raw, data_dir=data_path, home=home, install_dirs=storage_move.install_dirs())
        if answer["kind"] != "library":
            raise HTTPException(409, answer.get("reason") or answer["kind"])
        try:
            return storage_move.use_existing(home, answer["final"], current_data_dir=data_path)
        except storage_move.MoveStopped as e:
            raise HTTPException(409, e.reason) from None

    @app.post("/storage/location/remove-old", dependencies=[Depends(require_session)])
    def storage_remove_old():
        home = _home()
        journal = storage_move.read_journal(home)
        if not journal or not storage_move.same_folder(journal.get("target", ""), data_path):
            raise HTTPException(409, "not_ready")
        try:
            return storage_move.remove_old(home)
        except storage_move.MoveStopped as e:
            raise HTTPException(409, e.reason) from None

    @app.post("/storage/location/forget-partial", dependencies=[Depends(require_session)])
    def storage_forget_partial():
        home = _home()
        try:
            return storage_move.forget_partial(home)
        except storage_move.MoveStopped as e:
            raise HTTPException(409, e.reason) from None


def _old_copy_bytes(journal: dict) -> int:
    """What removing the old copy would free at most: the verified files
    that are still there."""
    manifest = paths.read_json(Path(journal["target"]) / storage_move.MANIFEST_NAME) or {}
    total = 0
    for entry in manifest.get("files") or []:
        try:
            total += os.stat(entry["src"]).st_size
        except (OSError, KeyError, TypeError):
            continue
    return total
