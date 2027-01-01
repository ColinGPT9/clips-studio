"""FFmpeg's messages are UTF-8 on every PC, and Python's default isn't.

`text=True` alone decodes with the PC's own code page: cp932 on a Japanese
Windows, cp1252 on an English one. FFmpeg's messages name the file, so a video
called ゲーム実況.mp4 made the decode fail. subprocess.run doesn't raise for that
on Windows: it returns with stderr None. A failed render then stopped on
"'NoneType' object is not subscriptable" in place of FFmpeg's reason, and the
editor's loudness measurement, which FFmpeg prints beside the file's name,
silently came back as "not measured".

The shipped engine can't be switched to UTF-8 from outside (a frozen Python
ignores PYTHONUTF8), so each call has to say it.
"""

import ast
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
NAME = "ゲーム実況.mp4"

# The files that show or read what FFmpeg wrote on stderr.
READERS = [
    "gaming/compose.py", "kitty_editor/fastbase.py", "kitty_editor/sections.py", "longform/assemble.py",
    "multilingual/burn.py", "multilingual/dub.py", "sports/basketball/crop/observe.py",
    "transcription/cloud.py", "video/cropper.py", "video/cutter.py", "video/encoding.py",
    "video/hyperframes.py", "video/outro.py", "video_editor/export.py", "video_editor/watermark.py",
]


def _text_calls_without_encoding(path: Path) -> list[int]:
    """Lines of the calls in functions that read .stderr which decode it
    with whatever the PC uses."""
    found = set()
    for fn in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if not isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        nodes = list(ast.walk(fn))
        if not any(isinstance(n, ast.Attribute) and n.attr == "stderr" for n in nodes):
            continue
        for n in nodes:
            if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) and n.func.attr in ("run", "Popen"):
                names = {k.arg for k in n.keywords}
                if "text" in names and "encoding" not in names:
                    found.add(n.lineno)
    return sorted(found)


@pytest.mark.parametrize("name", READERS)
def test_what_ffmpeg_says_is_read_as_utf8(name):
    assert _text_calls_without_encoding(ROOT / name) == []


@pytest.fixture
def japanese_pc(monkeypatch):
    """Run a stand-in for FFmpeg that names the file in UTF-8, on a PC whose
    code page is cp932, whatever this one's is."""
    real = subprocess.run
    says = {"text": "", "code": 0}

    def run(cmd, *args, **kwargs):
        if kwargs.get("text"):
            kwargs.setdefault("encoding", "cp932")
        script = f"import sys; sys.stderr.buffer.write({says['text'].encode()!r}); sys.exit({says['code']})"
        try:
            return real([sys.executable, "-c", script], *args, **kwargs)
        except UnicodeDecodeError:  # what Windows returns, on the systems that raise
            return subprocess.CompletedProcess(cmd, says["code"], "", None)

    monkeypatch.setattr(subprocess, "run", run)
    return says


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_failed_cut_says_what_ffmpeg_said(japanese_pc, monkeypatch, tmp_path):
    from core.models import ClipCandidate
    from video import cutter

    monkeypatch.setattr(cutter, "using_hardware_encoder", lambda: False)
    monkeypatch.setattr(cutter, "video_encoder_args", lambda *a: ["-c:v", "libx264"])
    monkeypatch.setattr(cutter, "hwaccel_input_args", lambda: [])
    japanese_pc.update(text=f"{NAME}: Invalid data found when processing input", code=1)
    with pytest.raises(RuntimeError, match=f"{NAME}: Invalid data found"):
        cutter.cut_clip(tmp_path / NAME, ClipCandidate(start=0, end=5, score=1, reason=""), tmp_path / "out.mp4")


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_loudness_is_measured_whatever_the_file_is_called(japanese_pc):
    from kitty_editor import sections

    japanese_pc["text"] = f"Input #0, mov, from '{NAME}':\n" + '{\n "input_i" : "-25.0",\n "input_tp" : "-20.0"\n}\n'
    assert sections.loudness_gain(NAME, 0.0, 10.0) == pytest.approx(3.5481, abs=1e-3)
