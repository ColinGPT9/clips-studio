"""How far the one-time H.264 conversion has got (#309).

An AV1, VP9 or H.265 file is converted to H.264 once, before anything else
reads it. On a laptop that takes up to an hour, and it said nothing: the bar
sat at 15% and the time left, extrapolated from 15% of the whole job, grew
for as long as it ran. FFmpeg now reports its position (-progress pipe:1),
the stage carries the share converted, and the time left is the
conversion's own.
"""

import subprocess
import sys
import textwrap
import threading
import time

import pytest

from core import cancel

# Stands in for FFmpeg given -progress pipe:1: a block of key=value lines per
# step, the way FFmpeg prints them, then `progress=end`. With "forever" it
# keeps printing until it is killed.
FAKE_FFMPEG = textwrap.dedent("""
    import sys, time
    forever = sys.argv[1] == "forever"
    step = 0
    while True:
        step += 1
        micro = step * 2_000_000
        print("frame=%d" % (step * 60))
        print("out_time_us=N/A" if step == 1 else "out_time_us=%d" % micro)
        print("out_time_ms=%d" % micro)
        print("out_time=00:00:%02d.000000" % (step * 2))
        print("progress=continue")
        sys.stdout.flush()
        time.sleep(0.15)
        if not forever and step == 5:
            print("progress=end")
            break
""")


def _fake(mode: str) -> list[str]:
    return [sys.executable, "-c", FAKE_FFMPEG, mode]


def test_the_wait_reports_how_much_is_written():
    seen: list[float] = []
    r = cancel.run_until_done(_fake("finish"), poll=0.1, on_progress=seen.append)
    assert r.returncode == 0
    assert seen, "no progress was reported"
    assert seen == sorted(seen)  # never goes back
    assert seen[-1] == pytest.approx(10.0)  # 5 steps of 2 s, the last one always told
    assert all(0 < s <= 10 for s in seen)


def test_without_a_listener_nothing_changes():
    r = cancel.run_until_done(_fake("finish"), poll=0.1)
    assert r.returncode == 0 and r.stdout == ""


def test_a_broken_listener_never_stops_the_pass():
    def broken(_seconds):
        raise RuntimeError("listener bug")

    assert cancel.run_until_done(_fake("finish"), poll=0.1, on_progress=broken).returncode == 0


def test_cancel_still_stops_a_pass_that_reports_progress():
    seen: list[float] = []
    cancel.set_active("local_progress")
    threading.Timer(1.0, cancel.request_cancel, args=("local_progress",)).start()
    started = time.monotonic()
    try:
        with pytest.raises(cancel.CancelledError):
            cancel.run_until_done(_fake("forever"), poll=0.1, on_progress=seen.append)
    finally:
        cancel.clear("local_progress")
        cancel.set_active(None)
    assert time.monotonic() - started < 10
    assert seen  # it was reporting until it was stopped


def test_the_conversion_reports_a_share_of_the_video(monkeypatch, tmp_path):
    """ensure_h264_source turns FFmpeg's position into a share of the whole
    video, from FFprobe's duration, and asks FFmpeg for it."""
    from video import encoding

    src = tmp_path / "recording.mp4"
    src.write_bytes(b"av1")
    monkeypatch.setattr(encoding, "source_codec", lambda _p: "av1")
    monkeypatch.setattr(encoding, "media_duration", lambda _p: 100.0)
    commands: list[list[str]] = []

    def fake_run(cmd, poll=0.5, on_progress=None):
        commands.append(cmd)
        for seconds in (0.0, 25.0, 50.0, 100.0):
            on_progress(seconds)
            time.sleep(1.05)  # the conversion tells at most once a second
        (tmp_path / "recording.h264.tmp.mp4").write_bytes(b"h264")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(cancel, "run_until_done", fake_run)
    fractions: list[float] = []
    assert encoding.ensure_h264_source(src, on_progress=fractions.append)
    assert fractions == [0.0, 0.25, 0.5, 1.0]
    cmd = commands[0]
    assert "-nostdin" in cmd and "-nostats" in cmd
    assert cmd[cmd.index("-progress") + 1] == "pipe:1"
    assert src.read_bytes() == b"h264"


def test_the_stage_carries_the_share_converted(monkeypatch):
    """convert_slow_source emits the conversion stage with `fraction`."""
    pytest.importorskip("numpy")  # core.pipeline needs it; CI's light install has none
    from types import SimpleNamespace

    from core import pipeline, progress
    from video import encoding

    events: list[dict] = []
    monkeypatch.setattr(progress, "_handler", events.append)
    monkeypatch.setattr(encoding, "source_codec", lambda _p: "av1")

    def fake_convert(path, config, on_progress=None):
        on_progress(0.123456)
        return True

    monkeypatch.setattr(encoding, "ensure_h264_source", fake_convert)
    pipeline.convert_slow_source(SimpleNamespace(path="x.mp4", video_id="local_x"), {})
    assert events == [{"stage": "converting source to H.264", "video_id": "local_x"},
                      {"stage": "converting source to H.264", "video_id": "local_x", "fraction": 0.1235}]


def test_a_real_av1_file_reports_progress(tmp_path):
    """A real AV1 file through the bundled FFmpeg: the shares come out in
    order and end with the file converted."""
    from core.binaries import ffmpeg
    from video.encoding import ensure_h264_source, source_codec

    binary = ffmpeg()
    src = tmp_path / "av1.mp4"
    made = None
    for encoder in ("libsvtav1", "libaom-av1"):
        extra = ["-preset", "12"] if encoder == "libsvtav1" else ["-cpu-used", "8", "-row-mt", "1"]
        try:
            made = subprocess.run(
                [binary, "-y", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=640x360:rate=30",
                 "-f", "lavfi", "-i", "sine", "-t", "8", "-c:v", encoder, *extra, "-pix_fmt", "yuv420p",
                 "-c:a", "aac", "-shortest", str(src)], capture_output=True, timeout=300)
        except (OSError, subprocess.TimeoutExpired):
            pytest.skip("FFmpeg isn't available")
        if made.returncode == 0 and source_codec(src) == "av1":
            break
    else:
        pytest.skip("this FFmpeg has no AV1 encoder")
    fractions: list[float] = []
    assert ensure_h264_source(src, on_progress=fractions.append)
    assert source_codec(src) == "h264"
    assert fractions == sorted(fractions)
    assert all(0.0 <= f <= 1.0 for f in fractions)
