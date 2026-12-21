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
