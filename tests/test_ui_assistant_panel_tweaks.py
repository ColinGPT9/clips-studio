"""AI Chat (was "Ask Clips Kitty"): a way back on every page, a dock side, the
app's colours and its new name.

His notes from clicking through the app (2026-11-26): a closed panel could
not be found again, a grey bar sat in the middle of the window, the name did
not say it was AI, and with more than one monitor he wants it docked on the
left or the right. lib/assistantPanel.ts and lib/editorBounds.ts run with
plain Node; the components are read as source, the way the other UI tests
here do it.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
UI = ROOT / "ui" / "src" / "renderer" / "src"

FAKE_STORAGE = """
globalThis.__store = new Map(Object.entries(data.stored || {}));
globalThis.localStorage = data.broken
  ? { getItem() { throw new Error('blocked') }, setItem() { throw new Error('blocked') },
      removeItem() { throw new Error('blocked') } }
  : { getItem: (k) => (__store.has(k) ? __store.get(k) : null), setItem: (k, v) => __store.set(k, String(v)),
      removeItem: (k) => __store.delete(k) };
"""


def _node(tmp_path, lib: str, body: str, data=None):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node isn't available")
    module = tmp_path / f"{lib}.ts"
    module.write_text((UI / "lib" / f"{lib}.ts").read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / "data.json").write_text(json.dumps(data or {}), encoding="utf-8")
    script = (
        "const fs = await import('node:fs');"
        f"const data = JSON.parse(fs.readFileSync({json.dumps(str(tmp_path / 'data.json'))}, 'utf8'));"
        + FAKE_STORAGE
        + f"const m = await import({json.dumps(module.as_uri())});"
        f"console.log(JSON.stringify((() => {{ {body} }})()));"
    )
    r = subprocess.run([node, "--experimental-strip-types", "--no-warnings", "--input-type=module", "-e", script],
                       capture_output=True, text=True, encoding="utf-8", timeout=120)
    if r.returncode != 0 and "strip-types" in r.stderr:
        pytest.skip("this Node can't run TypeScript directly")
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def _read(rel: str) -> str:
    return (UI / rel).read_text(encoding="utf-8")


def _code(source: str) -> str:
    return re.sub(r"(?s)/\*.*?\*/|//[^\n]*|\{/\*.*?\*/\}", "", source)


# ---- 1. always a way back --------------------------------------------------------

def test_the_toggle_is_at_the_top_right_of_every_page():
    app = _code(_read("App.tsx"))
    # One row above every page, its button at the right, outside the page's
    # scroll, so it is there however far a page is scrolled.
    row = app[app.index("data-page-header"):app.index("<main ")]
    assert "<PanelToggle />" in row
    assert 'className="h-9 shrink-0 flex items-center justify-end px-3 bg-base"' in app
    # Every page but the Editor page's strip, which holds the same button.
    assert "{!editorStrip && (" in app
    assert ("page === 'editor' && editorFound && !!(editor.shownId || editor.opening || editor.openError)"
            in app)
    editor = _code(_read("pages/Editor.tsx"))
    assert editor.count("<PanelToggle />") == 1
    # In the strip, at its right end, never in the area the editor covers.
    strip = editor[editor.index("ref={projectsButton}"):editor.index("ref={area}")]
    assert "<PanelToggle />" in strip
    # The lists' view (no project) is under the app's row like every page.
    lists = editor[editor.index("function ProjectLists"):] if "function ProjectLists" in editor else ""
    assert "<PanelToggle" not in lists.split("function ProjectView")[0]


def test_the_toggle_says_its_state_and_its_shortcut():
    panel = _read("components/AssistantPanel.tsx")
    toggle = panel[panel.index("export function PanelToggle"):panel.index("export const PANEL_FOCUS_ORDER")]
    assert "onClick={togglePanel}" in toggle
    assert "aria-expanded={open}" in toggle and "aria-controls={PANEL_ID}" in toggle
    assert "aria-label={open ? t('Hide AI Chat') : t('Show AI Chat')}" in toggle
    assert "t('Hide AI Chat (Ctrl+Alt+I)')" in toggle and "t('Show AI Chat (Ctrl+Alt+I)')" in toggle
    assert "${t(AI_CHAT_ABOUT)}" in toggle
    # Pressed look while it is open, in the app's colours.
    assert "open ? 'bg-accent/15 text-accent'" in toggle
    assert "<Sparkle size={15} />" in toggle and "{t(AI_CHAT)}" in toggle
    # The sidebar button stays too.
    app = _read("App.tsx")
    assert "onClick={togglePanel}" in app and "aria-controls={PANEL_ID}" in app


def test_close_says_where_the_way_back_is():
    panel = _read("components/AssistantPanel.tsx")
    assert "title={t(CLOSE_TIP)}" in panel
    tip = re.search(r"export const CLOSE_TIP =\s*'([^']*)'", panel).group(1)
    assert "top right of every page" in tip and "sidebar" in tip and "Ctrl+Alt+I" in tip
    # Minimize keeps its strip.
    assert "w-10 h-full" in panel and "setPanelMode('minimized')" in panel


# ---- the dock side (his 16:05 note) ---------------------------------------------

def test_it_docks_right_by_default_and_the_side_is_remembered(tmp_path):
    body = """
    const seen = [];
    m.subscribePanel(() => seen.push(m.panelSide()));
    const first = m.panelSide();
    m.setPanelSide('left'); m.setPanelSide('left'); m.setPanelSide('right'); m.setPanelSide('left');
    return [first, seen, __store.get(m.SIDE_KEY), m.panelState()];
    """
    first, seen, stored, state = _node(tmp_path, "assistantPanel", body)
    assert first == "right"
    # Each real change tells the listeners once (the panel, the page, the
    # editor's bounds); choosing the side it is on already does nothing.
    assert seen == ["left", "right", "left"]
    assert stored == "left"
    # Switching sides leaves open/minimized/closed and the width alone.
    assert state == {"mode": "open", "width": 380}
    assert _node(tmp_path, "assistantPanel", "return m.panelSide()",
                 {"stored": {"assistantPanel.side": "left"}}) == "left"
    assert _node(tmp_path, "assistantPanel", "return m.panelSide()",
                 {"stored": {"assistantPanel.side": "middle"}}) == "right"
    # Blocked storage: right, and a switch still moves it.
    assert _node(tmp_path, "assistantPanel", "m.setPanelSide('left'); return m.panelSide()",
                 {"broken": True}) == "left"


def test_docked_left_the_handle_grows_it_the_other_way(tmp_path):
    body = """
    return [m.dragWidth(380, 100, 1440, 'left'), m.dragWidth(380, -100, 1440, 'left'),
            m.dragWidth(380, -2000, 1440, 'left'), m.dragWidth(380, 100, 1440, 'right'),
            m.keyWidth(380, 'ArrowRight', 'left'), m.keyWidth(380, 'ArrowLeft', 'left'),
            m.keyWidth(380, 'ArrowLeft', 'right'), m.keyWidth(380, 'ArrowRight', 'right'),
            m.keyWidth(380, 'Enter', 'left')];
    """
    # Left: dragging its right edge right makes it wider. Right: narrower.
    assert _node(tmp_path, "assistantPanel", body) == [480, 300, 300, 300, 404, 356, 404, 356, 380]


def test_the_cards_at_the_bottom_right_only_make_room_when_it_docks_right(tmp_path):
    body = """
    const s = { mode: 'open', width: 380 };
    return [m.rightEdgeTakes(s, 'right', 1440), m.rightEdgeTakes(s, 'left', 1440),
            m.rightEdgeTakes({ mode: 'minimized', width: 380 }, 'right'), m.rightEdgeTakes(s, 'left')];
    """
    assert _node(tmp_path, "assistantPanel", body) == [380, 0, 40, 0]


def test_the_panel_mirrors_when_it_docks_left():
    panel = _code(_read("components/AssistantPanel.tsx"))
    assert "const side = useSyncExternalStore(subscribePanel, panelSide)" in panel
    # Placed by CSS order beside the page's column (order-2), so a switch
    # never remounts it: the chat and a half-typed message stay.
    assert "left ? 'order-1 border-r' : 'order-3 border-l'" in panel
    assert "<AssistantPanel" in _read("App.tsx") and _read("App.tsx").count("<AssistantPanel") == 1
    # The handle on the edge beside the page.
    assert "absolute ${left ? 'right-0' : 'left-0'} top-0 h-full" in panel
    assert "dragWidth(from.w, e.clientX - from.x, windowW, side)" in panel


def test_the_side_is_a_setting_with_the_other_look_preferences():
    settings = _read("pages/Settings.tsx")
    card = settings[settings.index("function AppearanceCard"):settings.index("function UpdateCard")]
    assert "{t('AI Chat side')}" in card
    assert '<option value="right">{t(\'Right\')}</option>' in card
    assert '<option value="left">{t(\'Left\')}</option>' in card
    assert "onChange={(e) => setPanelSide(e.target.value as PanelSide)}" in card
    assert "useSyncExternalStore(subscribePanel, panelSide)" in card


def test_the_editor_moves_with_the_panel_on_either_side():
    page = _code(_read("pages/Editor.tsx"))
    # A switch of sides moves the area without resizing it: no
    # ResizeObserver sees that, so the page sends on every panel change.
    assert "const stopPanel = subscribePanel(send)" in page and "stopPanel()" in page
    assert "areaToPhysical(el.getBoundingClientRect(), window.devicePixelRatio || 1)" in page


SIDEBAR = 208


@pytest.mark.parametrize("dpr", [1.0, 1.25, 1.5])
@pytest.mark.parametrize("panel_w", [380, 300.4, 517.6, 40])
def test_docked_left_the_editor_starts_right_of_the_panel(tmp_path, dpr, panel_w):
    """The page area starts where the panel ends: the editor's left edge is
    never left of it (never over the panel's handle), and its right edge is
    the window's, at 100, 125 and 150% scaling."""
    left_area = {"left": SIDEBAR + panel_w, "top": 36, "right": 1440, "bottom": 900}
    right_area = {"left": SIDEBAR, "top": 36, "right": 1440 - panel_w, "bottom": 900}
    body = f"""
    const dpr = {dpr};
    return [m.areaToPhysical({json.dumps(left_area)}, dpr), m.areaToPhysical({json.dumps(right_area)}, dpr)];
    """
    left, right = _node(tmp_path, "editorBounds", body)
    panel_end = (SIDEBAR + panel_w) * dpr
    assert left["x"] >= panel_end - 1e-6 and left["x"] - panel_end < 1
    assert left["x"] + left["width"] <= 1440 * dpr
    # Docked right: the editor ends at or before the panel's left edge.
    panel_start = (1440 - panel_w) * dpr
    assert right["x"] == round(SIDEBAR * dpr)
    assert right["x"] + right["width"] <= panel_start + 1e-6
    # Same size on either side: only the place changes.
    assert abs(left["width"] - right["width"]) <= 1


# ---- 3. no grey: the app's colours ----------------------------------------------

def test_the_app_is_dark_for_native_controls_and_scrollbars():
    css = _read("theme.css")
    assert re.search(r":root\s*\{\s*color-scheme:\s*dark;", css)
    # Chromium's own scrollbar parts: transparent track, raised thumb that
    # turns accent at 60% on hover.
    assert "::-webkit-scrollbar {" in css
    assert re.search(r"::-webkit-scrollbar-track,\s*::-webkit-scrollbar-corner\s*\{\s*background: transparent;", css)
    thumb = css[css.index("::-webkit-scrollbar-thumb {"):]
    assert "background-color: var(--color-raised);" in thumb.split("}")[0]
    assert re.search(r"::-webkit-scrollbar-thumb:hover,\s*::-webkit-scrollbar-thumb:active\s*\{\s*"
                     r"background-color: color-mix\(in srgb, var\(--color-accent\) 60%, transparent\);", css)
    # The standard properties too, for an engine without the parts above.
    assert "scrollbar-width: thin;" in css
    assert "scrollbar-color: var(--color-raised) transparent;" in css
    # .no-scrollbar still hides them on the timeline.
    assert re.search(r"\.no-scrollbar\s*\{\s*scrollbar-width: none;", css)
    assert re.search(r"\.no-scrollbar::-webkit-scrollbar\s*\{\s*display: none;", css)
    assert css.index(".no-scrollbar {") > css.index("::-webkit-scrollbar {")


def test_every_bar_of_the_panel_uses_the_theme_tokens():
    panel = _code(_read("components/AssistantPanel.tsx"))
    picker = _code(_read("components/AssistantModelPicker.tsx"))
    box = _code(_read("components/Assistant.tsx"))
    app = _code(_read("App.tsx"))
    grey = re.compile(r"\b(?:bg|border|text)-(?:gray|grey|slate|zinc|neutral|stone)-\d+|#(?:ccc|ddd|eee|888|999)\b")
    for name, source in (("panel", panel), ("picker", picker), ("box", box), ("app", app)):
        assert not grey.search(source), (name, grey.search(source))
    # The sash: invisible until hover or drag, then the accent colour.
    assert "hover:bg-accent" in panel and "dragW !== null ? 'bg-accent' : 'bg-transparent'" in panel
    assert "hover:bg-accent/60" not in panel
    assert "bg-surface border-b border-raised/60" in panel


# ---- 4. the name: AI Chat ------------------------------------------------------

def test_no_ask_clips_kitty_left_in_the_apps_ui():
    left = [str(p.relative_to(ROOT)) for p in (ROOT / "ui" / "src").rglob("*")
            if p.is_file() and p.suffix in {".ts", ".tsx", ".json", ".css", ".html"}
            and "Ask Clips Kitty" in p.read_text(encoding="utf-8", errors="ignore")]
    assert left == []
    for rel in ("llm/providers/http.py", "kitty_editor/build.py"):
        assert "Ask Clips Kitty" not in (ROOT / rel).read_text(encoding="utf-8"), rel
    app = _read("App.tsx")
    assert "<Sparkle size={16} />\n            {t(AI_CHAT)}" in app
    box = _read("components/Assistant.tsx")
    assert "aria-label={t('Message for AI Chat')}" in box


def test_hovering_its_name_says_what_it_is():
    panel = _read("components/AssistantPanel.tsx")
    about = re.search(r'export const AI_CHAT_ABOUT =\s*"([^"]*)"', panel).group(1)
    for words in ("an AI you can ask to find, make, edit and post your clips", "MCP server tools",
                  "Ollama on this PC", "OpenRouter", "provider key",
                  "Claude and other AI apps can use the same MCP server"):
        assert words in about, words
    assert about.count(". ") <= 2 and "—" not in about
    # The sidebar button, the toggle, the minimized strip and the header.
    assert "title={`${t(SHORTCUT_TIP)}\\n${t(AI_CHAT_ABOUT)}`}" in _read("App.tsx")
    assert panel.count("${t(AI_CHAT_ABOUT)}") == 2
    assert 'title={t(AI_CHAT_ABOUT)}' in panel


def test_the_try_examples_show_hyperframes_and_shorts():
    box = _read("components/Assistant.tsx")
    examples = box[box.index("{t('Try:')}"):box.index("].map((example)")]
    assert "t('Clip this stream: ')" in examples
    assert "t('Add a HyperFrames animation to my clip')" in examples
    assert "t('Publish my best Shorts, 5 a day')" in examples
    assert len(re.findall(r"\bt\('", examples)) == 4  # "Try:" and three examples
    assert "onClick={() => setInput(example)}" in box
