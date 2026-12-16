"""espeak-ng data under a path with non-English letters (voice/espeak_data.py).

espeak-ng cannot open its data folder when the path has a letter outside
English, and then ends the whole engine process. An English path must load
exactly as before; any other path gets a copy in an English-only folder.
"""

import subprocess
import sys
import textwrap
import types
from pathlib import Path

import pytest

from voice import espeak_data
from voice.base import VoiceError

FOREIGN = "José Олександр 中文"


@pytest.fixture(autouse=True)
def _fresh(monkeypatch, tmp_path):
    monkeypatch.setattr(espeak_data, "_ready", {})
    monkeypatch.setenv("PROGRAMDATA", str(tmp_path / "programdata"))
    monkeypatch.setenv("ALLUSERSPROFILE", str(tmp_path / "programdata"))


def _data(root: Path) -> Path:
    src = root / "espeak-ng-data"
    (src / "voices").mkdir(parents=True)
    (src / "phontab").write_bytes(b"p" * 10)
    (src / "voices" / "en").write_text("name english")
    return src


def test_an_english_path_changes_nothing(tmp_path):
    src = _data(tmp_path / "with space O'Brien")
    assert espeak_data.usable(src, "piper") is None
    assert not (tmp_path / "programdata").exists()


def test_a_missing_folder_changes_nothing(tmp_path):
    assert espeak_data.usable(tmp_path / FOREIGN / "nope", "piper") is None


def test_a_foreign_path_gets_one_english_copy(tmp_path, monkeypatch):
    src = _data(tmp_path / FOREIGN)
    got = espeak_data.usable(src, "piper")
    assert got is not None and str(got).isascii()
    assert got.parent == tmp_path / "programdata" / "Clips Kitty" / "espeak-ng-data"
    assert (got / "phontab").read_bytes() == b"p" * 10
    assert (got / "voices" / "en").read_text() == "name english"

    # Asked again (in this engine or the next one), the finished copy is used.
    assert espeak_data.usable(src, "piper") == got
    monkeypatch.setattr(espeak_data, "_ready", {})
    monkeypatch.setattr(espeak_data.shutil, "copytree",
                        lambda *a, **k: pytest.fail("copied twice"))
    assert espeak_data.usable(src, "piper") == got


def test_a_half_made_copy_is_made_again(tmp_path, monkeypatch):
    src = _data(tmp_path / FOREIGN)
    got = espeak_data.usable(src, "kokoro")
    (got / espeak_data._MARKER).unlink()
    (got / "phontab").unlink()
    monkeypatch.setattr(espeak_data, "_ready", {})
    assert espeak_data.usable(src, "kokoro") == got
    assert (got / "phontab").is_file()


def test_new_data_gets_its_own_copy(tmp_path):
    src = _data(tmp_path / FOREIGN)
    first = espeak_data.usable(src, "piper")
    espeak_data._ready.clear()
    (src / "phontab").write_bytes(b"p" * 11)
    second = espeak_data.usable(src, "piper")
    assert second != first and (second / "phontab").read_bytes() == b"p" * 11


def test_no_copy_means_a_plain_message(tmp_path, monkeypatch):
    src = _data(tmp_path / FOREIGN)
    monkeypatch.setattr(espeak_data, "_home", lambda: None)
    with pytest.raises(VoiceError) as e:
        espeak_data.usable(src, "piper")
    assert str(e.value) == espeak_data.PATH_MESSAGE
    assert "C:\\ClipsKitty" in str(e.value) and "\u2014" not in str(e.value)


def test_piper_gets_the_copy_only_when_needed(monkeypatch, tmp_path):
    from multilingual import dub

    calls = []

    class FakeVoice:
        @staticmethod
        def load(model, **kw):
            calls.append(kw)
            return object()

    monkeypatch.setitem(sys.modules, "piper", types.SimpleNamespace(PiperVoice=FakeVoice))
    monkeypatch.setattr(dub, "_voices", {})
    monkeypatch.setattr(espeak_data, "piper_dir", lambda: None)
    dub._load_voice(tmp_path / "a.onnx")
    assert calls == [{}]

    monkeypatch.setattr(espeak_data, "piper_dir", lambda: tmp_path / "copy")
    dub._load_voice(tmp_path / "b.onnx")
    assert calls[-1] == {"espeak_data_dir": tmp_path / "copy"}


def test_kokoro_gets_the_copy_only_when_needed(monkeypatch, tmp_path):
    pytest.importorskip("kokoro_onnx")
    pytest.importorskip("onnxruntime")
    from voice.engines import kokoro

    seen = []

    class FakeKokoro:
        @staticmethod
        def from_session(session, voices, espeak_config=None):
            seen.append(espeak_config)
            return object()

    import kokoro_onnx
    import onnxruntime

    monkeypatch.setattr(kokoro_onnx, "Kokoro", FakeKokoro)
    monkeypatch.setattr(onnxruntime, "InferenceSession", lambda *a, **k: object())
    monkeypatch.setattr(espeak_data, "kokoro_config", lambda: None)
    kokoro._session(tmp_path, 2)
    marker = object()
    monkeypatch.setattr(espeak_data, "kokoro_config", lambda: marker)
    kokoro._session(tmp_path, 2)
    assert seen == [None, marker]


# The real thing, in a child process because espeak-ng ends the process it
# fails in. Piper's own espeak-ng data, copied under a foreign folder name.
_PHONEMIZE = textwrap.dedent("""
    import sys
    from pathlib import Path
    sys.path.insert(0, sys.argv[2])
    from piper.phonemize_espeak import EspeakPhonemizer
    data = Path(sys.argv[1])
    if sys.argv[3] == "fixed":
        from voice import espeak_data
        data = espeak_data.usable(data, "piper") or data
    print(ascii(EspeakPhonemizer(data).phonemize("en-us", "hello")))
""")


def test_real_piper_espeak_under_a_foreign_path(tmp_path):
    pytest.importorskip("piper.phonemize_espeak")
    from piper.phonemize_espeak import ESPEAK_DATA_DIR

    if not str(ESPEAK_DATA_DIR).isascii():
        pytest.skip("this Python's own espeak-ng data is under a foreign path")
    foreign = tmp_path / FOREIGN / "espeak-ng-data"
    import shutil

    shutil.copytree(ESPEAK_DATA_DIR, foreign)
    script = tmp_path / "phonemize.py"
    script.write_text(_PHONEMIZE, encoding="utf-8")
    root = str(Path(__file__).resolve().parent.parent)

    def run(mode):
        return subprocess.run([sys.executable, str(script), str(foreign), root, mode],
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=120)

    broken = run("as-is")
    assert broken.returncode != 0 and "phontab" in broken.stderr
    fixed = run("fixed")
    assert fixed.returncode == 0, fixed.stderr
    assert "h" in fixed.stdout
