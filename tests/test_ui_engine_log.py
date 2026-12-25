"""The engine keeps a log, and a dead engine is not reported as Ollama (#272, #341).

Two reporters saw the engine (api.exe) never start. The app spawned it with
its output thrown away and kept no log of it, so nobody could see why; and the
Models page said "Ollama isn't reachable" for any failure, which sent both of
them to check an Ollama that was fine.

Now the packaged engine's stderr (where Python's start-up errors and uvicorn's
own errors go; its per-request access lines go to stdout and stay out) is
written to <data>/logs/engine.log, the previous run's log kept as
engine.prev.log. The Models page asks /health when /models fails, and only
blames Ollama when the engine itself answers.

The file handling (ui/src/main/engineLog.ts) and the choice of message
(ui/src/renderer/src/lib/offlineReason.ts) have no Electron or React in them
and are run here under Node; the wiring is checked as text.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
MAIN = ROOT / "ui" / "src" / "main"
RENDERER = ROOT / "ui" / "src" / "renderer" / "src"


def _node() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node isn't available")
    return node


def _run(tmp_path, source: Path, body: str):
    """Run `body` (JavaScript with `m` the module) and return what it prints as JSON."""
    copy = tmp_path / source.name
    copy.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
    script = f"const m = await import({json.dumps(copy.as_uri())});{body}"
    r = subprocess.run([_node(), "--experimental-strip-types", "--no-warnings", "--input-type=module", "-e", script],
                       capture_output=True, text=True, encoding="utf-8", timeout=120)
    if r.returncode != 0 and "strip-types" in r.stderr:
        pytest.skip("this Node can't run TypeScript directly")
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def _open_and_write(tmp_path, logs: Path, text: str):
    body = (
        "const fs = await import('node:fs');"
        f"const fd = m.openEngineLog({json.dumps(str(logs))});"
        f"if (fd !== null) {{ fs.writeSync(fd, {json.dumps(text)}); fs.closeSync(fd); }}"
        "console.log(JSON.stringify(fd !== null));"
    )
    return _run(tmp_path, MAIN / "engineLog.ts", body)


def test_the_engine_log_is_made_with_its_folder(tmp_path):
    logs = tmp_path / "data" / "logs"
    assert _open_and_write(tmp_path, logs, "Traceback: boom\n") is True
    text = (logs / "engine.log").read_text(encoding="utf-8")
    assert "Clips Kitty started the engine" in text
    assert text.endswith("Traceback: boom\n")


def test_the_previous_run_is_kept_once_and_the_log_stays_bounded(tmp_path):
    logs = tmp_path / "logs"
    _open_and_write(tmp_path, logs, "first run\n")
    _open_and_write(tmp_path, logs, "second run\n")
    _open_and_write(tmp_path, logs, "third run\n")
    assert (logs / "engine.log").read_text(encoding="utf-8").endswith("third run\n")
    prev = (logs / "engine.prev.log").read_text(encoding="utf-8")
    assert prev.endswith("second run\n")
    assert "first run" not in prev


def test_no_log_when_the_folder_cannot_be_made(tmp_path):
    blocker = tmp_path / "logs"
    blocker.write_text("a file where the folder should be", encoding="utf-8")
    assert _open_and_write(tmp_path, blocker, "x") is False


def test_an_exit_is_noted_in_the_log(tmp_path):
    logs = tmp_path / "logs"
    _open_and_write(tmp_path, logs, "")
    _run(tmp_path, MAIN / "engineLog.ts",
         f"m.noteEngineLog({json.dumps(str(logs))}, 'engine exited with code 3');console.log('null');")
    assert (logs / "engine.log").read_text(encoding="utf-8").rstrip().endswith("engine exited with code 3")


def test_noting_with_no_folder_does_not_throw(tmp_path):
    blocker = tmp_path / "logs"
    blocker.write_text("x", encoding="utf-8")
    assert _run(tmp_path, MAIN / "engineLog.ts",
                f"m.noteEngineLog({json.dumps(str(blocker))}, 'x');console.log('true');") is True


@pytest.mark.parametrize("health_ok, expected", [(True, "ollama"), (False, "engine")])
def test_models_blames_ollama_only_when_the_engine_answers(tmp_path, health_ok, expected):
    health = "() => Promise.resolve({ ok: true })" if health_ok else "() => Promise.reject(new TypeError('Failed to fetch'))"
    assert _run(tmp_path, RENDERER / "lib" / "offlineReason.ts",
                f"console.log(JSON.stringify(await m.offlineReason({health})));") == expected


def test_the_packaged_engine_writes_its_stderr_to_the_log():
    src = (MAIN / "index.ts").read_text(encoding="utf-8")
    start = src.index("function startBackend")
    body = src[start:src.index("\nfunction ", start + 1)]
    packaged = body[body.index("if (app.isPackaged) {"):body.index("} else if")]
    assert "openEngineLog(" in packaged
    # stderr only: stdout carries a line for every request the engine serves.
    assert re.search(r"\[\s*'ignore'\s*,\s*'ignore'\s*,\s*log\s*\]", packaged)
    assert "stdio: 'ignore'," not in packaged
    assert "child?.on('error'" in body or "backend?.on('error'" in body
    assert "noteEngineLog(" in body
    # Dev mode still shows the engine in the developer's terminal.
    assert "stdio: 'inherit'" in body


def test_the_models_page_has_a_message_for_a_dead_engine():
    src = (RENDERER / "pages" / "Models.tsx").read_text(encoding="utf-8")
    assert "offlineReason(" in src
    assert "engine isn" in src
    assert "Ollama isn’t reachable" in src


# ---- #341 hardening: a restart once, Ollama's failures noted, setup says why --------------------

def test_a_restart_adds_to_the_log_and_keeps_the_run_before(tmp_path):
    logs = tmp_path / "logs"
    _open_and_write(tmp_path, logs, "run before\n")
    _open_and_write(tmp_path, logs, "crashed on start\n")
    _run(tmp_path, MAIN / "engineLog.ts",
         "const fs = await import('node:fs');"
         f"const fd = m.openEngineLog({json.dumps(str(logs))}, true);"
         "fs.writeSync(fd, 'second try\\n'); fs.closeSync(fd); console.log('null');")
    text = (logs / "engine.log").read_text(encoding="utf-8")
    assert "crashed on start" in text
    assert "Clips Kitty restarted the engine ---" in text
    assert text.endswith("second try\n")
    assert (logs / "engine.prev.log").read_text(encoding="utf-8").endswith("run before\n")


def test_ollama_failures_are_noted_in_its_log(tmp_path):
    logs = tmp_path / "logs"
    logs.mkdir()
    (logs / "ollama.log").write_text("ollama output\n", encoding="utf-8")
    _run(tmp_path, MAIN / "engineLog.ts",
         f"m.noteOllamaLog({json.dumps(str(logs))}, 'Clips Kitty could not start Ollama: spawn EPERM');console.log('null');")
    text = (logs / "ollama.log").read_text(encoding="utf-8")
    assert text.startswith("ollama output\n")
    assert text.rstrip().endswith("Clips Kitty could not start Ollama: spawn EPERM")
    blocker = tmp_path / "blocked"
    blocker.write_text("x", encoding="utf-8")
    assert _run(tmp_path, MAIN / "engineLog.ts",
                f"m.noteOllamaLog({json.dumps(str(blocker))}, 'x');console.log('true');") is True


@pytest.mark.parametrize("code, ran_ms, restarted, stopping, expected", [
    (1, 2_000, False, False, True),       # died on start-up: one more try
    (3221225477, 29_000, False, False, True),  # a Windows crash code, still early
    (1, 31_000, False, False, False),     # ran a while first: not a start-up failure
    (1, 2_000, True, False, False),       # already had its one restart: never loops
    (1, 2_000, False, True, False),       # this app stopped it (quit, update)
    (0, 2_000, False, False, False),      # a clean exit is not a failure
    (None, 2_000, False, False, False),   # killed by a signal
])
def test_the_engine_is_restarted_once_only_after_an_early_failure(tmp_path, code, ran_ms, restarted, stopping, expected):
    exit_ = {"code": code, "ranMs": ran_ms, "restarted": restarted, "stopping": stopping}
    assert _run(tmp_path, MAIN / "engineLog.ts",
                f"console.log(JSON.stringify(m.shouldRestartEngine({json.dumps(exit_)})));") is expected


def _function_body(src: str, name: str) -> str:
    start = src.index(f"function {name}")
    return src[start:src.index("\nfunction ", start + 1)]


def test_start_backend_restarts_the_installed_engine_once():
    body = _function_body((MAIN / "index.ts").read_text(encoding="utf-8"), "startBackend")
    assert "function startBackend(restart = false)" in body
    assert "openEngineLog(logDir, restart)" in body
    assert "shouldRestartEngine({" in body and "restarted: restart" in body
    assert "startBackend(true)" in body
    # Only the installed engine; a developer's own Python is left alone.
    assert body.index("if (!app.isPackaged) return") < body.index("startBackend(true)")
    # Stopped by this app (stopChildren lets go of it first) is not a crash.
    assert "backend !== child" in body and "quitting" in body
    assert "starting it once more" in body


def test_start_ollama_notes_its_failures_in_ollama_log():
    body = _function_body((MAIN / "index.ts").read_text(encoding="utf-8"), "startOllama")
    assert "noteOllamaLog(logDir, `Clips Kitty could not start Ollama" in body
    assert "noteOllamaLog(logDir, `--- Ollama exited with code" in body
    assert "ollama === child" in body
    # No fallback to a system Ollama on the default port.
    assert "11434" not in body


def test_the_logs_folder_is_opened_by_main_from_a_fixed_path():
    main = (MAIN / "index.ts").read_text(encoding="utf-8")
    handler = main[main.index("ipcMain.handle('open-logs-folder'"):]
    handler = handler[:handler.index("\n})\n")]
    assert "shell.openPath(dir)" in handler
    assert "appLogsFolder()" in handler
    # The page passes nothing, so it can't name another folder to open.
    assert "async () =>" in handler
    preload = (ROOT / "ui" / "src" / "preload" / "index.ts").read_text(encoding="utf-8")
    assert "openLogsFolder: (): Promise<boolean> => ipcRenderer.invoke('open-logs-folder')" in preload
    assert "logsFolder: (): Promise<string> => ipcRenderer.invoke('logs-folder')" in preload


def test_setup_says_when_the_engine_is_down_and_offers_its_logs():
    src = (RENDERER / "components" / "SetupWizard.tsx").read_text(encoding="utf-8")
    assert "give it a few seconds and try again" not in src
    catch = src[src.index("const refresh = useCallback"):]
    catch = catch[catch.index("} catch {"):catch.index("} finally {")]
    assert "offlineReason(api.health)" in catch
    assert "reason === 'engine'" in catch
    assert "The Clips Kitty engine isn’t running" in catch
    # The other branch: the engine answers, so it isn't called down.
    assert "The Clips Kitty engine is running, but its setup check" in catch
    assert "openLogsFolder" in src and "t('Open logs folder')" in src
    # The button only with the engine-down message.
    button = src.index("t('Open logs folder')")
    assert src.rfind("offline === 'engine' && (", 0, button) != -1
    # Just opened: most likely still starting, so no alarm yet.
    assert "t('Starting the Clips Kitty engine…')" in src
