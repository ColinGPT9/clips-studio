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
    assert "backend?.on('error'" in body or "backend.on('error'" in body
    assert "noteEngineLog(" in body
    # Dev mode still shows the engine in the developer's terminal.
    assert "stdio: 'inherit'" in body


def test_the_models_page_has_a_message_for_a_dead_engine():
    src = (RENDERER / "pages" / "Models.tsx").read_text(encoding="utf-8")
    assert "offlineReason(" in src
    assert "engine isn" in src
    assert "Ollama isn’t reachable" in src
