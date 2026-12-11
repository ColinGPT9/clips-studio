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
    """adopt() changes the process's environment and temp folder: snapshot
    both and put them back exactly (nothing leaks into later tests), and
    start each test from a %TEMP% of its own."""
    saved_env = dict(os.environ)
    saved_tempdir = tempfile.tempdir
    system = tmp_path / "system-temp"
    system.mkdir()
    for name in ("TMP", "TEMP", "TMPDIR", "MPLCONFIGDIR", "TORCHINDUCTOR_CACHE_DIR", apptemp.SYSTEM_TEMP_VAR):
        os.environ.pop(name, None)
    os.environ["TEMP"] = os.environ["TMP"] = str(system)
    tempfile.tempdir = str(system)
    monkeypatch.setattr(apptemp, "_mine", None)
    monkeypatch.setattr(apptemp, "_system_temp", None)
    monkeypatch.setattr(apptemp, "_sweeper", None)
    registered = []
    monkeypatch.setattr(apptemp.atexit, "register", lambda *a, **k: registered.append(a))
    try:
        yield system
    finally:
        apptemp.wait_for_sweep(30)
        os.environ.clear()
        os.environ.update(saved_env)
        tempfile.tempdir = saved_tempdir


def _run(base: Path, pid: int, started: int, machine: str | None = None, marker: bool = True,
         ticks: int | None = None) -> Path:
    """A run folder as adopt() makes it (with its marker), or a look-alike."""
    import json

    folder = base / f"run-{pid}-{started}"
    (folder / "x").mkdir(parents=True)
    if marker:
        info = {"app": "clips-kitty", "pid": pid, "started": started,
                "machine": apptemp.machine() if machine is None else machine}
        if ticks is not None:
            info["ticks"] = ticks
        (folder / apptemp.MARKER).write_text(json.dumps(info), encoding="utf-8")
    return folder


def _junction(link: Path, target: Path) -> None:
    if os.name == "nt":
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)
    else:
        link.symlink_to(target, target_is_directory=True)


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
    assert os.environ[apptemp.SYSTEM_TEMP_VAR] == str(_restore)
    assert (mine / apptemp.MARKER).is_file()
    assert apptemp.adopt(data) == mine  # once per process


def test_the_environment_is_put_back_after_each_test():
    """Runs after the test above in this file: nothing adopt() set there
    (its run folder, its cache folders) is left in this process."""
    for name in ("TMP", "TEMP", "TMPDIR", "MPLCONFIGDIR", "TORCHINDUCTOR_CACHE_DIR", apptemp.SYSTEM_TEMP_VAR):
        value = os.environ.get(name, "")
        assert "run-" not in value and os.path.join("data", "cache") not in value, name


def test_a_child_engine_keeps_the_real_system_temp(tmp_path, _restore, monkeypatch):
    """The render worker's --run-job child starts with TMP = its parent's run
    folder; its system temp is still the one the first engine started with."""
    parent_run = tmp_path / "data" / "tmp" / "run-1-1"
    parent_run.mkdir(parents=True)
    os.environ["TEMP"] = os.environ["TMP"] = str(parent_run)
    os.environ[apptemp.SYSTEM_TEMP_VAR] = str(_restore)
    tempfile.tempdir = str(parent_run)
    mine = apptemp.adopt(tmp_path / "data")
    assert mine is not None and mine != parent_run
    assert apptemp.system_temp() == str(_restore)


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


def test_sweep_removes_only_dead_engines_run_folders(tmp_path, monkeypatch, _restore):
    data = tmp_path / "data"
    base = data / "tmp"
    _run(base, 111, 1000)              # dead
    _run(base, 222, 2000)              # still running
    _run(base, 333, 3000)              # its id now belongs to another program
    keep_out = [data / "clips" / "clip.mp4", data / "downloads" / "v.mp4", _restore / "theirs.tmp"]
    for f in keep_out:
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x")
    starts = {222: 2000, 333: 9999}
    monkeypatch.setattr(apptemp, "_started", lambda pid: starts.get(pid))

    assert apptemp.sweep(data) == 2
    assert sorted(p.name for p in base.iterdir()) == ["run-222-2000"]
    assert all(f.is_file() for f in keep_out)


def test_a_clock_step_never_sweeps_a_live_linux_engine(tmp_path, monkeypatch):
    """On Linux psutil's start time moves when the clock is stepped (NTP, a
    WSL2 VM waking up), so a live engine could look like another program.
    The start in ticks since boot is compared instead, and it never moves."""
    data = tmp_path / "data"
    base = data / "tmp"
    live = _run(base, 222, 2000, ticks=50_000)        # running; the clock jumped 90 s
    reused = _run(base, 333, 3000, ticks=60_000)      # its id now belongs to another program
    gone = _run(base, 444, 4000, ticks=70_000)        # no such process any more
    monkeypatch.setattr(apptemp, "_started", lambda pid: {222: 2090, 333: 3000}.get(pid))
    monkeypatch.setattr(apptemp, "_ticks", lambda pid: {222: 50_000, 333: 61_234}.get(pid))

    assert apptemp.sweep(data) == 2
    assert live.is_dir() and not reused.exists() and not gone.exists()


def test_start_ticks_are_read_from_proc_stat(monkeypatch, tmp_path):
    """Field 22 of /proc/<pid>/stat, counted after the last ")" because the
    process name may hold spaces and brackets; None anywhere else."""
    fields = ["S"] + [str(n) for n in range(4, 22)] + ["987654", "0", "0"]
    stat_file = tmp_path / "stat"
    stat_file.write_text("4242 (py (x) y) " + " ".join(fields) + "\n")
    real_path = apptemp.Path
    monkeypatch.setattr(apptemp.sys, "platform", "linux")
    monkeypatch.setattr(apptemp, "Path", lambda p: stat_file if p == "/proc/4242/stat" else real_path("/nonexistent-proc") / p.strip("/"))
    assert apptemp._ticks(4242) == 987654
    assert apptemp._ticks(4243) is None
    monkeypatch.setattr(apptemp.sys, "platform", "win32")
    assert apptemp._ticks(4242) is None


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux /proc only")
def test_a_real_linux_engine_marker_holds_its_start_ticks(tmp_path, _restore):
    import json

    mine = apptemp.adopt(tmp_path / "data")
    info = json.loads((mine / apptemp.MARKER).read_text(encoding="utf-8"))
    assert info["ticks"] == apptemp._ticks(os.getpid()) > 0
    assert apptemp._alive(os.getpid(), info["started"] + 100, info["ticks"])
    assert not apptemp._alive(os.getpid(), info["started"], info["ticks"] + 1)


def test_a_data_folder_on_a_whole_drive_keeps_everything_not_ours(tmp_path, monkeypatch):
    """data_dir = D:\\ makes <data>/tmp = D:\\tmp, someone else's folder: only
    our own marked run folders may go, never loose files, other folders,
    look-alike names without our marker, or a marker that doesn't match."""
    import json

    data = tmp_path / "drive"
    base = data / "tmp"
    base.mkdir(parents=True)
    (base / "notes.txt").write_text("theirs")
    (base / "stray.part").write_bytes(b"x")
    (base / "tmpk3j2" / "x").mkdir(parents=True)
    (base / "build" / "x").mkdir(parents=True)
    _run(base, 111, 1000, marker=False)                 # our name, no marker
    wrong = _run(base, 112, 1000)                       # marker for another folder
    (wrong / apptemp.MARKER).write_text(json.dumps({"app": "clips-kitty", "pid": 9, "started": 9,
                                                    "machine": apptemp.machine()}))
    bad = _run(base, 113, 1000, marker=False)           # a marker that isn't ours
    (bad / apptemp.MARKER).write_text("not json")
    (base / "run-114-1000").write_text("a file, not a folder")
    gone = _run(base, 115, 1000)                        # ours, dead: the only one that goes
    monkeypatch.setattr(apptemp, "_started", lambda pid: None)

    assert apptemp.sweep(data) == 1
    assert not gone.exists()
    assert sorted(p.name for p in base.iterdir()) == [
        "build", "notes.txt", "run-111-1000", "run-112-1000", "run-113-1000", "run-114-1000",
        "stray.part", "tmpk3j2"]


def test_another_machines_run_folders_are_never_swept(tmp_path, monkeypatch):
    """Two PCs or containers on one data folder: a pid from the other machine
    says nothing about this one, so its folders always stay."""
    base = tmp_path / "data" / "tmp"
    other = _run(base, 111, 1000, machine="another-pc")
    monkeypatch.setattr(apptemp, "_started", lambda pid: None)
    assert apptemp.sweep(tmp_path / "data") == 0
    assert other.is_dir()


def test_links_and_junctions_are_never_followed_or_removed(tmp_path, monkeypatch):
    """A run-named junction (even one pointing at a folder that holds a valid
    marker), a tmp folder that is itself a junction to shared scratch, and a
    junction inside one of our dead run folders: nothing outside goes."""
    shared = tmp_path / "shared-scratch"
    shared.mkdir()
    (shared / "theirs.txt").write_text("theirs")
    target = _run(tmp_path / "elsewhere", 111, 1000)
    data = tmp_path / "data"
    data.mkdir()
    _junction(data / "tmp", shared)                     # <data>/tmp -> shared scratch
    _junction(shared / "run-111-1000", target)          # a run-named junction
    dead = _run(shared, 222, 2000)
    _junction(dead / "inner", target)                   # a junction inside our folder
    monkeypatch.setattr(apptemp, "_started", lambda pid: None)

    assert apptemp.sweep(data) == 1
    assert not dead.exists()
    assert (shared / "theirs.txt").read_text() == "theirs"
    assert (shared / "run-111-1000").exists()
    assert (target / apptemp.MARKER).is_file() and (target / "x").is_dir()


def test_the_sweep_runs_in_the_background(tmp_path, monkeypatch):
    """adopt() returns without waiting for the sweep, so /health answers at once."""
    import threading

    gate = threading.Event()
    dead = _run(tmp_path / "data" / "tmp", 111, 1000)
    real = apptemp.sweep

    def slow(*a, **k):
        gate.wait(10)
        return real(*a, **k)

    monkeypatch.setattr(apptemp, "sweep", slow)
    monkeypatch.setattr(apptemp, "_started", lambda pid: 5000 if pid == os.getpid() else None)
    mine = apptemp.adopt(tmp_path / "data")
    assert mine is not None and dead.is_dir()   # adopt() is back, the sweep still waits
    assert not apptemp.wait_for_sweep(0.05)
    gate.set()
    assert apptemp.wait_for_sweep(10)
    assert not dead.exists()


def test_without_psutil_every_run_folder_is_kept(tmp_path, monkeypatch):
    data = tmp_path / "data"
    _run(data / "tmp", 111, 1000)
    monkeypatch.setitem(sys.modules, "psutil", None)
    assert apptemp.sweep(data) == 0
    assert (data / "tmp" / "run-111-1000").is_dir()


def test_adopt_sweeps_but_keeps_its_own_folder(tmp_path, monkeypatch):
    data = tmp_path / "data"
    _run(data / "tmp", 111, 1000)
    monkeypatch.setattr(apptemp, "_started", lambda pid: 5000 if pid == os.getpid() else None)
    mine = apptemp.adopt(data)
    assert apptemp.wait_for_sweep(30)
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


def _fake_cli(monkeypatch, tmp_path, seen: list):
    """Their CLI, faked: each run records its TMP and leaves a Chrome-like
    profile there, as their render's headless Chrome does."""
    from video import hyperframes as hf

    root = tmp_path / "vendor-hf"
    script = hf.cli_script(root)
    script.parent.mkdir(parents=True)
    script.write_text("// their CLI", encoding="utf-8")
    monkeypatch.setenv("CLIPS_STUDIO_HYPERFRAMES", str(root))
    monkeypatch.setattr(hf, "node_or_error", lambda: "node-test")
    monkeypatch.setattr(hf, "env", lambda root=None, base=None: dict(os.environ))
    monkeypatch.setattr(hf, "sleep", lambda s: None)

    def leave_profile(env):
        seen.append(Path(env["TMP"]))
        assert env["TEMP"] == env["TMP"] == env.get("TMPDIR", env["TMP"])
        (Path(env["TMP"]) / "puppeteer_dev_chrome_profile-x" / "Default").mkdir(parents=True)

    def spawn(cmd, cwd=None, env=None, **kw):
        leave_profile(env)
        return subprocess.CompletedProcess(cmd, 0, "", "")

    class Proc:
        def __init__(self, env):
            leave_profile(env)
            self.stdout = iter(())

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(hf, "spawn", spawn)
    monkeypatch.setattr(hf, "popen", lambda cmd, env=None, **kw: Proc(env))
    return hf


def test_each_hyperframes_run_gets_its_own_temp_folder_removed_after(tmp_path, monkeypatch):
    """An engine that runs for days must not collect a Chrome profile per render."""
    mine = apptemp.adopt(tmp_path / "data")
    seen: list[Path] = []
    hf = _fake_cli(monkeypatch, tmp_path, seen)
    hf.run_cli(["check"], cwd=tmp_path)
    hf.run_cli_live(["render", "-o", "x.mov"], cwd=tmp_path)
    hf.run_cli_live(["render", "-o", "y.mov"], cwd=tmp_path)
    assert len(seen) == 3 and len(set(seen)) == 3
    assert all(folder.parent == mine and folder.name.startswith("hf-") for folder in seen)
    assert not any(folder.exists() for folder in seen)
    assert sorted(p.name for p in mine.iterdir()) == [apptemp.MARKER]


def test_without_a_run_folder_hyperframes_keeps_the_temp_folder(tmp_path, monkeypatch, _restore):
    seen: list[Path] = []
    hf = _fake_cli(monkeypatch, tmp_path, seen)
    hf.run_cli(["check"], cwd=tmp_path)
    assert seen == [_restore]


def _port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _serve(data: Path, temp: Path, port: int) -> subprocess.Popen:
    env = {k: v for k, v in os.environ.items()
           if k not in ("TMPDIR", "MPLCONFIGDIR", "TORCHINDUCTOR_CACHE_DIR", apptemp.SYSTEM_TEMP_VAR)}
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


def _settled(folder: Path, count: int, wait: float = 30) -> list[Path]:
    """The folder's entries once the engine's background sweep is through
    (it has `count` entries), or as they are after `wait` seconds."""
    deadline = time.time() + wait
    while True:
        entries = list(folder.iterdir())
        if len(entries) == count or time.time() > deadline:
            return entries
        time.sleep(0.2)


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
        left = _settled(data / "tmp", 1)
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
        assert len(_settled(data / "tmp", 1)) == 1
        mine = next((data / "tmp").iterdir())
        assert [p.name for p in mine.iterdir()] == [apptemp.MARKER]
    finally:
        _force_stop(engine)
    assert list(temp.iterdir()) == []
