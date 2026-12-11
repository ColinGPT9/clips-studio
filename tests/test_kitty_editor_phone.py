"""The Phone preview's first app (kitty_editor/phone.py, editor suite platform
guides): until he picks one in Clips Kitty Editor's preview, it starts on the
app the clip was made for, written on the project as "kittyPhonePreview".
"""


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


def _project(extra=None):
    return {"name": "Clip", "timelines": [{"id": "t1", "clips": [{"id": "c1", "kind": "video"}]}],
            "media": [{"id": "m1", "path": "C:/x.mp4"}], **(extra or {})}


def test_mark_sets_the_key_and_keeps_the_rest():
    before = _project()
    after = phone.mark(_project(), "reels")
    assert after.pop(phone.KEY) == "reels" and after == before


def test_mark_takes_the_key_out_with_no_app_or_one_that_is_not_an_app():
    before = _project()
    assert phone.mark(_project({phone.KEY: "shorts"}), None) == before
    assert phone.mark(_project({phone.KEY: "shorts"}), "all") == before


def test_the_hint_reaches_the_editor_as_the_documents_own_key():
    """The project's hint is a key of the document (not of a record): the
    kittyPatch carries it in its "document" part."""
    from fakes.doc_editor import import_earlier

    from kitty_editor import doc

    raw = import_earlier({**_project(), "timelines": [{"id": "t1", "tracks": [{"id": "T1"}], "clips": []}]},
                         keep_ids=True)
    before = doc.view(raw)
    after = phone.mark(doc.view(raw), "tiktok")
    assert doc.patch(raw, before, after)["document"] == {"kittyPhonePreview": "tiktok"}


def test_app_for_marks_only_a_tall_project():
    assert phone.app_for({"safe_zone": "reels"}, None, {"width": 1080, "height": 1920}) == "reels"
    assert phone.app_for({"safe_zone": "reels"}, None, {"width": 1920, "height": 1080}) is None
    assert phone.app_for({"safe_zone": "reels"}, None, {}) is None
