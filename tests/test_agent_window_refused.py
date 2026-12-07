"""fix-1205b, desktop T4: an animation asked in AI Chat while the editor has a
window open (its Save window, for a clip) is refused AT ONCE, before the
model picks anything or anything is made, and the window is named.

Before, the chat showed "Making the animation / Getting it ready" for about
15 s while the model chose its tools, then said "Close the editor's open
window first". Now /agent/chat asks the editor first (live.ready, the same
probe the add route uses), and the add route asks before it even looks the
effect up. The window keeps the name Export for a whole video or an own file.
"""

import pytest

from kitty_editor import live, registry
from server import agent

PID = "0123456789abcdef0123456789abcdef"
PLACE = f"the Editor page (Clips Kitty Editor), with clip 7 of video abc open; editor project {PID}"
SAVE = "Close the Save window in the editor first, then ask again."
EXPORT = "Close the Export window in the editor first, then ask again."


@pytest.fixture
def kind(monkeypatch):
    """The project's kind in its manifest (registry.load), set per test."""
    box = {"kind": "clip"}
    monkeypatch.setattr(registry, "load", lambda data_dir, project_id: {"kind": box["kind"], "project_dir": "D:/p"})
    return box


# ---- the sentence ------------------------------------------------------------------------------

def test_a_named_export_window_is_save_for_a_clip_and_export_otherwise(kind):
    named = live.Refused("sheet", detail="the export window is open")
    assert live.window_sentence(named, "D:/data", PID) == SAVE
    kind["kind"] = "video"
    assert live.window_sentence(named, "D:/data", PID) == EXPORT
    kind["kind"] = "file"
    assert live.window_sentence(named, "D:/data", PID) == EXPORT


def test_an_unnamed_window_names_save_and_still_counts_the_others(kind):
    # Today's editor says only "a sheet or dialog is open".
    said = live.window_sentence(live.Refused("sheet", detail="a sheet or dialog is open"), "D:/data", PID)
    assert said == "Close the Save window or any other open window in the editor first, then ask again."
    assert "—" not in said and "’" not in said


@pytest.mark.parametrize("code", ["export", "drag", "conflict", "busy"])
def test_every_other_refusal_keeps_its_own_words(kind, code):
    assert live.window_sentence(live.Refused(code), "D:/data", PID) == live.MESSAGES[code]


def test_the_editors_own_words_ride_along_on_the_refusal():
    bridge = live.Bridge()
    from test_editor_live_bridge import SHOWN, FakeMain

    bridge.poll({"shown": SHOWN, "live": True}, hold=0)
    answer = {"ok": False, "error": {"code": "sheet", "message": "a sheet or dialog is open"}}
    with FakeMain(bridge, SHOWN, lambda job: answer):
        with pytest.raises(live.Refused) as e:
            bridge.ready("p1", "D:/x/p")
    assert e.value.code == "sheet" and e.value.detail == "a sheet or dialog is open"
    assert str(e.value) == live.MESSAGES["sheet"]


class Bridge:
    def __init__(self, window="", shown=True, detail=""):
        self.window, self.is_shown, self.detail, self.calls = window, shown, detail, []

    def shown(self, project_id):
        return self.is_shown

    def ready(self, project_id, path, timeout=5.0):
        self.calls.append(("ready", project_id))
        if self.window:
            raise live.Refused(self.window, detail=self.detail)


def test_live_ready_names_the_window(kind):
    with pytest.raises(live.Refused) as e:
        live.ready(Bridge("sheet", detail="the export window is open"), "D:/data", PID)
    assert e.value.code == "sheet" and str(e.value) == SAVE
    with pytest.raises(live.Refused) as e:
        live.ready(Bridge("export"), "D:/data", PID)
    assert str(e.value) == live.MESSAGES["export"]


# ---- AI Chat's pieces --------------------------------------------------------------------------

def test_the_open_clip_and_its_project_come_from_the_place_line():
    assert agent.open_clip_project(PLACE, "add a lower third that says GG") == (7, PID)
    assert agent.open_clip_project(PLACE, "add snow to clip 7") == (7, PID)
    # Another clip named: not the open one, so not this editor's window.
    assert agent.open_clip_project(PLACE, "add snow to clip 12") is None
    # A whole video or the list of projects: no clip open.
    assert agent.open_clip_project(f"the Editor page (Clips Kitty Editor); editor project {PID}", "add snow") is None
    assert agent.open_clip_project("the Library page", "add snow") is None


def test_the_answer_reads_as_a_refusal_with_the_apps_own_line():
    out = agent.window_refused("add a lower third that says GG", 7, SAVE)
    assert out["reply"] == agent.NOTHING_CHANGED
    assert out["steps"] == [{"tool": "add_animation", "arguments": {"clip_id": 7},
                             "result": f"That was refused: {SAVE}"}]
    assert agent.animation_failure(out["steps"]) == {"tool": "add_animation", "reason": SAVE}
    assert not agent.changed_something(out["steps"]) and agent.refused_something(out["steps"])
    changed = agent.window_refused("make the rain heavier", 7, SAVE)
    assert changed["steps"][0]["tool"] == "change_animation"


# ---- the chat route, on the real app ------------------------------------------------------------

@pytest.fixture
def chat(tmp_path, monkeypatch, kind):
    from test_agent_box import FakeOllama

    pytest.importorskip("yaml")
    pytest.importorskip("numpy")
    pytest.importorskip("yt_dlp")
    import shutil
    import sys
    from pathlib import Path

    from fastapi.testclient import TestClient

    from llm.signin import catalog as signin
    from main import BUNDLED_CONFIG, load_config
    from server.api import create_app

    root = Path(__file__).resolve().parent.parent
    settings = tmp_path / "settings.yaml"
    shutil.copy(root / "config" / "settings.yaml", settings)
    config = load_config(BUNDLED_CONFIG)
    config["paths"]["data_dir"] = str(tmp_path / "data")
    config["llm"]["ollama_host"] = "http://127.0.0.1:1"
    app = create_app(config, settings)
    monkeypatch.setitem(sys.modules, "requests", FakeOllama({"gemma4:e4b": True}))
    monkeypatch.setattr(signin, "all_for", lambda data_dir: [])
    ran = []

    def fake_run(message, history, tools, call_tool, host, model, num_ctx=16384, context="", **kw):
        ran.append(message)
        return {"reply": "ok", "steps": [], "plan": None, "model": model}

    monkeypatch.setattr(agent, "run", fake_run)
    http = TestClient(app, base_url="http://127.0.0.1")

    def send(message, bridge, context=PLACE):
        app.state.live_bridge = bridge
        return http.post("/agent/chat", json={"message": message, "model": "ollama/gemma4:e4b",
                                              "context": context, "run": "r1"})

    return send, ran, app


def test_the_save_window_is_said_at_once_before_the_model_or_any_make(chat):
    send, ran, app = chat
    bridge = Bridge("sheet", detail="the export window is open")
    r = send("add a lower third that says GG", bridge)
    assert r.status_code == 200, r.text
    out = r.json()
    assert ran == [] and bridge.calls == [("ready", PID)]
    assert out["reply"] == agent.NOTHING_CHANGED
    assert out["animation_failed"] == {"tool": "add_animation", "reason": SAVE}
    # No "Getting it ready" line was ever started for it.
    runs = getattr(app.state, "animation_runs", None)
    assert runs is None or runs.runs == {}


def test_today_editor_still_names_the_save_window(chat):
    send, ran, _ = chat
    out = send("add rain over this whole clip", Bridge("sheet", detail="a sheet or dialog is open")).json()
    assert ran == [] and out["animation_failed"]["reason"].startswith("Close the Save window")


def test_an_export_running_or_a_drag_is_also_said_at_once(chat):
    send, ran, _ = chat
    out = send("add snow", Bridge("export")).json()
    assert ran == [] and out["animation_failed"]["reason"] == live.MESSAGES["export"]


def test_a_ready_editor_goes_to_the_model_as_before(chat):
    send, ran, _ = chat
    bridge = Bridge("")
    assert send("add a lower third that says GG", bridge).json()["reply"] == "ok"
    assert ran == ["add a lower third that says GG"] and bridge.calls == [("ready", PID)]


def test_not_shown_another_clip_or_not_an_animation_ask_is_never_probed(chat):
    send, ran, _ = chat
    hidden = Bridge("sheet", shown=False)
    assert send("add snow", hidden).json()["reply"] == "ok" and hidden.calls == []
    other = Bridge("sheet")
    assert send("add snow to clip 12", other).json()["reply"] == "ok" and other.calls == []
    asked = Bridge("sheet")
    assert send("how many clips do I have?", asked).json()["reply"] == "ok" and asked.calls == []
    assert len(ran) == 3


def test_a_probe_that_fails_never_stops_the_ask(chat):
    send, ran, _ = chat

    class Broken(Bridge):
        def ready(self, project_id, path, timeout=5.0):
            raise RuntimeError("bridge gone")

    assert send("add snow", Broken()).json()["reply"] == "ok" and ran == ["add snow"]
