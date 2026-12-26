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
    assert server["timeout"] == 600000  # "gemini mcp list" gives up after 5 seconds without it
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
        assert {"skills/clips-kitty/SKILL.md", "skills/clips-kitty-game-plugin/SKILL.md"} <= set(pack.namelist())
        for name in pack.namelist():  # a skill's own pages come with it
            if name.endswith("SKILL.md"):
                folder = name.removesuffix("SKILL.md")
                for page in re.findall(r"\]\(((?:references|scripts|assets)/[^)#]+)", pack.read(name).decode("utf-8")):
                    assert folder + page in pack.namelist(), page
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
    help_text = answers[3]["result"]["content"][0]["text"]
    assert help_text.index("https://colingpt9.github.io/clips-studio/") < help_text.index("Microsoft Store version can't")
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
    assert "if yours is older" in answers[1]["result"]["instructions"]  # a current version can fail too


# The two ways Node reports that a program can't be started.
THROWN = "throw error"
LATER = """
    const { PassThrough } = require('node:stream')
    const app = Object.assign(new (require('node:events'))(), { stdin: new PassThrough(), stdout: new PassThrough() })
    setTimeout(() => app.emit('error', error), 50)
    return app
"""


@needs_node
@pytest.mark.parametrize("how", [THROWN, LATER], ids=["thrown", "event"])
@pytest.mark.parametrize(
    ("code", "text"),
    [("EPERM", "Microsoft Store"), ("EACCES", "Microsoft Store"), ("UNKNOWN", "did not answer")],
)
def test_an_engine_windows_will_not_start_gets_an_explanation(how, code, text):
    # The Microsoft Store's copy can be read by everyone and started by nobody else: Node throws EPERM from spawn().
    start = f"() => {{ const error = Object.assign(new Error('spawn {code}'), {{ code: '{code}' }}); {how} }}"
    said = _ask(HELLO, {"id": 2, "method": "tools/call", "params": {"name": "clips_kitty_help"}})
    answers = _answers(_node(f"m.handOver('api.exe', ['mcp'], {{ start: {start} }})", said=said))
    assert text in answers[1]["result"]["instructions"]
    assert text in answers[2]["result"]["content"][0]["text"]


def test_the_guide_does_not_promise_the_store_version():
    guide = (ROOT / "docs" / "API.md").read_text(encoding="utf-8")
    part = " ".join(guide[guide.index("Gemini CLI has an extension") :][:1200].split())
    assert "Microsoft Store version, so that one can't be used from Gemini CLI yet" in part


@needs_node
def test_where_it_looks_for_clips_kitty():
    found = json.loads(
        _node(
            r"""
            const engine = (folder) => folder + '\\resources\\backend\\api.exe'
            const nothing = {}
            const setup = { Uninstall: '\r\nHKEY_CURRENT_USER\\X\\{1}\r\n    DisplayName    REG_SZ    Clips Kitty 3.0.0\r\n' +
              '    UninstallString    REG_SZ    "D:\\My Apps\\CK\\Uninstall Clips Kitty.exe" /currentuser\r\n\r\nEnd of search: 1 match(es) found.\r\n' }
            const key = 'HKEY_CURRENT_USER\\P\\ClipsStudio.ClipsStudio_3.0.0.0_x64__315g1r74a6w58'
            const store = { Packages: '\r\n' + key + '\r\n\r\nEnd of search: 1 match(es) found.\r\n',
              [key]: '\r\n' + key + '\r\n    PackageRootFolder    REG_SZ    C:\\Program Files\\WindowsApps\\ClipsStudio\r\n\r\n' }
            const find = (here, registry, env = { LOCALAPPDATA: 'C:\\L', ProgramFiles: 'C:\\P' }) => {
              let asked = 0
              const ask = ([where]) => { asked++; const k = Object.keys(registry).find((k) => where.endsWith(k)); return k ? registry[k] : '' }
              return [m.findEngine({ env, exists: (p) => here.map(engine).includes(p), ask }), asked]
            }
            const usual = 'C:\\L\\Programs\\Clips Kitty'
            console.log(JSON.stringify({
              usual: find([usual, 'D:\\My Apps\\CK'], setup), everybody: find(['C:\\P\\Clips Kitty'], nothing),
              strict: find(['C:\\U\\AppData\\Local\\Programs\\Clips Kitty'], nothing, { USERPROFILE: 'C:\\U' }),
              chosen: find(['D:\\mine', usual], nothing, { LOCALAPPDATA: 'C:\\L', CLIPS_KITTY_FOLDER: 'D:\\mine' }),
              quoted: find(['D:\\mine'], nothing, { CLIPS_KITTY_FOLDER: ' "D:\\mine" ' }),
              the_exe: find(['D:\\mine'], nothing, { CLIPS_KITTY_FOLDER: '"D:\\mine\\Clips Kitty.exe"' }),
              own_folder: find(['D:\\My Apps\\CK'], setup), store: find(['C:\\Program Files\\WindowsApps\\ClipsStudio\\app'], store),
              gone: find([], { ...setup, ...store }), none: find([], nothing, {})
            }))
            """
        )
    )
    engine = r"{}\resources\backend\api.exe".format
    # Found without a question to the registry.
    assert found["usual"] == [engine(r"C:\L\Programs\Clips Kitty"), 0]
    assert found["everybody"] == [engine(r"C:\P\Clips Kitty"), 0]
    assert found["strict"] == [engine(r"C:\U\AppData\Local\Programs\Clips Kitty"), 0]
    assert found["chosen"] == found["quoted"] == found["the_exe"] == [engine(r"D:\mine"), 0]
    # From the setup program's entry, and from the Store's.
    assert found["own_folder"] == [engine(r"D:\My Apps\CK"), 1]
    assert found["store"] == [engine(r"C:\Program Files\WindowsApps\ClipsStudio\app"), 4]
    # An entry whose folder is gone, and nothing at all.
    assert found["gone"][0] == ""
    assert found["none"] == ["", 3]
