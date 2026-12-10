"""The engine's own temp folder (core/apptemp.py).

Clips Kitty left folders in %TEMP%: the desktop app stops the engine with
taskkill /F, so nothing that cleans up at exit runs. The engine now keeps its
temp files in <data>/tmp, and each start removes what an engine that is no
longer running left there, and nothing else.
"""

import os
import socket
import subprocess
import sys
import tempfile
import time
import types
import urllib.request
from pathlib import Path

import pytest

from core import apptemp

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _restore(monkeypatch, tmp_path):
    """adopt() changes the process's temp folder: put everything back, and
    start each test from a %TEMP% of its own."""
    system = tmp_path / "system-temp"
    system.mkdir()
    for name in ("TMP", "TEMP", "TMPDIR", "MPLCONFIGDIR", "TORCHINDUCTOR_CACHE_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TEMP", str(system))
    monkeypatch.setenv("TMP", str(system))
    monkeypatch.setattr(tempfile, "tempdir", str(system))
    monkeypatch.setattr(apptemp, "_mine", None)
    monkeypatch.setattr(apptemp, "_system_temp", None)
    registered = []
    monkeypatch.setattr(apptemp.atexit, "register", lambda *a, **k: registered.append(a))
    yield system


def test_adopt_points_python_and_children_at_the_data_folder(tmp_path, _restore):
    data = tmp_path / "data"
    mine = apptemp.adopt(data)
    assert mine is not None and mine.parent == data / "tmp" and mine.is_dir()
    assert mine.name.startswith(f"run-{os.getpid()}-")
    for name in ("TMP", "TEMP", "TMPDIR"):
        assert os.environ[name] == str(mine)
    assert tempfile.gettempdir() == str(mine)
    assert Path(tempfile.mkdtemp()).parent == mine
    assert os.environ["MPLCONFIGDIR"] == str(data / "cache" / "matplotlib")
    assert os.environ["TORCHINDUCTOR_CACHE_DIR"] == str(data / "cache" / "torchinductor")
    assert apptemp.system_temp() == str(_restore)
    assert apptemp.adopt(data) == mine  # once per process


def test_a_child_process_writes_its_temp_files_there(tmp_path):
    mine = apptemp.adopt(tmp_path / "data")
    out = subprocess.run([sys.executable, "-c", "import tempfile; print(tempfile.gettempdir())"],
                         capture_output=True, text=True, check=True)
    assert Path(out.stdout.strip()) == mine


def test_a_user_matplotlib_folder_is_kept(tmp_path, monkeypatch):
    monkeypatch.setenv("MPLCONFIGDIR", str(tmp_path / "mine"))
    apptemp.adopt(tmp_path / "data")
    assert os.environ["MPLCONFIGDIR"] == str(tmp_path / "mine")


def test_the_frozen_matplotlib_hook_folder_leaves_temp(tmp_path, monkeypatch, _restore):
    """PyInstaller's pyi_rth_mplconfig makes %TEMP%/tmpXXXXXXXX at every start
    and removes it only at a clean exit, which the app never gives it."""
    hook = _restore / "tmpab12cd34"
    hook.mkdir()
    other = _restore / "tmpsomeoneelse"
    other.mkdir()
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setenv("MPLCONFIGDIR", str(hook))
    apptemp.adopt(tmp_path / "data")
    assert not hook.exists()
    assert other.is_dir()  # never anything else in %TEMP%
    assert os.environ["MPLCONFIGDIR"] == str(tmp_path / "data" / "cache" / "matplotlib")


def test_sweep_removes_only_what_dead_engines_left_in_our_folder(tmp_path, monkeypatch, _restore):
    data = tmp_path / "data"
    base = data / "tmp"
    dead = base / "run-111-1000"
    live = base / "run-222-2000"
    reused = base / "run-333-3000"   # its id now belongs to another program
    loose = base / "tmpk3j2"
    for folder in (dead, live, reused, loose):
        (folder / "x").mkdir(parents=True)
    (base / "stray.part").write_bytes(b"x")
    keep_out = [data / "clips" / "clip.mp4", data / "downloads" / "v.mp4", _restore / "theirs.tmp"]
    for f in keep_out:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x")
    starts = {222: 2000, 333: 9999}
    monkeypatch.setattr(apptemp, "_started", lambda pid: starts.get(pid))

    assert apptemp.sweep(data) == 4
    assert sorted(p.name for p in base.iterdir()) == ["run-222-2000"]
    assert all(f.is_file() for f in keep_out)


def test_without_psutil_every_run_folder_is_kept(tmp_path, monkeypatch):
    data = tmp_path / "data"
    (data / "tmp" / "run-111-1000").mkdir(parents=True)
    monkeypatch.setitem(sys.modules, "psutil", None)
    assert apptemp.sweep(data) == 0
    assert (data / "tmp" / "run-111-1000").is_dir()


def test_adopt_sweeps_but_keeps_its_own_folder(tmp_path, monkeypatch):
    data = tmp_path / "data"
    (data / "tmp" / "run-111-1000").mkdir(parents=True)
    monkeypatch.setattr(apptemp, "_started", lambda pid: 5000 if pid == os.getpid() else None)
    mine = apptemp.adopt(data)
    assert [p.name for p in (data / "tmp").iterdir()] == [mine.name]


def test_an_unwritable_data_folder_changes_nothing(tmp_path, _restore):
    blocked = tmp_path / "file"
    blocked.write_text("not a folder")
    assert apptemp.adopt(blocked) is None
    assert tempfile.gettempdir() == str(_restore)
    assert os.environ["TEMP"] == str(_restore)


def test_espeak_copy_stays_in_the_system_temp(tmp_path, monkeypatch, _restore):
    """The one thing meant to outlive a run in %TEMP%: the English-only copy
    of espeak-ng's data when ProgramData can't be used."""
    from voice import espeak_data

    monkeypatch.delenv("PROGRAMDATA", raising=False)
    monkeypatch.delenv("ALLUSERSPROFILE", raising=False)
    # Not Windows, so no C:\ProgramData to fall back on either.
    monkeypatch.setattr(espeak_data, "os", types.SimpleNamespace(name="posix", environ=os.environ))
    apptemp.adopt(tmp_path / "data")
    assert espeak_data._home() == _restore / "clips-kitty-espeak-ng-data"


def _port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _serve(data: Path, temp: Path, port: int) -> subprocess.Popen:
    env = {k: v for k, v in os.environ.items() if k not in ("TMPDIR", "MPLCONFIGDIR", "TORCHINDUCTOR_CACHE_DIR")}
    env.update(TEMP=str(temp), TMP=str(temp), CLIPS_STUDIO_DATA_DIR=str(data))
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    proc = subprocess.Popen([sys.executable, "main.py", "serve", "--port", str(port)], cwd=str(ROOT), env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
    deadline = time.time() + 120
    while time.time() < deadline:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2).read()
            return proc
        except OSError:
            if proc.poll() is not None:
                pytest.fail(f"the engine exited with {proc.returncode}")
            time.sleep(0.5)
    proc.kill()
    pytest.fail("the engine never answered")


def _force_stop(proc: subprocess.Popen) -> None:
    """How the desktop app stops the engine: taskkill /T /F, no clean exit."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/pid", str(proc.pid), "/T", "/F"], capture_output=True)
    else:
        proc.kill()
    proc.wait(30)


def test_an_engine_stopped_like_the_app_stops_it_leaves_nothing_in_temp(tmp_path):
    """Start the engine, make it use temp files, force-stop it as the desktop
    app does: %TEMP% stays empty, and the next start clears what the first
    one left in <data>/tmp."""
    pytest.importorskip("fastapi")
    pytest.importorskip("uvicorn")
    temp = tmp_path / "user-temp"
    temp.mkdir()
    data = tmp_path / "data"
    port = _port()
    first = _serve(data, temp, port)
    try:
        runs = list((data / "tmp").iterdir())
        assert len(runs) == 1
        (runs[0] / "scratch-from-a-job").mkdir()  # what a job in flight would hold
    finally:
        _force_stop(first)
    assert list(temp.iterdir()) == []

    second = _serve(data, temp, port)
    try:
        left = list((data / "tmp").iterdir())
    finally:
        _force_stop(second)
    assert len(left) == 1 and left[0] != runs[0]
    assert list(temp.iterdir()) == []


def _api(port: int, path: str, body: dict | None = None):
    import json

    request = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method="GET" if body is None else "POST",
                                     data=None if body is None else json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read())


@pytest.mark.skipif(not os.environ.get("CLIPS_KITTY_TEMP_PLAIN_RUN"),
                    reason="a whole plain run: set CLIPS_KITTY_TEMP_PLAIN_RUN to a short video file")
def test_a_plain_run_leaves_nothing_in_temp(tmp_path):
    """A plain run (a local file, default settings) start to finish, then the
    engine stopped as the app stops it: nothing new in %TEMP%, and nothing
    left in <data>/tmp after the next start. Needs the full engine (models,
    FFmpeg, Ollama), so it runs only when asked."""
    video = Path(os.environ["CLIPS_KITTY_TEMP_PLAIN_RUN"])
    temp = tmp_path / "user-temp"
    temp.mkdir()
    data = tmp_path / "data"
    port = _port()
    engine = _serve(data, temp, port)
    try:
        job = _api(port, "/videos/local", {"path": str(video)})["job_id"]
        _api(port, "/queue/resume", {})
        deadline = time.time() + 1800
        status = ""
        while time.time() < deadline:
            status = _api(port, f"/jobs/{job}")["status"]
            if status in ("done", "failed", "cancelled"):
                break
            time.sleep(5)
        assert status == "done"
        assert list((data / "clips").rglob("*.mp4"))
    finally:
        _force_stop(engine)
    assert list(temp.iterdir()) == []

    engine = _serve(data, temp, port)
    try:
        assert len(list((data / "tmp").iterdir())) == 1
        mine = next((data / "tmp").iterdir())
        assert list(mine.iterdir()) == []
    finally:
        _force_stop(engine)
    assert list(temp.iterdir()) == []
