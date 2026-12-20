"""A damaged PyTorch copy is named as one, with a reinstall as the remedy.

Reports came in of a torch\\lib folder with most of its DLLs missing, and of a
truncated DLL ("[WinError 193] ... torch\\lib\\shm.dll"). Preflight said
"running on CPU ... Nothing to do on your end", which is false: transcription
and tracking need PyTorch too, so the job failed later with a raw
"DLL load failed while importing _C" and no hint at all. Preflight now says
the install is incomplete, and a job failing that way carries the reinstall
hint. Everything else reads as before.
"""

import json
import sys
import threading
import time
import types

import pytest

from core import gpu, preflight
from core.gpu import REINSTALL_HINT, TORCH_NOT_LOADED, damaged_torch


@pytest.fixture(autouse=True)
def _fresh_device_choice(monkeypatch):
    """check_gpu() reads gpu_status(), which caches its answer for the
    process. Each test fakes cuda_usable() and must not see an earlier
    test's cached device."""
    monkeypatch.setattr(gpu, "_DEVICE", None)
    monkeypatch.setattr(gpu, "_REASON", None)
    monkeypatch.setattr(gpu, "_PINNED_REASON", None)

SHM = r"C:\Program Files\Clips Kitty\python\Lib\site-packages\torch\lib\shm.dll"


def _raised_in_torch(exc: BaseException) -> BaseException:
    """`exc` as raised from inside a file at ...\\torch\\__init__.py, the way
    `from torch._C import *` raises it: the message names no package."""
    code = compile("raise exc", r"C:\venv\Lib\site-packages\torch\__init__.py", "exec")
    try:
        exec(code, {"exc": exc})
    except BaseException as e:
        return e
    raise AssertionError("unreachable")


# --- the helper ---------------------------------------------------------------

def test_a_truncated_torch_dll_is_damaged_torch():
    err = OSError(f"[WinError 193] %1 is not a valid Win32 application. "
                  f"Error loading \"{SHM}\" or one of its dependencies.")
    assert damaged_torch(err)


def test_a_missing_torch_c_is_damaged_torch():
    err = _raised_in_torch(ImportError(
        "DLL load failed while importing _C: The specified module could not be found."))
    assert damaged_torch(err)


def test_it_is_found_through_a_wrapping_error():
    inner = OSError(f"[WinError 126] The specified module could not be found. "
                    f"Error loading \"{SHM}\" or one of its dependencies.")
    try:
        try:
            raise inner
        except OSError as e:
            raise RuntimeError("Tracking failed") from e
    except RuntimeError as outer:
        assert damaged_torch(outer)


@pytest.mark.parametrize("err", [
    # The same Windows failure from another library gets no PyTorch hint.
    ImportError("DLL load failed while importing cv2: The specified module could not be found."),
    OSError("[WinError 193] %1 is not a valid Win32 application: ctranslate2.dll"),
    # PyTorch named, but not a DLL failure.
    RuntimeError("torch\\lib is fine, CUDA out of memory"),
    ValueError("Unknown job type 'x'"),
    None,
])
def test_other_errors_are_not_damaged_torch(err):
    assert not damaged_torch(err)


# --- preflight ----------------------------------------------------------------

def test_preflight_names_a_damaged_install_instead_of_a_cpu_fallback(monkeypatch):
    monkeypatch.setattr(gpu, "cuda_usable", lambda: (False, f"{TORCH_NOT_LOADED} (OSError)"))
    monkeypatch.setattr(preflight.sys, "frozen", True, raising=False)
    check = preflight.check_gpu()
    assert check.ok is False
    assert check.blocking is False
    assert "running on CPU" not in check.detail
    assert "Nothing to do on your end" not in check.fix
    assert check.fix == REINSTALL_HINT


def test_preflight_from_source_says_to_install_the_requirements(monkeypatch):
    monkeypatch.setattr(gpu, "cuda_usable", lambda: (False, f"{TORCH_NOT_LOADED} (ImportError)"))
    monkeypatch.delattr(preflight.sys, "frozen", raising=False)
    check = preflight.check_gpu()
    assert check.ok is False and check.blocking is False
    assert check.fix == preflight.TORCH_FROM_SOURCE
    assert "pip install -r requirements.txt" in check.fix


@pytest.mark.parametrize("reason", [
    "RTX 9999 found, but it is newer than this build supports (sm_130)",
    "GTX 750 found, but it is older than this build supports (sm_50)",
    gpu.NO_GPU,
])
def test_preflight_reads_as_before_for_a_gpu_reason(monkeypatch, reason):
    monkeypatch.setattr(gpu, "cuda_usable", lambda: (False, reason))
    # gpu_status() also asks about an Intel GPU (#330); without torch (CI's
    # light install) that answer would read as a damaged install.
    monkeypatch.setattr(gpu, "xpu_usable", lambda: (False, gpu.NO_XPU))
    check = preflight.check_gpu()
    assert check.detail == f"{reason} — running on CPU"
    assert check.fix != REINSTALL_HINT


# --- a job that fails on it ---------------------------------------------------

def _run_failing_job(tmp_path, monkeypatch, exc):
    """Run one process job whose pipeline raises `exc`; return the job row."""
    pytest.importorskip("numpy")  # the worker's imports; CI's light install lacks it
    jobs = pytest.importorskip("server.jobs")
    from core import progress, queue
    from core.state import StateDB
    from main import BUNDLED_CONFIG, load_config

    monkeypatch.setattr("llm.manager.installed_models",
                        lambda host, timeout=15: [{"name": "gemma:7b", "size_gb": 3.0}])
    config = load_config(BUNDLED_CONFIG)
    config["paths"]["data_dir"] = str(tmp_path)
    config["llm"].update(backend="ollama/gemma:7b", ollama_host="http://127.0.0.1:11435")
    worker = jobs.Worker(config)
    worker.prefetch = types.SimpleNamespace(wait_for=lambda vid: None,
                                            maybe_start=lambda _db: None)

    def process_video(url, cfg, db, force=False):
        raise exc

    monkeypatch.setitem(sys.modules, "core.pipeline",
                        types.SimpleNamespace(process_video=process_video))
    monkeypatch.setattr(progress, "_handler", progress._handler)
    db = StateDB(tmp_path / "state.db")
    try:
        job_id = db.add_job("process", json.dumps({"url": "local:one"}), video_id="one")
        queue.set_paused(db, False)
        thread = threading.Thread(target=worker.run, daemon=True)
        thread.start()
        deadline = time.time() + 30
        while db.get_job(job_id)["status"] in ("queued", "running") and time.time() < deadline:
            time.sleep(0.05)
        worker.stop()
        thread.join(timeout=10)
        return db.get_job(job_id)
    finally:
        db.close()


def test_a_job_failing_on_damaged_torch_says_to_reinstall(tmp_path, monkeypatch):
    raw = "DLL load failed while importing _C: The specified module could not be found."
    job = _run_failing_job(tmp_path, monkeypatch, _raised_in_torch(ImportError(raw)))
    assert job["status"] == "failed"
    assert job["error"].startswith(REINSTALL_HINT)
    assert raw in job["error"]  # the original error is kept for a report


def test_any_other_failure_is_stored_as_before(tmp_path, monkeypatch):
    job = _run_failing_job(tmp_path, monkeypatch, RuntimeError("ffmpeg exited with 1"))
    assert job["status"] == "failed"
    assert job["error"] == "ffmpeg exited with 1"


@pytest.mark.parametrize("before, after", [("queued", "failed"), ("transcribed", "failed"), ("done", "done")])
def test_a_failed_jobs_video_is_not_left_looking_unfinished(tmp_path, monkeypatch, before, after):
    # The Dashboard's list said "queued" or "transcribed" for good.
    from core.state import StateDB

    def status(value=None):
        db = StateDB(tmp_path / "state.db")
        try:
            if value:
                db.upsert_video("one", title="One")
                db.set_video_status("one", value)
            return db.conn.execute("SELECT status FROM videos WHERE video_id = 'one'").fetchone()[0]
        finally:
            db.close()

    status(before)
    assert _run_failing_job(tmp_path, monkeypatch, RuntimeError("x"))["status"] == "failed"
    assert status() == after


# --- out of memory, not damaged (WinError 1455) ---------------------------------

CUDNN = r"C:\Program Files\Clips Kitty\python\Lib\site-packages\torch\lib\cudnn_cnn_infer64_8.dll"


def _paging_file_error() -> OSError:
    return OSError(f"[WinError 1455] The paging file is too small for this operation "
                   f"to complete. Error loading \"{CUDNN}\" or one of its dependencies.")


def test_a_paging_file_error_is_not_damaged_torch():
    # The files are fine: Windows ran short of memory. A reinstall won't help.
    err = _paging_file_error()
    assert not damaged_torch(err)
    assert gpu.torch_short_of_memory(err)


def test_a_damaged_copy_is_not_short_of_memory():
    err = OSError(f"[WinError 193] %1 is not a valid Win32 application. "
                  f"Error loading \"{SHM}\" or one of its dependencies.")
    assert not gpu.torch_short_of_memory(err)
    assert not gpu.torch_short_of_memory(RuntimeError("ffmpeg exited with 1"))
    assert not gpu.torch_short_of_memory(None)


def test_preflight_says_memory_for_a_paging_file_error(monkeypatch):
    monkeypatch.setattr(gpu, "cuda_usable",
                        lambda: (False, f"{TORCH_NOT_LOADED} (Windows ran out of memory)"))
    check = preflight.check_gpu()
    assert not check.ok and not check.blocking
    assert check.fix == gpu.LOW_MEMORY_HINT
    assert "incomplete" not in check.detail


def test_cuda_usable_names_memory_when_torch_import_runs_out(monkeypatch):
    import builtins

    real_import = builtins.__import__

    def fake_import(name, *args, **kwargs):
        if name == "torch":
            raise _paging_file_error()
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fake_import)
    usable, reason = gpu.cuda_usable()
    assert not usable
    assert reason == f"{TORCH_NOT_LOADED} (Windows ran out of memory)"


def test_a_job_failing_short_of_memory_says_so(tmp_path, monkeypatch):
    job = _run_failing_job(tmp_path, monkeypatch, _paging_file_error())
    assert job["status"] == "failed"
    assert job["error"].startswith(gpu.LOW_MEMORY_HINT)
    assert REINSTALL_HINT not in job["error"]
    assert "WinError 1455" in job["error"]
