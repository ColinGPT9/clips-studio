"""Clips Kitty Editor's Phone preview gets the app's own platform tables
(editor suite, platform guides).

The editor draws TikTok's, Instagram Reels' and YouTube Shorts' interface
over its preview and snaps to their safe zones. It reads them from
clips-kitty-platforms.json, which the app writes beside the editor's
settings before it starts it (ui/src/main/editorPlatforms.ts), built from
the one table PlatformOverlay.tsx draws (ui/src/renderer/src/lib/
platformUi.json) and gaming/layouts.json's safe zones. These run the
TypeScript under Node (type-stripping, Node 22.6+) and check the file is
those tables and nothing else; skipped without Node.

The golden file (tests/fixtures/editor_platforms.json) is what the editor's
own tests read: the fork keeps a byte copy (src/crates/concat/src/
phone_fixture.json). After a change to the tables, regenerate it with
UPDATE_GOLDEN=1 and copy it into the fork.
"""

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
MAIN = ROOT / "ui" / "src" / "main"
LIB = ROOT / "ui" / "src" / "renderer" / "src" / "lib"
OVERLAY = ROOT / "ui" / "src" / "renderer" / "src" / "components" / "PlatformOverlay.tsx"
GOLDEN = ROOT / "tests" / "fixtures" / "editor_platforms.json"
APPS = ("tiktok", "reels", "shorts")


def _node() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node isn't available")
    return node


def _run_ts(script: str) -> str:
    r = subprocess.run([_node(), "--experimental-strip-types", "--no-warnings", "--input-type=module", "-e", script],
                       capture_output=True, text=True, encoding="utf-8", timeout=120)
    if r.returncode != 0 and "strip-types" in r.stderr:
        pytest.skip("this Node can't run TypeScript directly")
    assert r.returncode == 0, r.stderr
    return r.stdout


def _copy_sources(tmp_path: Path) -> None:
    """The main process's files beside the tables they import, with the
    import names Node needs (Vite resolves them without extensions)."""
    swaps = {
        "from '../renderer/src/lib/platformUi.json'": "from './platformUi.json' with { type: 'json' }",
        "from '../renderer/src/lib/gamingLayouts'": "from './gamingLayouts.ts'",
        "from './editorKeys'": "from './editorKeys.ts'",
        "from './editorPlatformsData'": "from './editorPlatformsData.ts'",
    }
    for src in (MAIN / "editorPlatforms.ts", MAIN / "editorPlatformsData.ts", MAIN / "editorKeys.ts",
                LIB / "gamingLayouts.ts", LIB / "platformUi.json"):
        text = src.read_text(encoding="utf-8")
        for a, b in swaps.items():
            text = text.replace(a, b)
        (tmp_path / src.name).write_text(text, encoding="utf-8")


def _built(tmp_path: Path) -> str:
    _copy_sources(tmp_path)
    script = (f"const m = await import({json.dumps((tmp_path / 'editorPlatforms.ts').as_uri())});"
              "process.stdout.write(m.editorPlatformsText());")
    return _run_ts(script)


def test_the_editors_file_is_the_apps_own_tables(tmp_path):
    from video import caption_presets

    doc = json.loads(_built(tmp_path))
    ui = json.loads((LIB / "platformUi.json").read_text(encoding="utf-8"))
    layouts = json.loads((ROOT / "gaming" / "layouts.json").read_text(encoding="utf-8"))
    assert doc["format"] == "clips-kitty-platforms" and doc["version"] == 1
    assert doc["order"] == list(APPS)
    assert doc["canvas"] == layouts["canvas"] == [1080, 1920]
    assert doc["look"] == ui["look"] and doc["icons"] == ui["icons"]
    assert set(doc["platforms"]) == set(APPS)
    for app in APPS:
        got = doc["platforms"][app]
        zone = dict(layouts["safe_zones"][app])
        popped = zone.pop("label")
        assert got["label"] == popped
        assert got["safe"] == zone
        assert {k: got["safe"][k] for k in ("top", "bottom", "right")} == caption_presets.SAFE_ZONES[app]
        assert got["shapes"] == ui["shapes"][app]
    # Every icon a shape names is in the file, so the editor skips none.
    names = {s["icon"] for app in APPS for s in doc["platforms"][app]["shapes"] if s["k"] == "icon"}
    assert names <= set(doc["icons"])
    assert {s["k"] for app in APPS for s in doc["platforms"][app]["shapes"]} <= {"icon", "text", "circle", "square",
                                                                                  "pill"}


def test_the_file_is_the_golden_byte_for_byte(tmp_path):
    text = _built(tmp_path)
    if os.environ.get("UPDATE_GOLDEN") == "1":
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_bytes(text.encode("utf-8"))
    assert GOLDEN.read_bytes() == text.encode("utf-8"), "regenerate with UPDATE_GOLDEN=1 and copy it into the fork"
    assert text.endswith("}\n") and "\r" not in text


def test_the_overlay_draws_from_the_one_table_and_keeps_no_copy():
    source = OVERLAY.read_text(encoding="utf-8")
    assert "import platformUi from '../lib/platformUi.json'" in source
    assert not re.search(r"\bconst\s+(TIKTOK|REELS|SHORTS|ICONS)\s*:", source)
    assert "export const PLATFORM_UI" in source            # still what the layout editor and caption controls use
    # No coordinates or look numbers of its own: no shape table, scrim or colour literals.
    for literal in ("1450", "0.92", "#3a3a3a", "#0f0f0f", "'tt-heart'", "Following"):
        assert literal not in source, literal
    data = (MAIN / "editorPlatformsData.ts").read_text(encoding="utf-8")
    assert not re.findall(r"^import ", data, re.M)          # pure: no table of its own, no imports


def test_the_file_is_placed_once_beside_the_editors_settings(tmp_path):
    _copy_sources(tmp_path)
    appdata = tmp_path / "appdata"
    program = tmp_path / "program"
    program.mkdir()
    exe = program / "clips-kitty-editor.exe"
    exe.write_bytes(b"")
    target = appdata / "com.clipskitty.editor" / "clips-kitty-platforms.json"
    script = (
        f"const m = await import({json.dumps((tmp_path / 'editorPlatforms.ts').as_uri())});"
        "const fs = await import('node:fs');"
        f"const exe = {json.dumps(str(exe))};"
        f"const env = {{ APPDATA: {json.dumps(str(appdata))} }};"
        f"const target = {json.dumps(str(target))};"
        "const first = m.placeEditorPlatforms(exe, env);"
        "const t1 = fs.statSync(target).mtimeMs;"
        "await new Promise((r) => setTimeout(r, 30));"
        "const second = m.placeEditorPlatforms(exe, env);"
        "const t2 = fs.statSync(target).mtimeMs;"
        "fs.writeFileSync(target, '{\"old\": true}');"
        "const third = m.placeEditorPlatforms(exe, env);"
        f"fs.mkdirSync({json.dumps(str(program / 'portable'))});"
        "const portable = m.placeEditorPlatforms(exe, env);"
        "const nowhere = m.placeEditorPlatforms(exe + 'x/none.exe', {});"
        "console.log(JSON.stringify({ first, second, same: t1 === t2, third, portable, nowhere }));"
    )
    got = json.loads(_run_ts(script))
    assert got == {"first": "written", "second": "current", "same": True, "third": "written",
                   "portable": "written", "nowhere": "nowhere"}
    golden = GOLDEN.read_bytes()
    assert target.read_bytes() == golden
    assert (program / "portable" / "clips-kitty-platforms.json").read_bytes() == golden
    assert not [p for p in target.parent.iterdir() if p.name.endswith(".part")]
    # Only its own file: the editor's settings are not created or touched.
    assert sorted(p.name for p in target.parent.iterdir()) == ["clips-kitty-platforms.json"]


def test_the_main_process_places_it_before_every_start_and_project_open():
    source = (MAIN / "editor.ts").read_text(encoding="utf-8")
    assert "import { placeEditorPlatforms } from './editorPlatforms'" in source
    start = source[source.index("async function start("):source.index("const token = randomBytes(32)")]
    # Beside the shortcuts, under the same rule: no editor running, nor one
    # asked to close that has not left yet.
    assert "if (ed === null && !(lingering && alive(lingering))) placeEditorPlatforms(exe, process.env)" in start
    assert start.index("shortcutDefaults(exe)") < start.index("placeEditorPlatforms(exe, process.env)")
    switch = source[source.index("async function switchTo("):]
    switch = switch[:switch.index("'host.open_project'")]
    assert "placeEditorPlatforms(target.exe, process.env)" in switch
    assert "    exe,\n" in source[source.index("const target: Running = {"):]
    node_config = json.loads((ROOT / "ui" / "tsconfig.node.json").read_text(encoding="utf-8"))
    assert node_config["compilerOptions"]["resolveJsonModule"] is True
