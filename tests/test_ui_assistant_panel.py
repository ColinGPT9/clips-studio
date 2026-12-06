"""AI Chat as one panel for the whole app, like a chat view in VS Code.

lib/assistantPanel.ts is run with Node (no imports, so no bundler); the
components are read as source, the way the other UI tests here do it.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

UI = Path(__file__).resolve().parent.parent / "ui" / "src" / "renderer" / "src"

# A stand-in for the window's localStorage, set before the module loads.
FAKE_STORAGE = """
globalThis.__store = new Map(Object.entries(data.stored || {}));
globalThis.localStorage = data.broken
  ? { getItem() { throw new Error('blocked') }, setItem() { throw new Error('blocked') } }
  : { getItem: (k) => (__store.has(k) ? __store.get(k) : null), setItem: (k, v) => __store.set(k, String(v)),
      removeItem: (k) => __store.delete(k) };
"""


def _run(tmp_path, body: str, data=None):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node isn't available")
    module = tmp_path / "assistantPanel.ts"
    module.write_text((UI / "lib" / "assistantPanel.ts").read_text(encoding="utf-8"), encoding="utf-8")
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


def test_open_by_default_the_first_time(tmp_path):
    assert _run(tmp_path, "return m.panelState()") == {"mode": "open", "width": 380}


def test_open_or_closed_and_the_width_are_remembered(tmp_path):
    body = """
    m.setPanelMode('closed');
    m.setPanelWidth(500);
    return [m.panelState(), __store.get(m.MODE_KEY), __store.get(m.WIDTH_KEY)];
    """
    assert _run(tmp_path, body) == [{"mode": "closed", "width": 500}, "closed", "500"]
    # And read back on the next start.
    stored = {"assistantPanel.mode": "closed", "assistantPanel.width": "444"}
    assert _run(tmp_path, "return m.panelState()", {"stored": stored}) == {"mode": "closed", "width": 444}


def test_a_panel_left_minimized_starts_closed(tmp_path):
    # The minimized strip is gone (his click-through, 2026-11-26): X closes
    # it, and a panel left minimized before starts closed, out of the way.
    stored = {"assistantPanel.mode": "minimized", "assistantPanel.width": "444"}
    assert _run(tmp_path, "return m.panelState()", {"stored": stored}) == {"mode": "closed", "width": 444}
    # Setting it by hand cannot bring the strip back either.
    assert _run(tmp_path, "return m.panelTakes({ mode: 'minimized', width: 380 })") == 0


def test_bad_or_blocked_storage_falls_back_to_the_defaults(tmp_path):
    stored = {"assistantPanel.mode": "huge", "assistantPanel.width": "abc"}
    assert _run(tmp_path, "return m.panelState()", {"stored": stored}) == {"mode": "open", "width": 380}
    body = "m.setPanelMode('closed'); return m.panelState()"
    assert _run(tmp_path, body, {"broken": True}) == {"mode": "closed", "width": 380}


def test_the_width_stays_between_a_minimum_and_a_maximum(tmp_path):
    body = """
    return [m.panelWidth(10), m.panelWidth(5000), m.panelWidth(400),
            m.panelWidth(700, 1440), m.panelWidth(700, 1920), m.panelWidth(500, 800)];
    """
    # 1440 wide: 1440 - 208 sidebar - 480 for the page = 752 at most.
    assert _run(tmp_path, body) == [300, 720, 400, 700, 700, 300]
    assert _run(tmp_path, "return m.panelWidth(740, 1440)") == 720
    assert _run(tmp_path, "return m.panelWidth(740, 1300)") == 612


def test_the_sidebar_button_shows_or_hides_it(tmp_path):
    body = """
    const seen = [];
    m.subscribePanel(() => seen.push(m.panelState().mode));
    m.togglePanel(); m.togglePanel(); m.togglePanel();
    return seen;
    """
    assert _run(tmp_path, body) == ["closed", "open", "closed"]


def test_ctrl_alt_i_opens_it_as_in_vs_code(tmp_path):
    body = """
    const k = (o) => m.isPanelShortcut({ ctrlKey: false, altKey: false, shiftKey: false, metaKey: false,
                                         code: 'KeyI', ...o });
    return [k({ ctrlKey: true, altKey: true }), k({ ctrlKey: true, shiftKey: true }),
            k({ ctrlKey: true, altKey: true, shiftKey: true }), k({ altKey: true }),
            k({ ctrlKey: true, altKey: true, code: 'KeyJ' }),
            k({ ctrlKey: true, altKey: true, getModifierState: (key) => key === 'AltGraph' })];
    """
    assert _run(tmp_path, body) == [True, False, False, False, False, False]


def test_ctrl_l_in_the_panel_starts_a_new_chat_as_in_vs_code(tmp_path):
    body = """
    const k = (o) => m.isNewChatShortcut({ ctrlKey: false, altKey: false, shiftKey: false, metaKey: false,
                                           code: 'KeyL', ...o });
    return [k({ ctrlKey: true }), k({ ctrlKey: true, shiftKey: true }), k({ ctrlKey: true, altKey: true }),
            k({}), k({ ctrlKey: true, code: 'KeyK' }),
            k({ ctrlKey: true, getModifierState: (key) => key === 'AltGraph' })];
    """
    assert _run(tmp_path, body) == [True, False, False, False, False, False]


def test_a_page_says_where_the_person_is_and_takes_it_back(tmp_path):
    body = """
    const out = [];
    const leaveStudio = m.setPanelPlace({ where: 'the Clip Editor, with clip 7' });
    out.push(m.panelPlace().where);
    // A newer page has spoken: the older one leaving does not clear it.
    const leaveOther = m.setPanelPlace({ where: 'the Editor' });
    leaveStudio();
    out.push(m.panelPlace().where);
    leaveOther();
    out.push(m.panelPlace());
    return out;
    """
    assert _run(tmp_path, body) == ["the Clip Editor, with clip 7", "the Editor", None]


def _source(rel: str) -> str:
    return (UI / rel).read_text(encoding="utf-8")


def _code(source: str) -> str:
    return re.sub(r"(?s)/\*.*?\*/|//[^\n]*|\{/\*.*?\*/\}", "", source)


def test_one_panel_mounted_once_beside_the_page():
    app = _source("App.tsx")
    assert app.count("<AssistantPanel") == 1
    # A plain flex sibling of the page's column, right after it: the page
    # shrinks to make room, nothing is covered.
    assert re.search(r"</main>\s*</div>\s*(\{/\*.*?\*/\}\s*)?<AssistantPanel pageWhere=\{PAGE_WHERE\[page\]\} />",
                     app, re.S)
    assert '<main className="flex-1 min-w-0' in app
    assert '<div className="flex-1 min-w-0 flex flex-col order-2">' in app
    panel = _code(_source("components/AssistantPanel.tsx"))
    for overlay in ("createPortal", "fixed", "absolute inset-0", "z-50"):
        assert overlay not in panel, overlay
    assert "className={`shrink-0 h-full ${closed ? 'hidden' : 'flex'} bg-surface" in panel
    # The chat core is the same component, given the page it is on.
    assert "<Assistant where={place?.where || pageWhere} onAnswered={place?.onAnswered} />" in panel


def test_the_panel_header_close_and_reopen():
    panel = _source("components/AssistantPanel.tsx")
    assert "{t(AI_CHAT)}" in panel and "export const AI_CHAT = 'AI Chat'" in panel
    assert "setPanelMode('closed')" in panel
    assert "aria-label={t('Close AI Chat')}" in panel
    # No minimize and no strip (his click-through, 2026-11-26): X closes it,
    # and the AI Chat toggle, the sidebar button or Ctrl+Alt+I brings it back.
    assert "'minimized'" not in panel and "Minimize" not in panel and "w-10 h-full" not in panel
    # Closed, it is hidden but stays mounted, so a half-typed message stays.
    assert "if (mode === 'closed') return null" not in panel
    assert "const closed = mode !== 'open'" in panel
    # While it is closed and still working, the toggle shows a pulsing dot.
    assert "{!open && (busy || clipping !== null) && (" in panel
    # Resize from the edge beside the page, by mouse or keyboard.
    assert 'role="separator"' in panel and 'aria-orientation="vertical"' in panel
    assert "keyWidth(shown, e.key, side)" in panel and "cursor-ew-resize" in panel
    assert "ArrowLeft" in _source("lib/assistantPanel.ts")
    assert "isPanelShortcut(e)" in panel
    app = _source("App.tsx")
    assert "onClick={togglePanel}" in app and "title={`${t(SHORTCUT_TIP)}\\n${t(AI_CHAT_ABOUT)}`}" in app
    assert "aria-pressed={assistantMode === 'open'}" in app
    assert "Ctrl+Alt+I" in panel


def test_the_header_has_a_new_chat_button_like_vs_code():
    # His click-through (2026-11-26): "i think it needs a refresh or clear
    # chat button like vs code has". VS Code's +, before Close.
    panel = _source("components/AssistantPanel.tsx")
    code = _code(panel)
    assert "aria-label={t('New chat')}" in code and "<Plus size={14} />" in code
    assert code.index("data-panel-new-chat") < code.rindex("data-panel-close")
    # Greyed while a request runs, its tooltip still saying why.
    assert "aria-disabled={busy}" in code
    assert "title={busy ? t(NEW_CHAT_WAIT_TIP) : t(NEW_CHAT_TIP)}" in code
    tip = re.search(r"export const NEW_CHAT_TIP =\s*'([^']*)'", panel).group(1)
    assert "Ctrl+L" in tip and "Nothing AI Chat already did is undone" in tip
    # The + and Ctrl+L share one handler, which puts the cursor back in the
    # message box once the chat is cleared.
    assert "onClick={startNewChat}" in code and code.count("startNewChat()") == 1
    assert "if (!isNewChatShortcut(e.nativeEvent)) return" in code
    assert "if (newChat()) focusFirst(document.getElementById(PANEL_ID), [PANEL_FOCUS_ORDER[0]])" in code
    assert "—" not in code


def test_the_chat_core_stays_in_assistant_tsx():
    box = _source("components/Assistant.tsx")
    panel = _source("components/AssistantPanel.tsx")
    # The /agent/* calls stay in the core, so the shell never needs them.
    for call in (".agentStatus(", ".agentModels(", ".agentChat("):
        assert call in box and call not in panel, call
    assert "data-assistant-input" in box
    # The title lives in the panel's header now, not twice in the box.
    assert "<p className=\"font-semibold\">{t('AI Chat')}</p>" not in box


def test_no_em_dashes_in_the_new_ui_strings():
    for rel in ("components/AssistantPanel.tsx", "lib/assistantPanel.ts"):
        assert "—" not in _code(_source(rel)), rel


def test_dragging_past_the_right_edge_stops_at_the_smallest_width(tmp_path):
    body = """
    return [m.dragWidth(380, 2000, 1440), m.dragWidth(380, 81, 1440), m.dragWidth(380, -100, 1440),
            m.dragWidth(380, -1000, 1440), m.dragWidth(300, 300, 1440)];
    """
    # Never the 380 default for a width of zero or less.
    assert _run(tmp_path, body) == [300, 300, 480, 720, 300]
    panel = _source("components/AssistantPanel.tsx")
    assert "setDragW(dragWidth(from.w, e.clientX - from.x, windowW, side))" in panel


def test_the_old_dashboard_box_height_is_forgotten_once(tmp_path):
    stored = {"dashboard.assistantHeight": "300", "assistantPanel.width": "444"}
    body = "const s = m.panelState(); return [s.width, __store.has('dashboard.assistantHeight')]"
    assert _run(tmp_path, body, {"stored": stored}) == [444, False]
    # Blocked storage still starts with the defaults.
    assert _run(tmp_path, "return m.panelState()", {"broken": True}) == {"mode": "open", "width": 380}


def test_opening_it_to_type_puts_the_cursor_in_the_message_box():
    panel = _code(_source("components/AssistantPanel.tsx"))
    # In priority order, not one selector list (which found a header button first).
    assert "'[data-assistant-input]:not([disabled])',\n  'select:not([disabled])',\n  'button[data-panel-close]'" in panel
    assert "for (const selector of selectors)" in panel
    assert "focusSoon" not in panel and "requestAnimationFrame" not in panel
    # Ctrl+Alt+I asks for it; it happens once the panel is open.
    assert panel.count("wantFocus.current = true") == 1
    assert "if (mode === 'open' && wantFocus.current) focusPanel()" in panel
    assert "data-panel-close" in panel


def test_pages_choose_their_columns_by_their_own_width():
    """With the panel open the page is narrower than the window: the grids
    follow the page (container queries), never the window's breakpoints."""
    studio = _code(_source("pages/ClipStudio.tsx"))
    creators = _code(_source("pages/Creators.tsx"))
    dashboard = _code(_source("pages/Dashboard.tsx"))
    assert "grid grid-cols-1 @5xl:grid-cols-5" in studio and "@5xl:col-span-3" in studio
    assert "@5xl:col-span-2 self-start @5xl:sticky" in studio
    assert "grid grid-cols-2 @xl:grid-cols-3" in studio
    assert "grid grid-cols-1 @3xl:grid-cols-5" in creators
    assert "@3xl:col-span-2" in creators and "@3xl:col-span-3" in creators
    for source in (studio, creators):
        assert '<div className="@container">' in source
        assert not re.search(r"(?<![@\w-])(?:sm|md|lg|xl|2xl):(?:grid-cols|col-span|sticky)", source)
    # The promo row too: two columns only when the page has room.
    assert "grid gap-4 @3xl:grid-cols-2" in dashboard and "@3xl:col-span-2" in dashboard
    assert "md:grid-cols-2" not in dashboard and "md:col-span-2" not in dashboard
    # Its text and button wrap instead of one word per line.
    assert dashboard.count("flex-1 flex flex-wrap items-center justify-between") == 2


def test_the_stacked_dashboard_keeps_two_rows_of_videos():
    dashboard = _code(_source("pages/Dashboard.tsx"))
    # Stacked below 64rem of page width (the @5xl the grid switches at).
    assert "const stacked = poolW > 0 && poolW < 1024" in dashboard
    assert "return Math.ceil(chrome + headH + unit * 2)" in dashboard
    # Each stacked card at least the videos card's header and two rows; the
    # page scrolls rather than squeezing them.
    assert "minHeight: cardFloor * 2 + STACK_GAP }" in dashboard
    assert "minHeight: cardFloor * 2 + STACK_GAP * 2 + promoH }" in dashboard
