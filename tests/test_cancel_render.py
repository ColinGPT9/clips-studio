"""Cancel has to land inside a clip render, not after it (#364).

On a PC with no GPU a clip's tracking pass and its tracked crop each take
minutes, and three clips render at once. The only cancel checks were when a
clip started and between finished clips, so Cancel waited for every clip
already being made to render to the end. These tests mark the video being
processed as cancelled and check that both frame loops stop at once.
"""

import subprocess
import time

import pytest

np = pytest.importorskip("numpy")
pytest.importorskip("cv2")

from core import cancel  # noqa: E402
from core.binaries import ffmpeg  # noqa: E402


@pytest.fixture(autouse=True)
def clean_cancel_state():
    cancel.set_active(None)
    yield
    active = cancel.active_video()
    if active:
        cancel.clear(active)
    cancel.set_active(None)


@pytest.fixture(scope="module")
def clip(tmp_path_factory):
    """A 3-second 640x360 clip with sound, made locally."""
    out = tmp_path_factory.mktemp("cancel_render") / "clip.mp4"
    subprocess.run(
        [ffmpeg(), "-v", "error", "-y",
         "-f", "lavfi", "-i", "testsrc=size=640x360:rate=30:duration=3",
         "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
         "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(out)],
        check=True, capture_output=True,
    )
    return out


def test_tracking_stops_on_cancel_before_reading_a_frame(clip, monkeypatch):
    from video import tracker

    calls = []

    class Model:
        def __call__(self, *a, **k):
            calls.append(1)
            raise AssertionError("the model ran after Cancel")

        track = predict = __call__

    monkeypatch.setattr(tracker, "_get_model", lambda _name: Model())
    monkeypatch.setattr(tracker, "speech_envelope", lambda *_a, **_k: None, raising=False)
    cancel.set_active("vid")
    cancel.request_cancel("vid")

    with pytest.raises(cancel.CancelledError):
        tracker.compute_tracking(clip)
    assert calls == []


def test_tracked_crop_stops_on_cancel_and_writes_no_clip(clip, tmp_path, capsys):
    from video import cropper

    out = tmp_path / "out.mp4"
    cancel.set_active("vid")
    cancel.request_cancel("vid")

    started = time.monotonic()
    with pytest.raises(cancel.CancelledError):
        cropper._render_tracked(clip, [(0.0, 0.5), (3.0, 0.5)], out, None)
    assert time.monotonic() - started < 15
    # A Cancel is not a decoder failure: no CPU fallback was tried.
    assert "GPU decode unavailable" not in capsys.readouterr().out
    # FFmpeg was stopped, not left to finish a short clip that looks real.
    assert not out.exists() or out.stat().st_size < 1024


def test_tracked_crop_stops_partway_when_cancelled_mid_clip(clip, tmp_path, monkeypatch):
    """Cancel pressed while the frames are flowing: the next frame stops it."""
    from video import cropper

    out = tmp_path / "out.mp4"
    cancel.set_active("vid")
    seen = []
    real = cancel.check_active

    def check_then_cancel_on_frame_10():
        seen.append(1)
        if len(seen) == 10:
            cancel.request_cancel("vid")
        real()

    monkeypatch.setattr(cancel, "check_active", check_then_cancel_on_frame_10)
    with pytest.raises(cancel.CancelledError):
        cropper._render_tracked(clip, [(0.0, 0.5), (3.0, 0.5)], out, None)
    assert len(seen) == 10  # stopped on the frame Cancel came in, of 90


def test_a_render_that_is_not_cancelled_still_finishes(clip, tmp_path):
    from video import cropper

    out = tmp_path / "out.mp4"
    cancel.set_active("vid")
    cancel.request_cancel("other")  # a different video's Cancel is not this one's
    try:
        cropper._render_tracked(clip, [(0.0, 0.5), (3.0, 0.5)], out, None)
    finally:
        cancel.clear("other")
    assert out.exists() and out.stat().st_size > 1024


# ---- work beside the video being processed --------------------------------------------------
# An editor project build, a clip's preview and the Layout worker render on
# threads of their own while a video is being processed. Cancelling that
# video must not stop them partway: the editor said "This project could not
# be made" for a build the person never cancelled.


def _beside(work):
    """Run work() on a plain thread that marked itself as not the active
    video's, as server/kitty_editor_api.py run_builds does; what it raised."""
    import threading

    raised = []

    def run():
        cancel.ignore_active_video_here()
        try:
            work()
        except BaseException as e:  # handed back to the test
            raised.append(e)

    thread = threading.Thread(target=run)
    thread.start()
    thread.join(60)
    assert not thread.is_alive()
    return raised


def test_a_render_beside_a_cancelled_video_finishes(clip, tmp_path):
    from video import cropper

    out = tmp_path / "out.mp4"
    cancel.set_active("vid")
    cancel.request_cancel("vid")
    raised = _beside(lambda: cropper._render_tracked(clip, [(0.0, 0.5), (3.0, 0.5)], out, None))
    assert raised == []
    assert out.exists() and out.stat().st_size > 1024


def test_a_thread_started_by_work_beside_the_video_is_not_stopped_either():
    """The basketball framing reads its frames on a thread of its own and is
    handed a check to call there (sports/basketball/action.py)."""
    import threading

    cancel.set_active("vid")
    cancel.request_cancel("vid")
    outcome = []

    def framing():
        check = cancel.checker()
        child = threading.Thread(target=lambda: outcome.append(check()))
        child.start()
        child.join(10)

    assert _beside(framing) == []
    assert outcome == [None]
    # On the video's own threads the check still stops it.
    with pytest.raises(cancel.CancelledError):
        cancel.checker()()


def test_not_the_active_video_puts_the_thread_back():
    cancel.set_active("vid")
    cancel.request_cancel("vid")
    with cancel.not_the_active_video():
        cancel.check_active()
    with pytest.raises(cancel.CancelledError):
        cancel.check_active()


def test_a_cancelled_render_leaves_no_half_written_clip(tmp_path):
    """With no end card the render writes straight to the clip's own name, so
    the part FFmpeg wrote before the Cancel would sit there as a clip."""
    from video import cropper

    out = tmp_path / "clip_00001-00004.mp4"
    w, h = 320, 240
    cmd = [ffmpeg(), "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24",
           "-s", f"{w}x{h}", "-r", "30", "-i", "-",
           "-c:v", "libx264", "-preset", "ultrafast", "-f", "mpegts", str(out)]
    frame = np.zeros((h, w, 3), np.uint8).tobytes()

    def produce(write):
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            for _ in range(30):
                write(frame)
            if out.exists() and out.stat().st_size > 0:
                break
        assert out.exists(), "FFmpeg never started writing"
        raise cancel.CancelledError("vid")

    with pytest.raises(cancel.CancelledError):
        cropper._run_ffmpeg_piped(cmd, None, produce)
    assert not out.exists()
