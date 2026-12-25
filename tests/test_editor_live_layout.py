"""Editor suite step KL: the Layout picker on live edits
(kitty_editor/relayout.py apply_live, kitty_editor/live.py edit).

A stand-in editor holds the project in memory and applies each kittyPatch as
the fork does (new: refs minted, puts by id replace, removes raw, one undo
step each). Checked:

- for each layout change already in the KG tests (gaming presets, Letterbox,
  Center, Auto from the source, Two boxes, and Auto as a base video), the
  live result is the file path's result (ids aside), and one undo gives the
  document back;
- not shown: "not_live" (the file path then, so the pending layout stays);
  a conflict re-plans; too many conflicts become a refusal, and every refusal
  drops the pending layout (the person is told to try again: it must not go
  in at the next open, black-box run 2 X2);
- the manifest's live block follows an undo (reconcile), and the old video
  is kept until the project closes (settle)."""

import copy
import json
import shutil
from pathlib import Path

import pytest
import test_kitty_editor_relayout as kg
from fakes.doc_editor import apply_patch, import_earlier, write_project

from kitty_editor import doc as docs
from kitty_editor import live, registry, relayout

made = kg.made          # the KG fixture: a gaming Split clip with captions


class FakeEditor:
    """The editor's window: a document (project.concat's own form, `raw`),
    its revision and its undo stack. Each kittyPatch goes in as the fork
    takes it (tests/fakes/doc_editor.py apply_patch: refs minted, all or
    nothing). `doc` is the document in 3.0's shape."""

    def __init__(self, document: dict):
        if docs.is_document(document) or not document:
            self.raw = copy.deepcopy(document)
        else:
            self.raw = import_earlier(document, keep_ids=True)
        self.rev = 0
        self.undos: list = []
        self.redos: list = []
        self.counter = 5000
        self.refuse: list = []          # codes to answer the next applies with

    @property
    def doc(self) -> dict:
        return docs.view(self.raw)

    def mint(self, prefix: str) -> str:
        self.counter += 1
        return f"{prefix}{self.counter}"

    def apply(self, patch: dict, rev: int) -> dict:
        if self.refuse:
            code = self.refuse.pop(0)
            if code == "conflict":
                self.rev += 1           # the person typed something meanwhile
            raise live.Refused(code, rev=self.rev)
        if rev != self.rev:
            raise live.Refused("conflict", rev=self.rev)
        assert patch["op"] == "kittyPatch"
        before = copy.deepcopy(self.raw)
        self.raw = apply_patch(self.raw, patch, self.mint)
        assert "new:" not in json.dumps(self.raw), "a ref was left unresolved"
        self.undos.append(before)
        self.redos.clear()
        self.rev += 1
        return {"rev_before": rev, "rev_after": self.rev}

    def undo(self):
        self.redos.append(copy.deepcopy(self.raw))
        self.raw = self.undos.pop()
        self.rev += 1

    def redo(self):
        self.undos.append(copy.deepcopy(self.raw))
        self.raw = self.redos.pop()
        self.rev += 1


class FakeBridge:
    """live.Bridge as live.edit uses it, straight onto a FakeEditor."""

    def __init__(self, editor: FakeEditor | None, project_id: str):
        self.editor, self.project_id = editor, project_id
        self.calls: list = []
        self.busy = False
        # What the editor's window is doing when asked before a make
        # (Bridge.ready, fix-1205): "" (ready), "export", "sheet" or "drag".
        self.window = ""

    def shown(self, project_id):
        return self.editor is not None and project_id == self.project_id

    def ready(self, project_id, path, timeout=5.0):
        self.calls.append("ready")
        if self.window:
            raise live.Refused(self.window)

    def read(self, project_id, path, document=True, timeout=5.0, wait=None):
        self.calls.append("read")
        if self.busy:
            raise live.Refused("busy")
        raw = copy.deepcopy(self.editor.raw)
        return live.Snapshot(document=docs.view(raw), raw=raw, rev=self.editor.rev)

    def apply(self, project_id, path, command, *, rev, timeout=15.0):
        self.calls.append("apply")
        got = self.editor.apply(command, rev)
        return live.Applied(rev_before=got["rev_before"], rev_after=got["rev_after"])


def _canon(document: dict) -> dict:
    """A document with its minted ids taken out: lanes by position, pieces by
    lane and time, files by path, links as groups."""
    paths = {m["id"]: m["path"].replace("\\", "/").casefold() for m in document["media"]}
    out = []
    for tl in document["timelines"]:
        lanes = {t["id"]: i for i, t in enumerate(tl["tracks"])}
        tracks = [{k: v for k, v in t.items() if k != "id"} for t in tl["tracks"]]
        groups: dict = {}
        for c in tl["clips"]:
            for key in ("kittyTimeLink", "kittyLookLink"):
                if key in c:
                    groups.setdefault((key, c[key]), []).append((lanes[c["trackId"]], round(c["start"], 6)))
        clips = []
        for c in tl["clips"]:
            body = {k: v for k, v in c.items() if k not in ("id", "trackId", "mediaId")}
            if body.get("masks"):       # a mask's id is the editor's own (minted)
                body["masks"] = [{k: v for k, v in m.items() if k != "id"} for m in body["masks"]]
            body["lane"] = lanes[c["trackId"]]
            body["file"] = paths.get(c.get("mediaId"), c.get("mediaId"))
            for key in ("kittyTimeLink", "kittyLookLink"):
                if key in c:
                    body[key] = sorted(groups[(key, c[key])])
            clips.append(body)
        clips.sort(key=lambda c: (c["lane"], c["start"]))
        out.append({"id": tl["id"], "tracks": tracks, "clips": clips})
    used = {c["file"] for tl in out for c in tl["clips"]}
    return {"timelines": out, "files": sorted(p for p in paths.values() if p in used)}


def _prepare(data, manifest, row, body):
    pytest.importorskip("numpy")  # prepare() reaches core.pipeline, which needs numpy
    relayout.prepare(data, manifest["id"], body, row=row, config=kg.CONFIG)


def _both(data, manifest, row, project_dir, body, *, undo=True):
    """The change made live (onto a FakeEditor of the saved file) and through
    the file; returns (live document, file document). The file path's result
    is left in place, as the next change's start."""
    pid = manifest["id"]
    _prepare(data, manifest, row, body)
    pending = (relayout.folder(data, pid) / relayout.PENDING).read_bytes()
    saved = (project_dir / "project.concat").read_bytes()
    kept = registry.load(data, pid)
    editor = FakeEditor(json.loads(saved))
    bridge = FakeBridge(editor, pid)
    out = relayout.apply_live(data, pid, bridge=bridge)
    assert out["live"] is True and not relayout.has_pending(data, pid)
    live_doc = copy.deepcopy(editor.doc)
    if undo:
        editor.undo()
        assert editor.raw == json.loads(saved)                     # one undo: as it was
    # The file path from the same start.
    registry.save(data, kept)
    (relayout.folder(data, pid) / relayout.PENDING).write_bytes(pending)
    relayout.apply(data, pid, exe="editor.exe", open_session=kg.FakeSession)
    return live_doc, kg._read(project_dir)


LAYOUTS = [{"gaming": {**kg.GAMING, "preset": p}} for p in
           ("circle_cam", "basecam", "half", "fullscreen", "blurred", "small_cam", "game_ui", "dual_cam", "split")]


def test_live_equals_the_file_for_gaming_layouts_letterbox_and_center(made):
    data, manifest, row, project_dir, _ = made
    for body in [*LAYOUTS, {"crop": "letterbox"}, {"crop": "center"}, {"gaming": kg.GAMING}]:
        live_doc, file_doc = _both(data, manifest, row, project_dir, body)
        assert _canon(live_doc) == _canon(file_doc), body


def test_live_equals_the_file_for_auto_two_boxes_and_a_base(made, monkeypatch):
    from kitty_editor import fastbase, reframe

    data, manifest, row, project_dir, bases = made
    clip = project_dir.parent / "clip.mp4"
    clip.write_bytes(b"the clip as the AI made it")
    rf_row = {**row, "path": str(clip), "render_opts": json.dumps({"crop": "track"})}
    monkeypatch.setattr(fastbase, "framing", lambda *a, **k: kg._rf_framing())
    monkeypatch.setattr(reframe, "_still", lambda *a: False)
    for body in ({"crop": "track"}, {"crop": "two_boxes"}, {"crop": "letterbox"}, {"gaming": kg.GAMING}):
        live_doc, file_doc = _both(data, manifest, rf_row, project_dir, body)
        assert _canon(live_doc) == _canon(file_doc), body
    # Auto made as a base video (its framing can't be read): a new file in the bin.
    monkeypatch.setattr(fastbase, "framing", lambda *a, **k: None)
    live_doc, file_doc = _both(data, manifest, {**row, "path": str(clip), "render_opts": json.dumps({})},
                               project_dir, {"crop": "track"})
    assert _canon(live_doc) == _canon(file_doc)


def test_not_shown_is_not_live_and_keeps_the_pending_layout(made):
    data, manifest, row, project_dir, _ = made
    _prepare(data, manifest, row, {"crop": "letterbox"})
    for bridge in (None, FakeBridge(None, manifest["id"]), FakeBridge(FakeEditor({}), "another")):
        with pytest.raises(live.NotShown):
            relayout.apply_live(data, manifest["id"], bridge=bridge)
    assert relayout.has_pending(data, manifest["id"])


def test_a_conflict_is_planned_again_and_too_many_become_a_refusal(made):
    data, manifest, row, project_dir, _ = made
    pid = manifest["id"]
    _prepare(data, manifest, row, {"crop": "letterbox"})
    editor = FakeEditor(kg._read(project_dir))
    bridge = FakeBridge(editor, pid)
    editor.refuse = ["conflict"] * live.TRIES
    with pytest.raises(live.Refused) as e:
        relayout.apply_live(data, pid, bridge=bridge)
    assert e.value.code == "conflict" and bridge.calls == ["read", "apply"] * live.TRIES
    assert not relayout.has_pending(data, pid) and editor.undos == []
    # The person picks it again: made again, and in on the second try.
    _prepare(data, manifest, row, {"crop": "letterbox"})
    editor.refuse = ["conflict"]
    bridge.calls.clear()
    assert relayout.apply_live(data, pid, bridge=bridge)["live"] is True
    assert bridge.calls == ["read", "apply", "read", "apply"] and len(editor.undos) == 1
    for code in ("export", "sheet", "drag"):
        _prepare(data, manifest, row, {"crop": "center"})
        editor.refuse = [code]
        with pytest.raises(live.Refused) as e:
            relayout.apply_live(data, pid, bridge=bridge)
        assert e.value.code == code and str(e.value) == live.MESSAGES[code]
        assert not relayout.has_pending(data, pid)


def test_a_refused_layout_never_goes_in_at_the_next_open(made):
    """Black-box run 2 X2: Two boxes refused during an export ("Try again when
    it finishes"), never tried again, was in the project at its next open.
    Refused live, the layout made is dropped; the next open's file path
    (relayout.apply, as _pending_in runs it) then has nothing to put in."""
    data, manifest, row, project_dir, _ = made
    pid = manifest["id"]
    saved = (project_dir / "project.concat").read_bytes()
    kept = registry.load(data, pid)
    for code in ("export", "sheet"):
        _prepare(data, manifest, row, {"crop": "letterbox"})
        editor = FakeEditor(json.loads(saved))
        editor.refuse = [code]
        with pytest.raises(live.Refused):
            relayout.apply_live(data, pid, bridge=FakeBridge(editor, pid))
        assert editor.undos == []
    assert relayout.apply(data, pid, exe="editor.exe", open_session=kg.FakeSession) == {}
    assert (project_dir / "project.concat").read_bytes() == saved
    assert registry.load(data, pid).get("layout") == kept.get("layout")
    # Dropped by the app (the close-and-reopen route given up): the same.
    _prepare(data, manifest, row, {"crop": "center"})
    relayout.drop(data, pid)
    assert not relayout.has_pending(data, pid)
    assert relayout.apply(data, pid, exe="editor.exe", open_session=kg.FakeSession) == {}


def test_the_live_block_follows_undo_and_the_old_video_waits_for_the_close(made, monkeypatch):
    from kitty_editor import fastbase

    data, manifest, row, project_dir, bases = made
    pid = manifest["id"]
    clip = project_dir.parent / "clip.mp4"
    clip.write_bytes(b"x")
    monkeypatch.setattr(fastbase, "framing", lambda *a, **k: None)
    editor = FakeEditor(kg._read(project_dir))
    bridge = FakeBridge(editor, pid)
    # Auto as a base video (in the project's media folder), then back to a gaming layout.
    _prepare(data, manifest, {**row, "path": str(clip), "render_opts": json.dumps({})}, {"crop": "track"})
    relayout.apply_live(data, pid, bridge=bridge)
    base = Path(registry.load(data, pid)["video_file"])
    assert registry.load(data, pid)["clock"] == "base" and base.is_file()
    _prepare(data, manifest, row, {"gaming": kg.GAMING})
    out = relayout.apply_live(data, pid, bridge=bridge)
    assert registry.same_path(out["old_video"], base)
    m = registry.load(data, pid)
    assert m["clock"] == "source" and len(m["live"]["applied"]) == 2
    assert base.is_file()                                       # kept: an undo still plays it

    def saved(doc):
        write_project(project_dir, doc)

    def drop(manifest_, kept):
        Path(manifest_["video_file"]).unlink(missing_ok=True)

    # Ctrl+Z in the editor, autosaved: the manifest reads as Auto again.
    editor.undo()
    saved(editor.doc)
    m = registry.load(data, pid)
    assert live.reconcile(m, editor.doc)["clock"] == "base"
    # Ctrl+Y: back to the gaming layout.
    editor.redo()
    saved(editor.doc)
    assert live.reconcile(registry.load(data, pid), editor.doc) is None
    # The project leaves the editor: the base video no piece plays goes, out of the bin too.
    live.settle(data, pid, drop, exe="editor.exe", open_session=kg.FakeSession)
    m = registry.load(data, pid)
    assert "live" not in m and m["clock"] == "source" and not base.is_file()
    assert not any(registry.same_path(x["path"], base) for x in kg._read(project_dir)["media"])


def test_settle_after_an_undo_keeps_what_the_saved_file_plays(made, monkeypatch):
    from kitty_editor import fastbase

    data, manifest, row, project_dir, bases = made
    pid = manifest["id"]
    clip = project_dir.parent / "clip.mp4"
    clip.write_bytes(b"x")
    monkeypatch.setattr(fastbase, "framing", lambda *a, **k: None)
    editor = FakeEditor(kg._read(project_dir))
    bridge = FakeBridge(editor, pid)
    _prepare(data, manifest, {**row, "path": str(clip), "render_opts": json.dumps({})}, {"crop": "track"})
    relayout.apply_live(data, pid, bridge=bridge)
    base = Path(registry.load(data, pid)["video_file"])
    _prepare(data, manifest, row, {"gaming": kg.GAMING})
    relayout.apply_live(data, pid, bridge=bridge)
    editor.undo()                       # back on Auto's base video, then the project closes
    write_project(project_dir, editor.doc)
    dropped = []
    live.settle(data, pid, lambda m_, kept: dropped.append(m_["video_file"]))
    m = registry.load(data, pid)
    assert m["clock"] == "base" and registry.same_path(m["video_file"], base) and base.is_file()
    assert not any(registry.same_path(d, base) for d in dropped)


def test_settle_waits_while_the_editor_holds_the_file(made):
    data, manifest, row, project_dir, _ = made
    pid = manifest["id"]
    editor = FakeEditor(kg._read(project_dir))
    _prepare(data, manifest, row, {"crop": "letterbox"})
    relayout.apply_live(data, pid, bridge=FakeBridge(editor, pid))
    (project_dir / "concat.lock").write_text("x")
    live.settle(data, pid, lambda *a: pytest.fail("nothing is dropped while held"))
    assert registry.load(data, pid)["live"]["applied"]
    (project_dir / "concat.lock").unlink()
    shutil.rmtree(relayout.folder(data, pid), ignore_errors=True)


def test_an_undo_between_two_gaming_layouts_on_the_same_lanes_is_read_back(made):
    # Split and Circle cam have the same lanes and play the same file: only
    # how the pieces sit tells them apart (found by the headless check).
    data, manifest, row, project_dir, _ = made
    pid = manifest["id"]
    editor = FakeEditor(kg._read(project_dir))
    bridge = FakeBridge(editor, pid)
    _prepare(data, manifest, row, {"gaming": {**kg.GAMING, "preset": "circle_cam"}})
    relayout.apply_live(data, pid, bridge=bridge)
    m = registry.load(data, pid)
    assert m["layout"]["gaming"]["preset"] == "circle_cam"
    assert live.fingerprint(editor.doc) != m["live"]["applied"][-1]["before"]["fingerprint"]
    editor.undo()
    undone = live.reconcile(m, editor.doc)
    assert undone is not None and undone["layout"] == manifest.get("layout")
    editor.redo()
    assert live.reconcile(m, editor.doc) is None


def test_right_after_a_live_change_the_project_reads_the_new_layout_not_the_saved_file(made):
    # The headless check (fix:kl): the saved project.concat keeps the old layout
    # until the editor autosaves, so reconciling against it right after a
    # live change said the layout just left. While shown, the window is read.
    data, manifest, row, project_dir, _ = made
    pid = manifest["id"]
    editor = FakeEditor(kg._read(project_dir))
    bridge = FakeBridge(editor, pid)
    _prepare(data, manifest, row, {"gaming": {**kg.GAMING, "preset": "circle_cam"}})
    relayout.apply_live(data, pid, bridge=bridge)
    m = registry.load(data, pid)
    stale = live.reconcile(m, kg._read(project_dir))        # the file, not saved yet
    assert stale is not None and stale["layout"] == manifest.get("layout")
    assert live.current(bridge, data, pid, m) is None       # the window: the new layout stands
    # Ctrl+Z in the editor, not saved yet: read from the window too.
    editor.undo()
    undone = live.current(bridge, data, pid, m)
    assert undone is not None and undone["layout"] == manifest.get("layout")
    editor.redo()
    # A change of it going in meanwhile: nothing overrides the manifest.
    bridge.busy = True
    assert live.current(bridge, data, pid, m) is None
    bridge.busy = False
    # Not shown any more: the saved file decides, as before.
    bridge.editor = None
    assert live.current(bridge, data, pid, m) == stale


def test_a_read_that_may_not_wait_is_refused_as_busy_while_another_holds_the_project():
    bridge = live.Bridge()
    held = bridge._lock("p1")
    held.acquire()
    try:
        with pytest.raises(live.Refused) as e:
            bridge.read("p1", "x", wait=0.05)
        assert e.value.code == "busy"
    finally:
        held.release()
