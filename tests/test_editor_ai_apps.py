"""Editor suite step K6: Settings > AI > "Connect AI apps"
(server/ai_apps_api.py) and main's side of the switch (ui/src/main).

- the switch is off by default; PUT turns it on and the bridge hears it;
- the setup lines come from the real install (frozen or a source checkout),
  paste as valid JSON (Claude Desktop) and TOML (Codex), and quote paths;
- no editor installed: only Clips Kitty's own lines;
- main tells the editor only from the poll, turns it off before closing,
  and gives it only the project's folder and the clips folder."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import tomllib

from kitty_editor import live

# The routes module needs FastAPI (CI's light install has none).
pytest.importorskip("fastapi")
from server import ai_apps_api

ROOT = Path(__file__).resolve().parent.parent
MAIN = ROOT / "ui" / "src" / "main"
API = r"C:\Users\me\AppData\Local\Programs\Clips Kitty\resources\backend\api.exe"
EDITOR = r"C:\Users\me\AppData\Local\Programs\Clips Kitty\resources\editor\clips-kitty-editor.exe"


def test_lines_for_an_install_paste_as_valid_json_and_toml():
    found = ai_apps_api.servers(frozen=True, executable=API, editor=EDITOR)
    text = ai_apps_api.lines(found)
    assert text["editor"] is True
    assert text["claude_code"].splitlines() == [
        f'claude mcp add --scope user clips-kitty -- "{API}" mcp',
        f'claude mcp add --scope user clips-kitty-editor -- "{EDITOR}" --mcp window']
    desktop = json.loads(text["claude_desktop"])["mcpServers"]
    assert desktop["clips-kitty"] == {"command": API, "args": ["mcp"]}
    assert desktop["clips-kitty-editor"] == {"command": EDITOR, "args": ["--mcp", "window"]}
    codex = tomllib.loads(text["codex"])["mcp_servers"]
    assert codex["clips-kitty"] == {"command": API, "args": ["mcp"]}
    assert codex["clips-kitty-editor"] == {"command": EDITOR, "args": ["--mcp", "window"]}
    assert text["other"].splitlines() == [f'"{API}" mcp', f'"{EDITOR}" --mcp window']


def test_a_source_checkout_shows_its_own_python_and_main_py_and_another_port():
    found = ai_apps_api.servers(frozen=False, executable=r"C:\Python311\python.exe", editor="",
                                repo=Path(r"C:\src\clips studio"), port=8820)
    text = ai_apps_api.lines(found)
    assert text["editor"] is False and "clips-kitty-editor" not in text["codex"]
    assert text["claude_code"] == ('claude mcp add --scope user --env CLIPS_STUDIO_API=http://127.0.0.1:8820 '
                                   r'clips-kitty -- "C:\Python311\python.exe" "C:\src\clips studio\main.py" mcp')
    entry = tomllib.loads(text["codex"])["mcp_servers"]["clips-kitty"]
    assert entry["env"] == {"CLIPS_STUDIO_API": "http://127.0.0.1:8820"}
    assert json.loads(text["claude_desktop"])["mcpServers"]["clips-kitty"]["args"][0].endswith("main.py")
    with pytest.raises(ValueError):
        ai_apps_api.servers(frozen=True, executable='C:\\a"b\\api.exe', editor="")


def test_toml_strings_escape_what_toml_needs():
    for value in ("C:\\a b\\c.exe", 'say "hi"', "tab\there"):
        assert tomllib.loads(f"x = {ai_apps_api.toml_string(value)}")["x"] == value


def test_the_state_follows_what_main_reported():
    assert ai_apps_api.state(None, False) == {"on": False, "serving": False, "reason": "off"}
    bridge = live.Bridge()
    bridge.set_ai_apps(True)
    assert ai_apps_api.state(bridge, True)["reason"] == "no_project"
    shown = {"project_id": "a" * 32, "path": "D:/p", "ready": True}
    bridge.poll({"shown": shown, "live": True, "ai_apps": True, "outside": {"on": True, "reason": "serving"}}, hold=0)
    assert ai_apps_api.state(bridge, True) == {"on": True, "serving": True, "reason": "serving"}
    for reason in ("taken", "old_editor", "failed"):
        bridge.poll({"shown": shown, "live": True, "ai_apps": True, "outside": {"on": False, "reason": reason}},
                    hold=0)
        assert ai_apps_api.state(bridge, True) == {"on": True, "serving": False, "reason": reason}
    # On Settings (where the card is) the Editor page is hidden, but its
    # project is still open and served: the card says so (black-box S6).
    bridge.poll({"shown": None, "live": True, "ai_apps": True, "outside": {"on": True, "reason": "serving"}}, hold=0)
    assert ai_apps_api.state(bridge, True) == {"on": True, "serving": True, "reason": "serving"}
    bridge.poll({"shown": None, "live": True, "ai_apps": True, "outside": {"on": False, "reason": "no_project"}},
                hold=0)
    assert ai_apps_api.state(bridge, True) == {"on": True, "serving": False, "reason": "no_project"}


def test_the_routes_default_off_need_the_session_and_reach_the_bridge(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from plugins import session

    flags: dict = {}

    class DB:
        def get_flag(self, key, default=""):
            return flags.get(key, default)

        def set_flag(self, key, value):
            flags[key] = value

        def close(self):
            pass

    monkeypatch.setattr(session, "matches", lambda secret, given: given == secret)
    monkeypatch.setattr("core.binaries.editor_exe", lambda: EDITOR)
    bridge = live.Bridge()
    app = FastAPI()
    ai_apps_api.install(app, db=DB, session_secret="s" * 64, data_dir=tmp_path, bridge=bridge)
    client = TestClient(app, base_url="http://127.0.0.1:8765")
    head = {"X-Clips-Kitty-Session": "s" * 64}
    assert client.get("/editor/ai-apps").status_code == 403
    got = client.get("/editor/ai-apps", headers=head).json()
    assert got["on"] is False and got["reason"] == "off" and "clips-kitty-editor" in got["lines"]["codex"]
    assert "CLIPS_STUDIO_API" not in got["lines"]["claude_code"]
    assert bridge.outside()["ai_apps"] is False
    assert client.put("/editor/ai-apps", json={"on": True}, headers=head).json()["on"] is True
    assert flags[ai_apps_api.FLAG] == "1" and bridge.outside()["ai_apps"] is True
    assert client.put("/editor/ai-apps", json={"on": False}, headers=head).json()["reason"] == "off"
    assert bridge.outside()["ai_apps"] is False
    assert client.put("/editor/ai-apps", json={"on": True, "x": 1}, headers=head).status_code == 422


# ---- main (static, like KL's UI tests) ---------------------------------------------------------------------

def _src(name: str) -> str:
    return (MAIN / name).read_text(encoding="utf-8")


def test_main_tells_the_editor_from_the_poll_only_and_off_before_closing():
    live_ts, editor_ts = _src("editorLive.ts"), _src("editor.ts")
    assert live_ts.count("'host.set_outside'") == 1                 # only in tellOutside
    assert "aiApps = answer.ai_apps === true" in live_ts
    assert re.search(r"host\.set_outside', \{ on: false \}[^\n]*\n\s*if \(target\.ready\) await rpc\(target, "
                     r"'host\.close'", editor_ts)
    assert "dropOutsideListing(process.env.APPDATA" in editor_ts
    assert "'host.live_undo'" in live_ts


def test_main_keeps_polling_with_nothing_shown_so_the_switch_going_off_reaches_the_editor():
    """Switch on with a project open, back to the project list, switch off:
    the loop must still poll (no hold) and tell the editor off."""
    live_ts = _src("editorLive.ts")
    loop = live_ts[live_ts.index("while (!stopped) {"):]
    loop = loop[:loop.index("\n  })()")]
    assert "continue" not in loop.split("'/editor/live/bridge/poll'")[0]   # nothing skips the poll
    assert "hold: shown ? HOLD_S : 0" in loop
    assert "if (view && view.ready) await tellOutside(view)" in loop
    assert "if (!shown && !stopped) await sleep(RETRY_MS)" in loop


def test_outside_roots_are_the_project_and_the_clips_folder_only():
    live_ts = _src("editorLive.ts")
    body = live_ts[live_ts.index("export function outsideRoots"):]
    body = body[:body.index("\n}\n")]
    assert "win32.join(roots[1], 'clips')" in body and "roots[0]" in body


def test_the_words_beside_the_switch_can_be_clicked():
    card = (ROOT / "ui" / "src" / "renderer" / "src" / "components" / "ConnectAppsCard.tsx").read_text(encoding="utf-8")
    switch = card.index('role="switch"')
    around = card[card.rindex("<label", 0, switch):card.index("</label>", switch)]
    assert "</label>" not in around and ">{t('Let AI apps edit the open project')}</span>" in around
