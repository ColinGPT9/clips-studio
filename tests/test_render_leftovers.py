"""A render's staging files left by an app closed in the middle of it.

Closing the app while a video renders stops the engine mid-clip, so the
clip's captions file and its in-between video stay in the clip's folder.
When that video renders again (the run resumes on the next start, or Process
again), they are removed, and only they: the clips themselves, anything
this engine is writing, and everything while another engine might be using
the data folder all stay.
"""

import json
import os
import time
from pathlib import Path

import pytest

from core import apptemp, housekeeping

SCRATCH = (
    "clip_00382-00408.ass",
    "clip_00382-00408.source.mp4",
    "clip_00382-00408.edited.mp4",
    "clip_00382-00408.plain.mp4",
    "clip_00382-00408.cropped.mp4",
    "clip_00382-00408.pre-card.mp4",
    "clip_123456-123480.source.mp4",
)
KEPT = (
    "clip_00023-00050.mp4",            # a finished clip
    "clip_00023-00050.clip-17.mp4",    # a Make clips again clip under its other name
    "clip_00023-00050.es.mp4",         # a translated burn
    "clip_00023-00050.es.ass",
    "notes.ass",                       # not the app's name for anything
    "my.source.mp4",
)


@pytest.fixture
def folders(tmp_path, monkeypatch):
    """A data folder with one video's clip folder, every file in it written
    an hour before this engine started."""
    data = tmp_path / "data"
    clip_dir = data / "clips" / "unknown-channel" / "a video [local_1]"
    clip_dir.mkdir(parents=True)
    (data / "tmp").mkdir()
    started = time.time()
    for name in SCRATCH + KEPT:
        f = clip_dir / name
        f.write_bytes(b"x")
        os.utime(f, (started - 3600, started - 3600))
    monkeypatch.setattr(apptemp, "started_at", lambda: started)
    monkeypatch.setattr(apptemp, "_mine", None)
    return data, clip_dir, started


def _names(folder: Path) -> set[str]:
    return {p.name for p in folder.iterdir()}


def test_an_earlier_engines_staging_files_go_and_the_clips_stay(folders):
    data, clip_dir, _ = folders
    assert housekeeping.clear_render_leftovers(clip_dir, data) == len(SCRATCH)
    assert _names(clip_dir) == set(KEPT)


def test_files_this_engine_wrote_stay(folders):
    """A Layout change rendering in this engine meanwhile keeps its own."""
    data, clip_dir, started = folders
    live = clip_dir / "clip_00500-00530.source.mp4"
    live.write_bytes(b"x")
    os.utime(live, (started + 5, started + 5))
    housekeeping.clear_render_leftovers(clip_dir, data)
    assert live.exists()


def test_nothing_goes_while_another_engine_may_use_the_data_folder(folders, monkeypatch):
    data, clip_dir, _ = folders
    folder = data / "tmp" / "run-111-1000"
    folder.mkdir()
    (folder / apptemp.MARKER).write_text(json.dumps(
        {"app": "clips-kitty", "pid": 111, "started": 1000, "machine": "another-pc"}), encoding="utf-8")
    assert housekeeping.clear_render_leftovers(clip_dir, data) == 0
    assert _names(clip_dir) == set(SCRATCH + KEPT)

    # A live engine on this machine counts too; a stopped one does not.
    folder.rename(data / "tmp" / "old")
    live = data / "tmp" / "run-222-2000"
    live.mkdir()
    (live / apptemp.MARKER).write_text(json.dumps(
        {"app": "clips-kitty", "pid": 222, "started": 2000, "machine": apptemp.machine()}), encoding="utf-8")
    monkeypatch.setattr(apptemp, "_started", lambda pid: 2000)
    assert housekeeping.clear_render_leftovers(clip_dir, data) == 0
    monkeypatch.setattr(apptemp, "_started", lambda pid: None)
    assert housekeeping.clear_render_leftovers(clip_dir, data) == len(SCRATCH)


def test_this_engines_own_run_folder_does_not_count(folders, monkeypatch):
    data, clip_dir, _ = folders
    mine = data / "tmp" / "run-333-3000"
    mine.mkdir()
    monkeypatch.setattr(apptemp, "_mine", mine)
    assert not apptemp.others_running(data)
    assert housekeeping.clear_render_leftovers(clip_dir, data) == len(SCRATCH)


def test_without_a_start_time_nothing_goes(folders, monkeypatch):
    data, clip_dir, _ = folders
    monkeypatch.setattr(apptemp, "started_at", lambda: None)
    assert housekeeping.clear_render_leftovers(clip_dir, data) == 0
    assert _names(clip_dir) == set(SCRATCH + KEPT)


def test_a_missing_clip_folder_is_fine(tmp_path, monkeypatch):
    monkeypatch.setattr(apptemp, "started_at", lambda: time.time())
    assert housekeeping.clear_render_leftovers(tmp_path / "nope", tmp_path) == 0


def test_the_engine_knows_when_it_started():
    pytest.importorskip("psutil")
    started = apptemp.started_at()
    assert started is not None and started <= time.time()


def test_the_pipeline_also_removes_the_caption_fonts(folders, monkeypatch):
    """The fonts copied beside the captions go once no captions file is left
    (video/fonts.py release), as after any render."""
    pipeline = pytest.importorskip("core.pipeline")
    data, clip_dir, _ = folders
    released = []
    import video.fonts

    monkeypatch.setattr(video.fonts, "release", lambda d: released.append(d))
    pipeline._clear_render_leftovers(clip_dir, data)
    assert _names(clip_dir) == set(KEPT)
    assert released == [clip_dir]


def test_the_pipeline_never_fails_over_leftovers(tmp_path, monkeypatch):
    pipeline = pytest.importorskip("core.pipeline")

    def boom(*a):
        raise RuntimeError("no")

    monkeypatch.setattr(housekeeping, "clear_render_leftovers", boom)
    pipeline._clear_render_leftovers(tmp_path, tmp_path)


def test_the_leftovers_of_a_second_clip_in_the_same_seconds_go_too():
    match = housekeeping._RENDER_SCRATCH.match
    assert match("clip_00179-00199-2.source.mp4") and match("clip_00179-00199-2.ass")
    assert not match("clip_00179-00199-2.mp4")
