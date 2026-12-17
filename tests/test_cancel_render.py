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
