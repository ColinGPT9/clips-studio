"""Clips Kitty Editor's native window follows the Editor page's area as the
AI Chat panel opens, closes, minimizes, is dragged or changes side, and never sits
over the panel.

lib/editorBounds.ts and lib/editorPlace.ts have no imports, so they run with
plain Node; the page, the main process and the panel are read as source, the
way the other UI tests here do it.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
UI = ROOT / "ui" / "src" / "renderer" / "src"


def _node(tmp_path, lib: str, body: str):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node isn't available")
    module = tmp_path / f"{lib}.ts"
    module.write_text((UI / "lib" / f"{lib}.ts").read_text(encoding="utf-8"), encoding="utf-8")
    script = (f"const m = await import({json.dumps(module.as_uri())});"
              f"console.log(JSON.stringify(await (async () => {{ {body} }})()));")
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


# The window at 1440 wide: the 208 px sidebar, then the page, then the panel.
SIDEBAR = 208


def _area(window_w: int, panel_w: int, top: float = 36.0, bottom: float = 900.0) -> dict:
    # The page's area ends where the panel begins (its border-l is the
    # panel's own first pixel).
    return {"left": SIDEBAR, "top": top, "right": window_w - panel_w, "bottom": bottom}


def test_the_editor_follows_the_page_area_as_the_panel_changes(tmp_path):
    """Open at 380, dragged to 300 and 720, minimized to the 40 px strip,
    closed: the editor's right edge is the page area's right edge each time,
    which is the panel's left edge."""
    cases = [("open", 380), ("dragged narrow", 300), ("dragged wide", 720), ("minimized", 40), ("closed", 0)]
    areas = [_area(1440, w) for _, w in cases]
    got = _node(tmp_path, "editorBounds", f"return {json.dumps(areas)}.map((a) => m.areaToPhysical(a, 1))")
    for (name, panel_w), rect in zip(cases, got):
        assert rect["x"] == SIDEBAR and rect["y"] == 36, name
        assert rect["x"] + rect["width"] == 1440 - panel_w, name
        assert rect["height"] == 900 - 36, name
    # Each change gives a new width: the editor is moved every time.
    assert len({r["width"] for r in got}) == len(cases)


@pytest.mark.parametrize("dpr", [1.25, 1.5, 1.75])
def test_at_any_screen_scale_the_editor_never_reaches_the_panel(tmp_path, dpr):
    # CSS edges that fall between device pixels at these scales.
    areas = [{"left": 208.4, "top": 36.6, "right": 1060.2 + i * 0.37, "bottom": 712.3 + i * 0.11}
             for i in range(12)]
    body = f"""
    const dpr = {dpr};
    return {json.dumps(areas)}.map((a) => {{
      const r = m.areaToPhysical(a, dpr);
      return [r.x >= a.left * dpr - 1e-6, r.y >= a.top * dpr - 1e-6,
              r.x + r.width <= Math.floor(a.right * dpr + 1e-6),
              r.y + r.height <= Math.floor(a.bottom * dpr + 1e-6),
              (a.right * dpr) - (r.x + r.width) < 1, r.width >= 1];
    }});
    """
    for checks in _node(tmp_path, "editorBounds", body):
        assert all(checks), checks


def test_exact_edges_are_not_rounded_away(tmp_path):
    # 1440 - 380 = 1060 at 125%: 1325 device pixels, even through the
    # floating-point noise of 1060 * 1.25 computed the long way round.
    body = """
    return [m.areaToPhysical({ left: 208, top: 36, right: 1060, bottom: 864 }, 1.25),
            m.areaToPhysical({ left: 208, top: 36, right: 1059.9999999, bottom: 864 }, 1.25),
            m.areaToPhysical({ left: 10, top: 10, right: 10, bottom: 10 }, 1)];
    """
    exact, noisy, empty = _node(tmp_path, "editorBounds", body)
    assert exact == {"x": 260, "y": 45, "width": 1065, "height": 1035}
    assert noisy == exact
    assert empty == {"x": 10, "y": 10, "width": 1, "height": 1}


def test_a_drag_sends_about_30_a_second_and_always_the_last(tmp_path):
    body = """
    let now = 0; const timers = []; const sent = [];
    const clock = { now: () => now, later: (run, wait) => { const t = { at: now + wait, run }; timers.push(t); return t },
                    clear: (t) => { const i = timers.indexOf(t); if (i >= 0) timers.splice(i, 1) } };
    const send = m.throttled(() => sent.push(now), 33, clock);
    // A pointer move every 4 ms for 200 ms.
    for (now = 0; now <= 200; now += 4) {
      send();
      for (const t of [...timers]) if (t.at <= now) { timers.splice(timers.indexOf(t), 1); t.run() }
    }
    now = 1000; for (const t of [...timers]) { timers.splice(timers.indexOf(t), 1); t.run() }
    const afterCancel = (() => { now = 2000; send(); send(); send.cancel(); return timers.length })();
    return { sent, afterCancel };
    """
    got = _node(tmp_path, "editorBounds", body)
    sent = got["sent"]
    assert sent[0] == 0                      # the first change goes at once
    assert all(b - a >= 33 for a, b in zip(sent, sent[1:-1]))
    assert len(sent) <= 9                    # not 51, one per move
    assert sent[-1] >= 200 - 4               # the last position is sent
    assert got["afterCancel"] == 0


def test_the_page_sends_its_area_through_the_helper():
    page = _code(_read("pages/Editor.tsx"))
    assert "areaToPhysical(el.getBoundingClientRect(), window.devicePixelRatio || 1)" in page
    assert "throttled(() => {" in page and "BOUNDS_EVERY_MS)" in page and "send.cancel()" in page
    assert "const BOUNDS_EVERY_MS = 33" in page
    # The area is watched, and its parent (main, which the panel resizes).
    assert "observer.observe(el)" in page and "observer.observe(el.parentElement)" in page
    # The old rounding (which could reach one pixel over the panel) is gone.
    assert "Math.round(r.width * dpr)" not in page


def test_main_moves_the_editor_one_call_at_a_time_latest_wins():
    main = _code((ROOT / "ui" / "src" / "main" / "editor.ts").read_text(encoding="utf-8"))
    start = main.index("function place(): Promise<void>")
    place = main[start:main.index("\n}\n", start)]
    assert "if (placing) return placing" in place
    assert "const sent = bounds" in place and "if (bounds === sent) return" in place
    assert "placing = null" in place


def _run_place(tmp_path, body: str):
    """Runs editor.ts's own place() with a stand-in editor and rpc."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node isn't available")
    main = (ROOT / "ui" / "src" / "main" / "editor.ts").read_text(encoding="utf-8")
    start = main.index("let placing: Promise<void> | null = null")
    end = main.index("\n}\n", main.index("function place(): Promise<void>")) + 3
    module = tmp_path / "place.ts"
    module.write_text(
        "type EditorRect = { x: number; y: number; width: number; height: number }\n"
        "let ed: any = null\nlet bounds: EditorRect | null = null\nconst sent: EditorRect[] = []\n"
        "async function rpc(_t: unknown, _m: string, p: EditorRect): Promise<void> {"
        " sent.push(p); await new Promise((r) => setTimeout(r, 5)) }\n"
        + main[start:end]
        + "\nexport const h = { place, sent, setEd: (v: any) => { ed = v }, setBounds: (b: EditorRect) => { bounds = b } }\n",
        encoding="utf-8")
    script = (f"const {{ h }} = await import({json.dumps(module.as_uri())});"
              f"console.log(JSON.stringify(await (async () => {{ {body} }})()));")
    r = subprocess.run([node, "--experimental-strip-types", "--no-warnings", "--input-type=module", "-e", script],
                       capture_output=True, text=True, encoding="utf-8", timeout=120)
    if r.returncode != 0 and "strip-types" in r.stderr:
        pytest.skip("this Node can't run TypeScript directly")
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_a_first_place_before_the_editor_is_ready_does_not_stop_later_ones(tmp_path):
    """The first call returns before its first await (editor not ready). The
    panel then minimizes, closes and is dragged: each new area still reaches
    the editor."""
    got = _run_place(tmp_path, """
      h.setBounds({ x: 0, y: 0, width: 100, height: 50 });
      await h.place();                       // not ready: nothing sent
      const before = h.sent.length;
      h.setEd({ ready: true, software: false });
      for (const w of [200, 300, 400]) {
        h.setBounds({ x: 0, y: 0, width: w, height: 50 });
        await h.place();
      }
      return { before, widths: h.sent.map((b) => b.width) };
    """)
    assert got["before"] == 0
    assert got["widths"] == [200, 300, 400]


def test_calls_in_flight_send_only_the_latest_area(tmp_path):
    got = _run_place(tmp_path, """
      h.setEd({ ready: true, software: false });
      h.setBounds({ x: 0, y: 0, width: 100, height: 50 });
      const a = h.place();
      for (const w of [110, 120, 130]) { h.setBounds({ x: 0, y: 0, width: w, height: 50 }); h.place(); }
      await a;
      h.setBounds({ x: 0, y: 0, width: 140, height: 50 });
      await h.place();
      return h.sent.map((b) => b.width);
    """)
    assert got == [100, 130, 140]


def test_nothing_of_the_panel_sits_under_the_native_window():
    panel = _code(_read("components/AssistantPanel.tsx"))
    # The drag handle is wholly inside the panel, not half over the page: at
    # its left edge docked right, at its right edge docked left.
    assert "absolute ${left ? 'right-0' : 'left-0'} top-0 h-full w-1.5 z-10" in panel
    assert "-translate-x-1/2" not in panel
    # The panel is beside main, never over it.
    app = _read("App.tsx")
    assert re.search(r"</main>\s*</div>\s*(\{/\*.*?\*/\}\s*)?<AssistantPanel", app, re.S)
    # No custom popover could spill left over the editor: no fixed, portal or
    # dialog in the panel, its chat core or its model picker. The dropdowns
    # are native selects (Chromium draws them above child windows).
    for rel in ("components/AssistantPanel.tsx", "components/Assistant.tsx",
                "components/AssistantModelPicker.tsx"):
        code = _code(_read(rel))
        for overlay in ("createPortal", "<dialog", "showModal(", "fixed "):
            assert overlay not in code, (rel, overlay)
    assert "<select" in _read("components/AssistantModelPicker.tsx")


def test_approval_cards_sit_beside_the_panel(tmp_path):
    body = """
    return [m.panelTakes({ mode: 'open', width: 380 }, 1440), m.panelTakes({ mode: 'open', width: 720 }, 1280),
            m.panelTakes({ mode: 'minimized', width: 380 }), m.panelTakes({ mode: 'closed', width: 380 })];
    """
    module = tmp_path / "assistantPanel"
    module.mkdir()
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node isn't available")
    src = module / "assistantPanel.ts"
    src.write_text(_read("lib/assistantPanel.ts"), encoding="utf-8")
    script = (f"const m = await import({json.dumps(src.as_uri())});"
              f"console.log(JSON.stringify((() => {{ {body} }})()));")
    r = subprocess.run([node, "--experimental-strip-types", "--no-warnings", "--input-type=module", "-e", script],
                       capture_output=True, text=True, encoding="utf-8", timeout=120)
    if r.returncode != 0 and "strip-types" in r.stderr:
        pytest.skip("this Node can't run TypeScript directly")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == [380, 592, 40, 0]
    app = _read("App.tsx")
    assert "rightOffset={rightEdgeTakes(assistant, assistantSide, window.innerWidth)}" in app
    cards = _read("components/ApprovalCard.tsx")
    assert "style={rightOffset ? {right: 20 + rightOffset} : undefined}" in cards


def test_the_panel_knows_the_clip_open_in_the_editor(tmp_path):
    body = """
    return [
      m.editorWhere(null),
      m.editorWhere(null, true),
      m.editorWhere({ name: 'Boss fight', kind: 'clip', clip: { id: 12, video_id: 'abc' }, layout: { kind: 'gaming' } }),
      m.editorWhere({ name: 'x'.repeat(200), kind: 'clip', clip: { id: 3, video_id: 'v' }, clip_gone: true }),
      m.editorWhere({ name: 'Whole stream', kind: 'video', video_id: 'v9' }),
      m.editorWhere({ name: 'holiday.mp4', kind: 'file' }),
      m.editorWhere({ id: 'a'.repeat(32), name: 'Lower third', kind: 'clip', clip: { id: 7, video_id: 'v' } }),
    ];
    """
    none, opening, gaming, gone, video, file, named = _node(tmp_path, "editorPlace", body)
    # The open project's id, which server/api.py hands to the animation tools (HF-L).
    assert named.endswith("; editor project " + "a" * 32) and "editor project" not in gaming
    assert "no clip is open" in none and "list of projects" in none
    assert "no clip is open yet" in opening
    assert gaming.startswith("the Editor page (Clips Kitty Editor), with clip 12 of video abc open")
    assert '("Boss fight")' in gaming and "gaming clip" in gaming
    assert "with clip 3 of video v open" in gone and "deleted from the Library" in gone
    assert '"' + "x" * 80 + '"' in gone and "x" * 81 not in gone
    assert "whole video v9" in video and "no single clip is open" in video
    assert "video file from this PC" in file and "no clip from the Library is open" in file
    page = _read("pages/Editor.tsx")
    assert "useAssistantPlace(editorWhere(null))" in page
    assert "useAssistantPlace(editorWhere(shownProject, !!store.shownId), () => void refreshShownProject())" in page
    app = _read("App.tsx")
    assert "editor: 'the Editor page (Clips Kitty Editor)'" in app
    assert "studio: 'the Clips page'" in app
