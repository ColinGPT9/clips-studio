"""The in-app download of the speech model AMD and Intel cards use (#227, #296).

transcription/dml_whisper_download.py fetches the six ONNX files Whisper needs
on DirectML, on the person's click, into <data>/models/whisper-onnx/large-v3-turbo.
Here a stand-in HTTP server on a loopback port (8965-8969) serves small fake
files: a good download, a damaged file, a cut download that resumes, a server
that ignores Range, Cancel, a 404, no internet and a full disk. One check
streams the real 1.95 GB export through the stand-in when
CLIPS_KITTY_TEST_REAL_ONNX=1 and the export folder is on this PC.
"""

import errno
import hashlib
import http.server
import os
import shutil
import socket
import threading
import time
from pathlib import Path

import pytest

from transcription import dml_whisper_download as dl

PORTS = range(8965, 8970)


def _dw():
    """transcription/dml_whisper (it needs numpy, which CI's light install lacks)."""
    pytest.importorskip("numpy")
    from transcription import dml_whisper

    return dml_whisper


class _Server(http.server.ThreadingHTTPServer):
    # Windows lets a second socket share a port with SO_REUSEADDR, which would
    # send one test's requests to another's server when tests run in parallel.
    allow_reuse_address = False
# The real export, only when a developer points at it (never a fixed path).
_REAL_DIR = os.environ.get("CLIPS_KITTY_TEST_REAL_ONNX_DIR", "").strip()
REAL_EXPORT = Path(_REAL_DIR) if _REAL_DIR else None


# ---- the stand-in server --------------------------------------------------------------


class StandIn:
    """Serves `files` ({name: bytes}, or {name: Path}) under /m/, with Range.

    cut: {name: n} ends that file's first response after n bytes.
    ignore_range: answers every Range request with the whole file (200).
    slow: seconds to wait between 64 KB pieces.
    missing: names that answer 404."""

    def __init__(self, files):
        self.files = files
        self.cut: dict[str, int] = {}
        self.ignore_range = False
        self.slow = 0.0
        self.missing: set[str] = set()
        self.ranges: list[tuple[str, str | None]] = []
        stand_in = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                name = self.path.removeprefix("/m/")
                rng = self.headers.get("Range")
                stand_in.ranges.append((name, rng))
                if name in stand_in.missing or name not in stand_in.files:
                    self.send_error(404)
                    return
                body = stand_in.files[name]
                size = body.stat().st_size if isinstance(body, Path) else len(body)
                start = 0
                if rng and not stand_in.ignore_range:
                    start = int(rng.removeprefix("bytes=").split("-")[0])
                    self.send_response(206)
                    self.send_header("Content-Range", f"bytes {start}-{size - 1}/{size}")
                else:
                    self.send_response(200)
                self.send_header("Content-Length", str(size - start))
                self.end_headers()
                stop = size
                if name in stand_in.cut:
                    stop = min(size, start + stand_in.cut.pop(name))
                try:
                    if isinstance(body, Path):
                        with open(body, "rb") as f:
                            f.seek(start)
                            left = stop - start
                            while left > 0:
                                piece = f.read(min(8 * 1024 * 1024, left))
                                if not piece:
                                    break
                                self.wfile.write(piece)
                                left -= len(piece)
                    else:
                        pos = start
                        while pos < stop:
                            self.wfile.write(body[pos:min(stop, pos + 65536)])
                            pos += 65536
                            if stand_in.slow:
                                time.sleep(stand_in.slow)
                except (ConnectionError, OSError):
                    pass
                if stop < size:
                    self.close_connection = True

        # Parallel test workers share the five ports: wait for a free one.
        deadline = time.monotonic() + 60
        self.server = None
        while self.server is None:
            for port in PORTS:
                try:
                    self.server = _Server(("127.0.0.1", port), Handler)
                    break
                except OSError:
                    continue
            if self.server is None:
                if time.monotonic() > deadline:
                    pytest.skip("loopback ports 8965-8969 are all in use")
                time.sleep(0.2)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/m/"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def _fake(n: int, seed: int) -> bytes:
    return bytes((i * 31 + seed) % 251 for i in range(n))


FAKE = {"encoder.onnx": _fake(700_000, 1), "decoder.onnx": _fake(300_000, 2),
        "decoder_with_past.onnx": _fake(250_000, 3), "tokenizer.json": b'{"model": {}}',
        "preprocessor_config.json": b'{"feature_size": 128}', "generation_config.json": b'{"alignment_heads": []}'}


@pytest.fixture
def small(monkeypatch, tmp_path):
    """A small fake manifest served by the stand-in; yields (server, folder, job)."""
    manifest = tuple((n, len(b), hashlib.sha256(b).hexdigest()) for n, b in FAKE.items())
    monkeypatch.setattr(dl, "MANIFEST", manifest)
    monkeypatch.setattr(dl, "TOTAL_BYTES", sum(s for _n, s, _h in manifest))
    monkeypatch.setattr(dl, "SPARE_BYTES", 0)
    monkeypatch.setattr(dl, "TIMEOUT", 5.0)
    server = StandIn(dict(FAKE))
    monkeypatch.setenv(dl.ENV_URL, server.url)
    folder = tmp_path / "data" / "models" / "whisper-onnx" / "large-v3-turbo"
    job = dl.Download()
    yield server, folder, job
    job.cancel()
    job.wait(10)
    server.close()


def _run(job, folder):
    assert job.start(folder)
    job.wait(60)
    assert not job.running()
    return job.snapshot()


def _files(folder):
    return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


# ---- downloading ----------------------------------------------------------------------


def test_a_download_puts_every_file_in_place_checked(small):
    server, folder, job = small
    state = _run(job, folder)
    assert state["status"] == "done" and state["error"] is None and state["done"]
    assert state["completed"] == state["total"] == dl.TOTAL_BYTES
    assert _files(folder) == sorted(FAKE)                      # no .part left behind
    for name, body in FAKE.items():
        assert (folder / name).read_bytes() == body
    assert dl.missing(folder) == []


def test_files_already_there_are_not_fetched_again(small):
    server, folder, job = small
    folder.mkdir(parents=True)
    (folder / "encoder.onnx").write_bytes(FAKE["encoder.onnx"])
    _run(job, folder)
    assert "encoder.onnx" not in [n for n, _r in server.ranges]
    assert dl.missing(folder) == []


def test_a_damaged_file_is_refused_and_removed(small):
    server, folder, job = small
    server.files["decoder.onnx"] = _fake(300_000, 9)          # right size, wrong bytes
    state = _run(job, folder)
    assert state["status"] == "error"
    assert "decoder.onnx arrived damaged" in state["error"] and "Try again" in state["error"]
    assert not (folder / "decoder.onnx").exists() and not (folder / "decoder.onnx.part").exists()


def test_a_cut_download_carries_on_where_it_stopped(small):
    server, folder, job = small
    server.cut["encoder.onnx"] = 300_000
    state = _run(job, folder)
    assert state["status"] == "error" and state["error"] == dl.OFFLINE
    assert (folder / "encoder.onnx.part").stat().st_size == 300_000
    assert not (folder / "encoder.onnx").exists()

    job2 = dl.Download()
    state = _run(job2, folder)
    assert state["status"] == "done"
    assert ("encoder.onnx", "bytes=300000-") in server.ranges      # asked only for the rest
    assert (folder / "encoder.onnx").read_bytes() == FAKE["encoder.onnx"]
    assert _files(folder) == sorted(FAKE)


def test_a_server_that_ignores_range_starts_the_file_again(small):
    server, folder, job = small
    folder.mkdir(parents=True)
    (folder / "encoder.onnx.part").write_bytes(FAKE["encoder.onnx"][:200_000])
    server.ignore_range = True
    state = _run(job, folder)
    assert state["status"] == "done"
    assert (folder / "encoder.onnx").read_bytes() == FAKE["encoder.onnx"]


def test_a_part_file_with_wrong_bytes_is_caught_by_the_check(small):
    server, folder, job = small
    folder.mkdir(parents=True)
    (folder / "decoder.onnx.part").write_bytes(b"\0" * 1000)
    state = _run(job, folder)
    assert state["status"] == "error" and "decoder.onnx arrived damaged" in state["error"]
    assert not (folder / "decoder.onnx.part").exists()            # so the next try starts it clean
    assert _run(dl.Download(), folder)["status"] == "done"


def test_a_full_size_part_that_fails_its_check_is_downloaded_again_in_one_click(small):
    server, folder, job = small
    folder.mkdir(parents=True)
    (folder / "decoder.onnx.part").write_bytes(_fake(300_000, 9))     # right size, wrong bytes
    state = _run(job, folder)
    assert state["status"] == "done" and state["error"] is None
    assert state["completed"] == dl.TOTAL_BYTES
    assert (folder / "decoder.onnx").read_bytes() == FAKE["decoder.onnx"]
    assert ("decoder.onnx", None) in server.ranges                    # fetched whole, from the start
    assert _files(folder) == sorted(FAKE)


def test_bytes_left_counts_what_a_cut_download_already_has(small):
    server, folder, job = small
    assert dl.bytes_left(folder) == dl.TOTAL_BYTES
    folder.mkdir(parents=True)
    (folder / "encoder.onnx").write_bytes(FAKE["encoder.onnx"])
    (folder / "decoder.onnx.part").write_bytes(FAKE["decoder.onnx"][:100_000])
    expected = dl.TOTAL_BYTES - len(FAKE["encoder.onnx"]) - 100_000
    assert dl.bytes_left(folder) == expected
    _dw()                                       # status() reads the engine's folder setting (numpy)
    info = dl.status({"paths": {"data_dir": str(folder.parents[2])}}, job)
    assert info["missing_bytes"] == expected and info["missing_text"] == dl.size_text(expected)
    assert info["size_bytes"] == dl.TOTAL_BYTES                        # the full size is still given


def test_cancel_stops_and_keeps_what_came_so_resuming_works(small):
    server, folder, job = small
    server.slow = 0.05
    assert job.start(folder)
    deadline = time.monotonic() + 20
    while job.snapshot()["completed"] < 100_000 and time.monotonic() < deadline:
        time.sleep(0.02)
    assert job.cancel()
    job.wait(20)
    state = job.snapshot()
    assert state["status"] == "cancelled" and state["error"] == dl.CANCELLED and state["done"]
    assert not (folder / "encoder.onnx").exists()
    kept = (folder / "encoder.onnx.part").stat().st_size
    assert 0 < kept < len(FAKE["encoder.onnx"])
    assert not job.cancel()                                        # nothing running now

    server.slow = 0
    assert _run(dl.Download(), folder)["status"] == "done"
    assert ("encoder.onnx", f"bytes={kept}-") in server.ranges


def test_a_second_start_while_running_is_the_same_download(small):
    server, folder, job = small
    server.slow = 0.05
    assert job.start(folder)
    assert not job.start(folder)
    job.cancel()
    job.wait(20)


def test_a_404_says_the_files_are_not_there_yet(small):
    server, folder, job = small
    server.missing.add("encoder.onnx")
    state = _run(job, folder)
    assert state["status"] == "error" and state["error"] == dl.NOT_THERE


def test_no_internet_says_check_the_connection(small, monkeypatch):
    server, folder, job = small
    # A loopback port nothing listens on: the connection is refused.
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    monkeypatch.setenv(dl.ENV_URL, f"http://127.0.0.1:{port}/m/")
    state = _run(job, folder)
    assert state["status"] == "error" and state["error"] == dl.OFFLINE


def test_not_enough_space_is_said_before_anything_downloads(small, monkeypatch):
    server, folder, job = small
    monkeypatch.setattr(dl.shutil, "disk_usage", lambda p: shutil._ntuple_diskusage(10**12, 10**12 - 1000, 1000))
    state = _run(job, folder)
    assert state["status"] == "error"
    assert state["error"].startswith("Not enough free space") and "Free up some space" in state["error"]
    assert server.ranges == []


def test_a_disk_that_fills_up_part_way_says_so(small, monkeypatch):
    server, folder, job = small

    class Full:
        def __init__(self, path, mode):
            self.f = open(path, mode)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            self.f.close()

        def write(self, data):
            raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(dl, "_open_part", Full)
    state = _run(job, folder)
    assert state["status"] == "error" and "disk filled up" in state["error"] and "Free up some space" in state["error"]


# ---- the address ----------------------------------------------------------------------


def test_the_address_is_one_constant_with_an_override(monkeypatch):
    monkeypatch.delenv(dl.ENV_URL, raising=False)
    assert dl.base_url() == dl.BASE_URL
    assert dl.BASE_URL.startswith("https://huggingface.co/ColinGPT9/clips-studio-releases/resolve/main/")
    assert dl.BASE_URL.endswith("/models/whisper-onnx/large-v3-turbo-fp16-v1/")
    monkeypatch.setenv(dl.ENV_URL, "https://example.org/x")
    assert dl.base_url() == "https://example.org/x/"
    monkeypatch.setenv(dl.ENV_URL, "http://localhost:8965/m")
    assert dl.base_url() == "http://localhost:8965/m/"


@pytest.mark.parametrize("url", ["http://example.org/m/", "ftp://127.0.0.1/m/", "file:///C:/m/"])
def test_plain_http_is_refused_except_to_this_pc(monkeypatch, url):
    monkeypatch.setenv(dl.ENV_URL, url)
    with pytest.raises(dl.DownloadError):
        dl.base_url()


def test_the_manifest_has_every_file_the_engine_needs_at_the_export_sizes():
    names = [n for n, _s, _h in dl.MANIFEST]
    assert set(_dw().FILES) <= set(names) and "generation_config.json" in names
    assert all(len(h) == 64 and int(h, 16) >= 0 for _n, _s, h in dl.MANIFEST)
    assert dl.TOTAL_BYTES == 1_949_795_296
    assert dl.size_text(dl.TOTAL_BYTES) == "1.95 GB"


def test_the_download_goes_where_the_transcriber_looks(monkeypatch, tmp_path):
    dml_whisper = _dw()
    assert (dl.MODEL_NAME, dl.ENV_DIR) == (dml_whisper.MODEL_NAME, dml_whisper.ENV_DIR)
    monkeypatch.delenv(dml_whisper.ENV_DIR, raising=False)
    config = {"paths": {"data_dir": str(tmp_path / "data")}}
    assert dl.target_dir(config) == dml_whisper.onnx_dir(config)
    assert dl.target_dir(config) == tmp_path / "data" / "models" / "whisper-onnx" / "large-v3-turbo"


# ---- who is offered it ----------------------------------------------------------------


@pytest.fixture
def card(monkeypatch, tmp_path):
    """card(backend, forced=False): this PC's gpu_backend(); returns a config."""
    from core import gpu

    _dw()
    monkeypatch.delenv(dl.ENV_DIR, raising=False)

    def apply(backend, forced=False):
        monkeypatch.setattr(gpu, "gpu_backend", lambda config=None: backend)
        monkeypatch.setattr(gpu, "backend_preference", lambda config=None: "directml" if forced else "auto")
        return {"paths": {"data_dir": str(tmp_path / "data")}}

    return apply


AMD = ("directml", "AMD Radeon RX 9060 XT", 1)
INTEL = ("directml", "Intel(R) Arc(TM) B580 Graphics", 0)
NVIDIA_CUDA = ("cuda", "NVIDIA GeForce RTX 3060", 0)
NVIDIA_DML = ("directml", "NVIDIA GeForce RTX 3060", 0)
CPU = ("cpu", "No compatible GPU detected", None)


@pytest.mark.parametrize("backend, forced, expected", [
    (AMD, False, True), (INTEL, False, True), (NVIDIA_DML, True, True),
    (NVIDIA_CUDA, False, False), (NVIDIA_DML, False, False), (CPU, False, False), (CPU, True, False),
])
def test_only_amd_intel_or_forced_directml_is_offered_it(card, backend, forced, expected):
    config = card(backend, forced)
    assert dl.offered(config)[0] is expected
    info = dl.status(config)
    assert info["offered"] is expected and info["installed"] is False
    assert info["size_text"] == "1.95 GB" and info["download"]["status"] == "idle"


def test_whisper_set_to_the_cpu_or_another_size_is_not_offered_it(card):
    config = card(AMD)
    config["whisper"] = {"device": "cpu"}
    assert dl.offered(config)[0] is False
    config["whisper"] = {"model": "small"}
    assert dl.offered(config)[0] is False


def test_an_nvidia_or_cpu_only_pc_never_downloads_it(card):
    for backend in (NVIDIA_CUDA, NVIDIA_DML, CPU):
        job = dl.Download()
        with pytest.raises(dl.DownloadError):
            dl.start(card(backend), job)
        assert not job.running() and job.snapshot()["status"] == "idle"


def test_the_files_already_there_mean_nothing_to_download(card):
    config = card(AMD)
    folder = dl.target_dir(config)
    folder.mkdir(parents=True)
    for name, size, _h in dl.MANIFEST:
        with open(folder / name, "wb") as f:
            f.truncate(size)                   # sparse: the size is what status reads
    info = dl.status(config)
    assert info["installed"] and info["missing_bytes"] == 0
    job = dl.Download()
    assert dl.start(config, job) == {"started": False, "installed": True}
    assert not job.running()


def test_someone_with_their_own_model_folder_is_not_offered_it(card, monkeypatch, tmp_path):
    config = card(AMD)
    monkeypatch.setenv(dl.ENV_DIR, str(tmp_path / "mine"))
    info = dl.status(config)
    assert info["offered"] is False and info["folder"] == str(tmp_path / "mine")


# ---- preflight ------------------------------------------------------------------------


def test_preflight_shows_the_row_only_where_it_is_offered(card):
    from core import preflight

    for backend in (NVIDIA_CUDA, NVIDIA_DML, CPU):
        assert preflight.check_gpu_speech(card(backend)) is None
    config = card(AMD)
    row = preflight.check_gpu_speech(config)
    assert row.name == "gpu_speech" and not row.ok and not row.blocking
    assert "runs on the processor until" in row.detail and "1.95 GB" in row.detail and "Settings" in row.fix
    folder = dl.target_dir(config)
    folder.mkdir(parents=True)
    for name, size, _h in dl.MANIFEST:
        with open(folder / name, "wb") as f:
            f.truncate(size)
    row = preflight.check_gpu_speech(config)
    assert row.ok and "AMD Radeon RX 9060 XT" in row.detail


def test_preflight_says_what_is_left_after_a_cut_download(card):
    from core import preflight

    config = card(AMD)
    folder = dl.target_dir(config)
    folder.mkdir(parents=True)
    with open(folder / "encoder.onnx.part", "wb") as f:
        f.truncate(830_000_000)
    row = preflight.check_gpu_speech(config)
    assert not row.ok and "1.12 GB left of 1.95 GB" in row.detail


def test_a_failing_speech_check_never_takes_preflight_down(monkeypatch):
    from core import preflight

    def boom(config=None, job=None):
        raise RuntimeError("no")

    monkeypatch.setattr(dl, "status", boom)
    assert preflight.check_gpu_speech({}) is None


# ---- the routes -----------------------------------------------------------------------


@pytest.fixture
def client(tmp_path):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    pytest.importorskip("yaml")
    pytest.importorskip("numpy")
    from fastapi.testclient import TestClient

    from main import BUNDLED_CONFIG, load_config
    from server.api import create_app

    root = Path(__file__).resolve().parent.parent
    settings = tmp_path / "settings.yaml"
    shutil.copy(root / "config" / "settings.yaml", settings)
    config = load_config(BUNDLED_CONFIG)
    config["paths"]["data_dir"] = str(tmp_path / "data")
    return TestClient(create_app(config, settings), base_url="http://127.0.0.1")


def test_the_routes_on_an_nvidia_pc(client, card, monkeypatch):
    card(NVIDIA_CUDA)
    body = client.get("/models/gpu-speech").json()
    assert body["offered"] is False and body["size_bytes"] == dl.TOTAL_BYTES
    r = client.post("/models/gpu-speech/download")
    assert r.status_code == 409 and "nothing to download" in r.json()["detail"]
    assert client.post("/models/gpu-speech/cancel").json() == {"cancelled": False}


def test_the_routes_download_on_an_amd_pc(client, card, small, monkeypatch):
    server, _folder, job = small
    card(AMD)
    monkeypatch.setattr(dl, "JOB", job)
    assert client.get("/models/gpu-speech").json()["offered"] is True
    assert client.post("/models/gpu-speech/download").json()["started"] is True
    job.wait(60)
    body = client.get("/models/gpu-speech").json()
    assert body["download"]["status"] == "done" and body["installed"] is True


# ---- the transcriber picks the download up -------------------------------------------


def test_the_next_job_after_the_download_uses_the_card_without_a_restart(monkeypatch, tmp_path, card):
    import sys
    import types

    from core import dml
    from transcription import transcriber

    dml_whisper = _dw()
    config = card(AMD)
    dml._reset()
    made = []

    class WhisperModel:
        def __init__(self, name, device="cpu", compute_type="auto"):
            made.append(("ct2", device))

    monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=WhisperModel))
    monkeypatch.setattr(transcriber, "_cuda12_blas", lambda: ".")
    monkeypatch.setattr(dml_whisper, "make_model", lambda f, i, **k: made.append(("dml", str(f))) or "dml")
    transcriber._load_model("auto", "auto", config)
    assert made == [("ct2", "cpu")]
    folder = dl.target_dir(config)
    folder.mkdir(parents=True)
    for name, _s, _h in dl.MANIFEST:
        (folder / name).write_bytes(b"x")
    assert transcriber._load_model("auto", "auto", config) == "dml"
    assert made[-1] == ("dml", str(folder))
    dml._reset()


# ---- the real files -------------------------------------------------------------------


@pytest.mark.skipif(not (REAL_EXPORT and REAL_EXPORT.is_dir()),
                    reason="set CLIPS_KITTY_TEST_REAL_ONNX_DIR to the export folder (streams 1.95 GB)")
def test_the_real_export_streams_through_and_passes_the_pinned_checks(monkeypatch, tmp_path):
    server = StandIn({name: REAL_EXPORT / name for name, _s, _h in dl.MANIFEST})
    try:
        monkeypatch.setenv(dl.ENV_URL, server.url)
        folder = tmp_path / "large-v3-turbo"
        server.cut["encoder.onnx"] = 500 * 1024 * 1024      # cut once, so the real size resumes too
        job = dl.Download()
        assert _run(job, folder)["status"] == "error"
        state = _run(dl.Download(), folder)
        assert state["status"] == "done", state["error"]
        assert ("encoder.onnx", f"bytes={500 * 1024 * 1024}-") in server.ranges
        assert dl.missing(folder) == [] and _files(folder) == sorted(n for n, _s, _h in dl.MANIFEST)
        assert _dw().missing_files(folder) == []
    finally:
        server.close()
