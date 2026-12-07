"""A clip from an older version that names one of the free music tracks the
app no longer ships, rendered for real by FFmpeg.

Needs FFmpeg; skips without it. Nothing is downloaded: the clip is FFmpeg's
own solid colour with a silent sound track, so anything heard in the result
is the music. The editor's pass (video_editor/export.py) runs exactly as a
render runs it.

- The app ships no music: such a clip is made, without music, as long as the
  clip, with one line in the job log. The render never fails over it.
- The person's own music file is still heard.
"""

import re
import subprocess
from pathlib import Path

import pytest

from core import binaries
from video import encoding
from video_editor import export
from video_editor.timeline import EditList

SECONDS = 3.0


@pytest.fixture
def ffmpeg(monkeypatch):
    if binaries.missing():
        pytest.skip("needs FFmpeg")
    exe = binaries.ffmpeg()
    encoders = ""                  # pytest.skip below raises; set for readers
    try:
        encoders = subprocess.run([exe, "-hide_banner", "-encoders"], capture_output=True, text=True,
                                  timeout=60).stdout
    except (OSError, subprocess.SubprocessError):
        pytest.skip("FFmpeg could not be run")
    if " libx264 " not in encoders:
        pytest.skip("this FFmpeg has no libx264")
    # The CPU encoder, whatever this PC has: the sound is what is checked.
    monkeypatch.setattr(encoding, "_selected", ("cpu", ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "30"]))
    return exe


def _silent_clip(exe: str, path: Path) -> Path:
    cmd = [exe, "-hide_banner", "-loglevel", "error", "-y",
           "-f", "lavfi", "-i", f"color=c=0x203050:s=320x180:r=25:d={SECONDS}",
           "-f", "lavfi", "-i", "anullsrc=r=44100:cl=stereo", "-t", str(SECONDS),
           "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "aac", str(path)]
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-800:]
    return path


def _loudness(exe: str, path: Path) -> tuple[float, float]:
    """(mean volume in dB, seconds of sound) of a file's sound track."""
    out = subprocess.run([exe, "-hide_banner", "-i", str(path), "-vn", "-af", "volumedetect", "-f", "null", "-"],
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-800:]
    mean = re.search(r"mean_volume: (-?[0-9.]+|-inf) dB", out.stderr)
    time = re.findall(r"time=(\d+):(\d+):([0-9.]+)", out.stderr)
    assert mean and time, out.stderr[-800:]
    h, m, s = time[-1]
    return float(mean.group(1)), int(h) * 3600 + int(m) * 60 + float(s)


def _render(clip: Path, music: dict | None, out: Path) -> Path:
    # A fade keeps the pass worth running when there is no music, as a saved edit would.
    edit = EditList.from_dict({"fade_in": 0.1, **({"music": music} if music else {})}, duration=SECONDS)
    return export.apply_edits(clip, edit, out)


def _tone(exe: str, path: Path) -> Path:
    """The person's own music file: a loud tone."""
    cmd = [exe, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi",
           "-i", f"sine=frequency=3000:sample_rate=44100:duration={SECONDS}", "-c:a", "pcm_s16le", str(path)]
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-800:]
    return path


def test_an_old_free_track_gives_a_clip_without_music_and_one_log_line(ffmpeg, tmp_path, capsys):
    clip = _silent_clip(ffmpeg, tmp_path / "clip.source.mp4")
    assert _loudness(ffmpeg, clip)[0] < -80                          # the clip itself is silent
    made = []
    for n, track in enumerate(("music-doodles", "music-roof-tops", "no-such-track")):
        made.append(_render(clip, {"library": track, "volume": 0.5, "duck": n % 2 == 0}, tmp_path / f"{n}.mp4"))
        assert capsys.readouterr().out == (f'      The free music "{track}" no longer comes with Clips Kitty, '
                                           "so this clip has no music\n")
    for path in made:
        mean, seconds = _loudness(ffmpeg, path)
        assert path.is_file() and mean < -80 and abs(seconds - SECONDS) < 0.25, (path, mean, seconds)


def test_the_persons_own_music_is_still_heard(ffmpeg, tmp_path, capsys):
    clip = _silent_clip(ffmpeg, tmp_path / "clip.source.mp4")
    song = _tone(ffmpeg, tmp_path / "song.wav")
    without = _loudness(ffmpeg, _render(clip, None, tmp_path / "without.mp4"))[0]
    loud, seconds = _loudness(ffmpeg, _render(clip, {"path": str(song), "volume": 0.5, "duck": False},
                                              tmp_path / "with.mp4"))
    assert capsys.readouterr().out == ""
    assert without < -80 and loud > -45 and abs(seconds - SECONDS) < 0.25, (without, loud, seconds)
