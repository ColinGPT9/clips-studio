"""The developer docs say what the code does: "Your first game pipeline", the
"Signals cookbook" and the editor in "Steps" run as written, on this
checkout's SDK, and no page shows a real game as our example, says a plugin
can't post or is sandboxed, or gives PowerShell a command it would run
differently.

The tutorial's install lines are never run (they would fetch the SDK from
GitHub's main branch, not this checkout): every other command runs with
PYTHONPATH set to this checkout's sdk/python. The runs on the sample video
skip without FFmpeg. This file reads the names of real games from Clips
Kitty's own registry, so it is an engine test, not one of the SDK's own
(tests/test_plugin_sdk_*.py) that CI also runs on Windows.
"""

import ast
import http.server
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import threading
import unicodedata
from pathlib import Path
from typing import ClassVar

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
SDK = ROOT / "sdk" / "python"
for path in (str(ROOT), str(SDK)):
    if path not in sys.path:
        sys.path.insert(0, path)

from clipskitty_sdk import counters, media, read_job, scaffold, testing  # noqa: E402
from clipskitty_sdk.lint import lint_folder  # noqa: E402
from clipskitty_sdk.manifest import load, offers, validate, validate_folder, version_satisfies  # noqa: E402

from plugins import registry  # noqa: E402

DEV_DOCS = ROOT / "docs" / "developers"
TUTORIAL = DEV_DOCS / "first-game-pipeline.md"
COOKBOOK = DEV_DOCS / "signals-cookbook.md"
STEPS = DEV_DOCS / "steps.md"
VERSIONING = DEV_DOCS / "versioning.md"
FFMPEG = bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))
needs_ffmpeg = pytest.mark.skipif(not FFMPEG, reason="needs FFmpeg and FFprobe")

# Every page a plugin developer reads, and the files a template writes.
PAGES = sorted([*DEV_DOCS.glob("*.md"), *SDK.rglob("*.md"), *(ROOT / "examples").rglob("*.md"),
                ROOT / "README.md", ROOT / "CONTRIBUTING.md", ROOT / "docs" / "API.md",
                ROOT / "docs" / "EXTENDING.md"])
OUR_EXAMPLES = sorted(p for p in [*DEV_DOCS.glob("*.md"), *SDK.rglob("*"), *(ROOT / "examples").rglob("*")]
                      if p.is_file() and p.suffix in {".md", ".py", ".yaml", ".yml", ".txt", ".json"}
                      and "__pycache__" not in p.parts)

PICTURE = """\
Clips Kitty SDK

Input                      a link or a video file
  ↓
Video                      Clips Kitty downloads it and writes down what is said
  ↓
Your plugin                every step is optional
  ├── find                 picks the moments                  built
  ├── understand           says what happens in each one      built
  ├── rate                 scores each moment                 built
  └── edit                 suggests edits for the creator     built
  ↓
Clips Kitty                does every step no plugin does, then cuts, frames and captions the clips
  ↓
Creator / Social Platform  posts when the creator clicks Publish, or on a schedule or automatic posting the creator switched on
"""
CAPTION = ("posts when the creator clicks Publish, or on a schedule or automatic posting the creator "
           "switched on")


# ---- reading the pages ----------------------------------------------------------------------

FENCE = re.compile(r"^(\s*)```\s*([\w-]*)\s*$")
SKIP = re.compile(r"^<!-- not run by tests/test_plugin_docs\.py: (.+?) -->$")


class Block:
    def __init__(self, lang: str, lines: list[str], line: int, skip: str | None, after_text: str):
        self.lang, self.lines, self.line, self.skip, self.after_text = lang, lines, line, skip, after_text

    @property
    def text(self) -> str:
        return "".join(f"{line}\n" for line in self.lines)


def blocks(path: Path) -> list[Block]:
    """The fenced blocks of a Markdown page, in order. A block's `skip` is the
    reason given by a `<!-- not run by tests/test_plugin_docs.py: ... -->`
    line before it, and `after_text` the prose between it and the block
    before it."""
    out: list[Block] = []
    lang = None
    body: list[str] = []
    start = 0
    skip = None
    between: list[str] = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        m = FENCE.match(line)
        if lang is None:
            if m:
                lang, body, start, indent = m.group(2) or "text", [], n, len(m.group(1))
                continue
            s = SKIP.match(line.strip())
            if s:
                skip = s.group(1)
            elif line.strip():
                between.append(line.strip())
        elif m and not m.group(2):
            out.append(Block(lang, body, start, skip, " ".join(between)))
            lang, skip, between = None, None, []
        else:
            body.append(line[indent:] if line[:indent].strip() == "" else line)
    return out


def flat(text: str) -> str:
    return " ".join(text.split())


def release_sentence() -> str:
    """The one sentence that says which release runs plugins (versioning.md is its source)."""
    text = VERSIONING.read_text(encoding="utf-8")
    section = text.split("## Which release runs plugins", 1)[1]
    return flat(section.strip().split("\n\n", 1)[0])


def pip_line(line: str) -> bool:
    return bool(re.match(r"^\s*(pip|python -m pip|py -m pip)\b", line))


# ---- the tutorial ---------------------------------------------------------------------------


def _shim(folder: Path) -> Path:
    """A folder whose `python` is the Python running these tests, for the tutorial's bash blocks."""
    bin_dir = folder / "bin"
    bin_dir.mkdir()
    python = bin_dir / "python"
    python.write_text(f'#!/bin/sh\nexec {shlex.quote(sys.executable)} "$@"\n', encoding="utf-8")
    python.chmod(0o755)
    return bin_dir


def _matches(expected: str, got: str) -> bool:
    """Whether output `got` is `expected`, line for line, where … stands for any text."""
    want, have = expected.rstrip("\n").split("\n"), got.rstrip("\n").split("\n")
    if len(want) != len(have):
        return False
    return all(re.fullmatch(".*".join(re.escape(part) for part in w.split("…")), h) for w, h in zip(want, have))


@needs_ffmpeg
def test_the_tutorial_runs_as_written(tmp_path):
    page = blocks(TUTORIAL)
    work = tmp_path / "tutorial"
    work.mkdir()
    env = {**os.environ, "PATH": f"{_shim(tmp_path)}{os.pathsep}{os.environ.get('PATH', '')}",
           "PYTHONPATH": str(SDK), "PYTHONUNBUFFERED": "1", "COLUMNS": "80"}
    for name in ("PYTEST_CURRENT_TEST", "PYTEST_ADDOPTS", "PYTEST_XDIST_WORKER"):
        env.pop(name, None)

    ran, skipped, outputs = [], [], 0
    for i, block in enumerate(page):
        if block.lang != "bash":
            continue
        if block.skip:
            skipped.append(block.skip)
            continue
        commands = [line for line in block.lines if line.strip() and not pip_line(line)]
        for line in block.lines:
            if pip_line(line):  # not run: it would install main's SDK from GitHub, not this checkout's
                assert '#subdirectory=sdk/python"' in line and "[yaml,test]" in line, line
                assert (SDK / "pyproject.toml").is_file()
        if not commands:
            continue
        done = subprocess.run(["bash", "-e", "-c", "\n".join(commands)], cwd=work, env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=600)
        shown = page[i + 1] if i + 1 < len(page) else None
        assert done.returncode == 0, f"{TUTORIAL.name} line {block.line}:\n{done.stdout}"
        if shown is not None and shown.lang == "text" and not shown.after_text:
            outputs += 1
            assert _matches(shown.text, done.stdout), (
                f"{TUTORIAL.name} line {shown.line} shows:\n{shown.text}\nbut it printed:\n{done.stdout}")
        ran.append(" ".join(commands))

    joined = "\n".join(ran)
    for command in ("clipskitty_sdk new quarkbloom-bursts --template game-events", "run quarkbloom-bursts --sample",
                    "clipskitty_sdk frame sample.mp4", "--set louder_by_db=30", "python -m pytest -q"):
        assert command in joined, command
    assert outputs >= 5
    assert skipped and all(reason.startswith("it ") for reason in skipped)

    # What the page shows of the plugin is what `new` wrote.
    plugin = work / "quarkbloom-bursts"
    main_py = (plugin / "src" / "main.py").read_text(encoding="utf-8")
    manifest = (plugin / "clipskitty.yaml").read_text(encoding="utf-8")
    for block in page:
        if block.lang == "python":
            assert block.text in main_py, f"{TUTORIAL.name} line {block.line} isn't in src/main.py"
        elif block.lang == "yaml":
            assert block.text in manifest, f"{TUTORIAL.name} line {block.line} isn't in clipskitty.yaml"
    tree = next(b for b in page if b.lang == "text" and b.lines[0] == "quarkbloom-bursts/")
    listed = [line.split()[0] for line in tree.lines[1:]]
    assert sorted(listed) == sorted(p.relative_to(plugin).as_posix() for p in plugin.rglob("*")
                                    if p.is_file() and ".pytest_cache" not in p.parts
                                    and "__pycache__" not in p.parts)


def test_every_tutorial_command_is_shown_for_powershell_and_bash():
    page = blocks(TUTORIAL)
    shells = [b for b in page if b.lang in ("powershell", "bash")]
    assert [b.lang for b in shells] == ["powershell", "bash"] * (len(shells) // 2)
    for ps, sh in zip(shells[::2], shells[1::2]):
        assert len(ps.lines) == len(sh.lines), f"{TUTORIAL.name} line {ps.line}"
        for a, b in zip(ps.lines, sh.lines):
            first_a, first_b = a.split()[:2], b.split()[:2]
            if first_b == ["python", "-m"]:
                assert first_a == ["py", "-m"], a
                assert a.split()[2] == b.split()[2], a  # the same module
            else:
                assert first_a == first_b, a
    # The command `new` prints at the end points at this page.
    assert scaffold.GUIDE.endswith("/docs/developers/first-game-pipeline.md")


# ---- the cookbook ---------------------------------------------------------------------------

MANIFEST = """\
manifest_version: 1
id: your-github-name/{name}
name: Recipe {name}
version: 0.1.0
kind: pipeline
capability: highlight_detection
description: A recipe from the signals cookbook.
license: MIT
requires: {{clips_kitty: ">=2.0", plugin_api: 1}}
run:
  command: ["{{python}}", "src/main.py"]
execution: local
{roles}"""

# What each recipe gives on the sample video, as its "On the sample" line says.
RECIPES = {
    "A region's frames": {"notes": "The middle of the banner's part of the screen is red in 20 frames."},
    "A colour share": {"ranges": [(16.0, 29.75, "banner", "the banner shows from 22 to 26.75 s")]},
    "A brightness change": {"ranges": [(4.0, 14.0, "flash", "the screen's brightness jumps from 53 to 208"),
                                       (14.0, 24.0, "flash", "the screen's brightness jumps from 208 to 90"),
                                       (24.0, 34.0, "flash", "the screen's brightness jumps from 90 to 220")]},
    "An icon by colour at a fixed spot": {"ranges": [(16.0, 29.5, "icon", "the white icon shows from 22 to 26.5 s")]},
    # On the scoreboard its own first block draws, and not on the sample, which has none.
    "Read a score or another number on the screen": {"ranges": [(12.0, 39.0, "multikill", "3 kills from 20 to 34 s")],
                                                     "sdk": "1.4.0"},
    # On the video its own first block draws: the covered number at 20 s and the cut at 30 s give nothing.
    "A number without a clock": {"ranges": [
        (4.0, 16.0, "big_fall", "it falls from 48,343 to 9,506 at 12 s"),
        (36.0, 48.0, "big_fall", "it falls from 1,119 to 85 at 44 s")]},
    # On the video its own first block draws: grass where the bar was, and a cut from low life to full, give nothing.
    "How full a bar is": {"ranges": [(14.0, 30.0, "close_call", "life is down to 18% at 22 s and back at 26 s")]},
    "A loudness spike": {"ranges": [(16.0, 30.0, "loud", "loud from 22 to 27 s")]},
    "Scene cuts": {"ranges": [(20.0, 30.0, "loud", "loud from 22 s; the scene starts at 20 s")]},
    "Words said": {"ranges": [(19.5, 32.0, "words_said", 'the commentary says "quark burst"')]},
    "Asking the local model about a frame": {"context": "A red banner shows at the top of the screen."},
}


def recipes() -> dict[str, tuple[str, str, str]]:
    """Each recipe on the cookbook page: its manifest lines, its code and its text."""
    out = {}
    for part in re.split(r"(?m)^## ", COOKBOOK.read_text(encoding="utf-8"))[1:]:
        title, text = part.split("\n", 1)
        roles = re.findall(r"```yaml\n(.*?)```", text, re.S)
        code = [block for block in re.findall(r"```python\n(.*?)```", text, re.S) if "def main(" in block]
        assert len(roles) == 1 and len(code) == 1, title
        out[title] = (roles[0], code[0], text)
    return out


class _FakeModel(http.server.BaseHTTPRequestHandler):
    """A stand-in for Ollama on 127.0.0.1 that can see, and says one sentence."""
    asked: ClassVar[list] = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        _FakeModel.asked.append((self.path, body))
        answer = ({"capabilities": ["completion", "vision"]} if self.path == "/api/show"
                  else {"response": RECIPES["Asking the local model about a frame"]["context"]})
        data = json.dumps(answer).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


def test_the_cookbook_has_every_recipe_with_what_it_needs():
    found = recipes()
    assert list(found) == list(RECIPES)
    for title, (_roles, code, text) in found.items():
        for part in (f"**Needs:** SDK {RECIPES[title].get('sdk', '1.2.0')}", "**On the sample", "**Cost:**", "**How it fails:**"):
            assert part in text, (title, part)
        tree = ast.parse(code)
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                assert node in tree.body, f"{title}: an import inside a function"
                names = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module]
                assert all(n.split(".")[0] in sys.stdlib_module_names or n.split(".")[0] == "clipskitty_sdk"
                           for n in names), (title, names)
        assert code.rstrip().endswith('if __name__ == "__main__":\n    run(main)'), title
        for line in code.splitlines():
            assert "open(" not in line or "encoding=" in line, (title, line)


@pytest.mark.parametrize("title", list(RECIPES))
def test_the_cookbook_recipes_run(tmp_path, title):
    roles, code, text = recipes()[title]
    plugin = tmp_path / "recipe"
    (plugin / "src").mkdir(parents=True)
    (plugin / "clipskitty.yaml").write_text(MANIFEST.format(name="recipe", roles=roles), encoding="utf-8")
    (plugin / "src" / "main.py").write_text(code, encoding="utf-8")
    manifest, report = validate_folder(plugin)
    assert report.ok and not report.warnings, (report.errors, report.warnings)
    # A recipe that needs a later Clips Kitty than the first with plugins says what to ask for.
    asks = re.search(r'clips_kitty: "([^"]+)"', text)
    if asks:
        assert lint_folder(plugin, manifest) != []
        manifest["requires"]["clips_kitty"] = asks.group(1)
    assert lint_folder(plugin, manifest) == []

    reads_video = "video.read" in manifest["permissions"]
    if reads_video and not FFMPEG:
        pytest.skip("needs FFmpeg and FFprobe")
    if "counters" in code:
        video = _the_recipes_scoreboard(tmp_path)
    elif title == NUMBER:
        video = _the_recipes_purse(tmp_path)
    elif title == BAR:
        video = _the_recipes_bar(tmp_path)
    else:
        video = testing.sample_video(tmp_path / "media") if reads_video else None
    server, model = None, {}
    if "ollama" in manifest["permissions"]:
        _FakeModel.asked = []
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _FakeModel)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        model = {"ollama_host": f"http://127.0.0.1:{server.server_address[1]}", "ollama_model": "test-model"}
    try:
        folder = testing.make_job(tmp_path / "job", plugin, video=video, transcript=testing.sample_transcript(),
                                  duration=testing.SAMPLE_VIDEO_SECONDS, **model)
        namespace = {"__name__": "recipe"}
        exec(compile(code, str(plugin / "src" / "main.py"), "exec"), namespace)
        job = read_job(folder, out=io.StringIO())
        namespace["main"](job)
        if not job._finished:
            job.finish()
    finally:
        if server is not None:
            server.shutdown()
            server.server_close()

    result = json.loads((folder / "result.json").read_text(encoding="utf-8"))
    want = RECIPES[title]
    ranges = [(r["start"], r["end"], r.get("label"), r.get("reason")) for r in result.get("ranges", [])]
    assert ranges == want.get("ranges", [])
    if "notes" in want:
        assert result.get("notes") == want["notes"]
    if "context" in want:
        handed = json.loads((folder / "job.json").read_text(encoding="utf-8"))["moments"]
        assert result["moments"] == [{"id": m["id"], "context": [want["context"]]} for m in handed]
        generate = [body for path, body in _FakeModel.asked if path == "/api/generate"]
        assert len(generate) == len(handed) and all(body["model"] == "test-model" for body in generate)
        assert all(len(body["images"]) == 1 for body in generate)


SCORE = "Read a score or another number on the screen"
NUMBER = "A number without a clock"
BAR = "How full a bar is"


def _script(title: str, words: str) -> str:
    """The Python block of a recipe that has these words in it."""
    return next(block for block in re.findall(r"```python\n(.*?)```", recipes()[title][2], re.S) if words in block)


def _the_recipes_purse(tmp_path) -> Path:
    """The video the number recipe has the reader draw, drawn by its own script."""
    (tmp_path / "purse.py").write_text(_script(NUMBER, "def purse("), encoding="utf-8")
    subprocess.run([sys.executable, "purse.py"], cwd=tmp_path, check=True, timeout=300)
    return tmp_path / "purse.mp4"


def _the_recipes_bar(tmp_path) -> Path:
    """The video the bar recipe has the reader draw, drawn by its own script."""
    (tmp_path / "bar.py").write_text(_script(BAR, "drawbox"), encoding="utf-8")
    subprocess.run([sys.executable, "bar.py"], cwd=tmp_path, check=True, timeout=300)
    return tmp_path / "bar.mp4"


def test_the_bar_recipe_says_no_when_it_is_not_sure():
    namespace = {"__name__": "recipe"}
    exec(compile(recipes()[BAR][1], "main.py", "exec"), namespace)
    calls, life = namespace["close_calls"], namespace["life"]
    looks = [(0, 1.0), (1, 0.2), (2, 0.1), (3, 0.9)]
    assert calls(looks, []) == [(1, 3, 0.1)]
    assert calls(looks, [2.5]) == []  # the video was cut before life came back
    assert calls([(0, 1.0), (1, 0.2), (2, 0.1), (2.5, 0.0), (3, 0.9)], []) == []  # dead
    assert calls([(0, 1.0), (1, 0.2), (2, 0.1), (3, None), (6, 0.9)], []) == []  # out of sight
    assert calls([(0, 1.0), (1, 0.2), (2, 0.9)], []) == []  # one look alone

    def look(filled, edge=b"\xff\xff\xff"):  # 80 x 9 dots: the edge, and inside it the dots `filled` says
        dots = [edge if y in (0, 8) or x in (0, 79) else b"\x3c\xaf\x32" if filled(x - 1) else bytes(3)
                for y in range(9) for x in range(80)]
        return media.Frame(0, 80, 9, b"".join(dots))

    assert life(look(lambda x: x < 39)) == 0.5
    assert life(look(lambda x: False)) == 0.0
    assert life(look(lambda x: 10 < x < 20)) is None  # not from the left end
    assert life(look(lambda x: x < 39, edge=bytes(3))) is None  # no edge
    assert life(media.Frame(0, 80, 9, b"\xff" * (80 * 9 * 3))) is None  # a white sky, not an edge


@needs_ffmpeg
def test_the_number_recipe_teaches_its_digits_as_it_says(tmp_path):
    """learn.py, as the page has it, prints the DIGITS the page's plugin has."""
    _the_recipes_purse(tmp_path)
    code = recipes()[NUMBER][1]
    scaffold.make(tmp_path / "my-recipe", "blank")
    before, rest = code.split("DIGITS = {", 1)
    digits = rest.split("\n", 1)[1].split("}\n", 1)[0]
    (tmp_path / "my-recipe" / "src" / "main.py").write_text(
        before + "DIGITS = {}\n" + rest.split("}\n", 1)[1], encoding="utf-8")
    (tmp_path / "learn.py").write_text(_script(NUMBER, "KNOWN = {"), encoding="utf-8")
    done = subprocess.run([sys.executable, "learn.py"], cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(SDK)},
                          capture_output=True, text=True, timeout=300)
    assert done.returncode == 0, done.stderr
    assert done.stdout == digits


def test_the_number_recipe_says_no_when_it_is_not_sure():
    namespace = {"__name__": "recipe"}
    exec(compile(recipes()[NUMBER][1], "main.py", "exec"), namespace)
    falls = namespace["falls"]
    high = [(n / 2, 1000) for n in range(20)]  # up to 9.5 s
    low = [(10 + n / 2, 100) for n in range(20)]
    assert falls(high + low, []) == [(10, 1000, 100, True)]
    assert falls(high + low, [9.8]) == []  # the video was cut between the two
    assert falls(high + [(t + 2, n) for t, n in low], []) == []  # two seconds without a number between them
    assert falls(high + low[:4] + [(12 + n / 2, 1000) for n in range(20)], []) == []  # it was only covered
    assert falls([*high, (10, 600)], [10.5]) == []  # not half of it
    assert falls(high + low[:1], [10.4]) == [(10, 1000, 100, False)]  # seen once, right before the end
    assert falls(high + low[:1], []) == []  # seen once, and nobody knows why it went


def _the_recipes_scoreboard(tmp_path) -> Path:
    """The video the score recipe has the reader draw, drawn by its own script."""
    script = next(block for block in re.findall(r"```python\n(.*?)```", recipes()[SCORE][2], re.S) if "counter_video" in block)
    (tmp_path / "board.py").write_text(script, encoding="utf-8")
    subprocess.run([sys.executable, "board.py"], cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(SDK)}, check=True, timeout=300)
    return tmp_path / "scoreboard.mp4"


@needs_ffmpeg
def test_the_score_recipe_says_what_the_sample_video_gives(tmp_path):
    plugin = tmp_path / "plugin"
    scaffold.make(plugin, "blank")
    job = testing.make_job(tmp_path / "job", plugin, video=testing.sample_video(tmp_path / "media"), duration=testing.SAMPLE_VIDEO_SECONDS)
    why = counters.read(read_job(job, out=io.StringIO()), testing.COUNTER_LAYOUT).why
    assert why and f'says "{why}"' in flat(recipes()[SCORE][2])


@needs_ffmpeg
def test_two_single_numbers_are_read_as_the_score_recipe_says(tmp_path):
    """The recipe's row for a football game: a region for each team, and every change a moment."""
    assert '`{"home": "...", "away": "..."}`' in recipes()[SCORE][2]
    drawn = testing.COUNTER_LAYOUT
    layout = counters.Layout("a broadcast", clock=drawn.clock, numbers={"home": drawn.numbers["left"], "away": drawn.numbers["right"]})
    video = testing.counter_video(tmp_path, [(20, "left"), (45, "right")], seconds=60, fps=4)
    plugin = tmp_path / "plugin"
    scaffold.make(plugin, "blank")
    job = read_job(testing.make_job(tmp_path / "job", plugin, video=video, duration=60), out=io.StringIO())
    board = counters.read(job, [layout])
    assert (board.layout, board.why) == ("a broadcast", "")
    assert [(c.t, c.name, c.before, c.after, c.hidden) for c in board.changes] == [(20.0, "home", 0, 1, False), (45.0, "away", 0, 1, False)]


def test_troubleshooting_has_every_sentence_a_score_reader_says():
    text = (DEV_DOCS / "troubleshooting.md").read_text(encoding="utf-8").split("## Reading a score\n", 1)[1].split("\n## ", 1)[0]
    for sentence in (counters.NO_CLOCK, counters.UNCLEAR, counters.COUNTS_DOWN, counters.HARD, counters.FAST,
                     counters.NO_NUMBERS, counters._Watch.LATE):
        assert f'"{sentence}"' in text, sentence
    # The sentences with a number or a name in them, by the words around it.
    source = (SDK / "clipskitty_sdk" / "counters.py").read_text(encoding="utf-8")
    for start, end in (("The video is too small to read (", "p; 720p or more works)"),
                       ("The video is too short: reading its score needs about a minute", ""),
                       ("These numbers couldn't be read: ", ""),
                       ("The score was not at this place any more after ", ", so nothing was read from there on"),
                       ("There was only time to read the first ", " of the video"),
                       ('there is no number "', '" in your layouts, only ')):
        for page in (source, text):
            assert re.search(re.escape(start) + '[^"|]*' + re.escape(end), page), start


def test_the_pages_say_which_release_reads_a_score():
    """Until the next release is out, a plugin asks for any release after the newest one, which hasn't got counters."""
    asks = 'clips_kitty: ">3.0.0"'
    for page in (COOKBOOK, VERSIONING, scaffold.TEMPLATES_DIR / scaffold.SHARED / "AGENTS.md"):
        assert asks in page.read_text(encoding="utf-8"), page.name
    newest = re.search(r"^## (\d+\.\d+\.\d+)\b", (ROOT / "CHANGELOG.md").read_text(encoding="utf-8"), re.M).group(1)
    assert not version_satisfies(newest, ">3.0.0"), (
        "A Clips Kitty release with counters was added to CHANGELOG.md: the pages that say \"the next release\" can name it")


def test_the_cookbook_says_what_each_recipe_found():
    for title, want in RECIPES.items():
        text = flat(recipes()[title][2])
        for start, end, _label, reason in want.get("ranges", []):
            assert f"{start:.1f} to {end:g}" in text or f"{start:.1f} to {end:.1f}" in text, (title, start, end)
            assert reason.split(" ")[0] in text, title
        if "notes" in want:
            assert want["notes"] in text, title


# ---- what no page says ------------------------------------------------------------------------


def _norm(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    return " " + re.sub(r"[^a-z0-9]+", " ", text).strip() + " "


def real_games() -> set[str]:
    """Names and short names of real games: the catalog's game sections and the search's aliases."""
    sections = json.loads((ROOT / "plugins" / "catalog_index.json").read_text(encoding="utf-8"))["sections"]
    names = set()

    def walk(node):
        if isinstance(node, dict):
            sid = node.get("id")
            if isinstance(sid, str) and sid.startswith("gaming/") and sid != "gaming/generic":
                names.add(sid.split("/", 1)[1])
                names.add(str(node.get("title") or ""))
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(sections)
    not_games = {"football", "soccer", "yt"}
    for short, long in registry.ALIASES.items():
        if short not in not_games:
            names |= {short, long}
    return {_norm(n).strip() for n in names if n.strip()}


# Lines that state catalog facts about real games, not examples of ours.
REAL_NAMES_ALLOWED = (
    "A small alias table maps common short names",
    "`tests/test_registry.py` checks that each of the searches in the platform brief",
    "like [the one for GTA 6](",
)


def test_no_real_game_is_shown_as_our_example():
    games = real_games()
    assert {"marvel rivals", "world of warcraft", "wow", "minecraft"} <= games
    found = []
    for path in OUR_EXAMPLES:
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if any(allowed in line for allowed in REAL_NAMES_ALLOWED):
                continue
            words = _norm(line)
            found += [f"{path.relative_to(ROOT)}:{n}: {game}" for game in sorted(games) if f" {game} " in words]
    assert not found, "\n".join(found)


def test_the_naming_example_is_found_by_its_searches():
    listing = {"id": "example-dev/quarkbloom-burst-highlights", "name": "Quarkbloom Arena Burst Highlights",
               "games": ["quarkbloom-arena"], "tags": ["ranked"], "category": "gaming"}
    text = flat((DEV_DOCS / "marketplace-publishing.md").read_text(encoding="utf-8"))
    example = ('"Quarkbloom Arena Burst Highlights" (for a made-up game) is found by "Quarkbloom", '
               '"Quarkbloom Arena bursts" and "burst"')
    assert example in text
    for query in ("Quarkbloom", "Quarkbloom Arena bursts", "burst"):
        assert registry.search([listing], query) == [listing], query


CLAIMS = (
    re.compile(r"\bplugins?\b[^.;]{0,40}\b(?:can't|cannot|can not|isn't able to|is not able to|is unable to)\b"
               r"[^.;]{0,40}\b(?:post|publish|install|remove|uninstall)", re.I),
    re.compile(r"\b(?:is|are) (?:fully |completely )?sandboxed\b", re.I),
    re.compile(r"\bruns? in(?:side)? a sandbox\b", re.I),
    re.compile(r"\bsandboxed (?:plugin|process)", re.I),
    re.compile(r"\bposts? only when the creator clicks\b", re.I),
)


def test_no_page_says_a_plugin_cannot_post_or_is_sandboxed():
    found = []
    for path in PAGES:
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            found += [f"{path.relative_to(ROOT)}:{n}: {m.group(0)}" for claim in CLAIMS for m in claim.finditer(line)]
    assert not found, "\n".join(found)
    # The sentence that replaced the old claim, in local-apis.md.
    local = flat((DEV_DOCS / "local-apis.md").read_text(encoding="utf-8"))
    assert ("It keeps out web pages and scripts that don't know it, not programs running as you: any program "
            "running as the user can read the file that holds it, plugins included. A plugin must not install "
            "or remove plugins; Clips Kitty can't stop one that tries.") in local


# A sentence that names export or publisher plugins, and one that says they are still to come.
POSTING_PLUGINS = re.compile(r"\bexport\b|kind: publisher|`publisher`|\bpublishers\b|\bpublisher plugins?\b", re.I)
STILL_TO_COME = re.compile(r"(?<!not )\b(?:coming later|later|planned|still to come|coming soon)\b", re.I)
# What the pages say instead (D34).
POSTING = ("Posting isn't a plugin step: Clips Kitty posts clips itself, and through WoopSocial it can post to "
           "many sites at once on the creator's own account")
# Every page that names WoopSocial links it with the referral address and has the note beside it. The
# README has both once, in its publishing section; on the other pages the name itself is the link.
REFERRAL = "https://woopsocial.com/?via=clipskitty"
POSTING_LINKED = POSTING.replace("WoopSocial", f"[WoopSocial]({REFERRAL})")
AFFILIATE = "Affiliate link - Clips Kitty may earn a commission if you sign up through it, at no extra cost to you."
NO_PUBLISHER = "`kind: publisher` is refused: plugins don't post."


def _sentences(markdown: str) -> list[str]:
    """A Markdown page's sentences. A table's rows are read one at a time, so
    a sentence never runs from one row into the next."""
    out = []
    for block in re.split(r"\n\s*\n", markdown):
        for part in block.splitlines() if block.lstrip().startswith("|") else [block]:
            out += re.split(r"(?<=[.;!?])\s+", flat(part))
    return out


def test_no_page_says_export_or_publisher_plugins_are_coming():
    found = []
    for path in PAGES:
        if path.name == "CHANGELOG.md":
            continue  # a changelog says what each version had, such as the SDK's PLANNED_STEPS
        found += [f"{path.relative_to(ROOT)}: {sentence}" for sentence in _sentences(path.read_text(encoding="utf-8"))
                  if POSTING_PLUGINS.search(sentence) and STILL_TO_COME.search(sentence)]
    assert not found, "\n".join(found)
    assert POSTING in flat((ROOT / "README.md").read_text(encoding="utf-8"))
    for page in (DEV_DOCS / "README.md", SDK / "README.md", STEPS, TUTORIAL):
        said = flat(page.read_text(encoding="utf-8"))
        assert POSTING_LINKED in said, page.relative_to(ROOT)
        assert f"<sub>{AFFILIATE}</sub>" in said, page.relative_to(ROOT)
    for page in (ROOT / "README.md", DEV_DOCS / "README.md", SDK / "README.md", STEPS, DEV_DOCS / "plugin-manifest.md"):
        assert NO_PUBLISHER in flat(page.read_text(encoding="utf-8")), page.relative_to(ROOT)
    # The only WoopSocial address any page has is the referral one, and the README has its note too.
    addresses = {address for path in PAGES
                 for address in re.findall(r"https?://[^\s)\"'<>]*woopsocial[^\s)\"'<>]*",
                                           path.read_text(encoding="utf-8"))}
    assert addresses == {REFERRAL}
    assert AFFILIATE in flat((ROOT / "README.md").read_text(encoding="utf-8"))


# ---- the editor in Steps --------------------------------------------------------------------

# What the editor in Steps is handed there: the rater's three moments as the clips, and a
# transcript with word times saying "respawn timer" at 815.6 s, "Sam, a triple bloom" at
# 830.5 s and "triple bloom" again at 1003 s.
EDITOR_CLIPS = [{"start": 812, "end": 841.5, "score": 72}, {"start": 900, "end": 925, "score": 64},
                {"start": 1000, "end": 1012}]
EDITOR_TRANSCRIPT = {"language": "en", "segments": [
    {"start": 815.0, "end": 817.0, "text": "Just the respawn timer now.", "words": [
        {"start": 815.0, "end": 815.4, "word": "Just"}, {"start": 815.4, "end": 815.6, "word": "the"},
        {"start": 815.6, "end": 816.1, "word": "respawn"}, {"start": 816.1, "end": 816.6, "word": "timer"},
        {"start": 816.6, "end": 817.0, "word": "now."}]},
    {"start": 830.0, "end": 832.0, "text": "Nice one Sam, a triple bloom!", "words": [
        {"start": 830.0, "end": 830.3, "word": "Nice"}, {"start": 830.3, "end": 830.5, "word": "one"},
        {"start": 830.5, "end": 830.8, "word": "Sam,"}, {"start": 830.9, "end": 831.0, "word": "a"},
        {"start": 831.0, "end": 831.5, "word": "triple"}, {"start": 831.5, "end": 832.0, "word": "bloom!"}]},
    {"start": 905.0, "end": 915.0, "text": "Nothing happening here."},
    {"start": 1003.0, "end": 1010.0, "text": "What a triple bloom!"}]}


def suggestion_promise() -> str:
    """The one sentence that says when a suggested edit reaches a clip, as the
    app shows it on the Suggest edits switch and in the Marketplace."""
    marketplace = (ROOT / "ui" / "src" / "renderer" / "src" / "lib" / "marketplace.ts").read_text(encoding="utf-8")
    m = re.search(r"export const SUGGESTION_PROMISE =\s*'([^']*)'", marketplace)
    assert m, "SUGGESTION_PROMISE is not in marketplace.ts"
    return m.group(1)


def test_the_steps_page_editor_runs_as_written(tmp_path):
    """The editor in Steps, its manifest and its code exactly as the page shows
    them, run through `python -m clipskitty_sdk run --steps edit` on the
    inputs the page describes, prints what the page shows."""
    page = blocks(STEPS)
    manifest_text = next(b.text for b in page if b.lang == "yaml" and "quarkbloom-trimmer" in b.text)
    main = next(b.text for b in page if b.lang == "python" and "job.suggest_edit(m)" in b.text)
    shown = next(b.text for b in page if b.lang == "text" and b.text.startswith("Suggest edits:"))
    data = yaml.safe_load(manifest_text)
    report = validate(data)
    assert (report.errors, report.warnings) == ([], [])
    assert offers(data) == ("edit",)
    assert data["settings"]["mute_words"]["default"] == ""

    plugin = tmp_path / "quarkbloom-trimmer"
    (plugin / "src").mkdir(parents=True)
    (plugin / "clipskitty.yaml").write_text(manifest_text, encoding="utf-8")
    (plugin / "src" / "main.py").write_text(main, encoding="utf-8")
    assert lint_folder(plugin) == []
    transcript = tmp_path / "transcript.json"
    transcript.write_text(json.dumps(EDITOR_TRANSCRIPT), encoding="utf-8")
    clips = tmp_path / "clips.json"
    clips.write_text(json.dumps(EDITOR_CLIPS), encoding="utf-8")
    env = {**os.environ, "PYTHONPATH": str(SDK), "PYTHONUNBUFFERED": "1"}
    for name in ("PYTEST_CURRENT_TEST", "PYTEST_ADDOPTS", "PYTEST_XDIST_WORKER"):
        env.pop(name, None)
    done = subprocess.run([sys.executable, "-m", "clipskitty_sdk", "run", str(plugin), "--steps", "edit",
                           "--transcript", str(transcript), "--moments", str(clips), "--set", "mute_words=Sam",
                           "--job-dir", str(tmp_path / "job")],
                          cwd=tmp_path, env=env, capture_output=True, text=True, encoding="utf-8", timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr
    assert shown in done.stdout, f"steps.md shows:\n{shown}\nbut it printed:\n{done.stdout}"
    assert "changed:" not in done.stdout + done.stderr and "ignored:" not in done.stdout + done.stderr
    # The page says what it ran, and what each value means.
    prose = flat(STEPS.read_text(encoding="utf-8"))
    assert "`--set mute_words=Sam`, `run --steps edit` prints:" in prose
    assert "`tests/test_plugin_docs.py` runs it, as written here, through `python -m clipskitty_sdk run --steps edit`." in prose


def test_the_promise_sentence_is_the_apps():
    """Steps, Permissions and Security say when a suggestion reaches a clip in
    the app's own sentence, and none of them says a plugin can't change one."""
    promise = suggestion_promise()
    for name in ("steps.md", "permissions.md", "security.md"):
        text = flat((DEV_DOCS / name).read_text(encoding="utf-8"))
        assert promise in text, name
        assert not re.search(r"\bplugins? (?:can't|cannot|can not) (?:change|edit) (?:a |the )?clips?\b", text, re.I), name
    # What it is, and what it isn't: a description of what Clips Kitty does, not a wall.
    assert "That describes what Clips Kitty does with your answer; it is not a sandbox." in flat(
        STEPS.read_text(encoding="utf-8"))


# ---- PowerShell ------------------------------------------------------------------------------


def powershell_lines():
    for path in PAGES:
        for block in blocks(path):
            if block.lang in ("powershell", "pwsh", "ps1"):
                for k, line in enumerate(block.lines):
                    yield f"{path.relative_to(ROOT)}:{block.line + 1 + k}", line


def test_no_powershell_block_uses_double_ampersand():
    found = [f"{where}: {line}" for where, line in powershell_lines() if "&&" in line]
    assert not found, "\n".join(found)


def _outside_quotes(line: str) -> str:
    """The line without its quoted parts and without a comment."""
    bare = re.sub(r'"[^"]*"|\'[^\']*\'', "", line)
    return bare.split("#", 1)[0]


def test_no_powershell_block_has_an_unquoted_comma():
    found = [f"{where}: {line}" for where, line in powershell_lines() if "," in _outside_quotes(line)]
    assert not found, "PowerShell passes an unquoted a,b,c as separate arguments:\n" + "\n".join(found)


def test_powershell_blocks_use_py():
    found = [f"{where}: {line}" for where, line in powershell_lines()
             if re.match(r"^\s*(python3?|pip3?)\b", line)]
    assert not found, "PowerShell blocks run py -m, not python or pip:\n" + "\n".join(found)
    assert sum(1 for _ in powershell_lines()) > 20


def test_the_tutorial_and_cookbook_say_which_release_runs_plugins():
    sentence = release_sentence()
    assert sentence.startswith("Clips Kitty 2.1.0 is the first release that runs plugins")
    said = sentence.removesuffix(".")  # a page may end it with a link in brackets
    for page in (TUTORIAL, COOKBOOK, DEV_DOCS / "getting-started.md", DEV_DOCS / "sdk.md", DEV_DOCS / "README.md",
                 SDK / "README.md", ROOT / "CONTRIBUTING.md"):
        assert said in flat(page.read_text(encoding="utf-8")), page.name


# ---- settings, the picture, links -------------------------------------------------------------


def _template_for(folder: str, page_text: str) -> str | None:
    m = re.search(rf"clipskitty_sdk new {re.escape(folder)} --template ([\w-]+)", page_text)
    return m.group(1) if m else None


def _settings_of(page: Path, folder: str, tmp_path: Path) -> dict:
    here = page.parent
    template = _template_for(folder, page.read_text(encoding="utf-8"))
    if folder == "." and here.parent == scaffold.TEMPLATES_DIR:
        template = here.name
    if template:
        made = tmp_path / f"{template}-{len(list(tmp_path.iterdir()))}"
        scaffold.make(made, template)
        return load(made).get("settings") or {}
    for base in (here, ROOT):
        if (base / folder / "clipskitty.yaml").is_file():
            return load(base / folder).get("settings") or {}
    raise AssertionError(f"{page.relative_to(ROOT)}: can't tell which plugin `run {folder}` runs")


def test_settings_in_doc_commands_exist(tmp_path):
    checked = 0
    for page in PAGES:
        for block in blocks(page):
            for line in block.lines:
                if "clipskitty_sdk run " not in line or "--set" not in line:
                    continue
                words = shlex.split(line.replace("\\", "/"))
                folder = words[words.index("run") + 1]
                settings = _settings_of(page, folder, tmp_path)
                for i, word in enumerate(words):
                    if word == "--set":
                        name = words[i + 1].split("=", 1)[0]
                        assert name in settings, f"{page.relative_to(ROOT)}: {folder} has no setting {name}"
                        checked += 1
    assert checked >= 5


def test_the_picture_caption_is_exact():
    pictures = []
    for page in PAGES:
        for block in blocks(page):
            if block.lines and block.lines[0] == "Clips Kitty SDK":
                assert block.text == PICTURE, f"{page.relative_to(ROOT)} line {block.line}"
                pictures.append(page)
    assert {SDK / "README.md", DEV_DOCS / "README.md"} <= set(pictures)
    for page in pictures:
        assert CAPTION in page.read_text(encoding="utf-8")


def _anchors(path: Path) -> set[str]:
    """GitHub's anchors for a Markdown page's headings."""
    out = set()
    in_code = False
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.lstrip().startswith("```"):
            in_code = not in_code
        m = None if in_code else re.match(r"^#{1,6}\s+(.*?)\s*#*\s*$", line)
        if m:
            slug = re.sub(r"[^\w\- ]", "", m.group(1).strip().lower()).replace(" ", "-")
            n, base = 1, slug
            while slug in out:
                slug, n = f"{base}-{n}", n + 1
            out.add(slug)
    return out


def test_the_developer_pages_links_resolve():
    broken = []
    for page in sorted(DEV_DOCS.glob("*.md")):
        text = re.sub(r"```.*?```", "", page.read_text(encoding="utf-8"), flags=re.S)
        for target in re.findall(r"\]\(([^)\s]+)\)", text):
            if re.match(r"^[a-z]+:", target):
                continue
            file, _, anchor = target.partition("#")
            path = (page.parent / file).resolve() if file else page
            if not path.exists():
                broken.append(f"{page.name}: {target}")
            elif anchor and path.suffix == ".md" and anchor not in _anchors(path):
                broken.append(f"{page.name}: {target} (no such heading)")
    assert not broken, "\n".join(broken)
