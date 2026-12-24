"""#266: a non-video file picked through "All files" became a row, was saved
in the draft and came back on every launch, so every Generate posted it to
/videos/local again and got a 400. The row only keeps files whose extension
the engine opens, and a saved draft drops rows that are not video files.
The row has no React test harness, so this is checked in its source, as
tests/test_ui_steps.py does."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ROW = ROOT / "ui" / "src" / "renderer" / "src" / "components" / "queue" / "AddVideos.tsx"
# server/api.py takes its _VIDEO_SUFFIXES from here (server/attachments.py).
API = ROOT / "server" / "attachments.py"


def _source() -> str:
    return ROW.read_text(encoding="utf-8")


def _function(text: str, start: str) -> str:
    at = text.index(start)
    indent = at - (text.rfind("\n", 0, at) + 1)
    body = text[at:]
    # Its closing brace sits at the same indent as its first line.
    return body[: body.index("\n" + " " * indent + "}\n") + indent + 2]


def test_the_row_accepts_exactly_the_extensions_the_engine_opens():
    engine = re.search(r"^VIDEO_SUFFIXES = \(([^)]*)\)", API.read_text(encoding="utf-8"), re.M)
    assert engine
    engine_exts = {e.lstrip(".") for e in re.findall(r"\"([^\"]+)\"", engine.group(1))}
    row = re.search(r"const VIDEO_EXTS = \[([^\]]*)\]", _source())
    assert row, "AddVideos.tsx has no VIDEO_EXTS list"
    assert set(re.findall(r"'([^']+)'", row.group(1))) == engine_exts
    # Matched case-insensitively, as the engine lowercases the name.
    assert "toLowerCase()" in _function(_source(), "export function isVideoPath")


def test_picked_files_that_are_not_videos_are_skipped_with_a_message():
    add = _function(_source(), "const addFiles = async")
    assert "isVideoPath" in add
    assert "setError(" in add
    # Only the kept videos become rows and get the shape probe.
    assert re.search(r"const picked = \w+\.filter\(isVideoPath\)", add)
    assert add.index("filter(isVideoPath)") < add.index("setSlots(")
    assert "for (const path of picked)" in add


def test_a_saved_draft_drops_rows_that_are_not_video_files():
    load = _function(_source(), "function loadDraft")
    assert "isVideoPath" in load
    # URL rows and empty rows stay; an emptied list still gives one empty row.
    assert "!s.path ||" in load
    assert ": [emptySlot()]" in load
    # A corrupt draft starts clean.
    stored = _function(_source(), "function storedDraft")
    assert "catch" in stored and "return []" in stored
