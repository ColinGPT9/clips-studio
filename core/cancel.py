"""Cooperative cancellation for in-flight video processing.

The worker runs one video at a time in a thread. Killing a thread mid-FFmpeg
is unsafe, so cancellation is cooperative: the API marks a video_id cancelled,
and the pipeline checks at every stage boundary (and inside the download
progress hook and render loop), raising CancelledError to unwind cleanly.
"""

import subprocess
import threading
import time
from collections.abc import Callable
from contextlib import contextmanager

_lock = threading.Lock()
_cancelled: set[str] = set()
_active: str | None = None  # the video the worker is processing right now
# How many times each video has been cancelled since the app started. clear()
# leaves it: core/pipeline.py clears the flag as a run starts, so a Cancel
# pressed before then would otherwise leave no trace (core/remake.py).
_requested: dict[str, int] = {}
# Threads whose work is not the video being processed (check_active).
_here = threading.local()


def ignore_active_video_here() -> None:
    """From now on, check_active() never stops the calling thread: its work
    is not the video being processed, so that video's Cancel is not its."""
    _here.ignore_active = True


@contextmanager
def not_the_active_video():
    """ignore_active_video_here() for a block, for a thread that is not ours
    to keep (a web request's): the thread is as it was afterwards."""
    before = getattr(_here, "ignore_active", False)
    _here.ignore_active = True
    try:
        yield
    finally:
        _here.ignore_active = before


def _never() -> None:
    return None


def checker():
    """check_active as the calling thread sees it, for handing to code that
    calls it from a thread of its own (the basketball framing's frame
    reader). The ignore mark is per thread, so check_active itself, called
    there, would stop an editor build's work on a Cancel of the video being
    processed."""
    return _never if getattr(_here, "ignore_active", False) else check_active


def set_active(video_id: str | None) -> None:
    global _active
    with _lock:
        _active = video_id


def active_video() -> str | None:
    """The video currently being processed, or None. A video stuck in an
    in-progress DB status but NOT equal to this was orphaned by a crash/kill
    and is safe to delete."""
    with _lock:
        return _active


class CancelledError(Exception):
    """Raised inside the pipeline when its video has been cancelled."""


def request_cancel(video_id: str) -> None:
    with _lock:
        _cancelled.add(video_id)
        _requested[video_id] = _requested.get(video_id, 0) + 1


def times_requested(video_id: str | None) -> int:
    """How many times this video has been cancelled since the app started.
    Unlike is_cancelled(), clear() never resets it, so comparing it with an
    earlier reading tells whether a Cancel came in between."""
    with _lock:
        return _requested.get(video_id, 0) if video_id else 0


def is_cancelled(video_id: str) -> bool:
    with _lock:
        return video_id in _cancelled


def check(video_id: str) -> None:
    """Raise if this video was cancelled — call at stage boundaries."""
    if is_cancelled(video_id):
        raise CancelledError(video_id)


def check_active() -> None:
    """Raise if the video being processed right now has been cancelled.

    Stage boundaries are not enough. The two slowest stages — transcription
    and scoring — each run for many minutes in one call, and neither knows
    the video id: `transcribe()` is handed a path, `find_clips()` a list of
    segments. Cancel therefore did nothing until the whole stage finished,
    which on a long video with a big model is hours. The UI said
    "cancelling" and meant it; there was simply nobody listening.

    The worker runs one video at a time and already records which one, so
    deep code can ask "should I stop?" without a video id being threaded
    through every signature it sits behind.

    Cheap enough for a per-iteration call: one lock and a set lookup.

    Never raises in a thread that called ignore_active_video_here(): the
    editor's Layout worker (server/jobs.py), its project builds
    (server/kitty_editor_api.py) and a clip's preview render (server/api.py)
    run beside the video being processed, and a Cancel of that video is not
    a Cancel of their work. A thread they start calls checker() in theirs.
    """
    if getattr(_here, "ignore_active", False):
        return
    with _lock:
        current = _active
        stop = current is not None and current in _cancelled
    if stop:
        raise CancelledError(current)


def clear(video_id: str) -> None:
    with _lock:
        _cancelled.discard(video_id)


def wait(thread: threading.Thread, timeout: float | None = None, video_id: str | None = None) -> None:
    """thread.join(timeout), except that it stops waiting, raising
    CancelledError, as soon as the video is cancelled.

    The background passes over a whole video (its sound and picture, the chat
    replay) can run for many minutes on a long one, and a plain join() left
    Cancel unanswered for all of them: on a 3h46m Twitch VOD the person
    pressed Cancel six times and paused the queue while it carried on (#113)."""
    deadline = None if timeout is None else time.monotonic() + timeout
    while thread.is_alive():
        if video_id is not None:
            check(video_id)
        check_active()
        left = 0.5 if deadline is None else min(0.5, deadline - time.monotonic())
        if left <= 0:
            return
        thread.join(left)


def run(cmd: list[str]) -> subprocess.CompletedProcess:
    """subprocess.run(cmd, capture_output=True) for a long FFmpeg pass,
    except that the process is stopped and CancelledError raised as soon as
    the video being processed is cancelled, rather than decoding the rest of
    a long video for nobody."""
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    errors: list[bytes] = []
    reader = threading.Thread(target=lambda: errors.append(proc.stderr.read()), daemon=True)
    reader.start()
    chunks: list[bytes] = []
    try:
        while True:
            chunk = proc.stdout.read1(1 << 20)
            if not chunk:
                break
            chunks.append(chunk)
            check_active()
    except CancelledError:
        proc.kill()
        proc.wait()
        raise
    proc.wait()
    reader.join(5)
    return subprocess.CompletedProcess(cmd, proc.returncode, b"".join(chunks), errors[0] if errors else b"")


def run_until_done(cmd: list[str], poll: float = 0.5,
                   on_progress: Callable[[float], None] | None = None) -> subprocess.CompletedProcess:
    """subprocess.run(cmd, capture_output=True, text=True) for an FFmpeg pass
    that writes to a file, except that it stops FFmpeg and raises
    CancelledError as soon as the video being processed is cancelled.

    run() above checks between stdout chunks, but FFmpeg writing a file
    prints nothing on stdout, so it would wait out the whole pass. The
    one-time H.264 conversion of a long AV1 recording runs for an hour on a
    laptop, and Cancel and pause did nothing all that time (#309, #314,
    #332). Here the wait wakes every `poll` seconds to ask. Stderr is read
    on a thread so a chatty FFmpeg never stalls on a full pipe.

    `on_progress`, for a command given `-progress pipe:1`: called from this
    thread, at most once a wake-up, with how many seconds of the output
    FFmpeg has written so far (its out_time), so the window can show how far
    a long pass has got (#309). Without it stdout is thrown away as before."""
    check_active()
    proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE if on_progress else subprocess.DEVNULL,
                            stderr=subprocess.PIPE)
    errors: list[bytes] = []
    reader = threading.Thread(target=lambda: errors.append(proc.stderr.read()), daemon=True)
    reader.start()
    written = [-1.0]  # seconds of output so far, from the stdout thread
    progress_reader = None
    if on_progress:
        progress_reader = threading.Thread(target=_read_progress, args=(proc.stdout, written), daemon=True)
        progress_reader.start()
    told = -1.0

    def tell() -> None:
        nonlocal told
        if on_progress and written[0] > told:
            told = written[0]
            try:
                on_progress(told)
            except Exception:
                pass  # a broken listener must never stop the pass

    try:
        while True:
            try:
                proc.wait(timeout=poll)
                break
            except subprocess.TimeoutExpired:
                check_active()
                tell()
    except CancelledError:
        proc.kill()
        proc.wait()
        raise
    if progress_reader is not None:
        progress_reader.join(5)
    tell()
    reader.join(5)
    stderr = errors[0].decode("utf-8", "replace") if errors else ""
    return subprocess.CompletedProcess(cmd, proc.returncode, "", stderr)


def _read_progress(stream, written: list[float]) -> None:
    """FFmpeg's `-progress` lines ("key=value", one block a second) into
    written[0]: seconds of output so far. out_time_us is microseconds, and so
    is out_time_ms despite its name (an old FFmpeg quirk kept for scripts);
    N/A before the first frame is skipped."""
    for raw in iter(stream.readline, b""):
        key, _, value = raw.decode("utf-8", "replace").strip().partition("=")
        if key in ("out_time_us", "out_time_ms"):
            try:
                micro = int(value)
            except ValueError:
                continue
            if micro >= 0:
                written[0] = max(written[0], micro / 1_000_000)
