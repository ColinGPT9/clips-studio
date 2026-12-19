"""A clip's editor Save has its peaks held just under the top, on Clips
Kitty's side (kitty_editor/peaks.py, called from kitty_editor/intake.py):

- nothing over: the file is left exactly as the editor made it;
- no sound, or a sound format it can't limit: left alone;
- over: one limiter pass, the picture copied, measured again after encoding,
  a lower ceiling tried when still over;
- anything failing: the editor's file is kept, a plain line is printed, the
  work file is gone, and the Save still replaces the clip.

The real-FFmpeg cases skip where FFmpeg is missing (the CI light install).
"""

from __future__ import annotations

import subprocess
import threading
from pathlib import Path

import pytest

from core.state import StateDB
from kitty_editor import intake, peaks, registry

NOW = "2026-12-18T09:00:00"
SHAPE = {"streams": [{"index": 0, "codec_type": "video", "codec_name": "h264", "start_time": "0.000000"},
                     {"index": 1, "codec_type": "audio", "codec_name": "aac", "sample_rate": "48000",
                      "channels": 2, "bit_rate": "175113", "start_time": "0.000000"}],
         "format": {"duration": "21.966016"}}


class Done:
    def __init__(self, returncode=0, stderr=""):
        self.returncode, self.stderr, self.stdout = returncode, stderr, ""


def _no_run(*a, **k):
    raise AssertionError("FFmpeg must not run")


# ---- the pass and its skips ------------------------------------------------------------------


def test_a_save_with_nothing_over_is_left_alone(tmp_path, monkeypatch):
    saved = tmp_path / "clip.mp4"
    saved.write_bytes(b"as the editor saved it")
    monkeypatch.setattr(peaks, "measure", lambda path: (-14.6, -2.0))
    monkeypatch.setattr(peaks.subprocess, "run", _no_run)
    answer = peaks.hold(saved)
    assert answer["result"] == "fine" and answer["peak_before"] == -2.0
    assert saved.read_bytes() == b"as the editor saved it"


def test_a_peak_right_at_the_limit_is_not_over(tmp_path, monkeypatch):
    saved = tmp_path / "clip.mp4"
    saved.write_bytes(b"x")
    monkeypatch.setattr(peaks, "measure", lambda path: (-14.0, peaks.LIMIT_DBTP))
    monkeypatch.setattr(peaks.subprocess, "run", _no_run)
    assert peaks.hold(saved)["result"] == "fine"


def test_a_save_with_no_sound_is_left_alone(tmp_path, monkeypatch):
    saved = tmp_path / "clip.mp4"
    saved.write_bytes(b"picture only")
    monkeypatch.setattr(peaks, "measure", lambda path: (None, None))
    monkeypatch.setattr(peaks.subprocess, "run", _no_run)
    assert peaks.hold(saved)["result"] == "skipped"
    assert saved.read_bytes() == b"picture only"


def test_a_sound_format_it_cannot_limit_is_kept(tmp_path, monkeypatch, capsys):
    saved = tmp_path / "clip.mp4"
    saved.write_bytes(b"odd sound")
    odd = {**SHAPE, "streams": [SHAPE["streams"][0], {**SHAPE["streams"][1], "codec_name": "ac3"}]}
    monkeypatch.setattr(peaks, "measure", lambda path: (-14.0, 0.3))
    monkeypatch.setattr(peaks, "_streams", lambda path: odd)
    monkeypatch.setattr(peaks.subprocess, "run", _no_run)
    assert peaks.hold(saved)["result"] == "skipped"
    assert saved.read_bytes() == b"odd sound"
    assert "kept as the editor saved them" in capsys.readouterr().out


def test_the_pass_copies_the_picture_and_limits_only_the_sound(tmp_path):
    saved = tmp_path / "My clip.mp4"
    command = peaks._command(saved, tmp_path / ".My clip.peaks.tmp", SHAPE["streams"][1], -1.5, 21.966016)
    assert command is not None
    text = " ".join(command)
    assert command[command.index("-c") + 1] == "copy"                 # the picture copied, untouched
    assert command[command.index("-c:a") + 1] == "aac"
    assert command[command.index("-b:a") + 1] == "192k"               # never under 192 kb/s
    assert command[command.index("-ar") + 1] == "48000" and command[command.index("-ac") + 1] == "2"
    assert command[command.index("-t") + 1] == "21.966016"            # no longer than before
    assert "-map_metadata 0" in text and "-dn" in command
    assert "aresample=192000,alimiter=limit=0.8414" in text and "latency=1" in text   # held between samples, in sync
    assert command[command.index("-f") + 1] == "mp4" and command[-1].endswith(".peaks.tmp")
    assert peaks._command(tmp_path / "a.avi", tmp_path / "p", SHAPE["streams"][1], -1.5, 1.0) is None


def _fake_pass(monkeypatch, after_peaks, *, shape_after=None):
    """FFmpeg's pass stood in for: each run writes the work file; the
    measures answer the editor's file first, then each try's result."""
    runs = []

    def run(command, **k):
        runs.append(command)
        Path(command[-1]).write_bytes(b"limited " + command[command.index("-af") + 1].encode())
        return Done()

    answers = iter([(-13.0, 0.4), *[(-13.1, p) for p in after_peaks]])
    monkeypatch.setattr(peaks, "measure", lambda path: next(answers))
    monkeypatch.setattr(peaks, "_streams", lambda path: shape_after if (shape_after and ".peaks." in str(path))
                        else SHAPE)
    monkeypatch.setattr(peaks.subprocess, "run", run)
    return runs


def test_a_peak_over_is_held_and_measured_after_encoding(tmp_path, monkeypatch, capsys):
    saved = tmp_path / "clip.mp4"
    saved.write_bytes(b"over the top")
    runs = _fake_pass(monkeypatch, [-1.5])
    answer = peaks.hold(saved)
    assert answer["result"] == "limited" and (answer["peak_before"], answer["peak_after"]) == (0.4, -1.5)
    assert len(runs) == 1 and saved.read_bytes().startswith(b"limited ")
    assert not list(tmp_path.glob(".*peaks*"))                         # the work file is gone
    assert "peaks held from +0.4 to -1.5 dBTP" in capsys.readouterr().out


def test_still_over_after_encoding_tries_a_lower_ceiling(tmp_path, monkeypatch):
    saved = tmp_path / "clip.mp4"
    saved.write_bytes(b"over the top")
    runs = _fake_pass(monkeypatch, [-0.8, -1.2])
    answer = peaks.hold(saved)
    assert answer["result"] == "limited" and answer["peak_after"] == -1.2
    assert len(runs) == 2
    assert "limit=0.8414" in runs[0][runs[0].index("-af") + 1]        # -1.5 dBTP
    assert "limit=0.7943" in runs[1][runs[1].index("-af") + 1]        # then -2.0 dBTP


def test_a_failed_pass_keeps_the_editors_file(tmp_path, monkeypatch, capsys):
    saved = tmp_path / "clip.mp4"
    saved.write_bytes(b"as the editor saved it")
    monkeypatch.setattr(peaks, "measure", lambda path: (-13.0, 0.4))
    monkeypatch.setattr(peaks, "_streams", lambda path: SHAPE)

    def broken(command, **k):
        Path(command[-1]).write_bytes(b"half written")
        return Done(1, "Conversion failed!")

    monkeypatch.setattr(peaks.subprocess, "run", broken)
    answer = peaks.hold(saved)
    assert answer["result"] == "failed"
    assert saved.read_bytes() == b"as the editor saved it"
    assert not list(tmp_path.glob(".*peaks*"))
    assert "the editor's file is kept as it saved it" in capsys.readouterr().out


def test_a_pass_that_changes_the_length_is_thrown_away(tmp_path, monkeypatch):
    saved = tmp_path / "clip.mp4"
    saved.write_bytes(b"as the editor saved it")
    longer = {**SHAPE, "format": {"duration": "22.100000"}}
    _fake_pass(monkeypatch, [-1.5], shape_after=longer)
    assert peaks.hold(saved)["result"] == "failed"
    assert saved.read_bytes() == b"as the editor saved it"


def test_a_pass_that_moves_the_sound_is_thrown_away(tmp_path, monkeypatch):
    saved = tmp_path / "clip.mp4"
    saved.write_bytes(b"as the editor saved it")
    late = {**SHAPE, "streams": [SHAPE["streams"][0], {**SHAPE["streams"][1], "start_time": "0.021333"}]}
    _fake_pass(monkeypatch, [-1.5], shape_after=late)
    assert peaks.hold(saved)["result"] == "failed"
    assert saved.read_bytes() == b"as the editor saved it"


def test_no_ffmpeg_never_raises(tmp_path, monkeypatch):
    saved = tmp_path / "clip.mp4"
    saved.write_bytes(b"x")

    def missing():
        raise RuntimeError("FFmpeg not found")

    monkeypatch.setattr(peaks, "_ffmpeg", missing)
    assert peaks.hold(saved)["result"] == "failed"
    assert saved.read_bytes() == b"x"


# ---- for real, with FFmpeg ---------------------------------------------------------------------


def _tool() -> str:
    from core.binaries import ffmpeg, ffprobe

    try:
        subprocess.run([ffprobe(), "-version"], capture_output=True, check=True, timeout=30)
        return ffmpeg()
    except (OSError, subprocess.SubprocessError, RuntimeError):
        pytest.skip("FFmpeg is not on this machine")


def _video_md5(tool: str, path: Path) -> str:
    return subprocess.run([tool, "-v", "error", "-i", str(path), "-map", "0:v", "-c", "copy", "-f", "md5", "-"],
                          capture_output=True, text=True, timeout=60).stdout.strip()


def _make(tool: str, path: Path, volume: str) -> None:
    # Square-ish sound clipped at full scale: AAC's own peaks go over the top.
    made = subprocess.run(
        [tool, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=s=64x64:r=30:d=3", "-f", "lavfi",
         "-i", "sine=f=220:d=3:sample_rate=48000", "-af", f"volume={volume},aformat=channel_layouts=stereo",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-shortest", str(path)],
        capture_output=True, timeout=120)
    if made.returncode != 0:
        pytest.skip("this FFmpeg can't make the test files")


def test_for_real_a_peak_over_is_held_with_the_picture_untouched(tmp_path):
    tool = _tool()
    saved = tmp_path / "over.mp4"
    _make(tool, saved, "40dB")
    before_md5 = _video_md5(tool, saved)
    loud_before, peak_before = peaks.measure(saved)
    assert peak_before is not None and peak_before > peaks.LIMIT_DBTP
    seconds = registry.probe_seconds(saved)
    answer = peaks.hold(saved)
    assert answer["result"] == "limited", answer
    loud_after, peak_after = peaks.measure(saved)
    assert peak_after <= peaks.LIMIT_DBTP
    assert _video_md5(tool, saved) == before_md5
    assert registry.probe_seconds(saved) == pytest.approx(seconds, abs=0.02)
    assert not list(tmp_path.glob(".*peaks*"))


def test_for_real_a_quiet_save_is_byte_for_byte_the_same(tmp_path):
    tool = _tool()
    saved = tmp_path / "quiet.mp4"
    _make(tool, saved, "-12dB")
    before = saved.read_bytes()
    assert peaks.hold(saved)["result"] == "fine"
    assert saved.read_bytes() == before


# ---- the Save still replaces the clip ---------------------------------------------------------


@pytest.fixture
def clip_project(tmp_path, monkeypatch):
    monkeypatch.setattr(registry, "probe_seconds", lambda path: 12.5)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    db = StateDB(data_dir / "state.db")
    db.conn.execute("INSERT INTO videos (video_id, title, status, duration, created_at, updated_at)"
                    " VALUES ('vid1', 'Friday stream', 'done', 3600, ?, ?)", (NOW, NOW))
    folder = data_dir / "clips" / "channel" / "Friday stream [vid1]"
    folder.mkdir(parents=True)
    old = folder / "clip_00010-00055.mp4"
    old.write_bytes(b"the clip as the AI made it")
    clip_id = db.conn.execute(
        "INSERT INTO clips (video_id, start_s, end_s, score, hook, path, title, render_opts, created_at)"
        " VALUES ('vid1', 10, 55, 80, 'h', ?, 'Clip one', '', ?)", (str(old), NOW)).lastrowid
    db.conn.commit()
    project_id = registry.new_id()
    home = registry.root(data_dir) / project_id
    (home / "out").mkdir(parents=True)
    registry.save(data_dir, {
        "schema": 1, "id": project_id, "name": "My clip", "kind": "clip", "state": "ready", "progress": 1.0,
        "message": "", "created_at": registry.now(), "last_opened_at": registry.now(),
        "canvas": {"width": 1080, "height": 1920, "fps_num": 30, "fps_den": 1}, "shape": "9:16",
        "project_dir": str(home / "p" / "My clip"), "export_dir": str(home / "out"), "export_name": "My clip",
        "clip": {"id": clip_id, "video_id": "vid1", "start_s": 10.0, "end_s": 55.0, "file": str(old),
                 "file_stamp": registry.stamp(old)},
        "video_id": None, "source_file": "", "media": [], "notes": [], "exports": []})
    (home / "out" / "My clip.mp4").write_bytes(b"exported by the editor")
    yield data_dir, db, project_id, clip_id
    db.conn.close()


def _take(data_dir, project_id):
    return intake.take_in(data_dir, project_id, "My clip.mp4", open_db=lambda: StateDB(data_dir / "state.db"),
                          clip_lock=lambda clip_id: threading.Lock())


def test_a_clip_save_has_its_peaks_held_before_it_replaces_the_clip(clip_project, monkeypatch):
    data_dir, db, project_id, clip_id = clip_project
    held = []

    def hold(path):
        held.append(Path(path))
        Path(path).write_bytes(b"held under the top")
        return {"result": "limited"}

    monkeypatch.setattr(peaks, "hold", hold)
    answer = _take(data_dir, project_id)
    target = registry.exports_folder(data_dir) / f"{project_id}-1.mp4"
    assert answer["result"] == "replaced_clip" and held == [target]
    row = db.conn.execute("SELECT path FROM clips WHERE id = ?", (clip_id,)).fetchone()
    assert row["path"] == str(target) and target.read_bytes() == b"held under the top"
    # The clip's record stands on the held file, so it is still "the file the project stands on".
    assert registry.load(data_dir, project_id)["clip"]["file_stamp"] == registry.stamp(target)


def test_a_clip_save_still_lands_when_the_limiter_fails(clip_project, monkeypatch):
    data_dir, db, project_id, clip_id = clip_project
    monkeypatch.setattr(peaks, "measure", lambda path: (-13.0, 0.4))
    monkeypatch.setattr(peaks, "_streams", lambda path: SHAPE)
    monkeypatch.setattr(peaks.subprocess, "run", lambda *a, **k: Done(1, "Conversion failed!"))
    answer = _take(data_dir, project_id)
    target = registry.exports_folder(data_dir) / f"{project_id}-1.mp4"
    assert answer["result"] == "replaced_clip"
    assert target.read_bytes() == b"exported by the editor"
    row = db.conn.execute("SELECT path FROM clips WHERE id = ?", (clip_id,)).fetchone()
    assert row["path"] == str(target)
    assert not list(target.parent.glob(".*peaks*"))


def test_a_save_to_the_export_folder_is_not_limited(tmp_path, monkeypatch):
    """A whole video's (or file's) Save to the person's folder is not changed."""
    monkeypatch.setattr(registry, "probe_seconds", lambda path: 12.5)
    monkeypatch.setattr(peaks, "hold", lambda path: pytest.fail("not for an export to the folder"))
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    StateDB(data_dir / "state.db").conn.close()
    project_id = registry.new_id()
    home = registry.root(data_dir) / project_id
    (home / "out").mkdir(parents=True)
    registry.save(data_dir, {
        "schema": 1, "id": project_id, "name": "Whole", "kind": "video", "state": "ready", "progress": 1.0,
        "message": "", "created_at": registry.now(), "last_opened_at": registry.now(),
        "canvas": {"width": 1920, "height": 1080, "fps_num": 30, "fps_den": 1}, "shape": "16:9",
        "project_dir": str(home / "p" / "Whole"), "export_dir": str(home / "out"), "export_name": "Whole",
        "clip": None, "video_id": None, "source_file": "", "media": [], "notes": [], "exports": []})
    (home / "out" / "Whole.mp4").write_bytes(b"a whole video")
    answer = intake.take_in(data_dir, project_id, "Whole.mp4", folder=str(tmp_path / "exports"),
                            open_db=lambda: StateDB(data_dir / "state.db"), clip_lock=lambda c: threading.Lock())
    assert answer["result"] == "saved_to_folder"
