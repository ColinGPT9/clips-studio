"""Animations by hand (Wave 2): the engine side of the editor's Library >
Animations page, and the GG pop.

His words: "we need a way to see effects manually which we planned"
(2026-11-30) and "like hyperframes but an option that works in a gameplay like
it saying gg after killing someone in GTA" (2026-11-27).

- the GG pop is an in-app template (no GSAP, no outside script), a card with
  its own length, first in the "Clips Kitty" group, found by "gg";
- the page's catalog (all=1): every template and block in its group, no
  components; the tools' listing is as before;
- previews come only from the catalog's own files (https, static.heygen.ai,
  at most 25 MB), cut into 12 pictures, kept in the data folder;
- a layer's record says what made it (hyperframes, template_rev, by);
- while the editor shows the project, a change goes in as ONE kittyPatch
  (one undo step, KL's live path); the same layers as the file path.
"""
import json
import re
import subprocess
import typing
from pathlib import Path

import pytest
from fakes.doc_editor import view_of, write_project
from test_editor_live_layout import FakeBridge, FakeEditor
from test_kitty_editor_animations import Data, FakeSession, entry, layers_on, on_tab, two_tabs

from kitty_editor import animations, live, registry
from video import hyperframes as hf

ROOT = Path(__file__).resolve().parent.parent
GG = ROOT / "video" / "hf_templates" / "gg-pop.html"


# ---- the GG pop -----------------------------------------------------------------------------------


def test_the_gg_pop_is_a_card_listed_first_with_typed_variables():
    items = hf.templates()
    gg = items[0]
    assert gg["name"] == "gg-pop" and gg["title"] == "GG pop" and gg["group"] == "Clips Kitty"
    assert gg["full_frame"] is False and gg["default_length"] == 1.6 and gg["duration"] == 1.6
    variables = {v["id"]: v for v in gg["variables"]}
    assert variables["text"]["type"] == "string" and variables["text"]["default"] == "GG"
    assert {variables[k]["type"] for k in ("fill", "outline", "glow")} == {"color"}
    assert [o["value"] for o in variables["size"]["options"]] == ["small", "medium", "large"]
    assert [o["value"] for o in variables["place"]["options"]] == ["upper", "center", "lower"]
    assert gg["text"] == ["text"]
    # The others keep their whole-clip length.
    rest = {i["name"]: i for i in items[1:]}
    assert rest["rain"]["full_frame"] is True and rest["rain"]["default_length"] == "whole"


def test_the_gg_pop_loads_nothing_and_uses_no_gsap():
    html = GG.read_text(encoding="utf-8")
    assert "<script src" not in html and "gsap" not in html.lower().replace("no gsap", "")
    assert ".animate(" in html and "fill: \"both\"" in html and ".pause()" in html
    assert "Math.random" not in html
    assert "\u2014" not in html


def test_gg_finds_the_gg_pop_first():
    for ask in ("say gg after the kill", "GG WP", "ggs"):
        assert hf.search(ask, hf.templates())[0]["name"] == "gg-pop", ask


def test_a_short_layer_for_the_gg_pop_is_its_own_length():
    pytest.importorskip("fastapi")
    from server.animations_api import length_for

    gg = hf.templates()[0]
    assert length_for(gg, "effect", 20.0, 5.0, None, None) == (1.6, False)
    assert length_for(gg, "effect", 6.0, 5.0, None, None) == (1.0, False)     # never past the end


def test_its_poster_and_preview_strip_ship_with_the_app():
    assert GG.with_suffix(".png").is_file()
    assert len(sorted((GG.parent / "gg-pop").glob("frame-*.png"))) == 12


# ---- groups, the page's catalog, catalog notes -------------------------------------------------------


def _block(name, tags, addable=True, text=(), over=False, preview=None):
    return {"name": name, "kind": "block", "title": name.title(), "tags": list(tags), "addable": addable,
            "reason": "" if addable else "a background that would hide the clip", "text": list(text),
            "over_footage": over, "duration": 3, "default_length": 3, "preview": preview}


def test_each_item_gets_its_page_group():
    assert hf.page_group(hf.templates()[0]) == "Clips Kitty"
    assert hf.page_group(_block("snow", ["weather"], over=True)) == "Over the video"
    assert hf.page_group(_block("card", ["title"], text=["title"])) == "Text and cards"
    assert hf.page_group(_block("orbit", ["3d"])) == "Other blocks"
    assert hf.page_group(_block("plasma", ["background"], addable=False, over=True)) == "Can't be added"


def test_the_page_catalog_is_in_group_order_without_components():
    items = [_block("plasma", ["background"], addable=False), _block("orbit", ["3d"]),
             {"name": "grain", "kind": "component", "addable": False}, *hf.templates(),
             _block("card", ["title"], text=["title"], preview={"poster": "https://static.heygen.ai/p.jpg"}),
             _block("snow", ["weather"], over=True)]
    got = hf.page_catalog(items)
    assert [i["name"] for i in got] == ["gg-pop", "lens-rain", "rain", "snow", "card", "orbit", "plasma"]
    card = next(i for i in got if i["name"] == "card")
    assert card["has_preview"] is True and card["poster"] == "https://static.heygen.ai/p.jpg"
    assert got[0]["has_preview"] is True and got[0]["poster"] == ""
    assert set(got[0]) == {"name", "kind", "group", "title", "description", "tags", "duration", "default_length",
                           "addable", "reason", "text", "has_preview", "poster"}
    assert len(json.dumps(got)) < 4000


def test_a_block_the_notes_measured_as_covering_is_not_addable(monkeypatch):
    monkeypatch.setattr(hf, "catalog_notes", lambda: {"orbit": {"covers": True, "share": 0.99},
                                                      "card": {"covers": False, "share": 0.2}})
    orbit = hf._item({"name": "orbit", "tags": ["3d-motion-graphics"]}, "block", {})
    card = hf._item({"name": "card", "tags": ["showcase"]}, "block", {})
    new = hf._item({"name": "brand-new", "tags": ["showcase"]}, "block", {})
    assert orbit["addable"] is False and orbit["reason"] == hf.COVERS
    assert card["addable"] is True and new["addable"] is True       # not in the notes: as today


# ---- previews -------------------------------------------------------------------------------------




def _mp4(dest: Path) -> None:
    from core.binaries import ffmpeg

    subprocess.run([ffmpeg(), "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=10:duration=1",
                    "-pix_fmt", "yuv420p", str(dest)], check=True, capture_output=True, timeout=120)


@pytest.fixture
def registry_with_preview(monkeypatch):
    previews = {"snow": {"preview": {"poster": "https://static.heygen.ai/snow.jpg",
                                     "video": "https://static.heygen.ai/snow.mp4"}},
                "plain": {"preview": {"poster": "http://static.heygen.ai/a.jpg",
                                      "video": "https://evil.example.com/a.mp4"}},
                "none": {}}
    monkeypatch.setattr(hf, "registry_item", lambda name, root=None: previews.get(name, {}))


def test_a_blocks_preview_is_fetched_once_and_cut_into_twelve_pictures(tmp_path, registry_with_preview):
    pytest.importorskip("numpy")    # stands for the full install: FFmpeg is there
    got = []

    def fetch(url, dest):
        got.append(url)
        if url.endswith(".mp4"):
            _mp4(dest)
        else:
            dest.write_bytes(b"\xff\xd8poster")

    first = hf.preview_files("snow", tmp_path, download=fetch)
    folder = tmp_path / "animations" / "previews" / "snow"
    assert first["poster"] == str(folder / "poster.jpg") and len(first["frames"]) == 12
    assert all(Path(f).parent == folder for f in first["frames"])
    assert got == ["https://static.heygen.ai/snow.jpg", "https://static.heygen.ai/snow.mp4"]
    again = hf.preview_files("snow", tmp_path, download=fetch)
    assert again == first and len(got) == 2                     # never fetched again


def test_only_https_on_their_preview_host_and_nothing_else(tmp_path, registry_with_preview):
    def never(url, dest):
        raise AssertionError(f"fetched {url}")

    assert hf.preview_files("plain", tmp_path, download=never) == {"error": hf.NO_PREVIEW}
    assert hf.preview_files("none", tmp_path, download=never) == {"error": hf.NO_PREVIEW}
    for bad in ("../evil", "a/b", "", "X" * 200):
        assert hf.preview_files(bad, tmp_path, download=never) == {"error": hf.NO_PREVIEW}
    assert not (tmp_path / "animations" / "previews" / "plain").exists() or not any(
        (tmp_path / "animations" / "previews" / "plain").iterdir())


def test_a_failed_download_is_a_plain_line_and_is_tried_again_later(tmp_path, registry_with_preview):
    def offline(url, dest):
        raise OSError("timed out")

    assert hf.preview_files("snow", tmp_path, download=offline) == {"error": hf.PREVIEW_FAILED}
    assert not (tmp_path / "animations" / "previews" / "snow" / "done").exists()


def test_a_block_whose_entry_names_no_preview_uses_the_catalogs_own_files(tmp_path, monkeypatch):
    # bb round 2 (S1): about 80 registry entries (every lower third) name no
    # preview, and the poster of some that do is missing on their host (403),
    # which used to cost the whole preview.
    import urllib.error

    pytest.importorskip("numpy")
    monkeypatch.setattr(hf, "registry_item", lambda name, root=None: {"name": name})
    got = []

    def fetch(url, dest):
        got.append(url)
        if url.endswith(".png"):
            raise urllib.error.HTTPError(url, 403, "Forbidden", {}, None)
        _mp4(dest)

    first = hf.preview_files("lt-neon-border", tmp_path, download=fetch)
    assert got == [hf.CATALOG_PREVIEWS + "lt-neon-border.png", hf.CATALOG_PREVIEWS + "lt-neon-border.mp4"]
    assert first["poster"] == "" and len(first["frames"]) == 12
    assert hf.preview_files("lt-neon-border", tmp_path, download=fetch) == first and len(got) == 2
    assert hf.page_catalog([{"name": "lt-neon-border", "kind": "block"}])[0]["has_preview"] is True


def test_a_png_poster_keeps_its_kind_and_a_block_with_no_files_says_so(tmp_path, monkeypatch):
    import urllib.error

    monkeypatch.setattr(hf, "registry_item", lambda name, root=None: {"name": name, "preview": {
        "poster": f"https://static.heygen.ai/{name}.png"}})
    shown = hf.preview_files("snow", tmp_path, download=lambda url, dest: dest.write_bytes(b"\x89PNG"))
    assert shown == {"poster": str(tmp_path / "animations" / "previews" / "snow" / "poster.png"), "frames": []}

    def missing(url, dest):
        raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)

    monkeypatch.setattr(hf, "registry_item", lambda name, root=None: {"name": name})
    assert hf.preview_files("lt-gone", tmp_path, download=missing) == {"error": hf.NO_PREVIEW}


def test_a_download_over_the_limit_is_refused(tmp_path, monkeypatch):
    import io
    import urllib.request

    class Big(io.BytesIO):
        headers: typing.ClassVar[dict] = {"Content-Length": str(hf.PREVIEW_MAX_BYTES + 1)}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(urllib.request, "urlopen", lambda req, timeout=None: Big(b"x"))
    with pytest.raises(hf.HyperFramesError):
        hf._download("https://static.heygen.ai/big.mp4", tmp_path / "big.mp4")
    assert not list(tmp_path.iterdir())


def test_a_templates_preview_is_copied_from_the_app_with_no_download(tmp_path):
    got = hf.preview_files("gg-pop", tmp_path, download=lambda *a: pytest.fail("downloaded"))
    folder = tmp_path / "animations" / "previews" / "gg-pop"
    assert got["poster"] == str(folder / "poster.png") and len(got["frames"]) == 12
    assert all(Path(f).is_file() and Path(f).parent == folder for f in got["frames"])


# ---- what is stored -------------------------------------------------------------------------------


def test_the_record_says_which_hyperframes_template_and_who(tmp_path, monkeypatch):
    def fake_render(project, out, fps=30, root=None, timeout=1800, on_frames=None, **k):
        Path(out).write_bytes(b"mov")

    monkeypatch.setattr(hf, "_scratch", lambda: tmp_path / "work")
    monkeypatch.setattr(hf, "new_project", lambda work, size, root=None: (work.mkdir(parents=True, exist_ok=True),
                                                                          work)[1])
    monkeypatch.setattr(hf, "validate", lambda *a, **k: [])
    monkeypatch.setattr(hf, "render", fake_render)
    monkeypatch.setattr(hf, "alpha_cover", lambda *a, **k: 0.1)
    monkeypatch.setattr(hf, "visibility", lambda *a, **k: {"frames": 9, "shown": 9, "peak_share": 0.1,
                                                           "mean_alpha": 0.1, "moved": True})
    monkeypatch.setattr(hf, "installed_version", lambda root: "0.9.94")
    out = tmp_path / "anims"
    made = hf.make({"effect": "gg-pop", "variables": {"text": "GG WP"}, "start": 2.0, "duration": 1.6,
                    "item": hf.templates()[0], "source": "page"}, size=(1080, 1920), fps=30, out_dir=out)
    record = hf.read_record(out, made["file"])
    assert record["effect"] == "gg-pop" and record["kind"] == "template"
    assert record["variables"]["text"] == "GG WP" and record["duration"] == 1.6
    assert record["hyperframes"] == "0.9.94" and re.fullmatch(r"[0-9a-f]{12}", record["template_rev"])
    assert record["by"] == "page"


# ---- the routes -----------------------------------------------------------------------------------


@pytest.fixture
def client(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from server import animations_api

    blocks = [_block("snow", ["weather"], over=True), {"name": "grain", "kind": "component", "addable": False}]
    monkeypatch.setattr(hf, "catalog_all", lambda root=None, data_dir=None: hf.templates() + blocks)
    monkeypatch.setattr(hf, "catalog", lambda query="", root=None, data_dir=None: hf.templates() + blocks[:1])
    monkeypatch.setattr(hf, "installed_version", lambda root: "0.9.94")
    app = FastAPI()
    animations_api.install(app, config={}, db=lambda: None, data_dir=tmp_path)
    return TestClient(app)


def test_catalog_all_lists_templates_and_blocks_in_groups(client):
    got = client.get("/animations/catalog?all=1").json()
    assert [i["name"] for i in got["items"]] == ["gg-pop", "lens-rain", "rain", "snow"]
    assert got["items"][0]["group"] == "Clips Kitty" and got["items"][3]["group"] == "Over the video"
    assert got["groups"][0] == "Clips Kitty" and got["version"] == "0.9.94"


def test_the_tools_listing_is_unchanged_without_all(client):
    got = client.get("/animations/catalog").json()
    assert {"items", "blocks", "page", "pages", "total", "query"} == set(got)
    assert "group" not in got["items"][-1]


def test_the_preview_route(client, tmp_path):
    got = client.get("/animations/preview?name=gg-pop").json()
    assert got["name"] == "gg-pop" and len(got["frames"]) == 12
    assert Path(got["poster"]).is_relative_to(tmp_path)
    assert client.get("/animations/preview?name=" + "x" * 90).status_code == 400
    assert client.get("/animations/preview?name=..%2Fevil").json()["error"] == hf.NO_PREVIEW


def test_a_bad_variable_is_refused_naming_the_right_fields():
    declared = hf.templates()[0]["variables"]
    with pytest.raises(hf.HyperFramesError) as e:
        hf.check_pick("gg-pop", {"colour": "#ff0000"}, declared)
    words = str(e.value)
    for name in ("text", "fill", "outline", "glow", "size", "place"):
        assert name in words
    with pytest.raises(hf.HyperFramesError) as e:
        hf.check_pick("gg-pop", {"size": "huge"}, declared)
    assert "small" in str(e.value) and "large" in str(e.value)


# ---- one undo step while the editor shows the project (KL's live path) -------------------------------


@pytest.fixture
def probed(monkeypatch):
    # The fake animation files are 4.0 s long, as the editor's fake import says.
    monkeypatch.setattr(registry, "probe_seconds", lambda path: 4.0)


def _live(data):
    editor = FakeEditor(data.doc())
    return editor, FakeBridge(editor, data.project_id)


def _layers(doc, tab_id):
    lanes = {t["id"]: i for i, t in enumerate(on_tab(doc, tab_id)["tracks"])}
    return sorted((c[animations.KEY], c["start"], c["duration"], lanes[c["trackId"]], c.get("name"),
                   c.get(animations.BLEND_KEY), c.get("blend")) for c in layers_on(doc, tab_id))


def test_an_add_is_one_patch_and_the_same_layers_as_the_file_path(tmp_path, probed):
    by_file = two_tabs(tmp_path / "a")
    by_live = two_tabs(tmp_path / "b")
    for data in (by_file, by_live):
        data.animation()
        data.animation("anim-bbbbbbbbbbbb.mov")
        animations.queue(data.data_dir, data.project_id, {"add": entry(duration=3.0, label="gg-pop")})
        animations.queue(data.data_dir, data.project_id, {"add": entry(file="anim-bbbbbbbbbbbb.mov", start=5.0,
                                                                       blend="screen", label="light-leak")})
    animations.apply(by_file.data_dir, by_file.project_id, exe="x", open_session=FakeSession())
    editor, bridge = _live(by_live)
    out = animations.apply_live(by_live.data_dir, by_live.project_id, bridge=bridge)
    assert out["live"] is True and out["added"] == 2
    assert bridge.calls.count("apply") == 1 and len(editor.undos) == 1       # ONE undo step
    for tab_id in ("tl1", "tl9"):
        assert _layers(editor.doc, tab_id) == _layers(by_file.doc(), tab_id)
        assert len(on_tab(editor.doc, tab_id)["tracks"]) == len(on_tab(by_file.doc(), tab_id)["tracks"])
    assert not animations.has_pending(by_live.data_dir, by_live.project_id)
    editor.undo()
    assert not layers_on(editor.doc, "tl1") and not layers_on(editor.doc, "tl9")
    editor.redo()
    assert len(layers_on(editor.doc, "tl1")) == 2


def test_replace_retime_and_delete_one_are_one_patch_each(tmp_path, probed):
    data = two_tabs(tmp_path)
    for name in ("anim-aaaaaaaaaaaa.mov", "anim-bbbbbbbbbbbb.mov", "anim-cccccccccccc.mov"):
        data.animation(name)
    animations.queue(data.data_dir, data.project_id, {"add": entry(label="rain")})
    animations.queue(data.data_dir, data.project_id, {"add": entry(file="anim-bbbbbbbbbbbb.mov", start=5.0,
                                                                   label="gg-pop")})
    editor, bridge = _live(data)
    animations.apply_live(data.data_dir, data.project_id, bridge=bridge)
    gg = next(c for c in layers_on(editor.doc, "tl1") if c[animations.KEY] == "anim-bbbbbbbbbbbb.mov")
    editor.raw["items"][gg["id"]].setdefault("picture", {})["scale"] = 1.3     # how he left it in the editor
    gg["scale"] = 1.3
    lanes = len(on_tab(editor.doc, "tl1")["tracks"])

    animations.queue(data.data_dir, data.project_id, {"replace": {"file": "anim-bbbbbbbbbbbb.mov",
                                                                  "add": entry(file="anim-cccccccccccc.mov",
                                                                               start=5.0, label="gg-pop")}})
    animations.apply_live(data.data_dir, data.project_id, bridge=bridge)
    assert len(editor.undos) == 2
    new = next(c for c in layers_on(editor.doc, "tl1") if c[animations.KEY] == "anim-cccccccccccc.mov")
    assert new["trackId"] == gg["trackId"] and new["scale"] == 1.3
    assert len(on_tab(editor.doc, "tl1")["tracks"]) == lanes

    animations.queue(data.data_dir, data.project_id, {"retime": {"file": "anim-cccccccccccc.mov", "start": 6.0,
                                                                 "duration": 1.0}})
    animations.apply_live(data.data_dir, data.project_id, bridge=bridge)
    assert len(editor.undos) == 3
    moved = next(c for c in layers_on(editor.doc, "tl9") if c[animations.KEY] == "anim-cccccccccccc.mov")
    assert moved["start"] == 6.0 and moved["duration"] == 1.0

    animations.queue(data.data_dir, data.project_id, {"remove": {"files": ["anim-cccccccccccc.mov"]}})
    animations.apply_live(data.data_dir, data.project_id, bridge=bridge)
    assert len(editor.undos) == 4
    for tab_id in ("tl1", "tl9"):
        assert [c[animations.KEY] for c in layers_on(editor.doc, tab_id)] == ["anim-aaaaaaaaaaaa.mov"]
    assert len(on_tab(editor.doc, "tl1")["tracks"]) == lanes - 1
    editor.undo()                           # the delete undone: GG is back on its lane
    assert sorted(c[animations.KEY] for c in layers_on(editor.doc, "tl1")) == [
        "anim-aaaaaaaaaaaa.mov", "anim-cccccccccccc.mov"]


def test_a_refusal_puts_the_change_back_with_the_editors_reason(tmp_path, probed):
    data = Data(tmp_path)
    data.animation()
    animations.queue(data.data_dir, data.project_id, {"add": entry()})
    editor, bridge = _live(data)
    editor.refuse = ["export"]
    with pytest.raises(live.Refused) as e:
        animations.apply_live(data.data_dir, data.project_id, bridge=bridge)
    assert str(e.value) == live.MESSAGES["export"]
    assert animations.has_pending(data.data_dir, data.project_id) and not editor.undos


def test_not_shown_goes_the_file_way(tmp_path, probed):
    data = Data(tmp_path)
    data.animation()
    animations.queue(data.data_dir, data.project_id, {"add": entry()})
    with pytest.raises(live.NotShown):
        animations.apply_live(data.data_dir, data.project_id, bridge=FakeBridge(None, data.project_id))
    out = animations.apply(data.data_dir, data.project_id, exe="x", open_session=FakeSession())
    assert "live" not in out and out["added"] == 1 and len(layers_on(data.doc(), "tl1")) == 1


def test_a_layout_change_keeps_the_gg_lane(tmp_path, probed):
    """The new lane has no kittyRole, so a relayout keeps it on top."""
    data = Data(tmp_path)
    data.animation()
    animations.queue(data.data_dir, data.project_id, {"add": entry()})
    editor, bridge = _live(data)
    animations.apply_live(data.data_dir, data.project_id, bridge=bridge)
    doc = editor.doc
    [gg] = layers_on(doc, "tl1")
    assert "kittyRole" not in gg and doc["timelines"][0]["tracks"][-1]["id"] == gg["trackId"]
    assert str(doc["media"][-1].get("path") or doc["media"][-1].get("$probe")).endswith("anim-aaaaaaaaaaaa.mov")


def test_an_empty_text_line_from_the_page_is_worded_for_a_person():
    declared = [{"id": "name", "type": "string", "label": "Name", "default": "Dr. Maya Chen"},
                {"id": "role", "type": "string", "label": "Role", "default": ""}]
    with pytest.raises(hf.HyperFramesError) as e:
        hf.check_pick("lt-neon-border", {"name": "KITTY"}, declared, page=True)
    assert str(e.value) == "Fill in Role: an empty line would show the block's sample words."
    with pytest.raises(hf.HyperFramesError) as e:
        hf.check_pick("lt-neon-border", {}, declared)
    assert "set name and role in variables" in str(e.value)        # AI Chat's wording stays
    # AI Chat with one line of words: the other line is blank (int:byhand GG fix).
    assert hf.check_pick("lt-neon-border", {"name": "KITTY"}, declared)["role"] == hf.BLANK_LINE
    assert hf.check_pick("lt-neon-border", {"name": "A", "role": "B"}, declared, page=True) == {"name": "A",
                                                                                                "role": "B"}
    # The page sends that blank line back on an edit: it stays blank (fix:int-byhand).
    assert hf.check_pick("lt-neon-border", {"name": "GG", "role": hf.BLANK_LINE}, declared, page=True) == {
        "name": "GG", "role": hf.BLANK_LINE}
    with pytest.raises(hf.HyperFramesError):         # every line blank is still refused
        hf.check_pick("lt-neon-border", {"name": "", "role": hf.BLANK_LINE}, declared, page=True)


# ---- black-box fix round 1 ----------------------------------------------------------------------

def test_a_withdrawn_change_never_lands_later(tmp_path):
    """X1: an add the person was told failed is taken back out of the queue,
    so the next close or open does not add it as a hidden copy."""
    data = Data(tmp_path)
    data.animation()
    kept = animations.queue(data.data_dir, data.project_id, {"add": entry()})
    told = animations.queue(data.data_dir, data.project_id, {"add": entry(file="anim-bbbbbbbbbbbb.mov")})
    animations.withdraw(data.data_dir, data.project_id, told["id"])
    animations.withdraw(data.data_dir, data.project_id, "not-there")
    assert animations.has_pending(data.data_dir, data.project_id)
    animations.withdraw(data.data_dir, data.project_id, kept["id"])
    assert not animations.has_pending(data.data_dir, data.project_id)


def test_a_refused_change_is_put_back_and_the_routes_withdraw_it(tmp_path, probed):
    """X1: apply keeps a refused change queued (its own contract), and every
    route that queues one hands it to _put_in, which withdraws it on a
    failure, so the person's "failed" is the truth."""
    data = Data(tmp_path)
    data.animation()
    queued = animations.queue(data.data_dir, data.project_id, {"add": entry()})
    editor, bridge = _live(data)
    editor.refuse = ["drag"]
    with pytest.raises(live.Refused):
        animations.apply_live(data.data_dir, data.project_id, bridge=bridge)
    animations.withdraw(data.data_dir, data.project_id, queued["id"])
    assert not animations.has_pending(data.data_dir, data.project_id) and not editor.undos
    source = (Path(__file__).resolve().parents[1] / "server" / "animations_api.py").read_text(encoding="utf-8")
    assert source.count("animations.queue(") == source.count("queued = animations.queue(") == 5
    assert source.count('_put_in(target["id"], queued)') == 4
    assert "animations.withdraw(data_path, project_id, change[\"id\"])" in source


def test_a_save_made_while_the_add_waited_is_kept(tmp_path, probed):
    """S7: the desktop editor saves the project as it closes, after the
    file path first read it. The add builds on that save (the headless
    editor's own open reads it), and a failure never puts the older file
    back."""
    data = Data(tmp_path)
    data.animation()

    def saved_meanwhile(project_dir):
        view = view_of(project_dir)
        view["kittyPhonePreview"] = "tiktok"            # what the window saved as it closed
        write_project(project_dir, view)

    class SavedMeanwhile(FakeSession):
        def tool(self, name, **args):
            if name == "project_open":
                saved_meanwhile(Path(args["path"]))
            return super().tool(name, **args)

    animations.queue(data.data_dir, data.project_id, {"add": entry()})
    animations.apply(data.data_dir, data.project_id, exe="x", open_session=SavedMeanwhile())
    doc = data.doc()
    assert doc.get("kittyPhonePreview") == "tiktok" and len(layers_on(doc, "tl1")) == 1

    data2 = Data(tmp_path / "b")
    data2.animation()
    animations.queue(data2.data_dir, data2.project_id, {"add": entry()})
    with pytest.raises(animations.Failed):
        animations.apply(data2.data_dir, data2.project_id, exe="x",
                         open_session=type("Fails", (SavedMeanwhile,), {})(fail="edit_apply"))
    assert data2.doc().get("kittyPhonePreview") == "tiktok"
