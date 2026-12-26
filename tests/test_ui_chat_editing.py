"""AI Chat beside a video that is open in the editor: Ctrl+Z on the app's own
page, the cursor after a reply, the grey text, and what stands under a reply.

lib/editorKeys.ts, editorPlace.ts and assistantChat.ts run with Node; the
pages are read as source."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from kitty_editor import chat_titles, chat_tools

UI = Path(__file__).resolve().parent.parent / "ui" / "src"
LIB = UI / "renderer" / "src" / "lib"


def _run(tmp_path, name, body, data=None):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node isn't available")
    module = tmp_path / name
    module.write_text((LIB / name).read_text(encoding="utf-8"), encoding="utf-8")
    script = (f"const m = await import({json.dumps(module.as_uri())}); const data = {json.dumps(data)};"
              f"console.log(JSON.stringify((() => {{ {body} }})()));")
    r = subprocess.run([node, "--experimental-strip-types", "--no-warnings", "--input-type=module", "-e", script],
                       capture_output=True, text=True, encoding="utf-8", timeout=120)
    if r.returncode != 0 and "strip-types" in r.stderr:
        pytest.skip("this Node can't run TypeScript directly")
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def _source(*parts):
    return UI.joinpath(*parts).read_text(encoding="utf-8")


def test_which_keys_are_undo(tmp_path):
    key = {"key": "z", "code": "KeyZ", "ctrlKey": True, "altKey": False, "shiftKey": False, "metaKey": False}
    presses = [key, {**key, "key": "Z"}, {**key, "key": "\u044f"}, {**key, "key": "y", "code": "KeyZ"},
               {**key, "shiftKey": True}, {**key, "ctrlKey": False}, {**key, "altKey": True}, {**key, "key": "z", "code": "KeyY"}]
    assert _run(tmp_path, "editorKeys.ts", "return data.map(m.isUndoKey)", presses) == [
        True, True, True, False, False, False, False, True]


def test_a_field_with_text_keeps_its_own_undo(tmp_path):
    body = """const el = (tagName, more = {}, box = false) => ({ tagName, hasAttribute: (n) => box && n === 'data-assistant-input', ...more })
      return [null, el('BODY'), el('BUTTON'), el('INPUT', { type: 'text', value: '' }, true), el('INPUT', { type: 'text', value: 'cut' }, true),
        el('INPUT', { type: 'text', value: '' }), el('TEXTAREA', { value: '' }), el('INPUT', { type: 'checkbox' }),
        el('DIV', { isContentEditable: true })].map(m.keepsOwnUndo)"""
    assert _run(tmp_path, "editorKeys.ts", body) == [False, False, False, False, True, True, True, False, True]


def test_the_page_hands_ctrl_z_to_the_editors_own_undo():
    page = _source("renderer", "src", "pages", "Editor.tsx")
    hook = page[page.index("const onUndo ="):page.index("removeEventListener('keydown', onUndo)")]
    assert "if (!editorUp) return" in page[:page.index("const onUndo =")][-120:] or "if (!editorUp) return" in page
    assert "keepsOwnUndo(document.activeElement" in hook and "bridge?.undo?.()" in hook
    main = _source("main", "editor.ts")
    handler = main[main.index("ipcMain.handle('editor:undo'"):]
    handler = handler[:handler.index("\n  })")]
    assert "ownFrame(event)" in handler and "'host.state'" in handler and "'host.live_undo'" in handler and "rev" in handler
    assert "ipcRenderer.invoke('editor:undo')" in _source("preload", "index.ts")


def test_the_grey_text_while_a_video_is_open(tmp_path):
    from server.agent import EDITOR_PLACE

    places = [f'{EDITOR_PLACE}, with clip 12 of video abc open ("X"); editor project 1', f"{EDITOR_PLACE}, on its list of projects",
              f'{EDITOR_PLACE}, editing a video that is not one of their clips ("X")', "the Clips page, with clip 12 open", ""]
    assert _run(tmp_path, "editorPlace.ts", "return data.map(m.videoOpen)", places) == [True, False, True, False, False]
    box = _source("renderer", "src", "components", "Assistant.tsx")
    assert re.search(r"videoOpen\(where\)\s*\? t\('Ask for a change, like \"cut the first 3 seconds\"'\)", box)


def test_the_cursor_goes_back_after_a_reply():
    box = _source("renderer", "src", "components", "Assistant.tsx")
    effect = box[box.index("if (busy || !asked.current) return"):]
    effect = effect[:effect.index("}, [busy])")]
    assert "document.hasFocus()" in effect and "runtime.focused" in effect and "inputRef.current?.focus()" in effect


def test_no_tool_names_under_a_reply_about_the_open_video(tmp_path):
    names = _run(tmp_path, "assistantChat.ts", "return [...m.EDIT_TOOLS]")
    assert set(names) == {*chat_tools.NAMES, chat_tools.CHANGE, chat_tools.TAKE_OFF, chat_tools.UNDO}
    assert "!EDIT_TOOLS.has(step.tool)" in _source("renderer", "src", "components", "Assistant.tsx")


def test_a_colour_is_said_in_the_windows_language(tmp_path):
    said = [{"text": chat_titles.COLORED, "values": {"words": "red", "color": "red"}}]
    tr = "(s) => ({ red: 'rojo' })[s] ?? s"
    assert _run(tmp_path, "assistantChat.ts", f"return m.editSaid(data, {tr})", said) == 'The title "red" is rojo now.'
