"""The Phone preview's first app (kitty_editor/phone.py, editor suite platform
guides): until he picks one in Clips Kitty Editor's preview, it starts on the
app the clip was made for, written on the project as "kittyPhonePreview".
"""

import json

from kitty_editor import phone


def test_the_clips_own_caption_zone_wins():
    assert phone.hint({"safe_zone": "reels"}, {"safe": "shorts"}) == "reels"
    assert phone.hint({"size": "large", "safe_zone": "shorts"}) == "shorts"


def test_with_no_caption_zone_the_gaming_layouts_zone_is_used():
    assert phone.hint({}, {"safe": "shorts"}) == "shorts"
    assert phone.hint(None, {"safe": "reels"}) == "reels"


def test_all_or_none_is_not_one_app_so_the_caption_default_is_used():
    assert phone.hint({}, {"safe": "all"}) == "tiktok"           # caption_presets' default zone
    assert phone.hint(None, None) == "tiktok"
    assert phone.hint({}, {"safe": "none"}) == "tiktok"


def test_captions_with_the_zone_off_and_no_gaming_zone_give_no_app():
    assert phone.hint({"safe_zone": "off"}, {"safe": "none"}) is None
    assert phone.hint({"safe_zone": "off"}, None) is None


def test_only_a_9_16_picture_is_tall():
    assert phone.is_tall(1080, 1920) and phone.is_tall(720, 1280)
    for w, h in ((1080, 1350), (1080, 1080), (1920, 1080), (0, 1920), (None, 1920), ("x", 1)):
        assert not phone.is_tall(w, h), (w, h)


def _project(tmp_path, extra=None):
    doc = {"version": 3, "name": "Clip", "timelines": [{"id": "t1", "clips": [{"id": "c1", "kind": "video"}]}],
           "media": [{"id": "m1", "path": "C:/x.mp4"}], "unknownKey": {"kept": [1, 2]}, **(extra or {})}
    (tmp_path / "concat.json").write_text(json.dumps(doc, indent=1), encoding="utf-8")
    return doc


def _saved(tmp_path):
    return json.loads((tmp_path / "concat.json").read_text(encoding="utf-8"))


def test_mark_file_sets_the_key_and_keeps_the_rest(tmp_path):
    before = _project(tmp_path)
    phone.mark_file(tmp_path, "reels")
    after = _saved(tmp_path)
    popped = after.pop(phone.KEY)
    assert popped == "reels"
    assert after == before
    assert not (tmp_path / "concat.json.tmp").exists()


def test_mark_file_takes_the_key_out_with_no_app(tmp_path):
    before = _project(tmp_path, {phone.KEY: "shorts"})
    phone.mark_file(tmp_path, None)
    after = _saved(tmp_path)
    before.pop(phone.KEY)
    assert after == before


def test_an_unchanged_or_absent_key_is_not_rewritten(tmp_path):
    _project(tmp_path, {phone.KEY: "tiktok"})
    path = tmp_path / "concat.json"
    text = path.read_text(encoding="utf-8")
    phone.mark_file(tmp_path, "tiktok")
    assert path.read_text(encoding="utf-8") == text
    _project(tmp_path)
    text = path.read_text(encoding="utf-8")
    phone.mark_file(tmp_path, None)
    assert path.read_text(encoding="utf-8") == text


def test_mark_clip_marks_only_a_tall_project(tmp_path):
    _project(tmp_path)
    phone.mark_clip(tmp_path, {"safe_zone": "reels"}, None, {"width": 1080, "height": 1920})
    assert _saved(tmp_path)[phone.KEY] == "reels"
    phone.mark_clip(tmp_path, {"safe_zone": "reels"}, None, {"width": 1920, "height": 1080})
    assert phone.KEY not in _saved(tmp_path)


def test_mark_clip_never_fails_a_build(tmp_path):
    phone.mark_clip(tmp_path / "missing", {"safe_zone": "reels"}, None, {"width": 1080, "height": 1920})
    (tmp_path / "concat.json").write_text("{not json", encoding="utf-8")
    phone.mark_clip(tmp_path, {"safe_zone": "reels"}, None, {"width": 1080, "height": 1920})
