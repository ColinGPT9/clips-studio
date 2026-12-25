"""A finished clip's sound lies where its picture is, right to the end, and is
saved at 48 kHz.

FFmpeg's loudnorm holds about three seconds back and hands over what is left
when the clip ends with the wrong time: up to 0.1 s too late, by the clip's
length. Every clip had a short hole there and played late to its end. It also
works at 192 kHz, which the AAC encoder took as 96 kHz."""

import array
import json
import shutil
import subprocess

import pytest

from core.models import ClipCandidate
from video import cutter, encoding
from video_editor import export
from video_editor.timeline import EditList

# Lengths whose rest over a tenth of a second differs: that is what the fault went by.
LENGTHS = [15.42, 7.3, 4.05, 2.2]


def _tools():
    from core import binaries

    ffmpeg, ffprobe = binaries.ffmpeg(), binaries.ffprobe()
    if not (shutil.which(ffmpeg) and shutil.which(ffprobe)):
        pytest.skip("needs FFmpeg")
    return ffmpeg, ffprobe


def _source(tmp_path, length, *, sound="", late=0.0):
    """A small video with a short beep every half second (at 0.25, 0.75, ...)
    over a quiet hum. `sound` goes over the sound before it is written;
    `late` starts the sound that much after the picture."""
    ffmpeg, _ = _tools()
    beeps = ("aevalsrc='if(lt(mod(t+0.25,0.5),0.01),0.5*sin(2*PI*1000*t),0.003*sin(2*PI*200*t))'"
             f":s=48000:d={length}")
    out = tmp_path / "source.mkv"
    subprocess.run([ffmpeg, "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size=320x180:rate=30:duration={length}",
                    "-itsoffset", str(late), "-f", "lavfi", "-i", beeps, *(["-af", sound] if sound else []),
                    "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "pcm_s16le", str(out)],
                   check=True, capture_output=True)
    return out


def _heard(path):
    """(sound rate, where each beep starts, the biggest hole between two bits
    of sound, where the sound ends), by the times in the file."""
    ffmpeg, ffprobe = _tools()
    said = json.loads(subprocess.run(
        [ffprobe, "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=sample_rate:frame=pts_time,nb_samples",
         "-of", "json", str(path)], check=True, capture_output=True, text=True).stdout)
    rate = int(said["streams"][0]["sample_rate"])
    raw = subprocess.run([ffmpeg, "-v", "error", "-i", str(path), "-map", "0:a:0", "-ac", "1", "-f", "s16le", "-"],
                         check=True, capture_output=True).stdout
    samples = array.array("h", raw[:len(raw) // 2 * 2])
    beeps, hole, at, end = [], 0.0, 0, None
    quiet_since = -1.0
    for frame in said["frames"]:
        starts, count = float(frame["pts_time"]), int(frame["nb_samples"])
        if end is not None:
            hole = max(hole, starts - end)
        for i in range(at, min(at + count, len(samples)), 4):
            when = starts + (i - at) / rate
            if abs(samples[i]) > 2500:
                if when - quiet_since > 0.1:
                    beeps.append(when)
                quiet_since = when
        at += count
        end = starts + count / rate
    return rate, beeps, hole, end


def _cut(monkeypatch, source, length, tmp_path):
    monkeypatch.setattr(cutter, "video_encoder_args", lambda *a, **k: encoding.CPU_ARGS)
    monkeypatch.setattr(cutter, "using_hardware_encoder", lambda: False)
    return cutter.cut_clip(source, ClipCandidate(start=0.0, end=length, score=80), tmp_path / "clip.mp4",
                           normalize=True, final=True)


@pytest.mark.parametrize("length", LENGTHS)
def test_a_clips_sound_has_no_hole_and_is_never_late(monkeypatch, tmp_path, length):
    clip = _cut(monkeypatch, _source(tmp_path, length), length, tmp_path)
    rate, beeps, hole, end = _heard(clip)

    assert rate == 48000
    assert hole < 0.002
    assert abs(end - length) < 0.03
    expected = [0.25 + 0.5 * n for n in range(int((length - 0.26) / 0.5) + 1)]
    assert len(beeps) == len(expected)
    assert max(abs(a - b) for a, b in zip(beeps, expected)) < 0.004


def test_a_sound_that_starts_late_still_does(monkeypatch, tmp_path):
    clip = _cut(monkeypatch, _source(tmp_path, 7.3, late=0.6), 7.3, tmp_path)
    _rate, beeps, hole, _end = _heard(clip)

    assert hole < 0.002
    assert abs(beeps[0] - 0.85) < 0.004 and abs(beeps[-1] - 6.85) < 0.004


def test_a_gap_in_the_sources_sound_moves_nothing_after_it(monkeypatch, tmp_path):
    """A stream's sound can miss a piece. What comes after it stays in its place."""
    source = _source(tmp_path, 9.1, sound="aselect='not(between(t,3,4))'")
    clip = _cut(monkeypatch, source, 9.1, tmp_path)
    _rate, beeps, hole, _end = _heard(clip)

    assert hole < 0.002
    assert not [b for b in beeps if 3.05 < b < 3.95]
    assert abs(beeps[-1] - 8.75) < 0.004


@pytest.mark.parametrize("edit", [
    EditList(duration=9.1, volume=0.9),
    EditList(duration=9.1, volume=0.9, fade_in=0.2),
], ids=["volume", "volume and a fade"])
def test_an_edited_clips_sound_too(monkeypatch, tmp_path, edit):
    monkeypatch.setattr(export, "video_encoder_args", lambda *a, **k: encoding.CPU_ARGS)
    source = _source(tmp_path, 9.1, sound="aselect='not(between(t,3,4))'")
    clip = export.apply_edits(source, edit, tmp_path / "edited.mp4", normalize=True, final=True)
    rate, beeps, hole, end = _heard(clip)

    assert rate == 48000
    assert hole < 0.002
    assert abs(beeps[0] - 0.25) < 0.004 and abs(beeps[-1] - 8.75) < 0.004
    assert abs(end - 9.1) < 0.03
