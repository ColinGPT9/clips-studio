"""The Gemini CLI extension: its file, the starter Gemini runs, and the zip for a release."""

import json
import re
import shutil
import subprocess
import zipfile
from pathlib import Path

import pytest

from scripts import build_gemini_extension

ROOT = Path(__file__).resolve().parents[1]
STARTER = ROOT / "integrations" / "gemini" / "start-mcp.js"
NODE = shutil.which("node")
needs_node = pytest.mark.skipif(NODE is None, reason="Node.js isn't installed here")


def _manifest() -> dict:
    return json.loads((ROOT / "gemini-extension.json").read_text(encoding="utf-8"))


def _node(code: str, *, said: str = "", cwd: Path | None = None) -> str:
    """Run a few lines of JavaScript with the starter loaded as `m`."""
    script = f"const m = require({json.dumps(str(STARTER))});\n{code}"
    done = subprocess.run([NODE, "-e", script], input=said.encode("utf-8"), capture_output=True, timeout=60, cwd=cwd)
    assert done.returncode == 0, done.stderr.decode("utf-8", "replace")
    return done.stdout.decode("utf-8")


def _answers(text: str) -> dict:
    return {a["id"]: a for a in map(json.loads, text.splitlines())}


def _ask(*messages: dict) -> str:
    return "".join(json.dumps({"jsonrpc": "2.0", **m}) + "\n" for m in messages)


HELLO = {"id": 1, "method": "initialize", "params": {"protocolVersion": "2025-03-26"}}


# ---- the file Google's gallery reads -----------------------------------------


def test_the_extension_file_is_what_gemini_expects():
    manifest = _manifest()
    assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", manifest["name"])
    assert re.fullmatch(r"\d+\.\d+\.\d+", manifest["version"])
    assert "Windows" in manifest["description"]  # the gallery shows this line to everyone
    server = manifest["mcpServers"]["clips-kitty"]
    assert "trust" not in server  # Gemini CLI refuses it in an extension
    [script] = server["args"]
    assert script.startswith("${extensionPath}/")
    assert (ROOT / script.removeprefix("${extensionPath}/")) == STARTER
    assert STARTER.is_file()


# ---- the zip on a release ----------------------------------------------------


def _picked_by_gemini(names: list[str], platform: str = "win32", arch: str = "x64") -> str | None:
    """findReleaseAsset() of google-gemini/gemini-cli, packages/cli/src/config/extensions/github.ts."""
    for start in (f"{platform}.{arch}.", f"{platform}."):
        for name in names:
            if name.lower().startswith(start):
                return name
    if len(names) == 1 and not any(p in names[0].lower() for p in ("darwin", "linux", "win32")):
        return names[0]
    return None


def test_gemini_takes_the_zip_and_not_the_setup_program():
    setup = "ClipsKitty-Web-Setup-3.0.0.exe"
    assert _picked_by_gemini([setup]) == setup  # why the zip is needed
    assert _picked_by_gemini([setup, build_gemini_extension.NAME]) == build_gemini_extension.NAME


def test_the_zip_holds_everything_the_extension_needs(tmp_path):
    zip_path = build_gemini_extension.build(tmp_path)
    with zipfile.ZipFile(zip_path) as pack:
        assert pack.namelist() == list(build_gemini_extension.FILES)
        assert json.loads(pack.read("gemini-extension.json")) == _manifest()
        assert b"\r\n" not in pack.read("integrations/gemini/start-mcp.js")
    first = zip_path.read_bytes()
    assert build_gemini_extension.build(tmp_path).read_bytes() == first


# ---- the starter -------------------------------------------------------------


@needs_node
def test_without_clips_kitty_it_says_what_to_do():
    said = _ask(
        HELLO,
        {"method": "notifications/initialized"},
        {"id": 2, "method": "tools/list"},
        {"id": 3, "method": "tools/call", "params": {"name": "clips_kitty_help", "arguments": {}}},
        {"id": 4, "method": "ping"},
        {"id": 5, "method": "toString"},
    )
    answers = _answers(_node("m.explain(m.MISSING)", said="not json\n" + said))
    assert sorted(answers) == [1, 2, 3, 4, 5]  # the notification and the broken line get no answer
    assert answers[1]["result"]["protocolVersion"] == "2025-03-26"
    assert answers[1]["result"]["serverInfo"] == {"name": "clips-kitty", "version": _manifest()["version"]}
    assert [t["name"] for t in answers[2]["result"]["tools"]] == ["clips_kitty_help"]
    assert "Microsoft Store" in answers[3]["result"]["content"][0]["text"]
    assert answers[4]["result"] == {}
    assert answers[5]["error"]["code"] == -32601


@needs_node
def test_the_app_answers_when_it_is_there(tmp_path):
    (tmp_path / "app.js").write_text(
        "process.stdin.on('data', (c) => process.stdout.write('{\"id\": 1, \"said\": ' + JSON.stringify(String(c)) + '}\\n'))",
        encoding="utf-8",
    )
    out = _node("m.handOver(process.execPath, ['app.js'])", said=_ask(HELLO), cwd=tmp_path)
    assert json.loads(out) == {"id": 1, "said": _ask(HELLO)}


@needs_node
def test_a_version_from_before_ai_apps_gets_an_explanation(tmp_path):
    # Clips Kitty 1.x ends at once with "invalid choice: 'mcp'". Gemini has asked by then.
    (tmp_path / "old.js").write_text("process.exitCode = 2", encoding="utf-8")
    said = _ask(HELLO, {"id": 2, "method": "tools/call", "params": {"name": "clips_kitty_help"}})
    answers = _answers(_node("m.handOver(process.execPath, ['old.js'])", said=said, cwd=tmp_path))
    assert "2.0" in answers[1]["result"]["instructions"]
    assert "update Clips Kitty" in answers[2]["result"]["content"][0]["text"]


@needs_node
def test_an_engine_that_cannot_start_gets_an_explanation(tmp_path):
    answers = _answers(_node("m.handOver('no-such-program-here')", said=_ask(HELLO), cwd=tmp_path))
    assert "did not answer" in answers[1]["result"]["instructions"]


@needs_node
def test_where_it_looks_for_clips_kitty():
    found = json.loads(
        _node(
            r"""
            const engine = (folder) => folder + '\\resources\\backend\\api.exe'
            const find = (here, others, env = { LOCALAPPDATA: 'C:\\L' }) => {
              let asked = 0
              const got = m.findEngine({ env, exists: (p) => here.map(engine).includes(p), ask: () => { asked++; if (!others) throw new Error('blocked'); return others } })
              return [got, asked]
            }
            const usual = 'C:\\L\\Programs\\Clips Kitty', store = 'C:\\Program Files\\WindowsApps\\ClipsStudio\\app'
            console.log(JSON.stringify({
              usual: find([usual, store], [store]), store: find([store], ['D:\\gone', store]), none: find([], ['D:\\gone']),
              strict: find(['C:\\U\\AppData\\Local\\Programs\\Clips Kitty'], [], { USERPROFILE: 'C:\\U' }),
              blocked: find([], null), chosen: find(['D:\\mine', usual], [], { LOCALAPPDATA: 'C:\\L', CLIPS_KITTY_FOLDER: 'D:\\mine' }),
              quotes: m.LOOK.includes('"')
            }))
            """
        )
    )
    engine = r"{}\resources\backend\api.exe".format
    assert found["usual"] == [engine(r"C:\L\Programs\Clips Kitty"), 0]  # no question to Windows needed
    assert found["store"] == [engine(r"C:\Program Files\WindowsApps\ClipsStudio\app"), 1]
    assert found["none"] == ["", 1]
    assert found["strict"] == [engine(r"C:\U\AppData\Local\Programs\Clips Kitty"), 0]
    assert found["blocked"] == ["", 1]
    assert found["chosen"] == [engine(r"D:\mine"), 0]
    assert found["quotes"] is False
