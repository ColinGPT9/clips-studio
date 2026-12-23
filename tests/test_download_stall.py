"""A YouTube download that gets no data (#219 #285 #331 #333 #338).

A connection that stays open but delivers nothing never times out and never
calls yt-dlp's progress hook: the job sat at "8%" forever and the queue
behind it never moved. sources/ytdlp_common.download_info watches for that
and asks once more over IPv4, keeping what was downloaded. An ordinary
download is asked exactly as before.

The downloads here are stand-ins for yt-dlp (no network, nothing to install):
each is handed the options the app would give yt-dlp and calls its hooks the
way yt-dlp does, or stops calling them, the way a stalled read does.
"""

import threading
import time

import pytest

from core import cancel, progress
from sources import ytdlp_common

URL = "https://www.youtube.com/watch?v=abcdefghijk"
VID = "abcdefghijk"
INFO = {"id": VID, "title": "t"}


@pytest.fixture
def fast(monkeypatch):
    monkeypatch.setattr(ytdlp_common, "STALL_SECONDS", 0.4)
    monkeypatch.setattr(ytdlp_common, "_TICK", 0.05)
    events: list = []
    progress.set_handler(events.append)
    yield events
    progress.set_handler(None)
    cancel.clear(VID)


def _opts():
    return {"format": "bv*+ba/b", "outtmpl": "x/%(id)s.%(ext)s", "quiet": True,
            **ytdlp_common.progress_opts(VID)}


def _report(opts, done, total=1000, name="x/abcdefghijk.f137.mp4.part"):
    for hook in opts["progress_hooks"]:
        hook({"status": "downloading", "downloaded_bytes": done, "total_bytes": total,
              "filename": name, "info_dict": {"format_id": "137"}})


def _stall(seconds=5.0):
    """A read that never returns to the hook: Python keeps running (as
    yt-dlp's socket code does between timeouts), but nothing arrives."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        time.sleep(0.01)
    raise AssertionError("the stall was never noticed")


def _watch_threads():
    return [t for t in threading.enumerate() if t.name == "download-watch"]


def _fake(monkeypatch, *steps):
    """extract_info replaced by `steps`, one per call, each given the options."""
    calls: list = []

    def extract_info(url, opts, *, download=False, process=True):
        calls.append(opts)
        return steps[len(calls) - 1](opts)

    monkeypatch.setattr(ytdlp_common, "extract_info", extract_info)
    return calls


def _steady(opts):
    for i in range(1, 21):          # 1 s of steady bytes, longer than the stall time
        _report(opts, i * 50)
        time.sleep(0.05)
    return INFO


def _stalls_after_bytes(opts):
    _report(opts, 300)
    _stall()


def test_an_ordinary_download_is_asked_once_and_exactly_as_before(fast, monkeypatch):
    opts = _opts()
    calls = _fake(monkeypatch, _steady)
    assert ytdlp_common.download_info(URL, opts, VID) is INFO
    assert len(calls) == 1
    asked = calls[0]
    assert "source_address" not in asked
    assert {k: v for k, v in asked.items() if not k.endswith("hooks")} == \
        {k: v for k, v in opts.items() if not k.endswith("hooks")}
    assert asked["progress_hooks"][0] is opts["progress_hooks"][0]
    assert not any(e.get("stage") == "download_retry" for e in fast)
    assert not _watch_threads()
    # Nothing was left pending for this thread to trip over later.
    end = time.monotonic() + 0.3
    while time.monotonic() < end:
        sum(range(100))


def test_a_stalled_download_is_asked_once_more_over_ipv4(fast, monkeypatch, capsys):
    opts = _opts()
    calls = _fake(monkeypatch, _stalls_after_bytes, _steady)
    assert ytdlp_common.download_info(URL, opts, VID) is INFO
    assert len(calls) == 2
    first, retry = calls
    assert "source_address" not in first
    assert retry["source_address"] == "0.0.0.0"
    # The same format and file names: the .part file is carried on.
    assert retry["format"] == opts["format"] and retry["outtmpl"] == opts["outtmpl"]
    stages = [e.get("stage") for e in fast]
    assert "download_retry" in stages
    # The retry's bytes are shown under the retry's label.
    assert stages[-1] == "download_retry" and fast[-1].get("fraction") is not None
    assert "trying once more over IPv4" in capsys.readouterr().out
    assert not _watch_threads()


def test_a_stall_before_any_byte_is_retried_too(fast, monkeypatch):
    calls = _fake(monkeypatch, lambda _o: _stall(), _steady)
    assert ytdlp_common.download_info(URL, _opts(), VID) is INFO
    assert len(calls) == 2 and calls[1]["source_address"] == "0.0.0.0"


def test_a_retry_with_short_quiet_stretches_finishes(fast, monkeypatch):
    """A quiet stretch shorter than the stall time on the IPv4 retry is ridden
    out as before."""
    def quiet_then_finishes(opts):
        time.sleep(0.2)             # under the stall time, before any byte
        _report(opts, 300)
        time.sleep(0.2)             # and again, after some
        return _steady(opts)

    # Room for a busy PC, where a 0.2 s sleep can take twice as long.
    monkeypatch.setattr(ytdlp_common, "STALL_SECONDS", 1.5)
    calls = _fake(monkeypatch, _stalls_after_bytes, quiet_then_finishes)
    assert ytdlp_common.download_info(URL, _opts(), VID) is INFO
    assert len(calls) == 2
    assert not _watch_threads()


def test_a_retry_that_stalls_too_stops_with_a_plain_message(fast, monkeypatch):
    """#331 #333: the queue no longer waits forever behind a download that
    gets no data over IPv4 either. There is no third try."""
    calls = _fake(monkeypatch, _stalls_after_bytes, _stalls_after_bytes)
    with pytest.raises(ValueError) as e:
        ytdlp_common.download_info(URL, _opts(), VID)
    assert str(e.value) == ytdlp_common.STALLED_TWICE
    assert "Check your internet connection" in str(e.value) and "Retry" in str(e.value)
    assert len(calls) == 2
    assert not _watch_threads()
    # A ValueError: the app's own words, shown as they are (failure_note adds nothing).
    assert ytdlp_common.failure_note(e.value) is None


def test_a_stall_landing_as_the_download_finishes_keeps_the_result(fast, monkeypatch):
    """The watch can fire in the moment after the call returns, and the
    exception land inside close() past where close() takes it back: the
    download had finished, so it is not asked again."""
    real_close = ytdlp_common._Watch.close
    fired = []

    def close(self):
        real_close(self)
        if not fired:
            fired.append(1)
            raise ytdlp_common.StalledDownload()

    monkeypatch.setattr(ytdlp_common._Watch, "close", close)
    calls = _fake(monkeypatch, _steady)
    assert ytdlp_common.download_info(URL, _opts(), VID) is INFO
    assert len(calls) == 1 and fired


def test_cancel_still_reaches_a_quiet_retry(fast, monkeypatch):
    def cancelled_on_retry(opts):
        _report(opts, 300)
        cancel.request_cancel(VID)
        _stall()

    calls = _fake(monkeypatch, _stalls_after_bytes, cancelled_on_retry)
    with pytest.raises(cancel.CancelledError):
        ytdlp_common.download_info(URL, _opts(), VID)
    assert len(calls) == 2
    assert not _watch_threads()


def test_a_download_after_a_look_that_needed_ipv4_starts_there(fast, monkeypatch):
    calls = _fake(monkeypatch, _steady)
    assert ytdlp_common.download_info(URL, _opts(), VID, ipv4=True) is INFO
    assert len(calls) == 1 and calls[0]["source_address"] == "0.0.0.0"


# ---- the look at the video before the download (the same "8%") ----------------------


def _fake_probe(monkeypatch, *steps):
    calls: list = []

    def extract_info(url, opts, *, download=False, process=True):
        assert download is False
        calls.append(opts)
        return steps[len(calls) - 1](opts)

    monkeypatch.setattr(ytdlp_common, "extract_info", extract_info)
    return calls


def test_an_ordinary_look_is_asked_once_and_as_before(fast, monkeypatch):
    calls = _fake_probe(monkeypatch, lambda _o: INFO)
    assert ytdlp_common.probe_info(URL, {"quiet": True}, VID) == (INFO, False)
    assert len(calls) == 1 and "source_address" not in calls[0]
    assert {k: v for k, v in calls[0].items() if not k.endswith("hooks")} == {"quiet": True}
    assert not any(e.get("stage") == "download_retry" for e in fast)
    assert not _watch_threads()


def test_a_look_with_no_answer_is_asked_once_more_over_ipv4(fast, monkeypatch):
    def slow_retry(_o):
        time.sleep(0.2)             # slow, but under the stall time
        return INFO

    # Room for a busy PC, where a 0.2 s sleep can take twice as long.
    monkeypatch.setattr(ytdlp_common, "STALL_SECONDS", 1.5)
    calls = _fake_probe(monkeypatch, lambda _o: _stall(), slow_retry)
    assert ytdlp_common.probe_info(URL, {"quiet": True}, VID) == (INFO, True)
    assert len(calls) == 2 and calls[1]["source_address"] == "0.0.0.0"
    assert any(e.get("stage") == "download_retry" for e in fast)
    assert not _watch_threads()


def test_a_look_with_no_answer_over_ipv4_either_stops_with_a_plain_message(fast, monkeypatch):
    calls = _fake_probe(monkeypatch, lambda _o: _stall(), lambda _o: _stall())
    with pytest.raises(ValueError, match="stopped twice"):
        ytdlp_common.probe_info(URL, {"quiet": True}, VID)
    assert len(calls) == 2
    assert not _watch_threads()


def test_cancel_reaches_a_look_with_no_answer(fast, monkeypatch):
    def cancelled(_o):
        cancel.request_cancel(VID)
        _stall()

    calls = _fake_probe(monkeypatch, cancelled)
    with pytest.raises(cancel.CancelledError):
        ytdlp_common.probe_info(URL, {"quiet": True}, VID)
    assert len(calls) == 1


def test_a_look_at_twitch_is_asked_as_ever(fast, monkeypatch):
    calls = _fake_probe(monkeypatch, lambda o: INFO)
    opts = {"quiet": True}
    assert ytdlp_common.probe_info("https://www.twitch.tv/videos/123", opts, VID) == (INFO, False)
    assert calls == [opts] and calls[0] is opts


def test_a_long_quiet_merge_is_not_a_stall(fast, monkeypatch):
    def merges(opts):
        _report(opts, 1000)
        for hook in opts["postprocessor_hooks"]:
            hook({"status": "started", "postprocessor": "Merger", "info_dict": {}})
        time.sleep(1.0)             # FFmpeg merging a long video sends nothing
        return INFO

    calls = _fake(monkeypatch, merges)
    assert ytdlp_common.download_info(URL, _opts(), VID) is INFO
    assert len(calls) == 1


@pytest.mark.parametrize("url", ["https://www.twitch.tv/videos/123", "https://kick.com/video/abc"])
def test_twitch_and_kick_are_asked_as_ever(fast, monkeypatch, url):
    opts = _opts()
    calls = _fake(monkeypatch, lambda o: INFO)
    assert ytdlp_common.download_info(url, opts, VID) is INFO
    assert calls == [opts] and calls[0] is opts


def test_cancel_reaches_a_stalled_download(fast, monkeypatch):
    def stalls_then_cancelled(opts):
        _report(opts, 300)
        cancel.request_cancel(VID)
        _stall()

    calls = _fake(monkeypatch, stalls_then_cancelled)
    started = time.monotonic()
    with pytest.raises(cancel.CancelledError):
        ytdlp_common.download_info(URL, _opts(), VID)
    assert len(calls) == 1          # no retry for a cancelled video
    assert time.monotonic() - started < 2
    assert not _watch_threads()


def test_the_retry_holds_the_bar_where_it_is():
    """No byte figure yet: the bar does not jump to the middle of the stage."""
    from server.jobs import Worker

    w = Worker.__new__(Worker)
    w._progress_lock = threading.Lock()
    w._progress = {7: {"started": time.time(), "fraction": 0.06, "stage": "download", "label": ""}}
    w._record_progress(7, {"stage": "download_retry"})
    assert w._progress[7]["fraction"] == pytest.approx(0.06)
    assert w._progress[7]["label"] == "Download stalled, trying again over IPv4"


# ---- the real yt-dlp against a local server that goes quiet -------------------------------


def test_real_ytdlp_resumes_the_part_file_after_a_stall(fast, monkeypatch, tmp_path):
    """The first connection sends part of the file and then nothing, holding
    the connection open; the retry asks for the rest with a Range request
    and the file comes out whole. Only localhost; the address the retry asks
    from (0.0.0.0) reaches it like any other."""
    pytest.importorskip("yt_dlp")
    import http.server

    body = bytes(range(256)) * 4096            # 1 MiB
    cut = 300 * 1024
    ranges: list = []
    release = threading.Event()

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_a):
            pass

        def do_GET(self):
            asked = self.headers.get("Range")
            ranges.append(asked)
            first = int(asked.split("=")[1].split("-")[0]) if asked else 0
            self.send_response(206 if asked else 200)
            self.send_header("Content-Type", "video/mp4")
            self.send_header("Content-Length", str(len(body) - first))
            if asked:
                self.send_header("Content-Range", f"bytes {first}-{len(body) - 1}/{len(body)}")
            self.end_headers()
            if len(ranges) == 2:          # the download's own request (the first is the extractor's look)
                self.wfile.write(body[:cut])
                self.wfile.flush()
                release.wait(30)                 # open, and silent
                return
            self.wfile.write(body[first:])

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/v.mp4"
        # Treated as a YouTube link for the watch; yt-dlp's generic extractor fetches it.
        monkeypatch.setattr(ytdlp_common, "_YOUTUBE", type("Any", (), {"search": staticmethod(lambda _u: True)}))
        # Long enough that a busy PC's slow start is not taken for the
        # stall; yt-dlp's own timeout above it, so the watch is what notices.
        monkeypatch.setattr(ytdlp_common, "STALL_SECONDS", 5.0)
        monkeypatch.setattr(ytdlp_common, "_TICK", 0.25)
        opts = {**ytdlp_common.progress_opts(VID), "outtmpl": str(tmp_path / "v.%(ext)s"),
                "quiet": True, "no_warnings": True, "socket_timeout": 15,
                "http_chunk_size": 0, "retries": 0, "noprogress": True}
        opts.pop("ffmpeg_location", None)
        info = ytdlp_common.download_info(url, opts, VID)
    finally:
        release.set()
        server.shutdown()
        server.server_close()
    assert info is not None
    assert (tmp_path / "v.mp4").read_bytes() == body
    assert ranges[1] is None
    # Asked from where the .part file ended (what yt-dlp had written of the
    # first connection's bytes), not from the start.
    assert ranges[-1].startswith("bytes=") and 0 < int(ranges[-1][6:-1]) <= cut
    assert any(e.get("stage") == "download_retry" for e in fast)
