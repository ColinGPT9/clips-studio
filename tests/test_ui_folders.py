"""Watched folders on the Watched channels page: the parts the page and the
engine have to agree on. What the engine does is tests/test_folders.py."""

import re
from pathlib import Path

from core.state import WATCH_ITEM_COLUMNS

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "ui" / "src" / "renderer" / "src"


def _read(*parts) -> str:
    return SRC.joinpath(*parts).read_text(encoding="utf-8")


CARD = _read("components", "watch", "WatchedFolders.tsx")


def test_the_picker_reaches_the_page():
    main = (ROOT / "ui" / "src" / "main" / "index.ts").read_text(encoding="utf-8")
    preload = (ROOT / "ui" / "src" / "preload" / "index.ts").read_text(encoding="utf-8")
    assert "ipcMain.handle('pick-recordings-folder'" in main
    assert "ipcRenderer.invoke('pick-recordings-folder')" in preload
    assert "window.studio.pickRecordingsFolder()" in CARD
    assert "pickRecordingsFolder" in _read("env.d.ts") and "pickRecordingsFolder" in _read("lib", "browserShim.ts")


def test_the_page_shows_the_section_whether_channels_are_on_or_not():
    page = _read("pages", "Watch.tsx")
    at = page.index("<WatchedFolders")
    assert not re.search(r"(&&|\?)\s*\(?\s*$", page[:at])
    assert "watched-folders" in page and 'id="watched-folders"' in CARD


def test_a_new_folder_asks_before_it_publishes():
    assert "mode: 'ask'" in CARD and "mode: 'auto'" not in CARD


def test_what_automatic_does_is_said_before_it_is_picked():
    """A click on Automatic is saved at once, so the words can't wait for it."""
    text = _read("components", "watch", "WatchPublishSettings.tsx")
    at = text.index("Automatic posts every new video in this folder without asking you")
    assert "{folder && (" in text[at - 400:at] and "private recording" in text[at:at + 200]
    assert "every recording you press Clip this on" in text[at:at + 250]


def test_clip_this_says_that_automatic_posts_it():
    there = CARD[CARD.index("{showThere && there && ("):]
    assert there.index("folder.publish.mode === 'auto'") < there.index("there.items.map(row)")
    assert "posted without asking you" in there


def test_what_happens_to_the_files_is_said_before_a_folder_is_added():
    said = CARD.index("Your recordings are never moved, changed or deleted")
    assert said < CARD.index("onClick={() => void add()}") and "title=" not in CARD[said - 200:said]


def test_a_video_without_clips_has_no_publish_button():
    row = _read("components", "watch", "WatchCard.tsx")
    assert "{item.publish_state === 'ask' && item.clips !== 0 && (" in row
    assert "item.clips === 0 ? { text: 'No clips'" in row


def test_every_word_goes_through_t():
    """Text between tags, or in a title, that is not handed to t()."""
    bare = re.findall(r">\s*([A-Z][a-z]+[^<>{}=]*)</", CARD) + re.findall(r'(?:title|placeholder)="([^"]+)"', CARD)
    assert bare == []
    assert "\u2014" not in CARD


def test_the_folder_card_names_no_campaign():
    assert not re.search(r"campaign|clipto|discord", CARD, re.I)


def test_what_the_engine_keeps_about_a_file():
    assert {"file_name", "file_size", "file_mtime", "file_gone"} <= set(WATCH_ITEM_COLUMNS)
