"""KL black-box S3: AI Chat's animations on live edits
(kitty_editor/animations.py apply_live, server/animations_api.py _put_in).

While the editor shows the project, an animation added or removed with AI
Chat goes into its window as ONE kittyPatch (one Ctrl+Z takes it back),
without closing and reopening it; the layers it leaves are those the file
path (the editor closed) leaves. Not shown: "not_live" and the change stays
queued for today's path; refused: the change stays queued too. A clip that
is not open keeps today's path."""

import json

import pytest
import test_kitty_editor_animations as ha
from test_editor_live_layout import FakeBridge, FakeEditor

from kitty_editor import animations, live, registry

routes = ha.routes      # the HF-L route fixture, with the stand-in editor


@pytest.fixture(autouse=True)
def probed(monkeypatch):
    # The fake animation files are 4.0 s long, as the editor's fake import says.
    monkeypatch.setattr(registry, "probe_seconds", lambda path: 4.0)


def _layers(doc):
    return {tl["id"]: [(c[animations.KEY], c["start"], c["duration"], c["name"])
                       for c in tl["clips"] if c.get(animations.KEY)] for tl in doc["timelines"]}


def _lanes(doc):
    return {tl["id"]: len(tl["tracks"]) for tl in doc["timelines"]}


def _live_and_file(data, change):
    """The queued change put in live (onto a FakeEditor of the saved file)
    and through the file path from the same start."""
    pid = data.project_id
    saved = data.doc()
    animations.queue(data.data_dir, pid, change)
    pending = (animations.folder(data.data_dir, pid) / animations.PENDING).read_bytes()
    editor = FakeEditor(saved)
    out = animations.apply_live(data.data_dir, pid, bridge=FakeBridge(editor, pid))
    assert out["live"] is True and not animations.has_pending(data.data_dir, pid)
    assert data.doc() == saved                                    # the saved file waits for the editor
    live_doc = json.loads(json.dumps(editor.doc))
    (animations.folder(data.data_dir, pid) / animations.PENDING).write_bytes(pending)
    session = ha.FakeSession()
    session.counter = 950     # the editor never mints an id it already used
    animations.apply(data.data_dir, pid, exe="x", open_session=session)
    return editor, saved, out, live_doc, data.doc()


def test_an_add_goes_in_live_as_one_undo_step_on_every_tab(tmp_path):
    data = ha.two_tabs(tmp_path)
    data.animation()
    editor, saved, out, live_doc, file_doc = _live_and_file(data, {"add": ha.entry(duration=3.0)})
    assert out["added"] == 1 and len(editor.undos) == 1
    assert _layers(live_doc) == _layers(file_doc) and _lanes(live_doc) == _lanes(file_doc)
    editor.undo()
    assert editor.doc == saved                                    # one Ctrl+Z: as it was


def test_a_remove_a_replace_and_a_retime_go_in_live_as_the_file_path_makes_them(tmp_path):
    for change in ({"remove": "all"}, {"remove": {"files": ["anim-aaaaaaaaaaaa.mov"]}},
                   {"replace": {"file": "anim-aaaaaaaaaaaa.mov", "add": ha.entry(file="anim-cccccccccccc.mov")}},
                   {"retime": {"file": "anim-bbbbbbbbbbbb.mov", "start": 6.0, "duration": 9}}):
        data = ha._two_layers(tmp_path / str(len(list(tmp_path.iterdir()))), tabs=True)
        data.animation("anim-cccccccccccc.mov")
        editor, saved, _, live_doc, file_doc = _live_and_file(data, change)
        assert _layers(live_doc) == _layers(file_doc) and _lanes(live_doc) == _lanes(file_doc), change
        assert len(editor.undos) == 1
        editor.undo()
        assert editor.doc == saved, change


def test_not_shown_or_refused_keeps_the_change_queued(tmp_path):
    data = ha.Data(tmp_path)
    data.animation()
    pid = data.project_id
    animations.queue(data.data_dir, pid, {"add": ha.entry()})
    for bridge in (None, FakeBridge(None, pid), FakeBridge(FakeEditor({}), "another")):
        with pytest.raises(live.NotShown):
            animations.apply_live(data.data_dir, pid, bridge=bridge)
        assert animations.has_pending(data.data_dir, pid)
    editor = FakeEditor(data.doc())
    editor.refuse = ["export"]
    with pytest.raises(live.Refused):
        animations.apply_live(data.data_dir, pid, bridge=FakeBridge(editor, pid))
    assert animations.has_pending(data.data_dir, pid) and editor.undos == []


def test_the_route_puts_an_ask_on_the_shown_project_in_live_and_never_closes_the_editor(routes):
    pid = routes.data.project_id
    routes.data.animation("anim-new000000000.mov")
    editor = FakeEditor(routes.data.doc())
    routes.client.app.state.live_bridge = FakeBridge(editor, pid)
    answer = routes.client.post("/clips/7/animations", json={"block": "lt", "start": 1.0, "project_id": pid}).json()
    assert answer["applied"] == "applied" and routes.applied == []        # no close-apply-reopen
    assert [c[animations.KEY] for c in ha.layers_on(editor.doc, "tl1")] == ["anim-new000000000.mov"]
    assert [la["file"] for la in answer["layers"]] == ["anim-new000000000.mov"]
    assert routes.events[-1] == {"type": "editor_animations", "project_id": pid, "state": "applied"}
    editor.undo()
    assert ha.layers_on(editor.doc, "tl1") == []


def test_the_route_keeps_todays_path_for_a_project_not_shown(routes):
    pid = routes.data.project_id
    routes.data.animation("anim-new000000000.mov")
    routes.client.app.state.live_bridge = FakeBridge(FakeEditor(routes.data.doc()), "another")
    answer = routes.client.post("/clips/7/animations", json={"block": "lt", "start": 1.0, "project_id": pid}).json()
    assert answer["applied"] == "applied" and routes.applied == [pid]



def test_the_route_reports_a_refusal_and_takes_the_change_back(routes):
    """KL DESIGN section 4 step 2 (review:int-anim 1, the by-hand merge): a
    refused live put-in is the editor's plain reason, never a silent
    close-and-reopen, and the change never lands later on its own."""
    pid = routes.data.project_id
    routes.data.animation("anim-new000000000.mov")
    editor = FakeEditor(routes.data.doc())
    editor.refuse = ["export"]
    routes.client.app.state.live_bridge = FakeBridge(editor, pid)
    answer = routes.client.post("/clips/7/animations", json={"block": "lt", "start": 1.0, "project_id": pid})
    assert answer.status_code == 500 and answer.json()["detail"]["message"] == live.MESSAGES["export"]
    assert routes.applied == [] and editor.undos == []
    assert not animations.has_pending(routes.data.data_dir, pid)
