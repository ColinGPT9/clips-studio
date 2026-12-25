"""Moving Clips Kitty's files (#313), the second half: the editor's own large
files go along, and the rare ways a move used to lose something (the app gone
while it runs, going back cut off, a folder that can't be read, an older copy
that was used meanwhile).

Everything is made up and in a temporary folder: the editor's usual folder is
the one beside the test's home, never the real one."""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from test_storage_move import _db_values, _move, _sha, _tree, home, make_library  # noqa: F401

from core import paths, storage_move

WINDOWS = os.name == "nt"
ROOT = Path(__file__).resolve().parent.parent


def make_editor(home: Path) -> Path:  # noqa: F811
    """A stand-in %LOCALAPPDATA%\\com.clipskitty.editor beside the home."""
    folder = home.parent / "com.clipskitty.editor"
    for name, size in (("whisper-models/base.bin", 40_000), ("tts-models/voice/model.onnx", 30_000),
                       ("audio/my sound.wav", 5_000), ("voices/me.wav", 4_000), ("caption-previews/a.png", 900)):
        f = folder / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(os.urandom(size))
    (folder / "voices" / "voices.json").write_text(json.dumps([{"file": str(folder / "voices" / "me.wav")}]),
                                                   encoding="utf-8")
    return folder


def with_sound(data: Path, editor: Path) -> Path:
    """The library's project uses a sound of the editor's Audio page."""
    project = data / "editor/projects/p1/p/Clip/project.concat"
    project.write_text(json.dumps({"media": [{"path": str(data / "clips" / "clip_0.mp4")},
                                             {"path": str(editor / "audio" / "my sound.wav")}]}), encoding="utf-8")
    return project


def sound_of(data: Path) -> Path:
    text = (data / "editor/projects/p1/p/Clip/project.concat").read_text(encoding="utf-8")
    return Path(json.loads(text)["media"][1]["path"])


def cli(capsys, *args) -> tuple[int, list[dict]]:
    code = storage_move.cli([str(a) for a in args])
    return code, [json.loads(x) for x in capsys.readouterr().out.splitlines() if x.startswith("{")]


def move_all(home, source, target):  # noqa: F811
    """A move with everything that goes along, as the command does it."""
    result, _events = _move(home, source, target, extras=None)
    storage_move.mark_done(home)
    return result


# --- the editor's own files ----------------------------------------------------------------------

def test_the_editors_files_move_are_counted_removed_and_come_back(home, tmp_path):  # noqa: F811
    data = home / "data"
    make_library(data)
    editor = make_editor(home)
    with_sound(data, editor)
    before = {k: v for k, v in _tree(editor).items() if not k.startswith("caption-previews/")}
    models = sum(len(v) for v in before.values())
    away = tmp_path / "E"
    plain = storage_move.folder_bytes(data)
    answer = storage_move.check_target(away, data_dir=data, home=home, env={}, estimate=False)
    assert answer["bytes"] == plain + models == answer["copy_bytes"]
    assert paths.moved_editor_data(data) is None

    move_all(home, data, away)
    there = _tree(away / "editor-data")
    assert set(there) == set(before)  # not the previews the editor draws again
    assert {k: v for k, v in there.items() if not k.endswith(".json")} == \
        {k: v for k, v in before.items() if not k.endswith(".json")}
    assert json.loads(there["voices/voices.json"])[0]["file"] == str(away / "editor-data" / "voices" / "me.wav")
    assert sound_of(away) == away / "editor-data" / "audio" / "my sound.wav" and sound_of(away).is_file()
    assert paths.moved_editor_data(away) == away / "editor-data"
    assert _tree(editor).keys() > before.keys()  # the move itself removes nothing

    pytest.importorskip("fastapi")
    from server.storage_api import _old_copy_bytes

    assert _old_copy_bytes(storage_move.read_journal(home)) >= models
    result = storage_move.remove_old(home)
    assert result["kept"] == [] and not editor.exists()
    assert (away / "editor-data" / "whisper-models" / "base.bin").is_file()

    # A sound made there, then everything back into the default folder.
    (away / "editor-data" / "audio" / "new.wav").write_bytes(b"made on the other drive")
    move_all(home, away, data)
    assert not (data / "editor-data").exists() and paths.moved_editor_data(data) is None
    assert (editor / "audio" / "new.wav").read_bytes() == b"made on the other drive"
    assert _tree(editor)["whisper-models/base.bin"] == before["whisper-models/base.bin"]
    assert _tree(editor)["voices/voices.json"] == before["voices/voices.json"]
    assert sound_of(data) == editor / "audio" / "my sound.wav" and sound_of(data).is_file()
    storage_move.remove_old(home)
    assert not away.exists() and (editor / "tts-models" / "voice" / "model.onnx").is_file()


def test_removing_old_copies_never_takes_the_editors_folder_in_use(home, tmp_path):  # noqa: F811
    """There and back with every old copy kept: the first move's list names
    the editor's usual folder, which is in use again."""
    data = home / "data"
    make_library(data)
    editor = make_editor(home)
    before = _tree(editor)
    away = tmp_path / "E"
    move_all(home, data, away)
    move_all(home, away, data)
    storage_move.remove_old(home)
    assert _tree(editor) == before
    assert not (away / "editor-data").exists()


def test_from_one_drive_to_another_the_editors_files_follow(home, tmp_path):  # noqa: F811
    data = home / "data"
    make_library(data)
    with_sound(data, make_editor(home))
    first, second = tmp_path / "E", tmp_path / "F"
    move_all(home, data, first)
    move_all(home, first, second)
    storage_move.remove_old(home)
    assert sound_of(second) == second / "editor-data" / "audio" / "my sound.wav" and sound_of(second).is_file()
    assert not (first / "editor-data").exists() and not (home.parent / "com.clipskitty.editor").exists()


def test_the_editor_uses_the_new_folder_also_when_it_had_nothing_yet(home, tmp_path):  # noqa: F811
    data = home / "data"
    make_library(data)
    away = tmp_path / "E"
    move_all(home, data, away)
    assert paths.moved_editor_data(away) == away / "editor-data"


def test_a_library_without_editor_files_keeps_the_usual_folder(home, tmp_path):  # noqa: F811
    """"Use the files in this folder" on a library that never had them: what
    the editor has stays within reach, and goes along with the next move."""
    data = home / "data"
    make_library(data)
    editor = make_editor(home)
    other = tmp_path / "E"
    make_library(other)
    paths.write_json_atomic(other / paths.MARKER_NAME, {"data_id": "lib-2", "generation": 0})
    storage_move.use_existing(home, other, current_data_dir=data)
    assert paths.moved_editor_data(other) is None
    assert storage_move.editor_folder_in_use(other, home) == editor
    move_all(home, other, tmp_path / "F")
    assert (tmp_path / "F" / "editor-data" / "voices" / "me.wav").is_file()


def test_a_stopped_move_back_leaves_the_editors_old_files_as_they_were(home, tmp_path, monkeypatch):  # noqa: F811
    data = home / "data"
    make_library(data)
    editor = make_editor(home)
    away = tmp_path / "E"
    move_all(home, data, away)
    kept = {**_tree(data), **{f"editor:{k}": v for k, v in _tree(editor).items()}}
    # Changed since on the other drive, so the move back replaces older files.
    (away / "editor-data" / "audio" / "my sound.wav").write_bytes(b"cut shorter")
    (away / "editor-data" / "audio" / "new.wav").write_bytes(b"new")
    (away / "clips" / "clip_1.mp4").write_bytes(b"made again")

    def stop(_path):
        raise storage_move.MoveStopped("copy_error", "right before the switch")

    monkeypatch.setattr(storage_move, "volume_serial", stop)
    with pytest.raises(storage_move.MoveStopped):
        _move(home, away, data, extras=None)
    assert (editor / "audio" / "new.wav").is_file()
    storage_move.forget_partial(home)
    assert {**_tree(data), **{f"editor:{k}": v for k, v in _tree(editor).items()}} == kept


@pytest.mark.skipif(not WINDOWS, reason="junctions are a Windows case")
def test_a_linked_models_folder_is_never_copied_or_emptied(home, tmp_path):  # noqa: F811
    import _winapi

    data = home / "data"
    make_library(data)
    editor = make_editor(home)
    own = tmp_path / "my own models"
    shutil.move(str(editor / "whisper-models"), str(own))
    _winapi.CreateJunction(str(own), str(editor / "whisper-models"))
    away = tmp_path / "E"
    move_all(home, data, away)
    assert storage_move._is_junction(str(away / "editor-data" / "whisper-models"))
    storage_move.remove_old(home)
    move_all(home, away, data)
    storage_move.remove_old(home)
    assert (own / "base.bin").is_file()


def test_every_editor_the_engine_starts_is_told_where_its_files_are(home, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setenv(paths.EDITOR_DATA_ENV, "left over")
    monkeypatch.setattr(paths, "ACTIVE_DATA_DIR", str(home / "data"))
    assert paths.EDITOR_DATA_ENV not in paths.editor_env(dict(os.environ))
    away = tmp_path / "E"
    monkeypatch.setattr(paths, "ACTIVE_DATA_DIR", str(away))
    assert paths.EDITOR_DATA_ENV not in paths.editor_env(dict(os.environ))  # no such folder there
    (away / "editor-data").mkdir(parents=True)
    seen = {}

    class Popen:
        def __init__(self, *_a, env=None, **_kw):
            seen.update(env)
            raise OSError("not started in a test")

    from kitty_editor import automation

    monkeypatch.setattr(automation.subprocess, "Popen", Popen)
    with pytest.raises(automation.EditorError):
        automation.Session("editor.exe", [tmp_path], tmp_path / "log.txt")
    assert seen[paths.EDITOR_DATA_ENV] == str(away / "editor-data") and seen["CLIPS_KITTY_HOST"] == "1"


# --- the app goes away while it moves (R2-S1) -----------------------------------------------------

@pytest.mark.parametrize("phase", ["copy", "database", "paths", "verify", "switch"])
def test_a_move_nobody_watches_never_switches(home, tmp_path, monkeypatch, capsys, phase):  # noqa: F811
    """The app's process ends (a real one, by its number) at each phase; the
    app opened again meanwhile and cleared the cancel file."""
    data = home / "data"
    make_library(data)
    settings = home / "settings.yaml"
    settings.write_text(f"x: {data}\n", encoding="utf-8")
    old = _tree(data)
    app = subprocess.Popen([sys.executable, "-c", "input()"], stdin=subprocess.PIPE)

    def end_app(*_a):
        app.kill()
        app.wait()
        (home / storage_move.CANCEL_NAME).unlink(missing_ok=True)

    def before(name):
        real = getattr(storage_move, name)

        def run(*a, **kw):
            end_app()
            return real(*a, **kw)

        monkeypatch.setattr(storage_move, name, run)

    if phase == "switch":
        real_write = paths.write_json_atomic

        def write(path, value):
            if Path(path).name == storage_move.POINTER_BEFORE:
                end_app()
            return real_write(path, value)

        monkeypatch.setattr(paths, "write_json_atomic", write)
    else:
        before({"copy": "_copy_file", "database": "_sqlite_backup", "paths": "_rewrite_text_file",
                "verify": "_side_stamps"}[phase])
    try:
        code, said = cli(capsys, "--to", tmp_path / "E", "--settings", settings, "--parent", app.pid)
    finally:
        app.kill()
        app.wait()
    assert code == 2 and said[-1]["reason"] == "app_closed"
    assert paths.read_pointer(home) is None and _tree(data) == old
    assert settings.read_text(encoding="utf-8") == f"x: {data}\n"
    assert storage_move.read_journal(home)["reason"] == "app_closed"
    monkeypatch.undo()
    monkeypatch.setenv(paths.STORAGE_HOME_ENV, str(home))
    assert cli(capsys, "--to", tmp_path / "E", "--settings", settings, "--parent", os.getpid())[0] == 0  # Carry on


# --- going back, cut off (R2-S2) ------------------------------------------------------------------

@pytest.mark.parametrize("lose_record", [False, True])
def test_going_back_twice_keeps_the_library_it_went_back_to(home, tmp_path, monkeypatch, lose_record):  # noqa: F811
    data = home / "data"
    make_library(data)
    settings = home / "settings.yaml"
    settings.write_text(f"x: {data}\n", encoding="utf-8")
    first, second = tmp_path / "E", tmp_path / "F"
    _move(home, data, first, settings=str(settings))
    storage_move.mark_done(home)
    storage_move.remove_old(home)
    on_first = settings.read_bytes()
    _move(home, first, second, settings=str(settings))
    if lose_record:
        (home / storage_move.POINTER_BEFORE).unlink()
    real = storage_move._write_journal

    def killed(h, j):
        if j.get("state") == "start_failed":
            raise SystemExit("killed here")
        return real(h, j)

    monkeypatch.setattr(storage_move, "_write_journal", killed)
    with pytest.raises(SystemExit):
        storage_move.undo_switch(home)
    monkeypatch.setattr(storage_move, "_write_journal", real)
    assert storage_move.undo_switch(home)
    pointer = paths.read_pointer(home)
    assert pointer["path"] == str(first) and paths.storage_status(first, pointer) == "ok"
    assert settings.read_bytes() == on_first
    assert storage_move.read_journal(home)["state"] == "start_failed"
    assert not (home / storage_move.POINTER_BEFORE).exists()


# --- a folder that can't be read (R2-S3) ----------------------------------------------------------

def test_a_folder_that_cannot_be_read_stops_the_move(home, tmp_path, monkeypatch, capsys):  # noqa: F811
    data = home / "data"
    make_library(data)
    locked = data / "clips" / "locked"
    locked.mkdir()
    (locked / "only_copy.mp4").write_bytes(b"the only one")
    if WINDOWS:
        user = os.environ["USERNAME"]
        subprocess.run(["icacls", str(locked), "/deny", f"{user}:(RX)"], capture_output=True, check=True)
    else:
        real = os.scandir

        def scandir(p):
            if str(p) == str(locked):
                raise PermissionError(13, "denied")
            return real(p)

        monkeypatch.setattr(os, "scandir", scandir)
    try:
        answer = storage_move.check_target(tmp_path / "E", data_dir=data, home=home, env={}, estimate=False)
        assert (answer["kind"], answer["reason"], answer["detail"]) == ("refused", "unreadable", "clips/locked")
        code, said = cli(capsys, "--to", tmp_path / "E")
        assert code == 2 and said[-1] == {"result": "stopped", "reason": "unreadable", "detail": "clips/locked"}
        with pytest.raises(storage_move.MoveStopped) as e:
            _move(home, data, tmp_path / "E")  # locked after the check
        assert e.value.reason == "unreadable" and paths.read_pointer(home) is None
    finally:
        if WINDOWS:
            subprocess.run(["icacls", str(locked), "/remove:d", user], capture_output=True, check=True)
    assert (locked / "only_copy.mp4").exists()


# --- "Use the older copy", then back (R2-S4) -------------------------------------------------------

def _use_older_and_make_a_clip(home, tmp_path):  # noqa: F811
    data = home / "data"
    make_library(data)
    away = tmp_path / "E"
    _move(home, data, away)
    storage_move.mark_done(home)
    pointer = paths.read_pointer(home)
    pointer.update(path=str(data), generation=0, previous=[str(away)], aliases=[str(data)])
    paths.write_json_atomic(home / paths.POINTER_NAME, pointer)
    new = data / "clips" / "made_meanwhile.mp4"
    new.write_bytes(b"only here")
    con = sqlite3.connect(data / "state.db")
    con.execute("INSERT INTO clips (path) VALUES (?)", (str(new),))
    con.commit()
    assert storage_move.clips_only_in(con, data, away) == 1
    con.close()
    return data, away, new


def test_clips_made_on_the_older_copy_stay_within_reach(home, tmp_path):  # noqa: F811
    data, away, new = _use_older_and_make_a_clip(home, tmp_path)
    assert storage_move.check_target(away, data_dir=data, home=home, env={})["kind"] == "library"
    storage_move.use_existing(home, away, current_data_dir=data)
    kept = _tree(data)
    pytest.importorskip("fastapi")
    from server.storage_api import _old_copy_bytes

    assert _old_copy_bytes(storage_move.read_journal(home)) == 0
    assert storage_move.remove_old(home)["removed"] == 0
    assert _tree(data) == kept  # the whole library, not only the new clip
    # And back to it: also the default folder is offered as a library.
    answer = storage_move.check_target(data, data_dir=away, home=home, env={})
    assert answer["kind"] == "library" and answer["library"]["clips"] == 4
    assert storage_move.related(paths.read_marker(data), paths.read_marker(away))
    storage_move.use_existing(home, data, current_data_dir=away)
    assert paths.storage_status(data, paths.read_pointer(home)) == "ok"
    assert str(new) in _db_values(data / "state.db", "SELECT path FROM clips")
    # The newer folder was not made another library by leaving it.
    assert paths.read_marker(away)["data_id"] == "lib-1"


# --- a failure after the switch (R2-M1) ------------------------------------------------------------

@pytest.mark.parametrize("what", ["journal once", "journal", "settings"])
def test_a_failure_after_the_switch_is_a_finished_move(home, tmp_path, monkeypatch, capsys, what):  # noqa: F811
    data = home / "data"
    make_library(data)
    settings = home / "settings.yaml"
    settings.write_text(f"x: {data}\n", encoding="utf-8")
    away = tmp_path / "E"
    left = {"n": 1 if what == "journal once" else 99}
    real = storage_move._write_journal

    def held(h, j):
        if j.get("state") == "switched" and left["n"] > 0:
            left["n"] -= 1
            raise PermissionError(13, "held by antivirus")
        return real(h, j)

    def open_elsewhere(_home):
        raise PermissionError(13, "settings.yaml is open in another program")

    with monkeypatch.context() as m:
        if what == "settings":
            m.setattr(storage_move, "apply_settings", open_elsewhere)
        else:
            m.setattr(storage_move, "_write_journal", held)
        code, said = cli(capsys, "--to", away, "--settings", settings)
        assert code == 0 and said[-1]["result"] == "switched" and said[-1]["clips"] == 3
        if what == "settings":
            assert not storage_move.mark_done(home)  # still to do
    storage_move.finish_pending(home)  # the next start
    assert settings.read_text(encoding="utf-8") == f"x: {away}\n"
    assert storage_move.mark_done(home) and storage_move.remove_old(home)["removed"] > 0


# --- Remove the partial copy never takes an older copy's files (R2-M4, R2-M3) ----------------------

def test_a_finished_moves_list_says_nothing_about_the_next_move(home, tmp_path, monkeypatch):  # noqa: F811
    data = home / "data"
    make_library(data)
    move_all(home, data, tmp_path / "E")
    move_all(home, tmp_path / "E", data)
    move_all(home, data, tmp_path / "F")
    assert (data / storage_move.WRITTEN_NAME).exists()
    (tmp_path / "F" / "clips" / "clip_2.mp4").unlink()
    (tmp_path / "F" / "clips" / "clip_1.mp4").write_bytes(b"new, so it is copied")
    kept = _tree(data)
    kept.pop(storage_move.WRITTEN_NAME)
    real = storage_move._copy_file

    def stop(src, dst, prog, cancel, rel):
        cancel.write_text("stop", encoding="utf-8")
        return real(src, dst, prog, cancel, rel)

    monkeypatch.setattr(storage_move, "_copy_file", stop)
    with pytest.raises(storage_move.MoveStopped):
        _move(home, tmp_path / "F", data)
    storage_move.forget_partial(home)
    left = _tree(data)
    kept.pop(storage_move.MANIFEST_NAME)
    assert left == kept


def test_what_a_hard_kill_left_goes_with_the_partial_copy(home, tmp_path, monkeypatch):  # noqa: F811
    data = home / "data"
    make_library(data)
    away = tmp_path / "E"

    def killed(src, dst, prog, cancel, rel):
        Path(dst).parent.mkdir(parents=True, exist_ok=True)
        Path(dst + ".ckmove").write_bytes(b"half a video")
        raise SystemExit("killed")

    monkeypatch.setattr(storage_move, "_copy_file", killed)
    with pytest.raises(SystemExit):
        _move(home, data, away)
    (away / "ckmove-db-x1").mkdir()
    (away / "ckmove-db-x1" / "state.db").write_bytes(b"private copy")
    storage_move.forget_partial(home)
    assert not away.exists()


def test_a_project_file_of_the_same_size_is_not_taken_for_copied(home, tmp_path):  # noqa: F811
    """Rewritten paths keep the file's time, and its size when both folders'
    names are as long: a move back over the kept copy must still copy it."""
    data = home / "data"
    make_library(data)
    away = home / "aata"  # as long as "data"
    _move(home, data, away)
    storage_move.mark_done(home)
    project = "editor/projects/p1/p/Clip/project.concat"
    assert (away / project).stat().st_size == (data / project).stat().st_size
    result, _events = _move(home, away, data)
    assert result["clips"] == 3
    assert json.loads((data / project).read_text(encoding="utf-8"))["media"][0]["path"].startswith(str(data))
    assert _sha(data / "clips/clip_0.mp4") == _sha(away / "clips/clip_0.mp4")


# --- a move back cut off, then started from the default folder ------------------------------------

def _stop_at(phase, home):  # noqa: F811
    def emit(event):
        if event.get("phase") == phase:
            (home / storage_move.CANCEL_NAME).write_text("stop", encoding="utf-8")
    return emit


def _cut_off_move_back(home, away, data, phase):  # noqa: F811
    with pytest.raises(storage_move.MoveStopped):
        storage_move.run_move(away, data, home=home, emit=_stop_at(phase, home), waits=(0, 0, 0))


def _both(data, editor):
    return {**_tree(data), **{f"editor:{k}": v for k, v in _tree(editor).items()}}


def _without_saved(data, editor):
    return {k: v for k, v in _both(data, editor).items() if not k.startswith(storage_move.KEPT_NAME)}


def _start_from(home, folder, away, data_id=None):  # noqa: F811
    """What the desktop app writes for "Use the older copy" (storageMove.ts)."""
    paths.write_json_atomic(home / paths.POINTER_NAME, {
        "version": 1, "path": str(folder), "data_id": data_id, "generation": 0, "previous": [str(away)],
        "aliases": [str(folder)]})


@pytest.mark.parametrize("phase", ["copy", "database", "verify", "switch"])
def test_the_older_copy_is_as_it_was_after_a_cut_off_move_back(home, tmp_path, capsys, phase):  # noqa: F811
    data, away = home / "data", tmp_path / "E"
    make_library(data)
    editor = make_editor(home)
    move_all(home, data, away)
    kept = _both(data, editor)
    (away / "clips" / "clip_1.mp4").write_bytes(b"made again")
    _cut_off_move_back(home, away, data, phase)
    away.rename(tmp_path / "unplugged")
    assert cli(capsys, "--forget-partial", tmp_path / "elsewhere")[0] == 0  # not that move's folder
    assert storage_move.read_journal(home)
    assert cli(capsys, "--forget-partial", data)[0] == 0
    assert _without_saved(data, editor) == kept and storage_move.read_journal(home) is None

    marker = storage_move.fork_library(data)
    _start_from(home, data, away, marker["data_id"])
    (tmp_path / "unplugged").rename(away)
    assert storage_move.check_target(away, data_dir=data, home=home, env={})["kind"] == "library"
    storage_move.use_existing(home, away, current_data_dir=data)
    assert (away / "clips" / "clip_1.mp4").read_bytes() == b"made again"


@pytest.mark.parametrize("old_copy", ["kept", "removed"])
@pytest.mark.parametrize("phase", ["database", "verify", "switch"])
def test_what_was_copied_from_a_drive_that_died_is_kept(home, tmp_path, capsys, phase, old_copy):  # noqa: F811
    data, away = home / "data", tmp_path / "E"
    make_library(data)
    editor = make_editor(home)
    move_all(home, data, away)
    if old_copy == "removed":
        storage_move.remove_old(home)
    before = _both(data, editor)
    (away / "clips" / "clip_1.mp4").write_bytes(b"made again")
    (away / "clips" / "new.mp4").write_bytes(b"made since")
    (away / "editor-data" / "voices" / "me.wav").write_bytes(b"said again")
    (away / "editor-data" / "voices" / "new.wav").write_bytes(b"said since")
    con = sqlite3.connect(away / "state.db")
    con.execute("CREATE TABLE since (x)")
    con.commit()
    con.close()
    clips = _tree(away / "clips")
    _cut_off_move_back(home, away, data, phase)
    shutil.rmtree(away)
    code, events = cli(capsys, "--forget-partial", data)
    saved = data / storage_move.KEPT_NAME
    assert code == 0 and events == [{"kept": str(saved)}] and storage_move.read_journal(home) is None
    # The library the app starts from is as it was, beside that folder.
    assert _without_saved(data, editor) == before
    there = _tree(saved)
    assert there["clips/new.mp4"] == b"made since" and there["clips/clip_1.mp4"] == b"made again"
    assert there["editor-data/voices/new.wav"] == b"said since" and there["editor-data/voices/me.wav"] == b"said again"
    if old_copy == "removed":
        assert _tree(saved / "clips") == clips
    if phase != "database":
        with sqlite3.connect(saved / "state.db") as con:
            con.execute("SELECT * FROM since")
        con.close()


def test_a_second_folder_is_made_for_what_is_kept(home, tmp_path):  # noqa: F811
    data, away, third = home / "data", tmp_path / "E", tmp_path / "F"
    make_library(data)
    move_all(home, data, away)
    _cut_off_move_back(home, away, third, "verify")
    (third / storage_move.KEPT_NAME).mkdir()
    (third / storage_move.KEPT_NAME / "mine.txt").write_text("mine", encoding="utf-8")
    away.rename(tmp_path / "unplugged")
    result = storage_move.forget_partial(home)
    assert result == {"removed": 0, "kept": str(third / f"{storage_move.KEPT_NAME} 2")}
    assert _tree(third / storage_move.KEPT_NAME) == {"mine.txt": b"mine"}
    assert _tree(Path(result["kept"]) / "clips") == _tree(data / "clips")


@pytest.mark.parametrize("carry_on", [True, False])
@pytest.mark.parametrize("how", ["clips linked", "voices linked", "editor-data deleted"])
@pytest.mark.parametrize("old_copy", ["kept", "removed"])
def test_a_stopped_moves_files_stay_while_the_library_uses_them(home, tmp_path, how, carry_on, old_copy):  # noqa: F811
    """After a stopped move the person links a folder in use to what was
    copied, or deletes the drive's editor-data, so the editor is back in its
    usual folder: those are the only copies then."""
    data, away = home / "data", tmp_path / "E"
    make_library(data)
    editor = make_editor(home)
    if how == "clips linked":
        source, target, used = data, away, away / "clips"
        if old_copy == "removed":
            pytest.skip("the first move has no old copy")
    else:
        source, target, used = away, data, editor / "voices" if how == "voices linked" else editor
        move_all(home, data, away)
        if old_copy == "removed":
            storage_move.remove_old(home)
        (away / "editor-data" / "voices" / "me.wav").write_bytes(b"said again")
    older = (editor / "voices" / "me.wav").read_bytes() if old_copy == "kept" else None
    _cut_off_move_back(home, source, target, "verify")
    if how == "editor-data deleted":
        shutil.rmtree(away / "editor-data")
        assert storage_move.editor_folder_in_use(away, home) == editor
    else:
        link = data / "clips" if how == "clips linked" else away / "editor-data" / "voices"
        shutil.rmtree(link)
        _link_folder(link, used)
    before = _tree(used)
    assert before
    if carry_on:
        move_all(home, source, target)
    else:
        kept = storage_move.forget_partial(home)["kept"]
        if how != "clips linked" and old_copy == "kept":  # the version it had replaced
            assert (Path(kept) / "editor-data" / "voices" / "me.wav").read_bytes() == older
        else:
            assert kept == ""
    assert _tree(used) == before


@pytest.mark.parametrize("empty", [False, True])
@pytest.mark.parametrize("restarted", [False, True])
def test_someone_already_stuck_gets_the_newer_files_back(home, tmp_path, empty, restarted):  # noqa: F811
    """Started from the stopped move's own target by a version that did not
    clear it first: the drive's folder can be picked, and nothing made in the
    default folder is copied over or removed afterwards."""
    data, away = home / "data", tmp_path / "E"
    make_library(data)
    make_editor(home)
    move_all(home, data, away)
    if empty:
        storage_move.remove_old(home)
    _cut_off_move_back(home, away, data, "verify")
    if empty:
        _start_from(home, data, away)
        marker = paths.ensure_marker(data)
    else:
        marker = storage_move.fork_library(data)
    _start_from(home, data, away, marker["data_id"])
    (data / "clips" / "made meanwhile.mp4").write_bytes(b"new")
    before = _tree(data)
    with pytest.raises(storage_move.MoveStopped):
        storage_move.forget_partial(home)
    if restarted:
        storage_move.finish_pending(home)
        assert storage_move.read_journal(home) is None
        assert storage_move.check_target(tmp_path / "F", data_dir=data, home=home, env={})["kind"] == "fine"
    assert storage_move.check_target(away, data_dir=data, home=home, env={})["kind"] == "library"
    storage_move.use_existing(home, away, current_data_dir=data)
    assert storage_move.read_journal(home) is None  # no Carry on over the default folder's library
    assert storage_move.check_target(data, data_dir=away, home=home, env={})["kind"] == "library"
    assert _tree(data) == before


def test_the_source_of_a_stopped_move_can_always_be_used(home, tmp_path):  # noqa: F811
    """E to F stopped, E away, the older copy used: E is offered again while
    F still has its partial copy, which can be carried on afterwards."""
    data, away, third = home / "data", tmp_path / "E" / "Clips Kitty", tmp_path / "F"
    make_library(data)
    move_all(home, data, away)
    _cut_off_move_back(home, away, third, "verify")
    marker = storage_move.fork_library(data)
    _start_from(home, data, away, marker["data_id"])
    for picked in (away, away.parent):
        answer = storage_move.check_target(picked, data_dir=data, home=home, env={})
        assert answer["kind"] == "library" and answer["final"] == str(away)
    assert storage_move.check_target(tmp_path / "G", data_dir=data, home=home, env={})["reason"] == "partial_left"
    storage_move.use_existing(home, away, current_data_dir=data)
    assert storage_move.check_target(third, data_dir=away, home=home, env={})["kind"] == "fine"
    move_all(home, away, third)


# --- paths longer than Windows' 260 characters ----------------------------------------------------

@pytest.mark.parametrize("length", [200, 245, 300])
def test_long_paths_are_set_aside_put_back_and_followed(home, tmp_path, length):  # noqa: F811
    data, away = home / "data", tmp_path / "E"
    make_library(data)
    base = data / "editor" / "projects"
    room = length - len(str(base)) - len("/project.concat") - 2
    if room < 1:
        pytest.skip("the temporary folder's own path is too long for this case")
    rel = Path("editor", "projects", *(["n" * room] if room < 200 else ["n" * (room // 2), "n" * (room - room // 2)]),
               "project.concat")

    def write(root, clip):
        file = storage_move._long(root / rel)
        os.makedirs(os.path.dirname(file), exist_ok=True)
        Path(file).write_text(json.dumps({"path": str(root / "clips" / clip)}), encoding="utf-8")

    def read(root):
        return Path(storage_move._long(root / rel)).read_text(encoding="utf-8")

    write(data, "clip_0.mp4")
    kept = read(data)
    move_all(home, data, away)
    assert json.loads(read(away))["path"] == str(away / "clips" / "clip_0.mp4")
    write(away, "clip_1.mp4")
    for _ in range(2):  # stopped, carried on, stopped again
        _cut_off_move_back(home, away, data, "verify")
    assert json.loads(read(data))["path"] == str(data / "clips" / "clip_1.mp4")
    storage_move.forget_partial(home)
    assert read(data) == kept
    # A partial copy in a new folder leaves nothing behind.
    _cut_off_move_back(home, away, tmp_path / "F", "verify")
    storage_move.forget_partial(home)
    assert not (tmp_path / "F").exists()


def test_a_database_with_a_long_path_keeps_its_last_writes(tmp_path):
    folder = tmp_path / ("d" * 100) / ("e" * 100)
    os.makedirs(storage_move._long(folder))
    db = folder / "a library with a long name.sqlite3"
    con = sqlite3.connect(storage_move._long(db))
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("CREATE TABLE t (x)")
    con.execute("INSERT INTO t VALUES (1)")
    con.commit()
    try:  # still open: the row is only in the -wal
        with storage_move._ReadOnly(db, tmp_path) as copy:
            assert copy.execute("SELECT x FROM t").fetchall() == [(1,)]
    finally:
        con.close()
    with storage_move._ReadOnly(db, tmp_path) as plain:
        assert plain.execute("SELECT x FROM t").fetchall() == [(1,)]


# --- the editor's folder: shared, emptied since, linked elsewhere -----------------------------------

def test_the_default_librarys_editor_files_stay_when_another_moves_on(home, tmp_path):  # noqa: F811
    data, other = home / "data", tmp_path / "D"
    make_library(data)
    editor = make_editor(home)
    before = _tree(editor)
    make_library(other)
    paths.write_json_atomic(other / paths.MARKER_NAME, {"data_id": "lib-2", "generation": 0})
    storage_move.use_existing(home, other, current_data_dir=data)
    move_all(home, other, tmp_path / "F")
    pytest.importorskip("fastapi")
    from server.storage_api import _old_copy_bytes

    said = _old_copy_bytes(storage_move.read_journal(home))
    result = storage_move.remove_old(home)
    assert result["freed_bytes"] == said and result["kept"] == []
    assert _tree(editor) == before and not (other / "state.db").exists()
    assert (tmp_path / "F" / "editor-data" / "voices" / "me.wav").is_file()


def _link_folder(folder: Path, to: Path) -> None:
    """A folder link: a junction on Windows, which needs no rights."""
    if WINDOWS:
        import _winapi

        _winapi.CreateJunction(str(to), str(folder))
    else:
        folder.symlink_to(to, target_is_directory=True)


@pytest.mark.parametrize("gone", ["deleted", "linked"])
def test_the_editors_usual_files_stay_without_the_drives_own_folder(home, tmp_path, gone):  # noqa: F811
    data, away, other = home / "data", tmp_path / "E", tmp_path / "other"
    make_library(data)
    editor = make_editor(home)
    (editor / "voices" / "old one").mkdir()
    (editor / "voices" / "old one" / "voice.wav").write_bytes(b"old one")
    move_all(home, data, away)
    kept, files = _both(data, editor), _tree(editor)
    drives = away / "editor-data"
    if gone == "linked":
        drives.rename(other)
        (other / "voices" / "new.wav").write_bytes(b"made since")
        _link_folder(drives, other)
        linked = _tree(other)
    else:
        shutil.rmtree(drives)
        assert storage_move.editor_folder_in_use(away, home) == editor
    # Stopped: the app runs on from the drive with the usual editor folder.
    _cut_off_move_back(home, away, data, "verify")
    assert _tree(editor) == files
    storage_move.forget_partial(home)
    assert _both(data, editor) == kept
    # Stopped and carried on.
    _cut_off_move_back(home, away, data, "verify")
    result = move_all(home, away, data)
    assert _tree(editor) == files and paths.read_pointer(home)["path"] == str(data)
    if gone == "linked":  # not followed, but said, and nothing in it is touched
        assert "editor-data" in result["not_moved"] and _tree(other) == linked


@pytest.mark.parametrize("finished", [True, False])
@pytest.mark.parametrize("linked", ["the folder", "one folder in it"])
def test_a_link_the_person_made_for_the_editors_folder_stays(home, tmp_path, linked, finished):  # noqa: F811
    data, away, own = home / "data", tmp_path / "E", tmp_path / "own"
    make_library(data)
    editor = make_editor(home)
    link = editor if linked == "the folder" else editor / "logs"
    (editor / "logs" / "deep").mkdir(parents=True)
    (editor / "logs" / "deep" / "old.log").write_text("old", encoding="utf-8")
    if linked == "the folder":
        link.rename(own)
        _link_folder(link, own)
    move_all(home, data, away)
    if linked != "the folder":  # linked after the move, so its files are in the list
        link.rename(own)
        _link_folder(link, own)
    before, kept = _tree(own), _both(data, editor)
    shutil.rmtree(away / "editor-data" / "logs")  # every file of one folder has gone there

    def link_is_there():
        return storage_move._is_link_or_junction(link) and storage_move.same_folder(storage_move._readlink(str(link)), own)

    _cut_off_move_back(home, away, data, "verify")
    assert link_is_there() and own.is_dir()
    if finished:
        move_all(home, away, data)
        assert link_is_there() and (editor / "voices" / "me.wav").is_file()
        assert linked != "the folder" or (own / "voices" / "me.wav").is_file()
    else:
        storage_move.forget_partial(home)
        assert link_is_there() and _tree(own) == before and _both(data, editor) == kept


@pytest.mark.parametrize("gone", ["nothing", "a voice", "what is in the folder", "the folder", "clips"])
def test_a_move_back_only_ever_replaces_files_of_the_usual_folder(home, tmp_path, gone):  # noqa: F811
    """The rule: a move back over a kept copy never deletes or sets aside a
    file there, except when the same file from the drive takes its place. So
    a voice deleted on the drive shows up again: accepted."""
    data, away = home / "data", tmp_path / "E"
    make_library(data)
    editor = make_editor(home)
    move_all(home, data, away)
    (editor / "voices" / "made here.wav").write_bytes(b"made here since")
    kept, drives = _both(data, editor), away / "editor-data"
    (drives / "audio" / "my sound.wav").write_bytes(b"changed on the drive")
    if gone == "a voice":
        (drives / "voices" / "me.wav").unlink()
    elif gone == "what is in the folder":
        for folder in drives.iterdir():
            shutil.rmtree(folder)
    elif gone == "the folder":
        shutil.rmtree(drives)
    elif gone == "clips":
        shutil.rmtree(away / "clips")
    there = {**{k: v for k, v in _tree(away).items() if not k.startswith("editor-data/")},
             **{f"editor:{k}": v for k, v in _tree(drives).items()}}
    _cut_off_move_back(home, away, data, "switch")
    move_all(home, away, data)
    now = _both(data, editor)
    own = {paths.MARKER_NAME, storage_move.MANIFEST_NAME, storage_move.WRITTEN_NAME}
    assert [k for k in kept if k not in now] == []
    # The database and the texts have the usual folder's paths again.
    same = {k for k in kept if now[k] == kept[k]}
    assert {k for k in kept if k not in same and now[k] != there.get(k)} <= own | {"state.db"}
    assert now["editor:voices/made here.wav"] == b"made here since"
    if gone in ("nothing", "a voice", "clips"):
        assert now["editor:audio/my sound.wav"] == b"changed on the drive"


@pytest.mark.parametrize("finished", [True, False])
def test_voices_linked_back_to_the_usual_folder_survive_a_move_back(home, tmp_path, finished):  # noqa: F811
    data, away = home / "data", tmp_path / "E"
    make_library(data)
    editor = make_editor(home)
    move_all(home, data, away)
    link = away / "editor-data" / "voices"
    shutil.rmtree(link)
    _link_folder(link, editor / "voices")
    kept = _both(data, editor)
    _cut_off_move_back(home, away, data, "verify")
    assert _tree(link) == _tree(editor / "voices") == {
        k[len("editor:voices/"):]: v for k, v in kept.items() if k.startswith("editor:voices/")}
    if finished:
        result = move_all(home, away, data)
        assert result["not_moved"] == []  # there already: nothing to report
        assert _tree(editor) == {
            k[len("editor:"):]: v for k, v in kept.items() if k.startswith("editor:")}
        storage_move.remove_old(home)
    else:
        storage_move.forget_partial(home)
        assert _both(data, editor) == kept
    assert (editor / "voices" / "me.wav").read_bytes() == kept["editor:voices/me.wav"]


def test_a_file_whose_link_cannot_be_made_stays(home, tmp_path, monkeypatch):  # noqa: F811
    """A link to one file (it needs rights on Windows): what the usual folder
    has under that name is put back when the link can't be made."""
    data, away, other = home / "data", tmp_path / "E", tmp_path / "other.wav"
    make_library(data)
    editor = make_editor(home)
    move_all(home, data, away)
    voice = away / "editor-data" / "voices" / "me.wav"
    other.write_bytes(b"elsewhere")
    voice.unlink()
    walk = storage_move._walk

    def with_link(root, *args, **kwargs):
        yield from walk(root, *args, **kwargs)
        if Path(root) == away:
            yield {"kind": "link", "rel": "editor-data/voices/me.wav", "src": str(other), "target": str(other)}

    before = (editor / "voices" / "me.wav").read_bytes()
    monkeypatch.setattr(storage_move, "_walk", with_link)
    monkeypatch.setattr(storage_move, "_make_link", lambda *_a: False)
    assert move_all(home, away, data)["not_moved"] == ["editor-data/voices/me.wav"]
    assert (editor / "voices" / "me.wav").read_bytes() == before


@pytest.mark.parametrize("through", ["straight", "a folder between"])
def test_the_old_copy_keeps_what_links_in_the_folder_in_use_lead_to(home, tmp_path, through):  # noqa: F811
    pytest.importorskip("fastapi")
    from server.storage_api import _old_copy_bytes

    data, away, between = home / "data", tmp_path / "E", tmp_path / "between"
    make_library(data)
    editor = make_editor(home)
    (editor / "sounds").mkdir()
    move_all(home, data, away)
    for link, to in ((away / "clips", data / "clips"), (away / "editor-data" / "voices", editor / "voices"),
                     (away / "editor-data" / "sounds", editor / "sounds")):
        shutil.rmtree(link)
        if through == "straight":
            _link_folder(link, to)
        else:
            (between / to.name).mkdir(parents=True)
            _link_folder(between / to.name / "deep", to)
            _link_folder(link, between / to.name)
    clips, voices = _tree(data / "clips"), _tree(editor / "voices")
    assert clips and voices
    said = _old_copy_bytes(storage_move.read_journal(home))
    result = storage_move.remove_old(home)
    assert _tree(data / "clips") == clips and _tree(editor / "voices") == voices
    assert (editor / "sounds").is_dir()  # empty, but the link still leads somewhere
    assert set(result["kept"]) == {f"clips/{k}" for k in clips} | {f"editor-data/voices/{k}" for k in voices}
    # The size offered leaves them out too (it still counts the app's own log).
    assert 0 < result["freed_bytes"] <= said < result["freed_bytes"] + min(map(len, clips.values()))
    assert not (data / "state.db").exists()
    assert not (editor / "whisper-models").exists()


def test_the_older_library_is_whole_after_a_failed_start_and_removing_the_partial_copy(home, tmp_path):  # noqa: F811
    """The engine that was started for the start test and then ended leaves its
    own -wal beside the copy: it must never meet the older database."""
    data, away = home / "data", tmp_path / "E"
    make_library(data)
    move_all(home, data, away)
    before = (data / "state.db").read_bytes()
    con = sqlite3.connect(away / "state.db")
    con.execute("CREATE TABLE more (x)")
    con.executemany("INSERT INTO more VALUES (?)", [("y" * 500,)] * 200)
    con.commit()
    con.close()
    storage_move.run_move(away, data, home=home, waits=(0, 0, 0))
    subprocess.run([sys.executable, "-c", "import os, sqlite3, sys; c = sqlite3.connect(sys.argv[1]);"
                    "c.execute('PRAGMA journal_mode=WAL'); c.execute('INSERT INTO more VALUES (1)'); c.commit();"
                    "os._exit(0)", str(data / "state.db")], check=True)
    assert (data / "state.db-wal").stat().st_size > 0
    assert storage_move.undo_switch(home)
    storage_move.forget_partial(home)
    assert (data / "state.db").read_bytes() == before
    assert not (data / "state.db-wal").exists() and not (data / "state.db-shm").exists()


@pytest.mark.skipif(not WINDOWS, reason="junctions are a Windows case")
def test_a_target_inside_a_linked_editor_folder_is_refused(home, tmp_path):  # noqa: F811
    import _winapi

    data, own = home / "data", tmp_path / "own"
    make_library(data)
    own.mkdir()
    (own / "a.wav").write_bytes(b"mine")
    _winapi.CreateJunction(str(own), str(home.parent / "com.clipskitty.editor"))
    for picked in (own, own / "new"):
        answer = storage_move.check_target(picked, data_dir=data, home=home, env={})
        assert (answer["kind"], answer.get("reason")) == ("refused", "nested")


# --- the drive the files are on goes away -----------------------------------------------------------

@pytest.mark.parametrize("phase", ["copy", "verify"])
def test_the_drive_the_files_are_on_going_away_is_named(home, tmp_path, monkeypatch, phase):  # noqa: F811
    data, away = home / "data", tmp_path / "E"
    make_library(data)
    move_all(home, data, away)

    copy_file = storage_move._copy_file

    def unplug(event):
        if event.get("phase") == phase and away.exists():
            away.rename(tmp_path / "unplugged")

    def copy(*args):
        unplug({"phase": "copy"})
        copy_file(*args)

    monkeypatch.setattr(storage_move, "_copy_file", copy)
    with pytest.raises(storage_move.MoveStopped) as e:
        storage_move.run_move(away, tmp_path / "F", home=home, emit=unplug if phase == "verify" else None,
                              waits=(0, 0, 0))
    assert (e.value.reason, e.value.detail) == ("source_unplugged", str(away))
    assert paths.read_pointer(home)["path"] == str(away)


# --- links back to an old copy, then another move ------------------------------------------------

def _no_links_below(monkeypatch, folder):
    """A drive that can't hold links (exFAT)."""
    for name in ("_make_junction", "_make_link"):
        real = getattr(storage_move, name)
        monkeypatch.setattr(storage_move, name, lambda e, dst, s, t, real=real:
                            False if storage_move.is_inside(dst, folder) else real(e, dst, s, t))


@pytest.mark.parametrize("links", ["can be made", "can't be made"])
def test_the_usual_editor_folder_stays_when_the_drives_one_led_to_it(home, tmp_path, monkeypatch, links):  # noqa: F811
    data, away, third = home / "data", tmp_path / "E", tmp_path / "F"
    make_library(data)
    editor = make_editor(home)
    move_all(home, data, away)
    shutil.rmtree(away / "editor-data")
    _link_folder(away / "editor-data", editor)
    before = _tree(editor)
    if links == "can't be made":
        _no_links_below(monkeypatch, third)
    result = move_all(home, away, third)
    assert result["not_moved"] == ([] if links == "can be made" else ["editor-data"])
    # The editor has its files again right after the move, through the link or in its usual folder.
    used = storage_move.editor_folder_in_use(third, home)
    assert storage_move.same_folder(os.path.realpath(used), os.path.realpath(editor))
    storage_move.remove_old(home)
    assert _tree(editor) == before
    assert not (data / "clips").exists() and not (away / "state.db").exists()  # what nothing uses is still removed


def test_the_old_copy_keeps_what_a_link_that_could_not_be_made_led_to(home, tmp_path, monkeypatch):  # noqa: F811
    pytest.importorskip("fastapi")
    from server.storage_api import _old_copy_bytes

    data, away, third = home / "data", tmp_path / "E", tmp_path / "F"
    make_library(data)
    move_all(home, data, away)
    shutil.rmtree(away / "clips")
    _link_folder(away / "clips", data / "clips")
    clips = _tree(data / "clips")
    _no_links_below(monkeypatch, third)
    assert move_all(home, away, third)["not_moved"] == ["clips"]
    said = _old_copy_bytes(storage_move.read_journal(home))
    result = storage_move.remove_old(home)
    assert _tree(data / "clips") == clips
    assert set(result["kept"]) == {f"clips/{k}" for k in clips}
    assert 0 < result["freed_bytes"] <= said < result["freed_bytes"] + min(map(len, clips.values()))
    assert not (data / "state.db").exists() and not (away / "state.db").exists()


def test_a_link_in_the_usual_editor_folder_that_could_not_be_made_counts_too(home, tmp_path, monkeypatch):  # noqa: F811
    """The usual folder is outside the library: its links are looked up there."""
    data, away, third = home / "data", tmp_path / "E", tmp_path / "F"
    make_library(data)
    editor = make_editor(home)
    move_all(home, data, away)
    move_all(home, away, data)
    shutil.rmtree(editor / "voices")
    _link_folder(editor / "voices", away / "editor-data" / "voices")
    voices = _tree(away / "editor-data" / "voices")
    assert voices
    _no_links_below(monkeypatch, third)
    assert move_all(home, data, third)["not_moved"] == ["editor-data/voices"]
    storage_move.remove_old(home)
    assert _tree(away / "editor-data" / "voices") == voices


def test_clips_made_on_a_drive_stay_after_a_third_folder_and_back(home, tmp_path):  # noqa: F811
    """The default folder still has its clips, so the link can't be made there."""
    data, away, third = home / "data", tmp_path / "E", tmp_path / "F"
    make_library(data)
    move_all(home, data, away)
    (away / "clips" / "new.mp4").write_bytes(b"made on the drive")
    move_all(home, away, third)
    shutil.rmtree(third / "clips")
    _link_folder(third / "clips", away / "clips")
    assert move_all(home, third, data)["not_moved"] == ["clips"]
    result = storage_move.remove_old(home)
    assert (away / "clips" / "new.mp4").read_bytes() == b"made on the drive"
    assert "clips/new.mp4" in result["kept"]


# --- files deleted by hand after a stop ----------------------------------------------------------

def _stop_and_delete(home, tmp_path, phase="verify"):  # noqa: F811
    """A move stopped after copying; then the person makes room by deleting a
    clip and one of the editor's voices that "are copied already"."""
    data, away = home / "data", tmp_path / "E"
    make_library(data)
    editor = make_editor(home)
    _cut_off_move_back(home, data, away, phase)
    clip, voice = data / "clips" / "clip_1.mp4", editor / "voices" / "me.wav"
    want = {"clips/clip_1.mp4": clip.read_bytes(), "editor-data/voices/me.wav": voice.read_bytes()}
    clip.unlink()
    voice.unlink()
    return data, away, want


def test_carry_on_keeps_what_was_deleted_after_the_stop(home, tmp_path):  # noqa: F811
    data, away, want = _stop_and_delete(home, tmp_path)
    result = move_all(home, data, away)
    kept = away / storage_move.KEPT_NAME
    assert _tree(kept) == want
    assert result["kept"] == storage_move.read_journal(home)["kept"] == str(kept)
    assert not (away / "clips" / "clip_1.mp4").exists()
    storage_move.remove_old(home)
    assert _tree(kept) == want


@pytest.mark.parametrize("then", ["carry on", "remove the partial copy"])
def test_a_second_stop_does_not_forget_where_files_were_kept(home, tmp_path, then):  # noqa: F811
    data, away, want = _stop_and_delete(home, tmp_path)
    _cut_off_move_back(home, data, away, "verify")
    kept = away / storage_move.KEPT_NAME
    assert _tree(kept) == want
    second = data / "clips" / "clip_2.mp4"
    want["clips/clip_2.mp4"] = second.read_bytes()
    second.unlink()
    result = move_all(home, data, away) if then == "carry on" else storage_move.forget_partial(home)
    assert result["kept"] == str(kept) and _tree(kept) == want  # one folder, named
    assert [p.name for p in away.iterdir() if p.name.startswith(storage_move.KEPT_NAME)] == [kept.name]


def test_removing_the_partial_copy_keeps_what_was_deleted_after_the_stop(home, tmp_path):  # noqa: F811
    data, away, want = _stop_and_delete(home, tmp_path)
    before = _tree(data)
    result = storage_move.forget_partial(home)
    kept = away / storage_move.KEPT_NAME
    assert result["kept"] == str(kept) and _tree(kept) == want
    assert set(_tree(away)) == {f"{storage_move.KEPT_NAME}/{k}" for k in want}  # and nothing else
    assert _tree(data) == before


def test_a_folder_kept_before_is_never_mixed_with_a_new_one(home, tmp_path):  # noqa: F811
    """The library brings an earlier "Saved from a stopped move" along."""
    data = home / "data"
    (data / storage_move.KEPT_NAME / "clips").mkdir(parents=True)
    (data / storage_move.KEPT_NAME / "clips" / "clip_1.mp4").write_bytes(b"from before")
    _data, away, want = _stop_and_delete(home, tmp_path, "copy")
    # Stopped before anything was copied: put one clip there as a cut-off copy has it.
    (away / "clips").mkdir(parents=True, exist_ok=True)
    (away / "clips" / "clip_1.mp4").write_bytes(want["clips/clip_1.mp4"])
    (away / storage_move.WRITTEN_NAME).write_text(json.dumps("clips/clip_1.mp4") + "\n", encoding="utf-8")
    result = move_all(home, data, away)
    assert result["kept"] == str(away / f"{storage_move.KEPT_NAME} 2")
    assert _tree(Path(result["kept"])) == {"clips/clip_1.mp4": want["clips/clip_1.mp4"]}
    assert _tree(away / storage_move.KEPT_NAME) == {"clips/clip_1.mp4": b"from before"}


@pytest.mark.parametrize("carry_on", [False, True])
def test_a_plain_move_makes_the_editors_folder_and_keeps_nothing_aside(home, tmp_path, carry_on):  # noqa: F811
    data, away = home / "data", tmp_path / "E"
    make_library(data)
    if carry_on:
        _cut_off_move_back(home, data, away, "verify")
    result = move_all(home, data, away)
    assert result["kept"] == storage_move.read_journal(home)["kept"] == ""
    assert (away / "editor-data").is_dir() and paths.moved_editor_data(away) == away / "editor-data"
    assert not list(away.glob(f"{storage_move.KEPT_NAME}*"))
