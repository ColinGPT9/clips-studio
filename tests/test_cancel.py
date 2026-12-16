"""Cancel has to land while a stage is running, not after it finishes.

Cancellation is cooperative: the API sets a flag and the pipeline unwinds at
the next check. That only works if something checks *often enough*. It did
not. The checks sat at stage boundaries, so pressing Cancel during the two
slowest stages did nothing until they completed on their own:

  * transcription — one call over the whole video, many minutes
  * scoring — one LLM call per chunk, and a 12b model makes each one long

The app showed "cancelling" and kept working for hours. Reported against a
2-hour video on gemma3:12b with 152 minutes remaining.

Neither `transcribe()` nor `find_clips()` receives a video id — one takes a
path, the other a list of segments — so the fix is `cancel.check_active()`,
which asks about the video the worker is processing right now.
"""

import time
from pathlib import Path

import pytest

from core import cancel


@pytest.fixture(autouse=True)
def clean_cancel_state():
    """Module-level state; leaking it between tests would be invisible and
    maddening."""
    cancel.set_active(None)
    yield
    active = cancel.active_video()
    if active:
        cancel.clear(active)
    cancel.set_active(None)


def test_check_active_passes_when_nothing_is_cancelled():
    cancel.set_active("vid1")
    cancel.check_active()  # must not raise


def test_check_active_raises_for_the_running_video():
    cancel.set_active("vid1")
    cancel.request_cancel("vid1")

    with pytest.raises(cancel.CancelledError):
        cancel.check_active()


def test_check_active_ignores_a_cancel_for_a_different_video():
    """Cancelling video B must not abort video A. The flag set survives, so
    a stale id from an earlier job could otherwise kill an unrelated run."""
    cancel.set_active("vid1")
    cancel.request_cancel("vid2")

    cancel.check_active()  # must not raise
    cancel.clear("vid2")


def test_check_active_is_quiet_when_nothing_is_running():
    """The API's re-render paths call into the same code with no job active."""
    cancel.set_active(None)
    cancel.request_cancel("vid1")

    cancel.check_active()  # must not raise
    cancel.clear("vid1")


def test_cancel_interrupts_a_long_transcription():
    """The reported bug, end to end.

    Whisper returns a generator and transcription happens as it is consumed.
    A fake generator stands in for that: cancel is requested part-way, and
    the loop must stop there rather than draining all 1000 segments.
    """
    from transcription import transcriber

    consumed = []

    class FakeWhisperSegment:
        def __init__(self, i):
            self.start, self.end, self.text, self.words = float(i), i + 1.0, f"line {i}", []

    def endless_segments():
        for i in range(1000):
            consumed.append(i)
            if i == 5:  # the user presses Cancel
                cancel.request_cancel("vid1")
            yield FakeWhisperSegment(i)

    class FakeInfo:
        duration, language = 1000.0, "en"

    class FakeModel:
        def transcribe(self, *a, **k):
            return endless_segments(), FakeInfo()

    cancel.set_active("vid1")

    with pytest.raises(cancel.CancelledError):
        _run_transcribe(transcriber, FakeModel(), tmp_target="vid1")

    # Stopped promptly rather than draining the generator.
    assert len(consumed) < 20, f"kept consuming after cancel: {len(consumed)} segments"
    cancel.clear("vid1")


def _run_transcribe(transcriber, model, tmp_target):
    """Drive transcribe() with a fake model, via the real code path."""
    import tempfile
    from pathlib import Path
    from unittest.mock import patch

    with tempfile.TemporaryDirectory() as td:
        with patch.object(transcriber, "_load_model", return_value=model):
            transcriber.transcribe(
                Path(td) / "video.mp4", tmp_target, Path(td), model_size="small", device="cpu"
            )


def test_cancel_interrupts_chunked_scoring():
    """Same failure in the analyze stage: one LLM call per chunk, so the
    check has to sit in the chunk loop."""
    from analysis import highlights
    from core.models import Segment

    calls = []

    class SlowBackend:
        name = "fake"

        def generate(self, prompt, *, json_mode=False):
            calls.append(1)
            if len(calls) == 2:  # cancel arrives during the second chunk
                cancel.request_cancel("vid1")
            return '{"clips": []}'

    # Long enough to chunk: chunk_seconds is 1200 by default.
    segments = [Segment(start=float(i * 30), end=float(i * 30 + 25), text=f"line {i}.")
                for i in range(300)]

    cancel.set_active("vid1")
    with pytest.raises(cancel.CancelledError):
        highlights.find_highlights(segments, SlowBackend(), chunk_seconds=600.0,
                                   long_video_threshold_seconds=100.0)

    assert len(calls) < 10, f"kept calling the model after cancel: {len(calls)}"
    cancel.clear("vid1")


def test_a_stuck_prefetch_does_not_wedge_the_job_queue():
    """One hung download must not stop the app processing anything, ever.

    wait_for used to be a bare join(). The single worker thread called it,
    a stalled Twitch fetch never returned, and the worker blocked there
    permanently — five jobs sat 'queued' with nothing in the UI to say why.
    A prefetch is best-effort, so it gets abandoned rather than waited on.
    """
    import threading

    # Imported as a module, not `from core.prefetch import ...`: the timeout
    # below is patched on the module object, and a name imported here would go
    # on holding the original value.
    import core.prefetch as pf

    p = pf.Prefetcher(Path("nonexistent.db"), Path("nonexistent"))
    never_finishes = threading.Event()
    t = threading.Thread(target=never_finishes.wait, daemon=True)
    t.start()
    try:
        p._thread, p._video_id = t, "vid1"
        original = pf._PREFETCH_JOIN_TIMEOUT
        pf._PREFETCH_JOIN_TIMEOUT = 0.2
        try:
            start = time.monotonic()
            p.wait_for("vid1")                 # must return despite the hang
            assert time.monotonic() - start < 5

            # And it must not block on the same dead thread a second time.
            start = time.monotonic()
            p.wait_for("vid1")
            assert time.monotonic() - start < 1
        finally:
            pf._PREFETCH_JOIN_TIMEOUT = original
    finally:
        never_finishes.set()
        t.join(timeout=5)


def test_waiting_for_a_different_video_returns_at_once():
    import threading

    # Module form, matching the test above — the other one patches a value on
    # the module, and mixing the two import styles for one module in a single
    # file is the kind of thing that quietly diverges later.
    import core.prefetch as pf

    p = pf.Prefetcher(Path("nonexistent.db"), Path("nonexistent"))
    never_finishes = threading.Event()
    t = threading.Thread(target=never_finishes.wait, daemon=True)
    t.start()
    try:
        p._thread, p._video_id = t, "vid1"
        start = time.monotonic()
        p.wait_for("vid2")          # not our video: nothing to wait for
        assert time.monotonic() - start < 1
    finally:
        never_finishes.set()
        t.join(timeout=5)


def test_waiting_on_a_background_pass_stops_when_the_video_is_cancelled():
    """#113: the job waited on its background passes (the whole video's sound
    and picture, the chat replay) with a plain join(), so six Cancels and a
    paused queue went unanswered on a 3h46m VOD."""
    import threading

    cancel.set_active("vid")
    slow = threading.Thread(target=time.sleep, args=(30,), daemon=True)
    slow.start()
    threading.Timer(0.3, cancel.request_cancel, args=("vid",)).start()
    started = time.monotonic()
    with pytest.raises(cancel.CancelledError):
        cancel.wait(slow, video_id="vid")
    assert time.monotonic() - started < 3


def test_waiting_keeps_its_timeout_and_returns_when_the_pass_is_done():
    import threading

    done = threading.Thread(target=time.sleep, args=(0.1,), daemon=True)
    done.start()
    cancel.wait(done, video_id="vid")
    assert not done.is_alive()
    slow = threading.Thread(target=time.sleep, args=(30,), daemon=True)
    slow.start()
    started = time.monotonic()
    cancel.wait(slow, timeout=0.5, video_id="vid")
    assert 0.4 < time.monotonic() - started < 2 and slow.is_alive()


def test_a_long_decode_is_stopped_when_the_video_is_cancelled():
    import sys
    import threading

    cancel.set_active("vid")
    # Writes a little every 0.1 s for a minute: a decode in progress.
    cmd = [sys.executable, "-c",
           "import sys, time\nfor _ in range(600):\n    sys.stdout.write('x' * 100); sys.stdout.flush(); time.sleep(0.1)"]
    threading.Timer(0.5, cancel.request_cancel, args=("vid",)).start()
    started = time.monotonic()
    with pytest.raises(cancel.CancelledError):
        cancel.run(cmd)
    assert time.monotonic() - started < 5


def test_a_decode_that_finishes_gives_its_output():
    import sys

    out = cancel.run([sys.executable, "-c", "import sys; sys.stdout.write('done'); sys.stderr.write('note')"])
    assert out.returncode == 0 and out.stdout == b"done" and out.stderr == b"note"


def _start_with_a_cancel_during_download(tmp_path, monkeypatch, active):
    """Runs process_video up to its first check, with Cancel pressed while
    the video downloads. `active` is the video the worker claimed, or None
    when nothing claimed it (a run from the command line)."""
    from types import SimpleNamespace

    pytest.importorskip("numpy")  # core.pipeline's imports; CI installs only the light ones
    pytest.importorskip("cv2")
    from core import pipeline
    from core.state import StateDB
    from main import BUNDLED_CONFIG, load_config

    config = load_config(BUNDLED_CONFIG)
    config = {**config, "paths": {**config["paths"], "data_dir": str(tmp_path)}}
    video = SimpleNamespace(video_id="local_stop", title="t", channel="c", duration=60.0,
                            path=tmp_path / "v.mp4", games=None)

    def download(*a, **k):
        cancel.request_cancel("local_stop")
        return video

    monkeypatch.setattr(pipeline, "_cached_or_download", download)
    monkeypatch.setattr(pipeline, "convert_slow_source", lambda *a, **k: None)
    cancel.set_active(active)
    try:
        pipeline.process_video("C:/v/stop.mp4", config, StateDB(tmp_path / "s.db"))
    finally:
        cancel.clear("local_stop")
        cancel.set_active(None)


def test_a_cancel_between_the_claim_and_the_pipeline_start_stops_the_run(tmp_path, monkeypatch):
    # The worker cleared the flag when it claimed the job (server/jobs.py);
    # a Stop pressed after that (right after AI Chat's Send) used to be wiped
    # by the pipeline's own fresh start, and the run went on.
    with pytest.raises(cancel.CancelledError):
        _start_with_a_cancel_during_download(tmp_path, monkeypatch, active="local_stop")


def test_a_run_nothing_claimed_still_starts_from_a_clean_slate(tmp_path, monkeypatch):
    # Outside the queue's worker the pipeline clears a stale flag as before;
    # the stubbed run then stops at its first real step, past the check.
    with pytest.raises(Exception) as e:
        _start_with_a_cancel_during_download(tmp_path, monkeypatch, active=None)
    assert not isinstance(e.value, cancel.CancelledError)
