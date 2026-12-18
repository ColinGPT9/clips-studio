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
