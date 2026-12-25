"""The skills people give their AI coding assistant (skills/) and the guide that hands one to them
(docs/developers/build-with-an-assistant.md): the format every assistant reads, links and anchors that
exist, commands and calls that exist, and the same four blanks in the guide and in the skill.

Light at import: no FFmpeg, Pillow or NumPy. What needs FFmpeg skips without it. The format is the
one of https://agentskills.io/specification.
"""

import importlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
SDK = ROOT / "sdk" / "python"
if str(SDK) not in sys.path:
    sys.path.insert(0, str(SDK))

from clipskitty_sdk import __main__ as cli  # noqa: E402
from clipskitty_sdk import counters, media, read_job, samples, scaffold, signals, testing  # noqa: E402

SKILLS = ROOT / "skills"
MAKER = SKILLS / "clips-kitty-game-plugin"
GUIDE = ROOT / "docs" / "developers" / "build-with-an-assistant.md"
PAGES = [*sorted(SKILLS.rglob("*.md")), GUIDE]
OURS = "https://github.com/ColinGPT9/clips-studio/"
RAW = "https://raw.githubusercontent.com/ColinGPT9/clips-studio/main/"
FENCE = re.compile(r"```.*?```", re.S)
needs_ffmpeg = pytest.mark.skipif(not (shutil.which("ffmpeg") and shutil.which("ffprobe")),
                                  reason="needs FFmpeg and FFprobe")


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def named(page: Path) -> str:
    return page.relative_to(ROOT).as_posix()


# ---- the format -----------------------------------------------------------------------------


def test_the_two_skills_are_there():
    assert [p.parent.name for p in sorted(SKILLS.glob("*/SKILL.md"))] == ["clips-kitty", "clips-kitty-game-plugin"]


@pytest.mark.parametrize("folder", ["clips-kitty", "clips-kitty-game-plugin"])
def test_a_skill_follows_the_format(folder):
    text = read(SKILLS / folder / "SKILL.md")
    found = re.match(r"---\n(.*?)\n---\n(.+)", text, re.S)
    assert found, "SKILL.md begins with its front matter"
    head = yaml.safe_load(found[1])
    assert set(head) <= {"name", "description", "license", "compatibility", "metadata", "allowed-tools"}
    assert head["name"] == folder
    assert len(folder) <= 64 and re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", folder)
    assert isinstance(head["description"], str) and 0 < len(head["description"]) <= 1024
    assert "Use when" in head["description"]
    if "compatibility" in head:
        assert 0 < len(head["compatibility"]) <= 500
    assert all(isinstance(k, str) and isinstance(v, str) for k, v in head.get("metadata", {}).items())
    assert len(text.splitlines()) < 300  # an assistant loads all of it at once; the format allows 500


def test_every_file_of_the_new_skill_is_linked_from_its_first_page():
    text = read(MAKER / "SKILL.md")
    files = [p.relative_to(MAKER).as_posix() for p in MAKER.rglob("*")
             if p.is_file() and p.name != "SKILL.md" and "__pycache__" not in p.parts]
    assert files
    for name in files:
        assert name in text, name
        assert name.count("/") == 1, f"{name}: one level deep"


# ---- links ----------------------------------------------------------------------------------


def anchors(page: Path) -> set[str]:
    """GitHub's anchors for a page's headings."""
    heads = re.findall(r"(?m)^#{1,6}\s+(.*?)\s*$", FENCE.sub("", read(page)))
    return {re.sub(r"[^\w\- ]", "", head.lower()).replace(" ", "-") for head in heads}


def target(page: Path, link: str) -> tuple[Path | None, str]:
    """The file in this repository a link leads to (None for another site), and its anchor."""
    link, _, anchor = link.partition("#")
    if link.startswith(RAW):
        return ROOT / link.removeprefix(RAW), anchor
    if link.startswith((OURS + "blob/main/", OURS + "tree/main/")):
        return ROOT / link.removeprefix(OURS).split("/", 2)[2], anchor
    if re.match(r"[a-z]+:", link):
        return None, anchor
    return (page.parent / link if link else page), anchor


@pytest.mark.parametrize("page", PAGES, ids=named)
def test_every_link_leads_somewhere(page):
    text = read(page)
    links = re.findall(r"\]\(([^)\s]+)\)", FENCE.sub("", text))
    links += [url.rstrip(".,)`") for url in re.findall(rf"{re.escape(RAW)}[^\s`\")]+", text)]
    broken = []
    for link in links:
        file, anchor = target(page, link)
        if file is not None and (not file.exists() or (anchor and anchor not in anchors(file))):
            broken.append(link)
    assert not broken, broken


# ---- commands and calls ---------------------------------------------------------------------


def test_every_command_exists(capsys):
    said = {(named(page), command) for page in PAGES
            for command in re.findall(r"-m clipskitty_sdk ([a-z]+)", read(page))}
    assert {command for _, command in said} >= {"new", "run", "listing"}
    for page, command in sorted(said):
        with pytest.raises(SystemExit) as stop:
            cli.main([command, "--help"])
        assert stop.value.code == 0, f"{page}: {command}"
    capsys.readouterr()


def test_every_option_of_new_run_and_listing_exists(capsys):
    for page in PAGES:
        for command, rest in re.findall(r"-m clipskitty_sdk ([a-z]+)([^\n`]*)", read(page)):
            with pytest.raises(SystemExit):
                cli.main([command, "--help"])
            known = capsys.readouterr().out
            for option in re.findall(r"(?<!\S)--[a-z-]+", rest):
                assert option in known, f"{named(page)}: {command} {option}"


@pytest.mark.parametrize("page", PAGES, ids=named)
def test_every_call_exists(page):
    text = re.sub(r"https?://\S+", "", read(page))
    for module, name in re.findall(r"\b(media|signals|counters|text|local_model|testing)\.([A-Za-z_]+)", text):
        if name not in ("py", "md"):
            assert hasattr(importlib.import_module(f"clipskitty_sdk.{module}"), name), f"{module}.{name}"
    for name in re.findall(r"\bboard\.([a-z_]+)", text):
        assert name in counters.Board.__dataclass_fields__ or hasattr(counters.Board, name), f"board.{name}"


# ---- the guide and the skill say the same ----------------------------------------------------


def test_the_text_to_paste_has_the_blanks_the_skill_asks_for():
    asked = re.findall(r"(?m)^\d\. \*\*(.+?):\*\*", read(MAKER / "SKILL.md").split("## 2.")[0])
    assert len(asked) == 4
    texts = re.findall(r"```text\n(.*?)\n```", read(GUIDE), re.S)
    blank, filled, _wrong, long = texts
    for text in (blank, filled, long):
        assert re.findall(r"(?m)^(My game or show|A great .+? when|My recording .+? PC|Moments .+? post): ", text) == asked
    assert len(re.findall(r"\[[^\]]+\]", blank)) == 4 and "[" not in filled
    for text in (blank, filled):
        assert RAW + "skills/clips-kitty-game-plugin/SKILL.md" in text
    # Only the four blanks differ.
    pattern = re.sub(r"\\\[.+?\\\]", ".+", re.escape(blank))
    assert re.fullmatch(pattern, filled)


def test_the_pages_say_nothing_about_this_pc_and_have_no_long_dashes():
    for page in [*sorted(MAKER.rglob("*.md")), *sorted(MAKER.rglob("*.py")), GUIDE]:
        text = read(page)
        assert "\u2014" not in text and "\u2013" not in text, named(page)
        assert not re.search(r"(?i)[a-z]:[\\/]+(users|clips_research)\b", text), named(page)


# ---- what the skill runs --------------------------------------------------------------------


def sample(folder: Path) -> Path:
    return samples.make_sample(folder / "sample.mp4", shutil.which("ffmpeg"))[0]


def contact_sheet():
    sys.path.insert(0, str(MAKER / "scripts"))
    try:
        return importlib.import_module("contact_sheet")
    finally:
        sys.path.pop(0)


def test_the_contact_sheet_writes_its_times():
    sheet = contact_sheet()
    assert [sheet.clock(t) for t in (0, 831, 3723, 97.5, 59.96)] == ["0:00", "13:51", "1:02:03", "1:37.5", "1:00"]
    bar = sheet.label("1:0", 60)
    assert len(bar) == 60 * sheet.BAR * 3 and bar.count(b"\xff\xff\x00") > 50
    assert sheet.label("10:00:00.5", 12)  # too narrow for the time: cut off, no error


def test_the_contact_sheet_refuses_a_plugins_folder(tmp_path, monkeypatch):
    sheet = contact_sheet()
    monkeypatch.setattr(sheet.shutil, "which", lambda name: name)
    (tmp_path / "clipskitty.yaml").write_text("id: a/b\n", encoding="utf-8")
    video = tmp_path / "a.mp4"
    video.write_bytes(b"")
    with pytest.raises(SystemExit, match="inside a plugin's folder"):
        sheet.main([str(video), "--out", str(tmp_path / "work" / "all")])


@needs_ffmpeg
def test_the_contact_sheet_shows_the_right_second_and_part(tmp_path, capsys):
    video = sample(tmp_path)
    sheet = contact_sheet()
    out = tmp_path / "my game" / "top"
    assert sheet.main([str(video), "--from", "14", "--to", "26", "--every", "12",
                       "--region", "0.30,0.10,0.40,0.10", "--wide", "200", "--out", str(out)]) == 0
    assert "0:14 to 0:26" in capsys.readouterr().out
    page = out.with_name("top-01.jpg")
    # Two pictures of the banner's place: without the banner at 14 s, with it at 26 s.
    size = json.loads(subprocess.run(["ffprobe", "-v", "error", "-of", "json", "-show_entries", "stream=width,height",
                                      str(page)], capture_output=True, text=True, check=True).stdout)["streams"][0]
    high = round(200 * 36 / 256)
    assert (size["width"], size["height"]) == (2 * (200 + sheet.GAP), sheet.BAR + high)
    rgb = subprocess.run(["ffmpeg", "-v", "error", "-i", str(page), "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True, check=True).stdout

    def dot(x):
        at = ((sheet.BAR + high // 2) * size["width"] + x) * 3
        return tuple(rgb[at:at + 3])

    red = dot(200 + sheet.GAP + 100)
    assert red[0] > 180 and max(red[1:]) < 100, red
    assert min(dot(100)) > 150, dot(100)  # the sample's light grey


@needs_ffmpeg
def test_the_probe_runs_as_written(tmp_path):
    code = re.search(r"```python\n(.*?)```", read(MAKER / "SKILL.md"), re.S)[1]
    sample(tmp_path)
    scaffold.make(tmp_path / "my-plugin", "blank")
    code = code.replace("SHORT-NAME", "my-plugin").replace("C:/Videos/match.mp4", "sample.mp4")
    (tmp_path / "probe.py").write_text(code, encoding="utf-8")
    done = subprocess.run([sys.executable, "probe.py"], cwd=tmp_path, capture_output=True, text=True,
                          env={**os.environ, "PYTHONPATH": str(SDK)})
    assert (done.returncode, done.stdout) == (0, "0:22.0 for 4.5 s\n"), done.stderr


@needs_ffmpeg
def test_a_sign_can_be_compared_with_a_kept_look(tmp_path):
    scaffold.make(tmp_path / "my-plugin", "blank")
    job = read_job(testing.make_job(tmp_path / "job", tmp_path / "my-plugin", video=sample(tmp_path)))
    frames = list(media.frames(job, fps=1, region="0.30,0.10,0.40,0.10"))
    kept = frames[24].rgb.hex()
    assert len(frames[24].rgb) == 768
    look = media.Frame(0, 32, 8, bytes.fromhex(kept))
    assert [f.t for f in frames if signals.difference(f, look) < 12] == [22, 23, 24, 25, 26]
