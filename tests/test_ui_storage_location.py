"""ui/src/main/storageLocation.ts against core/paths.py (#313).

Electron decides Ollama's models folder and whether to start the engine at
all before the engine runs, so its rules must give the same answers as
core/paths.py on the same files. The module runs under Node here (as
tests/test_ui_editor_fl2.py runs editorKeys.ts), on real files in a temporary
folder, and Python answers the same questions."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from core import paths

ROOT = Path(__file__).resolve().parent.parent
MODULE = ROOT / "ui" / "src" / "main" / "storageLocation.ts"


def _node() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node isn't available")
    return node


def _run(tmp_path, body: str, data=None):
    copy = tmp_path / MODULE.name
    copy.write_text(MODULE.read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "data.json").write_text(json.dumps(data), encoding="utf-8")
    script = (
        f"const m = await import({json.dumps(copy.as_uri())});"
        "const fs = await import('node:fs');"
        f"const data = JSON.parse(fs.readFileSync({json.dumps(str(tmp_path / 'data.json'))}, 'utf8'));"
        f"console.log(JSON.stringify(await (async () => {{ {body} }})()));"
    )
    r = subprocess.run([_node(), "--experimental-strip-types", "--no-warnings", "--input-type=module", "-e", script],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0 and "strip-types" in r.stderr:
        pytest.skip("this Node can't run TypeScript directly")
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "Local" / "Clips Studio"
    h.mkdir(parents=True)
    monkeypatch.setenv(paths.STORAGE_HOME_ENV, str(h))
    monkeypatch.delenv(paths.DATA_DIR_ENV, raising=False)
    return h


def _electron(tmp_path, home, settings_text, env=None):
    return _run(tmp_path, "return m.dataFolder({env: data.env, home: data.home, settingsText: data.text})",
                {"env": env or {}, "home": str(home), "text": settings_text})


def _python(settings_text, env_value=None):
    import yaml

    raw = (yaml.safe_load(settings_text) or {}).get("paths", {}).get("data_dir")
    config = {"paths": {"data_dir": env_value or raw or "data"}}
    return str(paths.resolve_data_dir(config)), paths.data_dir_source(raw if not env_value else None,
                                                                       {paths.DATA_DIR_ENV: env_value}
                                                                       if env_value else {})


@pytest.mark.parametrize("case", ["default", "pointer", "settings", "env", "settings_and_pointer"])
def test_same_folder_and_source_as_core_paths(tmp_path, home, monkeypatch, case):
    pytest.importorskip("yaml")
    moved = tmp_path / "E" / "Clips Kitty"
    pinned = tmp_path / "Pinned"
    text = "model: gemma\npaths:\n  data_dir: data\n"
    env = None
    if case in ("pointer", "settings_and_pointer"):
        paths.write_json_atomic(home / paths.POINTER_NAME, {"path": str(moved), "data_id": "a", "generation": 1})
    if case in ("settings", "settings_and_pointer"):
        text = f"paths:\n  data_dir: '{pinned}'\n  other: x\n"
    if case == "env":
        env = {paths.DATA_DIR_ENV: str(pinned)}
        monkeypatch.setenv(paths.DATA_DIR_ENV, str(pinned))
    got = _electron(tmp_path, home, text, env)
    want_path, want_source = _python(text, env_value=env[paths.DATA_DIR_ENV] if env else None)
    assert os.path.normcase(got["path"]) == os.path.normcase(want_path)
    assert got["source"] == want_source


def test_models_folder_rules(tmp_path, home):
    local = tmp_path / "Local"
    legacy = local / "Clips Kitty" / "data" / "models"
    body = ("const f = m.dataFolder({env: {}, home: data.home, settingsText: ''});"
            "return m.modelsFolder(data.local, f)")
    d = {"home": str(home), "local": str(local)}
    # No pointer, no legacy folder: today's answer.
    assert _run(tmp_path, body, d) == str(local / "Clips Studio" / "data" / "models")
    # No pointer, legacy folder with manifests: today's answer (the legacy one).
    (legacy / "manifests").mkdir(parents=True)
    assert _run(tmp_path, body, d) == str(legacy)
    # Moved: always <data>/models.
    moved = tmp_path / "E"
    paths.write_json_atomic(home / paths.POINTER_NAME, {"path": str(moved), "data_id": "a", "generation": 1})
    assert _run(tmp_path, body, d) == str(moved / "models")
    # Moved back to the default folder: a pointer to it, so <home>/data/models
    # even with the stale legacy folder still there.
    paths.write_json_atomic(home / paths.POINTER_NAME, {"path": str(home / "data"), "data_id": "a", "generation": 2})
    assert _run(tmp_path, body, d) == str(home / "data" / "models")


def test_status_matches_core_paths(tmp_path, home):
    folder = tmp_path / "lib"
    pointer = {"path": str(folder), "data_id": "lib-1", "generation": 1, "previous": []}
    body = "return m.storageStatus(data.path, data.pointer)"
    cases = [None, {"data_id": "other", "generation": 1}, {"data_id": "lib-1", "generation": 0},
             {"data_id": "lib-1", "generation": 1}]
    assert _run(tmp_path, body, {"path": str(folder), "pointer": pointer}) == paths.storage_status(folder, pointer)
    folder.mkdir()
    for marker in cases:
        if marker is not None:
            paths.write_json_atomic(folder / paths.MARKER_NAME, marker)
        got = _run(tmp_path, body, {"path": str(folder), "pointer": pointer})
        assert got == paths.storage_status(folder, pointer), marker


def test_settings_reader():
    pytest.importorskip("yaml")
    import yaml

    texts = [
        "paths:\n  data_dir: data\n",
        "paths:\n  data_dir: D:\\Clips\n",
        "paths:\n  data_dir: 'D:\\Clips'   # mine\n",
        'paths:\n  data_dir: "D:\\\\Clips"\n',
        "other:\n  data_dir: X:\\No\npaths:\n  db: 1\n",
        "model: x\n",
    ]
    for text in texts:
        want = ((yaml.safe_load(text) or {}).get("paths") or {}).get("data_dir")
        assert _settings(text) == want, text


def _settings(text):
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        return _run(Path(d), "return m.settingsDataDir(data)", text)


def test_drive_letter_search_takes_only_the_same_library(tmp_path):
    # The candidates stand in for the same path on other drive letters.
    drives = {k: tmp_path / k / "Clips Kitty" for k in ("other_lib", "older", "same")}
    for folder in drives.values():
        folder.mkdir(parents=True)
    old = tmp_path / "old"
    old.mkdir()
    paths.write_json_atomic(old / paths.MARKER_NAME, {"data_id": "lib-1", "generation": 1, "created": "2026-12-03"})
    paths.write_json_atomic(drives["other_lib"] / paths.MARKER_NAME, {"data_id": "lib-2", "generation": 2})
    paths.write_json_atomic(drives["older"] / paths.MARKER_NAME, {"data_id": "lib-1", "generation": 1})
    body = """
      const pointer = { path: 'X:\\Clips Kitty', data_id: 'lib-1', generation: 2, previous: [data.old] }
      return m.findAmong(pointer, data.candidates)
    """
    got = _run(tmp_path, body, {"old": str(old), "candidates": [str(drives["other_lib"]), str(drives["older"])]})
    assert got["found"] is None and got["older"]["path"] == str(drives["older"])
    paths.write_json_atomic(drives["same"] / paths.MARKER_NAME, {"data_id": "lib-1", "generation": 2})
    got = _run(tmp_path, body, {"old": str(old), "candidates": [str(drives["other_lib"]), str(drives["same"])]})
    assert got["found"] == str(drives["same"])
    # A folder the library was moved from is never "found", even with the
    # same generation (it can't have one, but nothing relies on that).
    paths.write_json_atomic(old / paths.MARKER_NAME, {"data_id": "lib-1", "generation": 2})
    got = _run(tmp_path, body, {"old": str(old), "candidates": []})
    assert got["found"] is None


def test_judge_folder_refuses_an_older_copy(tmp_path):
    lib = tmp_path / "lib"
    lib.mkdir()
    (lib / "state.db").write_bytes(b"")
    body = "return m.judgeFolder(data.path, data.pointer)"
    pointer = {"path": "X:\\gone", "data_id": "lib-1", "generation": 2, "previous": []}
    paths.write_json_atomic(lib / paths.MARKER_NAME, {"data_id": "lib-1", "generation": 1})
    assert _run(tmp_path, body, {"path": str(lib), "pointer": pointer}) == "older"
    paths.write_json_atomic(lib / paths.MARKER_NAME, {"data_id": "lib-1", "generation": 2})
    assert _run(tmp_path, body, {"path": str(lib), "pointer": pointer}) == "same"
    paths.write_json_atomic(lib / paths.MARKER_NAME, {"data_id": "lib-9", "generation": 0})
    assert _run(tmp_path, body, {"path": str(lib), "pointer": pointer}) == "other"
    assert _run(tmp_path, body, {"path": str(tmp_path / "none"), "pointer": pointer}) == "none"


def test_start_empty_never_reuses_an_older_copy(tmp_path):
    home = tmp_path / "home"
    (home / "data").mkdir(parents=True)
    paths.write_json_atomic(home / "data" / paths.MARKER_NAME, {"data_id": "lib-1", "generation": 0})
    body = "return m.startEmpty(data.home, {path: 'X:\\\\gone', previous: [], generation: 1})"
    folder = _run(tmp_path, body, {"home": str(home)})
    assert Path(folder).name.startswith("library-")
    pointer = json.loads((home / paths.POINTER_NAME).read_text(encoding="utf-8"))
    assert pointer["path"] == folder and pointer["data_id"] is None and "X:\\gone" in pointer["previous"]
    assert paths.storage_status(folder, pointer) == "ok"


def test_the_engine_is_not_restarted_for_a_missing_folder(tmp_path):
    copy = tmp_path / "engineLog.ts"
    copy.write_text((ROOT / "ui" / "src" / "main" / "engineLog.ts").read_text(encoding="utf-8"), encoding="utf-8")
    script = (
        f"const m = await import({json.dumps(copy.as_uri())});"
        "console.log(JSON.stringify([m.shouldRestartEngine({code: 78, ranMs: 100, restarted: false, stopping: false}),"
        " m.shouldRestartEngine({code: 1, ranMs: 100, restarted: false, stopping: false})]))"
    )
    r = subprocess.run([_node(), "--experimental-strip-types", "--no-warnings", "--input-type=module", "-e", script],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0 and "strip-types" in r.stderr:
        pytest.skip("this Node can't run TypeScript directly")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == [False, True]
    assert paths.STORAGE_EXIT_CODE == 78


# --- review round 1 ----------------------------------------------------------------------------

MAIN = ROOT / "ui" / "src" / "main"


def test_moved_prefix_is_boundary_safe_like_core_paths(tmp_path):
    body = "return data.cases.map(([v, olds, n]) => m.movedPrefix(v, olds, n))"
    cases = [
        ["C:\\Old\\data\\editor\\p1", ["C:\\Old\\data"], "E:\\Clips Kitty"],
        ["c:/old/data", ["C:\\Old\\data"], "E:\\Clips Kitty"],
        ["C:\\Old\\data2\\x", ["C:\\Old\\data"], "E:\\Clips Kitty"],
        ["D:\\Videos", ["C:\\Old\\data"], "E:\\Clips Kitty"],
    ]
    got = _run(tmp_path, body, {"cases": cases})
    assert got == ["E:\\Clips Kitty\\editor\\p1", "E:\\Clips Kitty", "C:\\Old\\data2\\x", "D:\\Videos"]
    for (value, olds, new), electron in zip(cases, got):
        python = paths.rewrite_prefix(value, olds[0], new, fold_case=True).replace("/", "\\")
        assert electron.replace("/", "\\") == python


def test_the_editors_recent_projects_follow_the_files(tmp_path):
    recents = tmp_path / "recents.json"
    recents.write_text(json.dumps([
        {"path": "C:\\Old\\data\\editor\\projects\\a\\p\\Clip", "name": "a", "width": 1080},
        {"path": "D:\\Mine\\b", "name": "b"},
    ]), encoding="utf-8")
    n = _run(tmp_path, "return m.rewriteRecents(data.file, ['C:\\\\Old\\\\data'], 'E:\\\\Clips Kitty')",
             {"file": str(recents)})
    assert n == 1
    after = json.loads(recents.read_text(encoding="utf-8"))
    assert after[0]["path"] == "E:\\Clips Kitty\\editor\\projects\\a\\p\\Clip" and after[0]["width"] == 1080
    assert after[1]["path"] == "D:\\Mine\\b"
    # No file, or not a list: nothing written.
    assert _run(tmp_path, "return m.rewriteRecents(data.file, ['C:\\\\x'], 'E:\\\\y')",
                {"file": str(tmp_path / "none.json")}) == 0


def test_the_async_drive_search_gives_the_same_answer(tmp_path):
    same = tmp_path / "same" / "Clips Kitty"
    same.mkdir(parents=True)
    paths.write_json_atomic(same / paths.MARKER_NAME, {"data_id": "lib-1", "generation": 2})
    older = tmp_path / "older"
    older.mkdir()
    paths.write_json_atomic(older / paths.MARKER_NAME, {"data_id": "lib-1", "generation": 1})
    # The drive letters stand in: the pointer path's first letter is swapped
    # for each, so the candidates are built from a one-letter-prefixed path.
    body = """
      const pointer = { path: 'Q' + data.rest, data_id: 'lib-1', generation: 2, previous: [data.older] }
      return await m.findOnOtherDrivesAsync(pointer, data.letter, 500)
    """
    rest = str(same)[1:]
    got = _run(tmp_path, body, {"rest": rest, "letter": str(same)[0], "older": str(older)})
    assert got["found"] == str(same) and got["older"]["path"] == str(older)


def test_a_called_off_move_never_leaves_the_engine_held():
    move = (MAIN / "storageMove.ts").read_text(encoding="utf-8")
    body = move[move.index("async function move("):move.index("/** Folders the page may ask to open")]
    exporting = body[body.index("editorExporting()"):body.index("blocker = powerSaveBlocker")]
    assert "resumeEngine()" in exporting
    # Taken before anything is awaited: no two moves at once.
    assert body.index("moving = true") < body.index("await deps.editorExporting()")
    assert "ipcMain.handle('storage:can-move'" in move
    card = (ROOT / "ui" / "src" / "renderer" / "src" / "components" / "StorageLocationCard.tsx").read_text(
        encoding="utf-8")
    go = card[card.index("const go = async"):card.index("const useExisting")]
    assert go.index("canMove") < go.index("storagePrepare")
    # A finished move: the engine may start new work again, and what the
    # editor and the pickers remember by path follows the files.
    confirm = move[move.index("async function confirmSwitch"):move.index("function sameFolder")]
    assert "--mark-done" in confirm and "resumeEngine()" in confirm and "followTheFiles" in confirm


def test_quitting_during_a_move_is_refused():
    index = (MAIN / "index.ts").read_text(encoding="utf-8")
    quit_handler = index[index.index("app.on('before-quit'"):]
    assert quit_handler.index("isMoving()") < quit_handler.index("confirmQuit(")


# --- desktop test round 1 (bb-storage-1) ---------------------------------------------------------

def test_find_my_files_marks_only_the_same_library_as_relocated(tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    lib = tmp_path / "C"
    lib.mkdir()
    paths.write_json_atomic(lib / paths.MARKER_NAME, {"data_id": "lib-1", "generation": 1})
    pointer = {"path": "X:\\B", "data_id": "lib-1", "generation": 1, "previous": ["X:\\A"], "aliases": ["X:\\B"]}
    body = ("return [m.repoint(data.home, data.pointer, data.lib, {relocated: true}),"
            " m.repoint(data.home, data.pointer, data.lib)]")
    same, plain = _run(tmp_path, body, {"home": str(home), "pointer": pointer, "lib": str(lib)})
    assert same["relocated_from"] == ["X:\\B"] and same["path"] == str(lib)
    assert "X:\\B" in same["previous"] and "X:\\A" in same["previous"]
    assert "relocated_from" not in plain
    # What Python reads from the pointer the app wrote last.
    assert "relocated_from" not in paths.read_pointer(home)


def test_find_my_files_rewrites_the_editors_recents():
    text = (MAIN / "storageMove.ts").read_text(encoding="utf-8")
    picked = text[text.index("ipcMain.handle('storage:use-picked'"):text.index("ipcMain.handle('storage:use-older'")]
    assert "relocated: verdict === 'same'" in picked and "followTheFiles(before.path, picked)" in picked
    found = text[text.index("ipcMain.handle('storage:use-found'"):text.index("ipcMain.handle('storage:use-picked'")]
    assert "relocated: true" in found and "followTheFiles(before.path, found)" in found
    older = text[text.index("ipcMain.handle('storage:use-older'"):text.index("ipcMain.handle('storage:start-empty'")]
    assert "relocated" not in older


# --- usability round 1 (ux:storage-1): what the screens say and how they are reached ----------

RENDERER = ROOT / "ui" / "src" / "renderer" / "src"


def _src(rel: str) -> str:
    return (RENDERER / rel).read_text(encoding="utf-8")


def test_the_full_window_screens_are_dialogs_that_take_the_keyboard():
    gate = _src("components/StorageGate.tsx")
    assert 'role="dialog"' in gate and 'aria-modal="true"' in gate and "aria-labelledby" in gate
    assert "data-autofocus" in gate  # "Keep it for now", never "Remove old copy", gets the keyboard
    # No raw file paths flash by: a count of files instead.
    assert "p.file" not in gate and "filesText(" in gate
    # Every stage that takes a while gives a time, the check of the copy too.
    assert "phase === 'verify' || phase === 'paths'" in gate


def test_the_card_is_reachable_and_its_confirm_closes_with_escape():
    card = _src("components/StorageLocationCard.tsx")
    assert "'Escape'" in card and 'aria-live="polite"' in card
    assert "aria-expanded={explain}" in card  # the (i) works from the keyboard
    assert "Open old copy" in card  # not a second "Open folder"
    for rel in ("components/SystemStats.tsx", "pages/Settings.tsx", "components/StorageGate.tsx"):
        assert "openStorageCard" in _src(rel), rel
    assert "storageCardWanted()" in _src("App.tsx")  # survives the reload after a stopped move


def test_a_full_drive_is_named_whatever_the_stop_was_called():
    lib = _src("lib/storageLocation.ts")
    assert "reason === 'copy_error' && isNoSpace(detail)" in lib
    assert "errno 28" in lib.lower()


# --- the editor's files, a mover still running, and the older copy (next to core/storage_move.py) --

def test_the_editors_folder_is_the_same_as_the_engines(tmp_path, home):
    away = tmp_path / "E"
    (home / "data" / "editor-data").mkdir(parents=True)
    (away / "editor-data").mkdir(parents=True)
    bare = tmp_path / "F"
    bare.mkdir()
    cases = [{"path": str(home / "data"), "source": "default"}, {"path": str(home / "data"), "source": "pointer"},
             {"path": str(away), "source": "pointer"}, {"path": str(away), "source": "env"},
             {"path": str(bare), "source": "pointer"}, {"path": None, "source": "default"}]
    got = _run(tmp_path, "return data.cases.map((c) => m.editorDataFolder({...c, pointer: null}, data.home))",
               {"cases": cases, "home": str(home)})
    assert got == [str(p) if p else None for p in (paths.moved_editor_data(c["path"]) for c in cases)]
    assert got == [None, None, str(away / "editor-data"), str(away / "editor-data"), None, None]
    editor = (MAIN / "editor.ts").read_text(encoding="utf-8")
    assert "if (editorData) env[EDITOR_DATA_ENV] = editorData" in editor
    assert _run(tmp_path, "return m.EDITOR_DATA_ENV") == paths.EDITOR_DATA_ENV


@pytest.mark.skipif(os.name != "nt", reason="the lock is Windows' own")
def test_a_running_mover_is_seen_at_the_start(tmp_path, home):
    from core import storage_move

    ask = "return m.moverRunning(data)"
    assert _run(tmp_path, ask, str(home)) is False
    with storage_move._MoverLock(home):
        assert _run(tmp_path, ask, str(home)) is True
    assert _run(tmp_path, ask, str(home)) is False
    move = (MAIN / "storageMove.ts").read_text(encoding="utf-8")
    launch = move[move.index("export function startAtLaunch"):move.index("/** Why a move can't start now, before")]
    # The cancel file is what stops that mover: cleared only once it is gone.
    assert launch.index("moverRunning(h)") < launch.index("return\n") < launch.index("clearStaleCancel()") < \
        launch.index("startChildren()")


def test_a_switch_the_journal_missed_is_still_tested(tmp_path):
    pointer = {"path": "E:\\Lib", "data_id": "a", "generation": 2, "previous": []}
    journal = {"state": "copying", "target": "e:\\lib\\", "data_id": "a", "generation": 2}
    cases = [[journal, pointer], [{**journal, "state": "stopped"}, pointer], [{**journal, "generation": 3}, pointer],
             [journal, {**pointer, "path": "C:\\data"}], [journal, None], [{**journal, "state": "switched"}, None],
             [{**journal, "state": "done"}, pointer], [{**journal, "state": "start_failed"}, pointer], [None, pointer]]
    got = _run(tmp_path, "return data.map(([j, p]) => m.movePending(j, p))", cases)
    assert got == [True, True, False, False, False, True, False, False, False]


def test_using_the_older_copy_makes_it_a_library_of_its_own(tmp_path):
    from core import storage_move

    older, home = tmp_path / "C", tmp_path / "home"
    older.mkdir()
    home.mkdir()
    marker = {"data_id": "lib-1", "generation": 0, "created": "2026-12-01"}
    paths.write_json_atomic(older / paths.MARKER_NAME, marker)
    pointer = {"path": "X:\\E", "data_id": "lib-1", "generation": 1, "previous": [str(older)]}
    got = _run(tmp_path, "m.fork(data.older); return m.repoint(data.home, data.pointer, data.older)",
               {"older": str(older), "home": str(home), "pointer": pointer})
    now = paths.read_marker(older)
    assert now["data_id"] not in (None, "lib-1") and now["created"] == "2026-12-01"
    assert got["data_id"] == now["data_id"] and paths.storage_status(older, paths.read_pointer(home)) == "ok"
    assert storage_move.related(now, marker) and "X:\\E" in got["previous"]
    use = (MAIN / "storageMove.ts").read_text(encoding="utf-8")
    use = use[use.index("ipcMain.handle('storage:use-older'"):]
    assert use.index("fork(older)") < use.index("repoint(h, pointer, older)")


def test_the_older_copy_is_offered_again_after_it_was_used_once(tmp_path):
    older = tmp_path / "C"
    older.mkdir()
    (older / "state.db").write_bytes(b"")
    paths.write_json_atomic(older / paths.MARKER_NAME, {"data_id": "lib-1", "generation": 0, "created": "2026-12-03"})
    body = """
      m.fork(data.older)
      const pointer = { path: 'X:\\\\Clips Kitty', data_id: 'lib-1', generation: 1, previous: [data.older] }
      const other = { ...pointer, data_id: 'lib-9' }
      return [m.findAmong(pointer, []), m.findAmong(other, []), m.judgeFolder(data.older, pointer),
              m.forkedFrom(m.readMarker(data.older), pointer)]
    """
    offered, unrelated, verdict, forked = _run(tmp_path, body, {"older": str(older)})
    assert offered == {"found": None, "older": {"path": str(older), "created": "2026-12-03"}}
    assert unrelated == {"found": None, "older": None}
    assert (verdict, forked) == ("other", True)


def test_a_stopped_moves_partial_copy_is_known_before_starting_from_it(tmp_path):
    target = tmp_path / "home" / "data"
    target.mkdir(parents=True)
    (target / "state.db").write_bytes(b"")
    pointer = {"path": "X:\\Clips Kitty", "data_id": "lib-1", "generation": 1, "previous": []}
    journal = {"target": str(target), "data_id": "lib-1", "generation": 2, "state": "stopped"}
    body = ("return [m.partialCopyIn(data.journal, data.pointer, data.folder),"
            " m.olderUnderPartial(data.journal, data.pointer)]")

    def ask(folder=target, live=pointer, **changed):
        return _run(tmp_path, body, {"journal": {**journal, **changed}, "pointer": live, "folder": str(folder)})

    from core import storage_move

    for state in storage_move.PARTIAL_STATES:
        assert ask(state=state) == [True, None]
    assert ask(state="done")[0] is False and ask(folder=tmp_path)[0] is False
    # It had switched already: a finished move, never taken back here.
    assert ask(live={**pointer, "path": str(target), "generation": 2})[0] is False
    # Cut off at the very end: the older copy's marker is only in the journal.
    before = {"data_id": "lib-1", "generation": 0, "created": "2026-12-03"}
    assert ask(target_marker_before=before)[1] == {"path": str(target), "created": "2026-12-03"}
    assert ask(target_marker_before={**before, "data_id": "lib-9"})[1] is None


# --- the editor leaves before a move starts --------------------------------------------------------

def _node_module(tmp_path, body: str, env=None):
    script = f"console.log(JSON.stringify(await (async () => {{ {body} }})()));process.exit(0)"
    r = subprocess.run([_node(), "--experimental-strip-types", "--no-warnings", "--input-type=module", "-e", script],
                       capture_output=True, text=True, encoding="utf-8", timeout=120, env=env)
    if r.returncode != 0 and "strip-types" in r.stderr:
        pytest.skip("this Node can't run TypeScript directly")
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def _storage_move_module(tmp_path, spawn: str) -> str:
    """storageMove.ts itself, with stand-ins for Electron and the mover: its
    address for an import."""
    stubs = {
        "electron": "export const app = { isPackaged: false, getAppPath: () => 'x', getPath: () => 'x' };"
                    "export const BrowserWindow = {}, dialog = {}, shell = {};"
                    "export const powerSaveBlocker = { start: () => 1, stop() {} };"
                    "export const ipcMain = { handle: (n, f) => { globalThis.handlers[n] = f } };",
        "./editor": "export const editorConfigFolders = () => [];",
        "./pickerFolders": "export const moveRememberedFolders = async () => {};",
        "node:child_process": spawn,
    }
    source = (MAIN / "storageMove.ts").read_text(encoding="utf-8")
    for n, (name, text) in enumerate(stubs.items()):
        assert source.count(f"from '{name}'") == 1, name
        source = source.replace(f"from '{name}'", f"from './stub{n}.mjs'")
        (tmp_path / f"stub{n}.mjs").write_text(text, encoding="utf-8")
    source = source.replace("from './storageLocation'", "from './storageLocation.ts'")
    (tmp_path / "storageMove.ts").write_text(source, encoding="utf-8")
    shutil.copyfile(MODULE, tmp_path / MODULE.name)
    return json.dumps((tmp_path / "storageMove.ts").as_uri())


@pytest.mark.parametrize("case", ["open", "failed", "stop", "gone"])
def test_a_move_starts_only_once_the_editor_has_left(tmp_path, home, case):
    """An editor still there could save after its files were copied."""
    module = _storage_move_module(tmp_path, "export const spawn = () => { globalThis.log.push('mover');"
                                  " return { on: (e, f) => { if (e === 'exit') setTimeout(() => f(1), 0) } } };")
    cancel = home / "storage-move.cancel"
    cancel.write_text("left by an earlier move", encoding="utf-8")
    close = {"open": "return false", "failed": "throw new Error('no answer')", "gone": "return true",
             "stop": "await handlers['storage:stop'](); return true"}[case]
    got = _node_module(tmp_path, f"""
      globalThis.handlers = {{}}; globalThis.log = []; const log = globalThis.log;
      globalThis.fetch = async (url) => {{ log.push(url.split('/').pop()); return {{ ok: true, json: async () => ({{}}) }} }};
      const m = await import({module});
      m.setupStorageMove({{ window: () => null, apiPort: 1, secret: 's', editorExporting: async () => false,
        startChildren: () => log.push('start'), stopChildren: () => log.push('stop'),
        closeEditor: async (...waits) => {{ log.push(waits); {close} }} }});
      const result = await handlers['storage:move'](null, 'E:/x');
      return {{ result, log, moving: m.isMoving() }}""", {**os.environ, paths.STORAGE_HOME_ENV: str(home)})
    assert got["log"][0] == [10000, 60000] and got["moving"] is False
    if case == "gone":
        assert got["log"][1:] == ["stop", "mover", "start"]
    else:  # nothing was stopped or moved, and the engine takes new work again
        assert got["log"][1:] == ["resume"]
        assert got["result"] == {"result": "stopped", "reason": "cancelled" if case == "stop" else "editor_open"}
        assert not cancel.exists()
    assert "case 'editor_open':" in _src("lib/storageLocation.ts")


@pytest.mark.parametrize("kept", ["", "E:/x/Saved from a stopped move"])
def test_the_finished_screen_is_told_where_files_were_kept(tmp_path, home, kept):
    said = json.dumps({"result": "switched", "clips": 2, "not_moved": [], "kept": kept}) + "\n"
    module = _storage_move_module(tmp_path, f"""
      export const spawn = () => ({{ stdout: {{ setEncoding() {{}}, on: (e, f) => f({json.dumps(said)}) }},
        on: (e, f) => {{ if (e === 'exit') setTimeout(() => f(0), 0) }} }});""")
    got = _node_module(tmp_path, f"""
      globalThis.handlers = {{}};
      globalThis.fetch = async () => ({{ ok: true, json: async () => ({{ path: 'E:/x', status: 'ok', clips: 2 }}) }});
      const m = await import({module});
      m.setupStorageMove({{ window: () => null, apiPort: 1, secret: 's', editorExporting: async () => false,
        startChildren() {{}}, stopChildren() {{}}, closeEditor: async () => true }});
      return await handlers['storage:move'](null, 'E:/x')""", {**os.environ, paths.STORAGE_HOME_ENV: str(home)})
    assert got["result"] == "done" and got["kept"] == kept
    # One plain sentence, and only when something was put there.
    assert "{move.result?.kept && " in _src("components/StorageGate.tsx")
    assert "move.kept && " in _src("components/StorageLocationCard.tsx")
    assert "'Files that were no longer in your library are kept in {folder}.'" in _src("lib/storageLocation.ts")


def test_closing_the_editor_says_whether_it_has_left(tmp_path):
    """editor.ts's own closeEditor: one that leaves late is waited for, also
    when it was asked to leave before; one that stays is said to be there."""
    main = (MAIN / "editor.ts").read_text(encoding="utf-8")

    def cut(head):
        return main[main.index(head):main.index("\n}\n", main.index(head)) + 3]

    module = tmp_path / "close.ts"
    module.write_text(
        "let ed: any = null, lingering = 0, leaves = 0, chain: Promise<unknown> = Promise.resolve()\n"
        "const alive = (_pid: number): boolean => Date.now() < leaves\n"
        "const sleep = (ms: number): Promise<void> => new Promise((r) => setTimeout(r, ms))\n"
        "async function closeNow(t: any, ms: number): Promise<void> {"
        " await sleep(ms); ed = null; if (alive(t.pid)) lingering = t.pid }\n"
        + cut("function serial<T>") + cut("export function closeEditor(")
        + "export const set = (e: any, l: number, ms: number): void => { ed = e; lingering = l; leaves = Date.now() + ms }\n",
        encoding="utf-8")
    got = _node_module(tmp_path, f"""
      const m = await import({json.dumps(module.as_uri())}); const out = [];
      for (const [e, l, ms, longer] of [[null, 0, 0, 0], [{{ pid: 5 }}, 0, 400, 5000], [{{ pid: 5 }}, 0, 9000, 300],
                                        [null, 5, 400, 5000], [null, 5, 9000, 300], [{{ pid: 5 }}, 0, 9000, 0]]) {{
        m.set(e, l, ms); out.push(await m.closeEditor(20, longer)) }}
      return out""")
    assert got == [True, True, False, True, False, False]
    # A number Windows may give to another program is forgotten once its editor is gone.
    gone = cut("function onExit(")
    assert gone.index("if (lingering === target.pid) lingering = 0") < gone.index("if (ed !== target) return")
