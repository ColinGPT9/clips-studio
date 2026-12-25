"""Moving the data folder (#313): core/storage_move.py and the pointer rules
in core/paths.py. Stdlib only, so CI's light install runs all of it.

The library here is a small stand-in made in a temporary folder: a state.db
with clips, jobs and project exports whose paths point into the old folder,
an editor project, a stand-in models folder, a second sqlite file and some
clip files. Nothing here touches the real app data.
"""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import sys
import tempfile
from pathlib import Path

import pytest

from core import paths, storage_move

NO_WAIT = (0.0, 0.0, 0.0)


def _sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv(paths.STORAGE_HOME_ENV, str(h))
    monkeypatch.delenv(paths.DATA_DIR_ENV, raising=False)
    monkeypatch.setattr(paths, "ACTIVE_SOURCE", None)
    # Fixed answers for the Windows-only probes.
    monkeypatch.setitem(storage_move.PROBES, "drive_type", lambda p: storage_move.DRIVE_FIXED)
    monkeypatch.setitem(storage_move.PROBES, "filesystem", lambda p: "NTFS")
    monkeypatch.setitem(storage_move.PROBES, "cloud", lambda p: False)
    monkeypatch.setitem(storage_move.PROBES, "disk_free", lambda p: 10 ** 12)
    monkeypatch.setattr(storage_move, "RETRY_WAIT", NO_WAIT)
    return h


def make_library(data: Path, clips: int = 3) -> dict:
    """A stand-in library at `data`; returns {clip rel path: sha256}."""
    data.mkdir(parents=True, exist_ok=True)
    (data / "clips").mkdir()
    (data / "downloads").mkdir()
    (data / "logs").mkdir()
    (data / "tmp" / "old-scratch").mkdir(parents=True)
    (data / "tmp" / "old-scratch" / "scratch.bin").write_bytes(b"x" * 10)
    (data / "cache").mkdir()
    (data / "cache" / "c.bin").write_bytes(b"c")
    shas = {}
    con = sqlite3.connect(data / "state.db")
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE clips (id INTEGER PRIMARY KEY, path TEXT, render_opts TEXT)")
    con.execute("CREATE TABLE jobs (id INTEGER PRIMARY KEY, log_path TEXT, payload TEXT)")
    con.execute("CREATE TABLE project_exports (id INTEGER PRIMARY KEY, path TEXT)")
    for i in range(clips):
        f = data / "clips" / f"clip_{i}.mp4"
        f.write_bytes(os.urandom(2000 + i))
        shas[f"clips/clip_{i}.mp4"] = _sha(f)
        con.execute("INSERT INTO clips (path, render_opts) VALUES (?, ?)",
                    (str(f), json.dumps({"overlay": str(data / "branding" / "logo.png")})))
    con.execute("INSERT INTO jobs (log_path, payload) VALUES (?, ?)",
                (str(data / "logs" / "job_1.log"), json.dumps({"file": str(data / "downloads" / "v.mp4")})))
    con.execute("INSERT INTO project_exports (path) VALUES (?)", (str(data / "clips" / "projects" / "a.mp4"),))
    # Not inside the library: a folder that only starts with the same name.
    con.execute("INSERT INTO project_exports (path) VALUES (?)", (str(data) + "2" + os.sep + "x.mp4",))
    con.commit()
    con.close()  # leaves a WAL behind only if not checkpointed; fine either way
    (data / "logs" / "job_1.log").write_text("log", encoding="utf-8")
    (data / "downloads" / "v.mp4").write_bytes(os.urandom(5000))
    proj = data / "editor" / "projects" / "p1" / "p" / "Clip"
    proj.mkdir(parents=True)
    (proj / "project.concat").write_text(json.dumps({"media": [{"path": str(data / "clips" / "clip_0.mp4")}]}),
                                         encoding="utf-8")
    (proj / "concat.lock").write_text("held", encoding="utf-8")
    (data / "models" / "manifests").mkdir(parents=True)
    (data / "models" / "blobs").mkdir()
    partial = data / "models" / "blobs" / "sha256-abc-partial"
    partial.write_bytes(b"p" * 100)
    os.utime(partial, ns=(1_600_000_000_000_000_000, 1_600_000_000_000_000_000))
    side = sqlite3.connect(data / "stream-workflows.sqlite3")
    side.execute("CREATE TABLE n (p TEXT)")
    side.execute("INSERT INTO n VALUES (?)", (str(data / "downloads" / "v.mp4"),))
    side.commit()
    side.close()
    paths.write_json_atomic(data / paths.MARKER_NAME, {"data_id": "lib-1", "created": "2026-12-01", "generation": 0})
    return shas


def _db_values(db: Path, sql: str) -> list:
    con = sqlite3.connect(db)
    try:
        return [r[0] for r in con.execute(sql)]
    finally:
        con.close()


def _tree(root: Path) -> dict:
    return {str(p.relative_to(root)).replace("\\", "/"): p.read_bytes()
            for p in sorted(root.rglob("*")) if p.is_file()}


# --- the pointer and where the folder is -------------------------------------------------------

def test_precedence_env_then_settings_then_pointer_then_default(home, tmp_path, monkeypatch):
    target = tmp_path / "E" / "Clips Kitty"
    assert paths.resolve_data_dir({"paths": {"data_dir": "data"}}) == home / "data"
    assert paths.data_dir_source("data") == "default"
    paths.write_json_atomic(home / paths.POINTER_NAME, {"path": str(target), "data_id": "x"})
    assert paths.resolve_data_dir({"paths": {"data_dir": "data"}}) == target
    assert paths.data_dir_source("data") == "pointer"
    absolute = str(tmp_path / "pinned")
    assert paths.resolve_data_dir({"paths": {"data_dir": absolute}}) == Path(absolute)
    assert paths.data_dir_source(absolute) == "settings"
    monkeypatch.setenv(paths.DATA_DIR_ENV, absolute)
    assert paths.data_dir_source(None) == "env"


def test_a_plain_checkout_is_unchanged(monkeypatch):
    monkeypatch.delenv(paths.STORAGE_HOME_ENV, raising=False)
    monkeypatch.delattr(sys, "frozen", raising=False)
    assert paths.storage_home() is None
    assert paths.resolve_data_dir({"paths": {"data_dir": "data"}}) == paths._REPO_ROOT / "data"


def test_broken_pointer_counts_as_none(home):
    (home / paths.POINTER_NAME).write_text("{not json", encoding="utf-8")
    assert paths.read_pointer() is None
    (home / paths.POINTER_NAME).write_text(json.dumps({"path": "relative/x"}), encoding="utf-8")
    assert paths.read_pointer() is None


def test_status(home, tmp_path):
    folder = tmp_path / "lib"
    pointer = {"path": str(folder), "data_id": "lib-1", "generation": 1}
    assert paths.storage_status(folder, None) == "ok"
    assert paths.storage_status(folder, pointer) == "missing"
    folder.mkdir()
    assert paths.storage_status(folder, pointer) == "missing"  # empty: not the library
    paths.write_json_atomic(folder / paths.MARKER_NAME, {"data_id": "other", "generation": 1})
    assert paths.storage_status(folder, pointer) == "other_library"
    paths.write_json_atomic(folder / paths.MARKER_NAME, {"data_id": "lib-1", "generation": 0})
    assert paths.storage_status(folder, pointer) == "older_copy"
    paths.write_json_atomic(folder / paths.MARKER_NAME, {"data_id": "lib-1", "generation": 1})
    assert paths.storage_status(folder, pointer) == "ok"


def test_ensure_marker_once(tmp_path):
    first = paths.ensure_marker(tmp_path / "d", "9.9")
    again = paths.ensure_marker(tmp_path / "d", "9.9")
    assert first["data_id"] == again["data_id"] and first["generation"] == 0


# --- the one rewrite ---------------------------------------------------------------------------

@pytest.mark.parametrize("fold", [True, False])
def test_rewrite_prefix_boundaries_and_forms(fold):
    old, new = r"C:\Users\A\data", r"E:\Clips Kitty"
    assert paths.rewrite_prefix(r"C:\Users\A\data\clips\a.mp4", old, new, fold) == r"E:\Clips Kitty\clips\a.mp4"
    assert paths.rewrite_prefix("C:/Users/A/data/clips/a.mp4", old, new, fold) == "E:/Clips Kitty/clips/a.mp4"
    assert paths.rewrite_prefix(json.dumps({"p": r"C:\Users\A\data\x"}), old, new, fold) == \
        json.dumps({"p": r"E:\Clips Kitty\x"})
    assert paths.rewrite_prefix(r"C:\Users\A\data", old, new, fold) == r"E:\Clips Kitty"
    for untouched in (r"C:\Users\A\data2\x", r"C:\Users\A\data old\x", r"XC:\Users\A\data\x"):
        assert paths.rewrite_prefix(untouched, old, new, fold) == untouched
    lower = r"c:\users\a\data\x"
    assert paths.rewrite_prefix(lower, old, new, fold) == (r"E:\Clips Kitty\x" if fold else lower)


def test_aliases_include_the_store_package_form(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "Local"))
    monkeypatch.setattr(paths, "package_family_name", lambda: "ClipsKitty_abc")
    form = paths._package_local_form(str(tmp_path / "Local" / "Clips Studio" / "data"))
    assert form == os.path.join(str(tmp_path / "Local"), "Packages", "ClipsKitty_abc", "LocalCache", "Local",
                                "Clips Studio", "data")
    # Every alias is rewritten: a stored path in the package form moves too.
    stored = os.path.join(form, "clips", "a.mp4")
    assert paths.rewrite_prefix(stored, form, str(tmp_path / "E")) == os.path.join(str(tmp_path / "E"), "clips",
                                                                                     "a.mp4")


def test_rebase_maps_a_missed_path(home, tmp_path):
    old, new = tmp_path / "old", tmp_path / "new"
    (new / "clips").mkdir(parents=True)
    (new / "clips" / "a.mp4").write_bytes(b"a")
    paths.write_json_atomic(home / paths.POINTER_NAME, {"path": str(new), "previous": [str(old)]})
    assert paths.rebase(str(old / "clips" / "a.mp4")) == str(new / "clips" / "a.mp4")
    assert paths.rebase(str(tmp_path / "else.mp4")) == str(tmp_path / "else.mp4")


# --- checking a target -------------------------------------------------------------------------

def _check(home, picked, data, env=None, **kw):
    env = {} if env is None else env
    return storage_move.check_target(picked, data_dir=data, home=home, env=env, source_bytes=1000, **kw)


def test_check_refusals(home, tmp_path, monkeypatch):
    data = home / "data"
    make_library(data)
    win = tmp_path / "Windows"
    win.mkdir()
    local = tmp_path / "Local"
    (local / "x").mkdir(parents=True)
    one = tmp_path / "OneDrive"
    (one / "v").mkdir(parents=True)
    env = {"SystemRoot": str(win), "LOCALAPPDATA": str(local), "OneDrive": str(one)}
    assert _check(home, data, data, env)["reason"] == "same"
    assert _check(home, data / "clips", data, env)["reason"] in ("nested", "not_empty")
    assert _check(home, win / "x", data, env)["reason"] == "windows"
    assert _check(home, local / "x", data, env)["reason"] == "appdata"
    assert _check(home, one / "v", data, env)["reason"] == "cloud"
    assert _check(home, tmp_path / "WindowsApps" / "x", data, env)["reason"] == "install"
    inst = tmp_path / "Program" / "resources"
    inst.mkdir(parents=True)
    assert _check(home, inst / "x", data, env, install_dirs=(str(inst),))["reason"] == "install"
    monkeypatch.setitem(storage_move.PROBES, "drive_type", lambda p: storage_move.DRIVE_REMOTE)
    assert _check(home, tmp_path / "net", data, env)["reason"] == "network"
    monkeypatch.setitem(storage_move.PROBES, "drive_type", lambda p: storage_move.DRIVE_FIXED)
    monkeypatch.setitem(storage_move.PROBES, "filesystem", lambda p: "FAT32")
    assert _check(home, tmp_path / "fat", data, env)["reason"] == "fat32"
    monkeypatch.setitem(storage_move.PROBES, "filesystem", lambda p: "NTFS")
    monkeypatch.setitem(storage_move.PROBES, "disk_free", lambda p: 100)
    small = _check(home, tmp_path / "small", data, env)
    assert small["reason"] == "no_space" and small["need_bytes"] > small["free_bytes"]
    monkeypatch.setitem(storage_move.PROBES, "cloud", lambda p: True)
    monkeypatch.setitem(storage_move.PROBES, "disk_free", lambda p: 10 ** 12)
    assert _check(home, tmp_path / "synced", data, env)["reason"] == "cloud"


def test_check_names_the_final_folder(home, tmp_path):
    data = home / "data"
    make_library(data)
    empty = tmp_path / "empty"
    empty.mkdir()
    assert _check(home, empty, data)["final"] == str(empty)
    busy = tmp_path / "busy"
    busy.mkdir()
    (busy / "holiday.jpg").write_bytes(b"j")
    answer = _check(home, busy, data)
    assert answer["kind"] == "fine" and answer["final"] == str(busy / "Clips Kitty")
    (busy / "Clips Kitty").mkdir()
    (busy / "Clips Kitty" / "notes.txt").write_text("n", encoding="utf-8")
    assert _check(home, busy, data)["reason"] == "not_empty"


def test_check_finds_an_existing_library_and_an_older_copy(home, tmp_path):
    data = home / "data"
    make_library(data)
    other = tmp_path / "other"
    make_library(other)
    paths.write_json_atomic(other / paths.MARKER_NAME, {"data_id": "lib-2", "generation": 0})
    answer = _check(home, other, data)
    assert answer["kind"] == "library" and answer["library"]["clips"] == 3
    paths.write_json_atomic(data / paths.MARKER_NAME, {"data_id": "lib-2", "generation": 2})
    assert _check(home, other, data)["kind"] == "older_copy"


def test_check_allows_the_default_folder_with_its_logs(home, tmp_path):
    moved = tmp_path / "E"
    make_library(moved)
    (home / "data" / "logs").mkdir(parents=True)
    (home / "data" / "logs" / "engine.log").write_text("e", encoding="utf-8")
    answer = _check(home, home / "data", moved, {"LOCALAPPDATA": str(home.parent)})
    assert answer["kind"] == "fine" and answer["default"] is True


def test_check_refuses_while_another_engine_uses_the_folder(home, tmp_path, monkeypatch):
    data = home / "data"
    make_library(data)
    from core import apptemp

    monkeypatch.setattr(apptemp, "others_running", lambda d: True)
    with pytest.raises(storage_move.MoveStopped) as e:
        storage_move.run_move(data, tmp_path / "E", home=home, extras=[])
    assert e.value.reason == "in_use_elsewhere"
    assert not (home / paths.POINTER_NAME).exists()


# --- the move ----------------------------------------------------------------------------------

def _move(home, data, target, **kw):
    events = []
    result = storage_move.run_move(data, target, home=home, emit=events.append, extras=kw.pop("extras", []),
                                   waits=NO_WAIT, **kw)
    return result, events


def test_move_copies_checks_and_switches(home, tmp_path):
    data = home / "data"
    shas = make_library(data)
    settings = home / "settings.yaml"
    settings.write_text(f"paths:\n  data_dir: data\nwhisper:\n  onnx_dir: {data / 'models' / 'w'}\n",
                        encoding="utf-8")
    before_settings = settings.read_bytes()
    target = tmp_path / "E" / "Clips Kitty"
    old_tree = _tree(data)
    result, events = _move(home, data, target, settings=str(settings))
    assert result["clips"] == 3
    # Never lose videos: every clip row's file is in the new folder, unchanged.
    rows = _db_values(target / "state.db", "SELECT path FROM clips")
    assert len(rows) == 3
    for row in rows:
        assert row.startswith(str(target))
        rel = os.path.relpath(row, target).replace("\\", "/")
        assert _sha(Path(row)) == shas[rel]
    # The old folder is untouched.
    assert _tree(data) == old_tree
    # Skipped: scratch, caches, editor locks, sqlite side files.
    assert not (target / "tmp").exists() and not (target / "cache").exists()
    assert not list(target.rglob("concat.lock"))
    assert not list(target.rglob("*-wal"))
    # Paths rewritten in the copy: every table, JSON inside, files, the second database.
    assert _db_values(target / "state.db", "SELECT log_path FROM jobs")[0].startswith(str(target))
    assert str(target) in _db_values(target / "state.db", "SELECT payload FROM jobs")[0].replace("\\\\", "\\")
    assert str(target) in _db_values(target / "state.db", "SELECT render_opts FROM clips")[0].replace("\\\\", "\\")
    exports = _db_values(target / "state.db", "SELECT path FROM project_exports ORDER BY id")
    assert exports[0].startswith(str(target)) and exports[1] == str(data) + "2" + os.sep + "x.mp4"
    assert _db_values(target / "stream-workflows.sqlite3", "SELECT p FROM n")[0].startswith(str(target))
    concat = json.loads((target / "editor/projects/p1/p/Clip/project.concat").read_text(encoding="utf-8"))
    assert concat["media"][0]["path"] == str(target / "clips" / "clip_0.mp4")
    # The pointer is written; the marker is one generation on; settings.yaml switched with it.
    pointer = paths.read_pointer(home)
    assert pointer["path"] == str(target) and pointer["data_id"] == "lib-1" and pointer["generation"] == 1
    assert any(storage_move.same_folder(p, data) for p in pointer["previous"])
    assert paths.read_marker(target)["generation"] == 1
    assert paths.read_marker(data)["generation"] == 0
    assert str(target / "models" / "w") in settings.read_text(encoding="utf-8")
    assert (home / "settings.yaml.before-move").read_bytes() == before_settings
    assert storage_move.read_journal(home)["state"] == "settings_applied"
    # Ollama's resumable partial keeps its time (dropStalePartials goes by it).
    assert (target / "models/blobs/sha256-abc-partial").stat().st_mtime_ns == 1_600_000_000_000_000_000
    # Progress: JSON-able, bytes never go down in the copy (updating the
    # paths and the check of the copy count their own).
    done = [e["done_bytes"] for e in events if "done_bytes" in e and e.get("phase") not in ("verify", "paths")]
    assert done == sorted(done)
    checked = [e["done_bytes"] for e in events if "done_bytes" in e and e.get("phase") == "verify"]
    assert checked and checked == sorted(checked)
    json.dumps(events)
    assert paths.resolve_data_dir({"paths": {"data_dir": "data"}}) == target
    assert paths.storage_status(target, pointer) == "ok"


def test_hard_links_stay_links(home, tmp_path):
    data = home / "data"
    make_library(data)
    blob = data / "plugin-models" / "blob.bin"
    blob.parent.mkdir()
    blob.write_bytes(b"b" * 4000)
    try:
        os.link(blob, data / "plugin-models" / "named.bin")
    except OSError:
        pytest.skip("no hard links here")
    target = tmp_path / "E"
    _move(home, data, target)
    a, b = target / "plugin-models" / "blob.bin", target / "plugin-models" / "named.bin"
    assert os.path.samefile(a, b)


def test_symlinks_are_remade(home, tmp_path):
    data = home / "data"
    make_library(data)
    snap = data / "plugin-models" / "snap"
    snap.mkdir(parents=True)
    (data / "plugin-models" / "blob").write_bytes(b"z" * 10)
    outside = tmp_path / "outside.bin"
    outside.write_bytes(b"o")
    try:
        os.symlink(os.path.join("..", "blob"), snap / "model.bin")
        os.symlink(str(outside), snap / "outside.bin")
    except (OSError, NotImplementedError):
        pytest.skip("no symbolic links here")
    target = tmp_path / "E"
    _move(home, data, target)
    assert os.readlink(target / "plugin-models/snap/model.bin") == os.path.join("..", "blob")
    assert (target / "plugin-models/snap/model.bin").read_bytes() == b"z" * 10
    # A link leading outside still points where it did, and is never followed.
    assert storage_move._readlink(str(target / "plugin-models/snap/outside.bin")) == str(outside)


def test_stop_then_carry_on(home, tmp_path, monkeypatch):
    data = home / "data"
    make_library(data)
    target = tmp_path / "E"
    real = storage_move._copy_file
    calls = {"n": 0}

    def stop_after_two(src, dst, prog, cancel, rel):
        calls["n"] += 1
        if calls["n"] == 3:
            cancel.write_text("stop", encoding="utf-8")
        return real(src, dst, prog, cancel, rel)

    monkeypatch.setattr(storage_move, "_copy_file", stop_after_two)
    old_tree = _tree(data)
    with pytest.raises(storage_move.MoveStopped) as e:
        _move(home, data, target)
    assert e.value.reason == "cancelled"
    assert not (home / paths.POINTER_NAME).exists()
    assert storage_move.read_journal(home)["state"] == "stopped"
    assert _tree(data) == old_tree
    first = calls["n"]
    monkeypatch.setattr(storage_move, "_copy_file", real)
    copied = []

    def counting(src, dst, prog, cancel, rel):
        copied.append(rel)
        return real(src, dst, prog, cancel, rel)

    monkeypatch.setattr(storage_move, "_copy_file", counting)
    _move(home, data, target)
    assert paths.read_pointer(home)["path"] == str(target)
    assert first >= 2 and len(copied) < len([f for f in old_tree if not f.startswith(("tmp/", "cache/"))])


def test_carry_on_sets_the_movers_copy_of_a_deleted_file_aside(home, tmp_path, monkeypatch):
    data = home / "data"
    make_library(data)
    target = tmp_path / "E"
    monkeypatch.setattr(storage_move, "_count_clips", lambda db, scratch=None: 0)  # this test deletes a clip file only
    real = storage_move._copy_file

    def stop_at_end(src, dst, prog, cancel, rel):
        real(src, dst, prog, cancel, rel)
        if rel == "clips/clip_1.mp4":
            cancel.write_text("stop", encoding="utf-8")

    monkeypatch.setattr(storage_move, "_copy_file", stop_at_end)
    with pytest.raises(storage_move.MoveStopped):
        _move(home, data, target)
    if not (target / "clips" / "clip_1.mp4").exists():
        pytest.skip("the walk order copied it after the stop")
    copied = (data / "clips" / "clip_1.mp4").read_bytes()
    (data / "clips" / "clip_1.mp4").unlink()
    monkeypatch.setattr(storage_move, "_copy_file", real)
    result, events = _move(home, data, target)
    assert not (target / "clips" / "clip_1.mp4").exists()  # no ghost in the library
    kept = target / storage_move.KEPT_NAME
    assert _tree(kept) == {"clips/clip_1.mp4": copied}
    assert result["kept"] == events[-1]["kept"] == str(kept)


@pytest.mark.parametrize("error,reason", [
    (OSError(28, "No space left on device"), "no_space"),
    (PermissionError(13, "in use"), "in_use"),
])
def test_copy_errors_stop_cleanly_and_carry_on_finishes(home, tmp_path, monkeypatch, error, reason):
    data = home / "data"
    make_library(data)
    settings = home / "settings.yaml"
    settings.write_text(f"x: {data / 'clips'}\n", encoding="utf-8")
    before = settings.read_bytes()
    target = tmp_path / "E"
    real = storage_move._copy_file

    def failing(src, dst, prog, cancel, rel):
        if rel == "downloads/v.mp4":
            raise error
        return real(src, dst, prog, cancel, rel)

    monkeypatch.setattr(storage_move, "_copy_file", failing)
    old_tree = _tree(data)
    with pytest.raises(storage_move.MoveStopped) as e:
        _move(home, data, target, settings=str(settings))
    assert e.value.reason == reason
    assert not (home / paths.POINTER_NAME).exists()
    assert settings.read_bytes() == before
    assert _tree(data) == old_tree
    monkeypatch.setattr(storage_move, "_copy_file", real)
    _move(home, data, target, settings=str(settings))
    assert paths.read_pointer(home)["path"] == str(target)


def test_a_bad_copy_fails_the_move(home, tmp_path, monkeypatch):
    data = home / "data"
    make_library(data)
    settings = home / "settings.yaml"
    settings.write_text(f"x: {data}\n", encoding="utf-8")
    before = settings.read_bytes()
    real = storage_move._copy_file

    def corrupt(src, dst, prog, cancel, rel):
        real(src, dst, prog, cancel, rel)
        if rel == "clips/clip_2.mp4":
            raw = bytearray(Path(dst).read_bytes())
            raw[10] ^= 0xFF
            st = os.stat(dst)
            Path(dst).write_bytes(bytes(raw))
            os.utime(dst, ns=(st.st_atime_ns, st.st_mtime_ns))

    monkeypatch.setattr(storage_move, "_copy_file", corrupt)
    with pytest.raises(storage_move.MoveStopped) as e:
        _move(home, data, tmp_path / "E", settings=str(settings))
    assert e.value.reason == "verify_failed"
    assert not (home / paths.POINTER_NAME).exists()
    assert settings.read_bytes() == before


def test_undo_switch_puts_everything_back(home, tmp_path):
    data = home / "data"
    make_library(data)
    settings = home / "settings.yaml"
    settings.write_text(f"x: {data}\n", encoding="utf-8")
    before = settings.read_bytes()
    target = tmp_path / "E"
    _move(home, data, target, settings=str(settings))
    assert settings.read_bytes() != before
    assert storage_move.undo_switch(home)
    assert not (home / paths.POINTER_NAME).exists()
    assert settings.read_bytes() == before
    assert storage_move.read_journal(home)["state"] == "start_failed"
    assert (target / "state.db").exists()  # the copy is kept
    storage_move.forget_partial(home)
    assert not (target / "state.db").exists() and not storage_move.read_journal(home)
    assert (data / "state.db").exists()


def test_settings_applied_at_the_next_start_after_a_crash(home, tmp_path, monkeypatch):
    data = home / "data"
    make_library(data)
    settings = home / "settings.yaml"
    settings.write_text(f"x: {data}\n", encoding="utf-8")
    monkeypatch.setattr(storage_move, "apply_settings", lambda h: False)  # "crash" right after the pointer
    _move(home, data, tmp_path / "E", settings=str(settings))
    assert storage_move.read_journal(home)["state"] == "switched"
    assert str(data) in settings.read_text(encoding="utf-8")
    monkeypatch.undo()
    monkeypatch.setenv(paths.STORAGE_HOME_ENV, str(home))
    storage_move.finish_pending(home)
    assert str(tmp_path / "E") in settings.read_text(encoding="utf-8")


# --- the old copy ------------------------------------------------------------------------------

def test_remove_old_keeps_changed_and_new_files(home, tmp_path):
    data = home / "data"
    make_library(data)
    target = tmp_path / "E"
    _move(home, data, target)
    storage_move.mark_done(home)
    (data / "clips" / "clip_1.mp4").write_bytes(b"edited after the move")
    (data / "clips" / "new_after_move.mp4").write_bytes(b"new")
    (data / "logs" / "engine.log").write_text("the app's own log", encoding="utf-8")
    result = storage_move.remove_old(home)
    assert "clips/clip_1.mp4" in result["kept"]
    assert (data / "clips" / "clip_1.mp4").exists()
    assert (data / "clips" / "new_after_move.mp4").exists()
    assert not (data / "clips" / "clip_0.mp4").exists()
    assert (data / "logs").is_dir()  # <home>/data/logs always stays
    assert result["freed_bytes"] > 0
    assert (target / "clips" / "clip_0.mp4").exists()
    assert not storage_move.read_journal(home)


def test_remove_old_needs_a_finished_move(home, tmp_path):
    data = home / "data"
    make_library(data)
    _move(home, data, tmp_path / "E")
    with pytest.raises(storage_move.MoveStopped):
        storage_move.remove_old(home)
    assert (data / "clips" / "clip_0.mp4").exists()


def test_move_back_writes_a_pointer_to_the_default(home, tmp_path, monkeypatch):
    data = home / "data"
    make_library(data)
    target = tmp_path / "E"
    _move(home, data, target)
    storage_move.mark_done(home)
    storage_move.remove_old(home)
    (data / "logs").mkdir(exist_ok=True)
    (data / "logs" / "engine.log").write_text("keep me", encoding="utf-8")
    (target / "logs" / "engine.log").write_text("the moved one", encoding="utf-8")
    answer = storage_move.check_target(data, data_dir=target, home=home, env={"LOCALAPPDATA": str(home.parent)},
                                       source_bytes=10)
    assert answer["kind"] == "fine", answer
    _move(home, target, data)
    pointer = paths.read_pointer(home)
    assert storage_move.same_folder(pointer["path"], data) and pointer["generation"] == 2
    assert (data / "logs" / "engine.log").read_text(encoding="utf-8") == "keep me"
    assert len(_db_values(data / "state.db", "SELECT path FROM clips")) == 3


# --- other libraries ---------------------------------------------------------------------------

def test_use_existing_switches_without_copying(home, tmp_path):
    data = home / "data"
    make_library(data)
    other = tmp_path / "F" / "Clips Kitty"
    make_library(other)
    paths.write_json_atomic(other / paths.MARKER_NAME, {"data_id": "lib-9", "generation": 4})
    before = _tree(data)
    out = storage_move.use_existing(home, other, current_data_dir=data)
    assert out["clips"] == 3
    pointer = paths.read_pointer(home)
    assert pointer["path"] == str(other) and pointer["data_id"] == "lib-9" and pointer["generation"] == 4
    assert _tree(data) == before


def test_an_older_copy_is_never_the_live_library(home, tmp_path):
    data = home / "data"
    make_library(data)
    target = tmp_path / "E"
    _move(home, data, target)
    # The old folder (generation 0) next to the live one (generation 1).
    with pytest.raises(storage_move.MoveStopped) as e:
        storage_move.use_existing(home, data, current_data_dir=target)
    assert e.value.reason == "older_copy"
    assert storage_move.check_target(data, data_dir=target, home=home, env={},
                                     source_bytes=1)["kind"] in ("older_copy", "fine")


# --- smaller pieces ----------------------------------------------------------------------------

def test_restamp_only_swaps_matching_stamps():
    stamps = {(100, 1_000_000_123): (100, 1_000_000_000)}
    data = {"a": [100, 1_000_000_123], "b": [100, 5], "nested": [{"s": [100, 1_000_000_123]}]}
    out = storage_move._restamp(data, stamps)
    assert out == {"a": [100, 1_000_000_000], "b": [100, 5], "nested": [{"s": [100, 1_000_000_000]}]}


def test_big_text_files_are_left_alone(home, tmp_path, monkeypatch):
    data = home / "data"
    make_library(data)
    monkeypatch.setattr(storage_move, "REWRITE_MAX", 10)
    target = tmp_path / "E"
    _move(home, data, target)
    concat = json.loads((target / "editor/projects/p1/p/Clip/project.concat").read_text(encoding="utf-8"))
    assert concat["media"][0]["path"].startswith(str(data))  # over the limit: copied as it is (rebase covers it)


def test_hyperframes_cache_follows_the_pointer(home, tmp_path, monkeypatch):
    from video import hyperframes

    monkeypatch.delenv("CLIPS_STUDIO_HYPERFRAMES_CACHE", raising=False)
    monkeypatch.setattr(hyperframes, "_frozen", lambda: True)
    paths.write_json_atomic(home / paths.POINTER_NAME, {"path": str(tmp_path / "E")})
    assert hyperframes.cache_dir(tmp_path) == tmp_path / "E" / "hyperframes-cache"


def test_sdk_session_file_follows_the_pointer(tmp_path, monkeypatch):
    sdk = Path(__file__).resolve().parent.parent / "sdk" / "python"
    monkeypatch.syspath_prepend(str(sdk))
    from clipskitty_sdk import installer

    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    assert installer.installed_app_file() == tmp_path / "Clips Studio" / "data" / "plugins" / installer.SESSION_FILE
    (tmp_path / "Clips Studio").mkdir()
    (tmp_path / "Clips Studio" / "storage.json").write_text(json.dumps({"path": str(tmp_path / "E")}),
                                                            encoding="utf-8")
    assert installer.installed_app_file() == tmp_path / "E" / "plugins" / installer.SESSION_FILE


def test_extras_move_with_the_folder(home, tmp_path, monkeypatch):
    data = home / "data"
    make_library(data)
    hf = home / "hyperframes-cache"
    hf.mkdir()
    (hf / "registry.json").write_text(json.dumps({"p": str(hf / "fonts")}), encoding="utf-8")
    # Beside the home, as %LOCALAPPDATA%\Clips Kitty is beside %LOCALAPPDATA%\Clips Studio.
    legacy = home.parent / "Clips Kitty" / "data" / "models"
    (legacy / "manifests").mkdir(parents=True)
    (legacy / "manifests" / "gemma").write_text("m", encoding="utf-8")
    extras = storage_move.extras_for(data, home, None)
    assert (hf, "hyperframes-cache") in extras and (legacy, "models") in extras
    target = tmp_path / "E"
    _move(home, data, target, extras=extras)
    assert (target / "models" / "manifests" / "gemma").read_text(encoding="utf-8") == "m"
    moved = json.loads((target / "hyperframes-cache" / "registry.json").read_text(encoding="utf-8"))
    assert moved["p"] == str(target / "hyperframes-cache" / "fonts")
    assert (legacy / "manifests" / "gemma").exists()  # never touched by the move


def test_the_engine_will_not_start_on_a_missing_folder(home, tmp_path):
    """A pointer to a drive that isn't there: main.py exits with its own
    code and creates nothing, never an empty library somewhere else."""
    import subprocess

    for mod in ("yaml", "numpy", "cv2"):
        pytest.importorskip(mod)
    root = Path(__file__).resolve().parent.parent
    gone = tmp_path / "unplugged" / "Clips Kitty"
    paths.write_json_atomic(home / paths.POINTER_NAME, {"path": str(gone), "data_id": "lib-1", "generation": 1})
    env = {**os.environ, paths.STORAGE_HOME_ENV: str(home), "PYTHONUTF8": "1"}
    env.pop(paths.DATA_DIR_ENV, None)
    r = subprocess.run([sys.executable, str(root / "main.py"), "status"], cwd=root, env=env,
                       capture_output=True, text=True, timeout=300)
    assert r.returncode == paths.STORAGE_EXIT_CODE, r.stderr[-2000:]
    assert "can't use its files" in r.stderr
    assert not gone.exists() and not (home / "data").exists()


def test_a_test_home_never_reaches_the_real_install(home, tmp_path, monkeypatch):
    """The legacy models folder is looked for beside the home only: with
    CLIPS_KITTY_STORAGE_HOME pointing elsewhere, the install's own
    %LOCALAPPDATA%\\Clips Kitty folder is never copied, and so never removed
    with an "old copy"."""
    local = tmp_path / "RealLocal"
    (local / "Clips Kitty" / "data" / "models" / "manifests").mkdir(parents=True)
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    data = home / "data"
    make_library(data)
    assert storage_move.extras_for(data, home, None) == []


def test_the_command_checks_the_target_itself(home, tmp_path, capsys):
    data = home / "data"
    make_library(data)
    assert storage_move.cli(["--to", str(data / "clips")]) == 2
    last = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert last["result"] == "stopped" and last["reason"] == "refused"
    assert not (home / paths.POINTER_NAME).exists()
    # A fine target goes through the same command.
    assert storage_move.cli(["--to", str(tmp_path / "E")]) == 0
    assert paths.read_pointer(home)["path"] == str(tmp_path / "E")
    assert storage_move.cli(["--mark-done"]) == 0
    assert storage_move.read_journal(home)["state"] == "done"


# === review round 1: the holes the first review found, each with the case that showed it ===

WINDOWS = os.name == "nt"


def _stop_after_first_copy(monkeypatch):
    real = storage_move._copy_file
    seen = []

    def stop(src, dst, prog, cancel, rel):
        real(src, dst, prog, cancel, rel)
        seen.append(rel)
        cancel.write_text("stop", encoding="utf-8")

    monkeypatch.setattr(storage_move, "_copy_file", stop)
    return real


# --- the install folder (finding 7) -------------------------------------------------------------

def test_the_install_folder_itself_is_never_a_target(home, tmp_path, monkeypatch):
    install = tmp_path / "Clips Kitty"
    exe = install / "resources" / "backend" / "api.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"")
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(exe))
    dirs = storage_move.install_dirs()
    assert any(storage_move.same_folder(d, install) for d in dirs)
    data = home / "data"
    make_library(data)
    # Picking the install folder gives <install>\Clips Kitty: refused, since
    # an update or the uninstaller empties all of the install folder.
    answer = _check(home, install, data, install_dirs=dirs)
    assert answer["kind"] == "refused" and answer["reason"] == "install"


# --- junctions on Python 3.11 (finding 8) -------------------------------------------------------

def _junction(link: Path, to: Path) -> None:
    import _winapi

    _winapi.CreateJunction(str(to), str(link))


@pytest.mark.skipif(not WINDOWS, reason="junctions are Windows only")
def test_a_junction_is_seen_on_this_python(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    _junction(tmp_path / "link", real)
    assert storage_move._is_junction(str(tmp_path / "link"))
    assert not storage_move._is_junction(str(real))


@pytest.mark.skipif(not WINDOWS, reason="junctions are Windows only")
def test_a_junction_to_the_persons_own_folder_is_never_emptied(home, tmp_path):
    data = home / "data"
    make_library(data)
    mine = tmp_path / "MyVideos"
    mine.mkdir()
    (mine / "a.mp4").write_bytes(b"a" * 100)
    (mine / "b.mp4").write_bytes(b"b" * 100)
    (mine / "empty-folder").mkdir()
    _junction(data / "my-downloads", mine)
    target = tmp_path / "E"
    _move(home, data, target)
    storage_move.mark_done(home)
    manifest = paths.read_json(target / storage_move.MANIFEST_NAME)
    assert not any("my-downloads" in e["rel"] for e in manifest["files"])
    # The copy has a junction leading to the same folder, not a copy of it.
    assert storage_move._is_junction(str(target / "my-downloads"))
    assert storage_move.same_folder(os.path.realpath(target / "my-downloads"), mine)
    storage_move.remove_old(home)
    assert (mine / "a.mp4").read_bytes() == b"a" * 100
    assert (mine / "b.mp4").read_bytes() == b"b" * 100
    assert (mine / "empty-folder").is_dir()


@pytest.mark.skipif(not WINDOWS, reason="junctions are Windows only")
def test_a_junction_inside_the_library_points_at_the_new_folder(home, tmp_path):
    data = home / "data"
    make_library(data)
    _junction(data / "clips-link", data / "clips")
    target = tmp_path / "E"
    _move(home, data, target)
    assert storage_move.same_folder(os.path.realpath(target / "clips-link"), target / "clips")


# --- Carry on uses the partial copy as it is (findings 9 and 15) ---------------------------------

def test_carry_on_resumes_in_the_same_folder(home, tmp_path, monkeypatch):
    data = home / "data"
    make_library(data)
    target = tmp_path / "E" / "Lib"
    real = _stop_after_first_copy(monkeypatch)
    with pytest.raises(storage_move.MoveStopped):
        _move(home, data, target)
    assert any(target.iterdir())
    answer = _check(home, target, data)
    assert answer["kind"] == "fine" and storage_move.same_folder(answer["final"], target), answer
    monkeypatch.setattr(storage_move, "_copy_file", real)
    _move(home, data, answer["final"])
    assert storage_move.same_folder(paths.read_pointer(home)["path"], target)
    assert not (target / "Clips Kitty").exists()


def test_carry_on_after_a_crash_between_marker_and_pointer(home, tmp_path):
    data = home / "data"
    make_library(data)
    target = tmp_path / "E"
    _move(home, data, target)
    # As if killed after the marker but before the pointer: the journal says
    # copying, the target has the new marker, the pointer is the old one.
    (home / paths.POINTER_NAME).unlink()
    journal = storage_move.read_journal(home)
    journal["state"] = "stopped"
    storage_move._write_journal(home, journal)
    assert paths.read_marker(target)["generation"] == 1
    answer = _check(home, target, data)
    assert answer["kind"] == "fine" and storage_move.same_folder(answer["final"], target), answer


def test_a_second_move_is_refused_while_a_partial_copy_is_left(home, tmp_path, monkeypatch):
    data = home / "data"
    make_library(data)
    _stop_after_first_copy(monkeypatch)
    with pytest.raises(storage_move.MoveStopped):
        _move(home, data, tmp_path / "E")
    before = storage_move.read_journal(home)
    assert _check(home, tmp_path / "F", data)["reason"] == "partial_left"
    with pytest.raises(storage_move.MoveStopped) as e:
        storage_move.run_move(data, tmp_path / "F", home=home, extras=[], waits=NO_WAIT)
    assert e.value.reason == "partial_left"
    after = storage_move.read_journal(home)
    assert after["target"] == before["target"] and after["state"] == "stopped"
    assert not (tmp_path / "F").exists()


# --- a kept old copy survives a second move (findings 4 and 19) ---------------------------------

def test_a_kept_old_copy_is_still_removed_after_a_second_move(home, tmp_path):
    data = home / "data"
    make_library(data)
    first, second = tmp_path / "E", tmp_path / "F"
    _move(home, data, first)
    storage_move.mark_done(home)
    _move(home, first, second)
    storage_move.mark_done(home)
    journal = storage_move.read_journal(home)
    assert journal["earlier"][0]["source"] == str(data)
    pytest.importorskip("fastapi")  # server.storage_api; CI's light install may lack it
    from server.storage_api import _old_copy_bytes

    assert _old_copy_bytes(journal) > 2 * 5000  # both copies' downloads at least
    storage_move.remove_old(home)
    for old in (data, first):
        assert not (old / "clips" / "clip_0.mp4").exists()
        assert not (old / "downloads" / "v.mp4").exists()
    assert (second / "clips" / "clip_0.mp4").exists()
    assert storage_move.read_journal(home) is None


# --- leftovers after a finished move (finding 6) ------------------------------------------------

def test_leftovers_go_after_done_and_remove(home, tmp_path):
    data = home / "data"
    make_library(data)
    settings = home / "settings.yaml"
    settings.write_text(f"paths:\n  export_dir: {data / 'exports'}\n", encoding="utf-8")
    target = tmp_path / "E"
    _move(home, data, target, settings=str(settings))
    assert Path(str(settings) + storage_move.SETTINGS_BEFORE).exists()
    storage_move.mark_done(home)
    assert not Path(str(settings) + storage_move.SETTINGS_BEFORE).exists()
    storage_move.remove_old(home)
    assert not (data / "cache").exists() and not (data / "tmp").exists()
    assert paths.read_marker(data) is None
    # Electron's own logs stay where they are.
    assert (data / "logs").is_dir()


# --- the clip count never needs C: (finding 13) -------------------------------------------------

def test_the_clip_count_copy_uses_the_target_not_temp(home, tmp_path, monkeypatch):
    data = home / "data"
    make_library(data)
    held = sqlite3.connect(data / "state.db")
    try:
        held.execute("PRAGMA journal_mode=WAL")
        held.execute("PRAGMA wal_autocheckpoint=0")
        held.execute("INSERT INTO clips (path, render_opts) VALUES ('x', '{}')")
        held.commit()
        assert (data / "state.db-wal").stat().st_size > 0
        monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "no-such-temp"))
        result, _events = _move(home, data, tmp_path / "E")
        assert result["clips"] == 4
    finally:
        held.close()


# --- the legacy models folder in both places (finding 16) ---------------------------------------

def test_the_same_manifest_in_both_models_folders_does_not_stop_the_move(home, tmp_path):
    data = home / "data"
    make_library(data)
    (data / "models" / "manifests" / "gemma").write_text("from data", encoding="utf-8")
    legacy = tmp_path / "Clips Kitty" / "data" / "models"
    (legacy / "manifests").mkdir(parents=True)
    (legacy / "manifests" / "gemma").write_text("the legacy one, in use", encoding="utf-8")
    target = tmp_path / "E"
    _move(home, data, target, extras=[(legacy, "models")])
    assert (target / "models" / "manifests" / "gemma").read_text(encoding="utf-8") == "the legacy one, in use"
    storage_move.mark_done(home)
    storage_move.remove_old(home)
    # The data folder's own file was not copied, so it is never removed.
    assert (data / "models" / "manifests" / "gemma").read_text(encoding="utf-8") == "from data"


# --- refused places (findings 12, 17, 18) -------------------------------------------------------

def test_anything_under_appdata_is_refused(home, tmp_path):
    data = home / "data"
    make_library(data)
    appdata = tmp_path / "AppData"
    for sub in ("Local", "LocalLow", "Roaming"):
        (appdata / sub).mkdir(parents=True)
    env = {"LOCALAPPDATA": str(appdata / "Local"), "APPDATA": str(appdata / "Roaming")}
    assert _check(home, appdata, data, env)["reason"] == "appdata"
    assert _check(home, appdata / "LocalLow" / "x", data, env)["reason"] == "appdata"


def test_folders_windows_cleans_are_refused(home, tmp_path):
    data = home / "data"
    make_library(data)
    profile = tmp_path / "Me"
    (profile / "Downloads").mkdir(parents=True)
    env = {"USERPROFILE": str(profile)}
    assert _check(home, profile / "Downloads" / "Clips", data, env)["reason"] == "downloads"
    if WINDOWS:
        drive = os.path.splitdrive(str(tmp_path))[0] + "\\"
        assert _check(home, Path(drive) / "Windows.old" / "x", data, env)["reason"] == "windows"
        assert _check(home, Path(drive) / "$WINDOWS.~BT" / "x", data, env)["reason"] == "windows"


@pytest.mark.skipif(not WINDOWS, reason="symbolic links to a share are a Windows case")
def test_a_link_to_a_share_is_refused(home, tmp_path, monkeypatch):
    data = home / "data"
    make_library(data)
    monkeypatch.setattr(os.path, "realpath", lambda p, **kw: "\\\\server\\share\\x"
                        if "netlink" in str(p) else os.path.abspath(str(p)))
    assert _check(home, tmp_path / "netlink", data)["reason"] == "network"


def test_a_folder_inside_the_real_data_folder_is_refused(home, tmp_path, monkeypatch):
    data = home / "data"
    make_library(data)
    via = tmp_path / "via-link"
    real_realpath = os.path.realpath

    def realpath(p, **kw):
        if storage_move.same_folder(p, via):
            return str(data)
        return real_realpath(p, **kw)

    monkeypatch.setattr(os.path, "realpath", realpath)
    answer = _check(home, data / "sub", via)
    assert answer["kind"] == "refused" and answer["reason"] in ("nested", "not_empty")


# --- an older copy, and a newer one (finding 10) ------------------------------------------------

def test_a_newer_copy_of_this_library_can_be_used(home, tmp_path):
    data = home / "data"
    make_library(data)
    newer = tmp_path / "E"
    make_library(newer)
    paths.write_json_atomic(newer / paths.MARKER_NAME, {"data_id": "lib-1", "generation": 3})
    assert _check(home, newer, data)["kind"] == "library"
    older = tmp_path / "F"
    make_library(older)
    paths.write_json_atomic(data / paths.MARKER_NAME, {"data_id": "lib-1", "generation": 2})
    paths.write_json_atomic(older / paths.MARKER_NAME, {"data_id": "lib-1", "generation": 1})
    assert _check(home, older, data)["kind"] == "older_copy"


# --- Remove the partial copy after a stopped move back (finding 19) ------------------------------

def test_a_stopped_move_back_keeps_the_older_copys_marker(home, tmp_path, monkeypatch):
    data = home / "data"
    make_library(data)
    target = tmp_path / "E"
    _move(home, data, target)
    storage_move.mark_done(home)
    old_marker = paths.read_marker(data)

    def crash_at_switch(path):
        raise storage_move.MoveStopped("copy_error", "stopped right before the switch")

    # Back into the default folder, over the older copy; stops after the new
    # marker was written there, right before the pointer.
    monkeypatch.setattr(storage_move, "volume_serial", crash_at_switch)
    with pytest.raises(storage_move.MoveStopped):
        _move(home, target, data)
    assert paths.read_marker(data)["generation"] == 2
    storage_move.forget_partial(home)
    assert paths.read_marker(data) == old_marker


# --- nothing half made after a database failure (finding 19) ------------------------------------

def test_a_failed_database_copy_leaves_no_temp_file(home, tmp_path, monkeypatch):
    data = home / "data"
    make_library(data)
    target = tmp_path / "E"

    class Failing:
        def backup(self, other, **_kw):
            other.execute("CREATE TABLE half (x)")  # something written, then the failure
            other.commit()
            raise sqlite3.DatabaseError("disk I/O error")

        def close(self):
            pass

    def enter(self):
        self.con = Failing()
        return self.con

    monkeypatch.setattr(storage_move._ReadOnly, "__enter__", enter)
    with pytest.raises((storage_move.MoveStopped, sqlite3.DatabaseError)):
        _move(home, data, target)
    assert not list(target.rglob("*.ckmove*"))


# --- one mover at a time; stopping says why (findings 14 and 19) ---------------------------------

def test_two_movers_never_run_at_once(home, tmp_path):
    data = home / "data"
    make_library(data)
    with storage_move._MoverLock(home):
        with pytest.raises(storage_move.MoveStopped) as e:
            storage_move.run_move(data, tmp_path / "E", home=home, extras=[], waits=NO_WAIT)
    assert e.value.reason == "busy"
    _move(home, data, tmp_path / "E")  # free again afterwards


def test_a_closed_app_stops_the_move_saying_so(home, tmp_path, monkeypatch):
    data = home / "data"
    make_library(data)
    real = storage_move._copy_file

    def closed(src, dst, prog, cancel, rel):
        real(src, dst, prog, cancel, rel)
        cancel.write_text("app_closed", encoding="utf-8")

    monkeypatch.setattr(storage_move, "_copy_file", closed)
    with pytest.raises(storage_move.MoveStopped) as e:
        _move(home, data, tmp_path / "E")
    assert e.value.reason == "app_closed"
    assert paths.read_pointer(home) is None


def test_the_command_reports_a_stop_before_it_began(home, tmp_path, monkeypatch, capsys):
    data = home / "data"
    make_library(data)
    with storage_move._MoverLock(home):
        code = storage_move.cli(["--to", str(tmp_path / "E"), "--source", str(data)])
    assert code == 2
    lines = [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.startswith("{")]
    assert lines[-1]["result"] == "stopped" and lines[-1]["reason"] == "busy"


# --- the safety net for paths the rewrite missed (finding 2) ------------------------------------

def test_a_missed_clip_path_is_found_in_the_new_folder(home, tmp_path):
    from core.state import StateDB

    old, new = tmp_path / "C" / "data", tmp_path / "E"
    (new / "clips").mkdir(parents=True)
    (new / "clips" / "a.mp4").write_bytes(b"v")
    paths.write_json_atomic(home / paths.POINTER_NAME, {"version": 1, "path": str(new), "data_id": "x",
                                                         "generation": 1, "previous": [str(old)]})
    db = StateDB(new / "state.db")
    try:
        db.conn.execute("PRAGMA foreign_keys=OFF")
        db.conn.execute("INSERT INTO clips (id, video_id, start_s, end_s, score, path, created_at) "
                        "VALUES (1, 'v', 0, 1, 50, ?, 'now')", (str(old / "clips" / "a.mp4"),))
        db.conn.commit()
        row = db.get_clip(1)
        assert storage_move.same_folder(row["path"], new / "clips" / "a.mp4")
        assert storage_move.same_folder(_db_values(new / "state.db", "SELECT path FROM clips")[0],
                                        new / "clips" / "a.mp4")
    finally:
        db.close()


def test_an_editor_project_reads_missed_media_in_the_new_folder(home, tmp_path):
    from kitty_editor import registry

    old, new = tmp_path / "C" / "data", tmp_path / "E"
    (new / "clips").mkdir(parents=True)
    (new / "clips" / "a.mp4").write_bytes(b"v")
    paths.write_json_atomic(home / paths.POINTER_NAME, {"version": 1, "path": str(new), "data_id": "x",
                                                         "generation": 1, "previous": [str(old)]})
    registry.set_path_rebase(paths.rebase)
    try:
        manifest = registry._rebased({"media": [str(old / "clips" / "a.mp4"), str(tmp_path / "elsewhere.mp4")],
                                      "clip": {"file": str(old / "clips" / "a.mp4")}})
    finally:
        registry.set_path_rebase(None)
    assert storage_move.same_folder(manifest["media"][0], new / "clips" / "a.mp4")
    assert manifest["media"][1] == str(tmp_path / "elsewhere.mp4")
    assert storage_move.same_folder(manifest["clip"]["file"], new / "clips" / "a.mp4")



def test_a_move_back_with_the_old_copy_kept_never_removes_the_live_files(home, tmp_path):
    data = home / "data"
    shas = make_library(data)
    away = tmp_path / "E"
    _move(home, data, away)
    storage_move.mark_done(home)
    _move(home, away, data)  # back into the default folder, over the kept old copy
    storage_move.mark_done(home)
    pytest.importorskip("fastapi")  # server.storage_api; CI's light install may lack it
    from server.storage_api import _old_copy_bytes

    journal = storage_move.read_journal(home)
    live_files = sum(f.stat().st_size for f in data.rglob("*") if f.is_file())
    assert _old_copy_bytes(journal) < live_files
    storage_move.remove_old(home)
    for rel, sha in shas.items():
        assert _sha(data / rel) == sha
        assert not (away / rel).exists()
    assert paths.read_marker(data)["generation"] == 2


# --- desktop test round 1 (bb-storage-1) ---------------------------------------------------------

def _rename_and_find(home, tmp_path, *, keep_old=True):
    """Move to B, keep the old copy, then B renamed to C and "Find my files..."
    picked C (the pointer as storageMove.ts writes it)."""
    data = home / "data"
    shas = make_library(data)
    b = tmp_path / "B"
    _move(home, data, b)
    storage_move.mark_done(home)
    c = tmp_path / "C"
    os.rename(b, c)
    pointer = paths.read_pointer(home)
    pointer.update({"path": str(c), "previous": [str(b), *pointer["previous"]], "aliases": [str(c)],
                    "relocated_from": [str(b)]})
    paths.write_json_atomic(home / paths.POINTER_NAME, pointer)
    return data, b, c, shas


def test_a_found_library_under_a_new_path_takes_its_stored_paths_along(home, tmp_path):
    data, b, c, shas = _rename_and_find(home, tmp_path)
    settings = home / "settings.yaml"
    settings.write_text(f"whisper:\n  onnx_dir: {b / 'models' / 'w'}\n", encoding="utf-8")
    proj = c / "editor" / "projects" / "p1" / "manifest.json"
    paths.write_json_atomic(proj, {"id": "p1", "kind": "clip", "project_dir": str(b / "editor" / "projects" / "p1"
                                                                                  / "p" / "Clip")})
    before = {rel: _sha(c / rel) for rel in shas}
    result = storage_move.settle_relocated(home, c, settings=str(settings))
    assert result and result["rewritten"] > 0
    # The library database, a side database, the editor's project record and its project file.
    for value in _db_values(c / "state.db", "SELECT path FROM clips"):
        assert storage_move.is_inside(value, c), value
    assert all(storage_move.is_inside(v, c) for v in _db_values(c / "stream-workflows.sqlite3", "SELECT p FROM n"))
    assert storage_move.is_inside(json.loads(proj.read_text(encoding="utf-8"))["project_dir"], c)
    concat = c / "editor" / "projects" / "p1" / "p" / "Clip" / "project.concat"
    assert str(b) not in concat.read_text(encoding="utf-8").replace("\\\\", "\\")
    assert str(c / "models" / "w") in settings.read_text(encoding="utf-8")
    # Nothing moved or deleted: every clip is where it was, unchanged, and so is the old copy.
    assert {rel: _sha(c / rel) for rel in shas} == before
    for rel, sha in shas.items():
        assert _sha(data / rel) == sha
    # Done once: the pointer no longer asks for it.
    assert "relocated_from" not in paths.read_pointer(home)
    assert storage_move.settle_relocated(home, c, settings=str(settings)) is None


def test_after_find_my_files_the_old_copy_is_still_offered_and_removable(home, tmp_path):
    data, b, c, shas = _rename_and_find(home, tmp_path)
    storage_move.settle_relocated(home, c)
    journal = storage_move.read_journal(home)
    assert storage_move.same_folder(journal["target"], c)
    pytest.importorskip("fastapi")
    from server.storage_api import _old_copy_bytes

    assert _old_copy_bytes(storage_move.read_journal(home)) > 0
    freed = storage_move.remove_old(home)
    assert freed["freed_bytes"] > 0
    for rel, sha in shas.items():
        assert _sha(c / rel) == sha  # the live library is untouched
        assert not (data / rel).exists()


def test_settle_does_nothing_without_a_relocation(home, tmp_path):
    data = home / "data"
    make_library(data)
    target = tmp_path / "E"
    _move(home, data, target)
    storage_move.mark_done(home)
    snapshot = _tree(target)
    assert storage_move.settle_relocated(home, target) is None
    assert _tree(target) == snapshot
    assert storage_move.settle_relocated(None, target) is None


def test_an_editor_project_opens_from_a_renamed_folder(tmp_path):
    from kitty_editor import registry

    lib = tmp_path / "C"
    home_dir = lib / "editor" / "projects" / "p1"
    (home_dir / "p" / "Flash Flood").mkdir(parents=True)
    stale = str(tmp_path / "B" / "editor" / "projects" / "p1" / "p" / "Flash Flood")
    paths.write_json_atomic(home_dir / "manifest.json", {"id": "p1", "kind": "clip", "project_dir": stale})
    found = registry._found_here({"project_dir": stale}, home_dir)
    assert storage_move.same_folder(found["project_dir"], home_dir / "p" / "Flash Flood")
    here = str(home_dir / "p" / "Flash Flood")
    assert registry._found_here({"project_dir": here}, home_dir)["project_dir"] == here
    gone = str(tmp_path / "B" / "x" / "p" / "Other")
    assert registry._found_here({"project_dir": gone}, home_dir)["project_dir"] == gone


def test_removing_a_partial_copy_keeps_the_folder_the_person_picked(home, tmp_path, monkeypatch):
    data = home / "data"
    make_library(data)
    picked = tmp_path / "picked"
    picked.mkdir()

    def crash_at_switch(path):
        raise storage_move.MoveStopped("copy_error", "stopped right before the switch")

    monkeypatch.setattr(storage_move, "volume_serial", crash_at_switch)
    with pytest.raises(storage_move.MoveStopped):
        _move(home, data, picked)
    assert storage_move.read_journal(home)["target_existed"] is True
    storage_move.forget_partial(home)
    assert picked.is_dir() and not any(picked.iterdir())
    # A folder the mover made itself still goes.
    made = tmp_path / "made"
    with pytest.raises(storage_move.MoveStopped):
        _move(home, data, made)
    storage_move.forget_partial(home)
    assert not made.exists()


def test_the_check_of_the_copy_reports_progress(home, tmp_path):
    data = home / "data"
    make_library(data)
    _result, events = _move(home, data, tmp_path / "E")
    checks = [e for e in events if e.get("phase") == "verify"]
    assert checks and all("done_bytes" in e and "total_bytes" in e for e in checks)


def test_the_folder_clips_kitty_keeps_its_settings_in_is_named_as_such(home, tmp_path):
    data = home / "data"
    make_library(data)
    (home / "settings.yaml").write_text("x: 1\n", encoding="utf-8")
    answer = _check(home, home, data, {})
    assert answer["kind"] == "refused" and answer["reason"] == "home"


# --- usability round 1 (ux:storage-1) ------------------------------------------------------------

def test_the_estimate_counts_files_as_well_as_bytes(tmp_path):
    few = storage_move.estimate_seconds(tmp_path, 10 ** 9, files=100)
    many = storage_move.estimate_seconds(tmp_path, 10 ** 9, files=12000)
    assert few and many
    # 12,000 small files take minutes whatever their size (about 248 s in ux:storage-1).
    assert many[0] > few[0] and many[1] >= 300
    assert many[0] <= many[1]


def test_the_check_says_how_much_is_left_to_copy(home, tmp_path, monkeypatch):
    data = home / "data"
    make_library(data)
    target = tmp_path / "E"
    answer = storage_move.check_target(target, data_dir=data, home=home, env={})
    assert answer["kind"] == "fine"
    assert answer["files"] > 0 and answer["copy_files"] == answer["files"]
    assert answer["copy_bytes"] == answer["bytes"]
    # A stopped move's partial copy: what is there unchanged is not counted again.
    real = storage_move._copy_file
    calls = {"n": 0}

    def stop_after_two(src, dst, prog, cancel, rel):
        calls["n"] += 1
        if calls["n"] == 3:
            cancel.write_text("stop", encoding="utf-8")
        return real(src, dst, prog, cancel, rel)

    monkeypatch.setattr(storage_move, "_copy_file", stop_after_two)
    with pytest.raises(storage_move.MoveStopped):
        _move(home, data, target)
    again = storage_move.check_target(target, data_dir=data, home=home, env={})
    assert again["kind"] == "fine", again
    assert again["copy_files"] < again["files"] and again["copy_bytes"] < again["bytes"]


def test_the_time_left_waits_and_counts_files(monkeypatch):
    clock = {"now": 100.0}
    monkeypatch.setattr(storage_move.time, "monotonic", lambda: clock["now"])
    events = []
    prog = storage_move._Progress(events.append, 10 * 1024 * 1024, files=1000)
    prog.done = 1024 * 1024
    prog.files_done = 10
    clock["now"] += 1.0
    prog.step("copy", force=True)
    assert events[-1]["eta_s"] is None  # too early to guess
    assert events[-1]["done_files"] == 10 and events[-1]["total_files"] == 1000
    clock["now"] += 9.0  # 10 s for 1 MB and 10 files: the 990 files left dominate
    prog.step("copy", force=True)
    eta = events[-1]["eta_s"]
    # By bytes alone it would say 90 s; files bring it near 10 s x 99.
    assert eta is not None and eta > 500
    assert "file" in events[-1]


def test_a_full_drive_while_checking_says_no_space(home, tmp_path, monkeypatch):
    data = home / "data"
    make_library(data)
    target = tmp_path / "E"
    real = paths.write_json_atomic

    def full(path, value, *a, **kw):
        if Path(path).name == storage_move.MANIFEST_NAME:
            raise OSError(28, "No space left on device")
        return real(path, value, *a, **kw)

    monkeypatch.setattr(paths, "write_json_atomic", full)
    old_tree = _tree(data)
    with pytest.raises(storage_move.MoveStopped) as e:
        _move(home, data, target)
    assert e.value.reason == "no_space"
    journal = storage_move.read_journal(home)
    assert journal["state"] == "stopped" and journal["reason"] == "no_space"
    assert not (home / paths.POINTER_NAME).exists()
    assert _tree(data) == old_tree


def test_the_command_names_a_full_drive_too(home, tmp_path, monkeypatch, capsys):
    data = home / "data"
    make_library(data)

    def boom(*a, **kw):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(storage_move, "run_move", boom)
    assert storage_move.cli(["--to", str(tmp_path / "E")]) == 2
    last = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert last["reason"] == "no_space"


def test_remove_old_leaves_no_logs_behind_after_a_move_back(home, tmp_path):
    data = home / "data"
    shas = make_library(data)
    away = tmp_path / "E"
    _move(home, data, away)
    storage_move.mark_done(home)
    storage_move.remove_old(home)
    # Used from the new folder: it writes logs of its own, one with the same
    # name as a log the default folder keeps.
    (away / "logs" / "agent.jsonl").write_text("from away", encoding="utf-8")
    (data / "logs").mkdir(exist_ok=True)
    (data / "logs" / "agent.jsonl").write_text("the app's own", encoding="utf-8")
    (data / "logs" / "engine.log").write_text("keep me", encoding="utf-8")
    _move(home, away, data)
    storage_move.mark_done(home)
    storage_move.remove_old(home)
    assert not (away / "logs").exists()
    assert not away.exists() or not any(away.iterdir())
    # The app's own logs in the default folder are never touched.
    assert (data / "logs" / "engine.log").read_text(encoding="utf-8") == "keep me"
    assert (data / "logs" / "agent.jsonl").read_text(encoding="utf-8") == "the app's own"
    for rel, sha in shas.items():
        assert _sha(data / rel) == sha
    # Picking the same folder again uses it as it is, not a folder inside it.
    away.mkdir(exist_ok=True)
    answer = storage_move.check_target(away, data_dir=data, home=home, env={})
    assert answer["kind"] == "fine" and storage_move.same_folder(answer["final"], away), answer
