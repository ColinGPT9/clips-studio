"""The move to Electron 45 (from contributor PR #259), read as source.

Electron 44 made clipboard.readText() async, Electron 43 opens a file dialog
with no defaultPath in Downloads, and Electron 45's sandboxed preload lost
its Node shims. These checks keep the app on the right side of each one.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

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
    assert index.count("dialog.showOpenDialog(") == len(blocks) == 8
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
    # The folder to watch for recordings starts in Videos, where OBS saves.
    assert "defaultPath: app.getPath('videos')" in blocks["pick-recordings-folder"]
    assert "rememberFolder(" not in blocks["pick-recordings-folder"]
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


# npm install stopped downloading the Electron program in Electron 42, and
# electron-vite stops with "Electron uninstall" without it. npm run dev
# (ui/scripts/dev.cjs) fetches it once; these run its helpers in Node.
_DEV_JS = r"""
const fs = require('fs'), path = require('path')
const dev = require(process.argv[1])
const dir = process.argv[2]
const out = {}
out.old = ['20.18.0', '22.11.0', 'v22.11.9'].map(dev.nodeIsNewEnough)
out.new = ['22.12.0', '22.19.1', '24.1.0', 'v23.0.0'].map(dev.nodeIsNewEnough)
const calls = []
const fake = (exe, args) => {
  calls.push(args[0])
  fs.writeFileSync(path.join(dir, 'path.txt'), 'electron.exe')
  fs.mkdirSync(path.join(dir, 'dist'), { recursive: true })
  fs.writeFileSync(path.join(dir, 'dist', 'electron.exe'), '')
  return { status: 0 }
}
out.before = dev.electronIsInstalled(dir)
out.override = dev.ensureElectron(dir, { ELECTRON_OVERRIDE_DIST_PATH: 'x' }, fake)
out.overrideCalls = calls.length
out.first = dev.ensureElectron(dir, {}, fake)
out.second = dev.ensureElectron(dir, {}, fake)
out.calls = calls.map((c) => path.basename(c))
fs.rmSync(path.join(dir, 'dist'), { recursive: true })
out.failed = dev.ensureElectron(dir, {}, () => ({ status: 1 }))
console.log(JSON.stringify(out))
"""


@pytest.mark.skipif(shutil.which("node") is None, reason="needs Node.js")
def test_npm_run_dev_fetches_the_electron_program_once(tmp_path):
    electron = tmp_path / "electron"
    electron.mkdir()
    (electron / "install.js").write_text("", encoding="utf-8")
    dev = UI / "scripts" / "dev.cjs"
    proc = subprocess.run(
        ["node", "-e", _DEV_JS, str(dev), str(electron)],
        capture_output=True, text=True, timeout=60, check=True,
    )
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert out["old"] == [False, False, False]
    assert out["new"] == [True, True, True, True]
    assert out["before"] is False
    assert out["override"] is True and out["overrideCalls"] == 0
    assert out["first"] is True and out["second"] is True
    assert out["calls"] == ["install.js"]  # once, with Electron's own installer
    assert out["failed"] is False


def test_npm_run_dev_checks_before_electron_vite_and_adds_no_postinstall():
    dev = _src(UI / "scripts" / "dev.cjs")
    assert dev.index("ensureElectron(electronDir)") < dev.index("'electron-vite', 'dev'")
    assert "nodeIsNewEnough(process.versions.node)" in dev
    assert "delete process.env.ELECTRON_RUN_AS_NODE" in dev
    pkg = json.loads(_src(UI / "package.json"))
    assert pkg["scripts"]["dev"] == "node scripts/dev.cjs"
    # CI and the installer build don't need the 110 MB download.
    assert not any(k in pkg["scripts"] for k in ("postinstall", "install", "preinstall"))


def test_the_from_source_steps_name_the_node_version():
    # The app runs on 22.12; the README asks for the 22.19 the animations need.
    for doc, version in (("README.md", "22.19"), ("CONTRIBUTING.md", "22.12")):
        text = _src(ROOT / doc)
        assert f"Node.js {version} or newer" in text, doc
        assert "Node.js 22 LTS**" not in text, doc
    for path in (ROOT / "docs" / "readme").glob("README_*.md"):
        text = _src(path)
        assert "Node.js 22 LTS" not in text and "Node.js 22.19+" in text, path.name
