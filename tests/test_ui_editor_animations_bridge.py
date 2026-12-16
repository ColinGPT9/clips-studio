"""Animations by hand: the bridge between the editor's Library > Animations
page and the app (as Other languages has, tests/test_ui_editor_languages_bridge.py).

- the editor asks in host.state.asks with "animations." kinds; the main
  process hands each to the page by project id and passes the answers on with
  host.animations, the project's folder set by itself;
- preview pictures pass only from the data folder's previews;
- lib/editorAnimations.ts answers with the engine's routes, marks its makes
  source "page" and never sends a request or html: no AI on this page.
Source checks, plus the main process's checks run under Node.
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
MAIN = ROOT / "ui" / "src" / "main"
UI = ROOT / "ui" / "src" / "renderer" / "src"
TYPES_MAIN = MAIN / "editorAnimations.ts"
MODULE = UI / "lib" / "editorAnimations.ts"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _node() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node isn't available")
    return node


def _run(tmp_path, body: str):
    copy = tmp_path / TYPES_MAIN.name
    copy.write_text(_read(TYPES_MAIN), encoding="utf-8")
    script = (f"const m = await import({json.dumps(copy.as_uri())});"
              f"console.log(JSON.stringify(await (async () => {{ {body} }})()));")
    r = subprocess.run([_node(), "--experimental-strip-types", "--no-warnings", "--input-type=module", "-e", script],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0 and "strip-types" in r.stderr:
        pytest.skip("this Node can't run TypeScript directly")
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_an_ask_is_checked(tmp_path):
    got = _run(tmp_path, """
      const good = { seq: 4, project: 'D:\\\\p', kind: 'animations.add', params: { effect: 'gg-pop', start: 5 } }
      return [
        m.validAnimAsk(good),
        m.validAnimAsk({ ...good, kind: 'languages.make' }),
        m.validAnimAsk({ ...good, kind: 'animations.write' }),
        m.validAnimAsk({ ...good, seq: 0 }),
        m.validAnimAsk({ ...good, project: '' }),
        m.validAnimAsk({ ...good, params: [] }),
        m.validAnimAsk({ ...good, params: { text: 'x'.repeat(2001) } }),
        m.validAnimAsk({ ...good, params: { list: Array(301).fill(1) } }),
        m.validAnimAsk(null),
      ]
    """)
    assert got[0] == {"seq": 4, "project": "D:\\p", "kind": "animations.add",
                      "params": {"effect": "gg-pop", "start": 5}}
    assert got[1:] == [None] * 8


def test_an_answer_is_checked_and_previews_come_only_from_the_previews_folder(tmp_path):
    got = _run(tmp_path, """
      const kinds = ['offer','catalog','preview','effect','layer','accepted','progress','done','failed']
      const p = 'C:/Users/x/AppData/Local/Clips Studio/data/animations/previews/snow/'
      return {
        ok: kinds.map((kind) => m.validAnimMessage({ kind }) !== null),
        unknown: m.validAnimMessage({ kind: 'options' }),
        big: m.validAnimMessage({ kind: 'catalog', x: 'x'.repeat(300000) }),
        good: m.validAnimMessage({ kind: 'preview', poster: p + 'poster.jpg', frames: [p + 'frame-01.png'] }) !== null,
        error: m.validAnimMessage({ kind: 'preview', name: 'snow', error: 'No preview for this one.' }) !== null,
        outside: m.validAnimMessage({ kind: 'preview', poster: 'C:/Windows/evil.png', frames: [] }),
        dots: m.validAnimMessage({ kind: 'preview', poster: p + '../../../x/poster.png', frames: [] }),
        relative: m.validAnimMessage({ kind: 'preview', poster: 'animations/previews/snow/poster.png' }),
        exe: m.validAnimMessage({ kind: 'preview', poster: p + 'run.exe' }),
        status: ['progress', 'done', 'accepted'].map((kind) => m.isAnimStatus({ kind })),
        failedReply: m.isAnimStatus({ kind: 'failed', re: 3 }),
        page: [m.hasAnimationsPage(3, ['languages', 'animations']), m.hasAnimationsPage(3, ['languages']),
               m.hasAnimationsPage(2, ['animations'])],
      }
    """)
    assert got["ok"] == [True] * 9
    assert got["unknown"] is None and got["big"] is None
    assert got["good"] is True and got["error"] is True
    assert got["outside"] is None and got["dots"] is None and got["relative"] is None and got["exe"] is None
    assert got["status"] == [True, True, False] and got["failedReply"] is False
    assert got["page"] == [True, False, False]


def test_main_routes_the_asks_by_kind_and_answers_with_host_animations():
    main = _read(MAIN / "editor.ts")
    assert "raw.map(validAnimAsk)" in main and "'editor:animations-ask'" in main
    assert "rpc(target, 'host.animations', { ...message, project: target.projectDir }" in main
    assert "ipcMain.handle('editor:animations'" in main and "validAnimMessage(message)" in main
    assert "replayAnimations(target, projectId)" in main
    preload = _read(ROOT / "ui" / "src" / "preload" / "index.ts")
    assert "ipcRenderer.invoke('editor:animations'" in preload and "'editor:animations-ask'" in preload


def test_the_page_uses_the_engines_routes_with_no_ai():
    module = _read(MODULE)
    for route in ("/animations/catalog?all=1", "/animations/preview?name=", "/animations/effect?name=",
                  "/animations/record?file=", "/clips/${clip}/animations"):
        assert route in module, route
    assert module.count("source: 'page'") == 2
    for never in ("request:", "html:", "llm", "model:"):
        assert never not in module, never
    assert "connectEditorAnimations()" in _read(UI / "App.tsx")
    assert "sendAnimationsOffer()" in _read(UI / "pages" / "Editor.tsx")
    assert "\u2014" not in module and "\u2014" not in _read(TYPES_MAIN)
