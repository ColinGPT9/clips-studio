"""fix-1205: the editor's window is asked BEFORE an animation is made.

On Dec 5 AI Chat spent about a minute making an animation while the editor's
Export window was open, and only then heard "close the open window first".
Now an add (and a change that makes the animation again) asks the editor
first, with an empty kittyPatch made for a revision it can't be at: the
editor checks its window (an export, a sheet, a drag) before the revision,
so the answer is the window's refusal or a conflict, and nothing is applied
(fork kitty_live.rs). A refusal is a 409 with the editor's plain sentence,
and nothing is made."""

import json

import pytest
import test_kitty_editor_animations as ha
from test_editor_live_bridge import SHOWN, FakeMain
from test_editor_live_layout import FakeBridge, FakeEditor

from kitty_editor import animations, live, registry

routes = ha.routes


@pytest.fixture(autouse=True)
def probed(monkeypatch):
    monkeypatch.setattr(registry, "probe_seconds", lambda path: 4.0)


# ---- the bridge ---------------------------------------------------------------------------------

def _bridge_answering(code):
    bridge = live.Bridge()
    bridge.poll({"shown": SHOWN, "live": True}, hold=0)

    def answer(job):
        if code is None:
            return None
        if code == "ok":
            return {"ok": True, "result": {"rev_before": 4, "rev_after": 5}}
        return {"ok": False, "error": {"code": code, "message": code, **({"rev": 4} if code == "conflict" else {})}}

    return bridge, answer


@pytest.mark.parametrize("code", ["export", "sheet", "drag"])
def test_a_window_refusal_is_raised_with_its_plain_sentence(code):
    bridge, answer = _bridge_answering(code)
    with FakeMain(bridge, SHOWN, answer) as main:
        with pytest.raises(live.Refused) as e:
            bridge.ready("p1", "D:/x/p")
    assert e.value.code == code and str(e.value) == live.MESSAGES[code]
    job = main.seen[-1]
    # The probe: an empty kittyPatch for a revision the editor never reaches.
    assert job["method"] == "host.live_apply" and job["command"] == live.PROBE and job["rev"] == live.PROBE_REV
    assert job["command"] == {"op": "kittyPatch", "media": [], "timelines": []}


@pytest.mark.parametrize("code", ["conflict", "busy", "not_allowed", "failed", "not_shown"])
def test_a_conflict_or_anything_else_means_go_on(code):
    bridge, answer = _bridge_answering(code)
    with FakeMain(bridge, SHOWN, answer):
        assert bridge.ready("p1", "D:/x/p") is None


def test_a_probe_that_times_out_is_not_a_change_to_look_into():
    bridge, answer = _bridge_answering(None)
    with FakeMain(bridge, SHOWN, answer) as main:
        assert bridge.ready("p1", "D:/x/p", timeout=0.5) is None
        # The next real apply goes straight out: no read of "a change that timed out".
        bridge_answer = {"ok": True, "result": {"rev_before": 4, "rev_after": 5}}
        main.answer = lambda job: bridge_answer
        done = bridge.apply("p1", "D:/x/p", {"op": "addTextClip"}, rev=4)
    assert done.rev_after == 5
    assert [j["method"] for j in main.seen] == ["host.live_apply", "host.live_apply"]


def test_not_shown_asks_nothing():
    bridge = live.Bridge()
    live.ready(bridge, "D:/nowhere", "p1")         # never polled: not shown, no job
    live.ready(None, "D:/nowhere", "p1")
    assert bridge.status()["seen"] is False


def test_the_main_process_lets_the_probe_through():
    """ui/src/main/editorLive.ts checks each job again: the probe must pass
    its allow-list (kittyPatch) and its number check on rev, and name no file."""
    from pathlib import Path

    source = (Path(__file__).resolve().parent.parent / "ui" / "src" / "main" / "editorLive.ts").read_text(
        encoding="utf-8")
    assert "'kittyPatch'" in source and "typeof job.rev !== 'number'" in source
    assert live.PROBE_REV <= 2 ** 53 - 1
    assert "path" not in json.dumps(live.PROBE) and "$probe" not in json.dumps(live.PROBE)


# ---- the routes -----------------------------------------------------------------------------

@pytest.mark.parametrize("window", ["sheet", "export", "drag"])
def test_an_add_is_refused_before_anything_is_made(routes, window):
    pid = routes.data.project_id
    routes.data.animation("anim-new000000000.mov")
    editor = FakeEditor(routes.data.doc())
    bridge = FakeBridge(editor, pid)
    bridge.window = window
    routes.client.app.state.live_bridge = bridge
    answer = routes.client.post("/clips/7/animations", json={"block": "lt", "start": 1.0, "project_id": pid})
    assert answer.status_code == 409
    # An open window is named: Save, for a clip project (fix-1205b T4).
    said = live.WINDOW_ANY.format(name="Save") if window == "sheet" else live.MESSAGES[window]
    assert answer.json()["detail"] == {"message": said, "reason": f"editor_{window}"}
    assert routes.made == [] and editor.undos == [] and bridge.calls == ["ready"]
    assert not animations.has_pending(routes.data.data_dir, pid)


def test_an_add_is_refused_before_the_effect_is_even_looked_up(routes, monkeypatch):
    """fix-1205b T4: the editor is asked first, before the effect's lookup
    (which may fetch the catalog) and before anything is made."""
    from video import hyperframes as hf

    looked = []
    monkeypatch.setattr(hf, "find_effect", lambda *a, **k: looked.append(a) or None)
    pid = routes.data.project_id
    bridge = FakeBridge(FakeEditor(routes.data.doc()), pid)
    bridge.window = "sheet"
    routes.client.app.state.live_bridge = bridge
    answer = routes.client.post("/clips/7/animations", json={"effect": "snow", "start": 1.0, "project_id": pid})
    assert answer.status_code == 409 and looked == [] and routes.made == []


def test_a_ready_editor_takes_the_add_as_before(routes):
    pid = routes.data.project_id
    routes.data.animation("anim-new000000000.mov")
    editor = FakeEditor(routes.data.doc())
    bridge = FakeBridge(editor, pid)
    routes.client.app.state.live_bridge = bridge
    answer = routes.client.post("/clips/7/animations", json={"block": "lt", "start": 1.0, "project_id": pid}).json()
    assert answer["applied"] == "applied" and len(routes.made) == 1
    assert bridge.calls[0] == "ready" and "apply" in bridge.calls


def test_a_project_not_shown_is_never_asked(routes):
    pid = routes.data.project_id
    routes.data.animation("anim-new000000000.mov")
    bridge = FakeBridge(FakeEditor(routes.data.doc()), "another")
    bridge.window = "sheet"
    routes.client.app.state.live_bridge = bridge
    answer = routes.client.post("/clips/7/animations", json={"block": "lt", "start": 1.0, "project_id": pid}).json()
    assert answer["applied"] == "applied" and "ready" not in bridge.calls


def test_the_mcp_tool_says_it_as_a_refusal(monkeypatch):
    """server/mcp.py _add_animation turns the engine's 409 into "That was
    refused: <the editor's sentence>", which AI Chat's line then shows."""
    import io
    import urllib.error

    from server import agent, mcp

    def refuse(method, path, body=None, timeout=None):
        detail = {"detail": {"message": live.MESSAGES["sheet"], "reason": "editor_sheet"}}
        raise urllib.error.HTTPError(path, 409, "Conflict", {}, io.BytesIO(json.dumps(detail).encode()))

    monkeypatch.setattr(mcp, "_request", refuse)
    text = mcp._add_animation({"clip_id": 7, "effect": "snow"})
    assert text == f"That was refused: {live.MESSAGES['sheet']}"
    assert agent.animation_failure([{"tool": "add_animation", "result": text}]) == {
        "tool": "add_animation", "reason": live.MESSAGES["sheet"]}
