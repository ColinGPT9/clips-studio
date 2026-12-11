"""The move to Electron 45 (from contributor PR #259), read as source.

Electron 44 made clipboard.readText() async, Electron 43 opens a file dialog
with no defaultPath in Downloads, and Electron 45's sandboxed preload lost
its Node shims. These checks keep the app on the right side of each one.
"""

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UI = ROOT / "ui"
MAIN = UI / "src" / "main"


def _src(path: Path) -> str:
    return path.read_text(encoding="utf-8").replace("\r\n", "\n")


def test_the_app_is_on_electron_45():
    pkg = json.loads(_src(UI / "package.json"))
    spec = pkg["devDependencies"]["electron"]
    assert re.match(r"^\^?45\.", spec), spec
    lock = json.loads(_src(UI / "package-lock.json"))
    assert lock["packages"]["node_modules/electron"]["version"].startswith("45.")
    assert lock["packages"][""]["devDependencies"]["electron"] == spec


def test_the_clipboard_key_is_awaited():
    index = _src(MAIN / "index.ts")
    assert "ipcMain.handle('read-clipboard-key', async () => {" in index
    assert "await clipboard.readText()" in index
    assert not re.search(r"clipboard\.readText\(\)\s*\.", index)
    # Still the only main-process clipboard read, and the key shape is kept.
    assert len(re.findall(r"clipboard\.readText\(\)", index)) == 1
    assert "const KEY_SHAPE = /^[A-Za-z0-9_\\-.]{20,200}$/" in index
    for path in MAIN.glob("*.ts"):
        if path.name != "index.ts":
            assert "clipboard.readText(" not in _src(path), path.name


def _dialog_blocks(index: str):
    # Each handler's text runs to the next handler.
    for part in re.split(r"(?m)^(?=ipcMain\.handle\(')", index)[1:]:
        name = re.match(r"ipcMain\.handle\('([^']+)'", part).group(1)
        if "dialog.showOpenDialog(" in part:
            yield name, part


def test_every_file_picker_opens_in_a_chosen_folder():
    index = _src(MAIN / "index.ts")
    blocks = dict(_dialog_blocks(index))
    assert index.count("dialog.showOpenDialog(") == len(blocks) == 7
    kinds = {
        "pick-audio-file": "audio",
        "pick-video-file": "video",
        "pick-video-files": "video",
        "pick-thumbnail-image": "image",
        "pick-image-file": "image",
        "pick-plugin-folder": "plugin",
    }
    for name, kind in kinds.items():
        body = blocks[name]
        assert f"defaultPath: await lastFolder('{kind}')" in body, name
        assert f"rememberFolder('{kind}'," in body, name
    # The export folder picker starts in Downloads on purpose.
    assert "defaultPath: app.getPath('downloads')" in blocks["pick-folder"]
    assert "rememberFolder(" not in blocks["pick-folder"]
    assert "import { lastFolder, rememberFolder } from './pickerFolders'" in index


def test_picker_folders_keep_folders_only_and_never_block():
    src = _src(MAIN / "pickerFolders.ts")
    assert "join(app.getPath('userData'), 'picker-folders.json')" in src
    # A folder is stored, never the file that was picked.
    assert "const folder = dirname(chosen)" in src
    # No synchronous file system calls on the main process.
    assert not re.search(r"\b(existsSync|statSync|readFileSync|writeFileSync|renameSync)\b", src)
    assert "fsp.stat(path)" in src and "STAT_TIMEOUT_MS" in src
    # Written to a temp file, then renamed into place.
    assert "await fsp.rename(temp, target)" in src
    assert "isAbsolute(value)" in src


def test_the_preload_needs_no_node_shims():
    preload = _src(UI / "src" / "preload" / "index.ts")
    assert re.search(r"import \{[^}]*\} from 'electron'", preload)
    for word in ("Buffer", "setImmediate", "clearImmediate", "require("):
        assert word not in preload, word
    assert not re.search(r"from '(node:)?(events|url|timers|fs|path)'", preload)
    # Dropped files are turned into paths the Electron 32+ way.
    assert "webUtils.getPathForFile(file)" in preload


def test_ci_builds_the_desktop_app_on_node_22():
    ci = _src(ROOT / ".github" / "workflows" / "ci.yml")
    versions = re.findall(r"node-version:\s*'(\d+)'", ci)
    assert versions and all(int(v) >= 22 for v in versions), versions
