"""The parts of Piper's Python API that dubbing and the voice layer call.

tests/test_voice_dub_piper_snapshot.py fakes Piper, so a Piper update that
renames or reshapes one of these would pass it and fail only in the app
(multilingual/dub.py, voice/espeak_data.py). This asks the installed Piper
itself. Skipped where Piper is not installed (the CI light install).

With CLIPS_TEST_PIPER_VOICE naming a voice model (.onnx, with its .onnx.json
beside it) one sentence is also spoken, at two paces, through dub._speak.
"""

import inspect
import os
import wave
from pathlib import Path

import pytest

piper = pytest.importorskip("piper")


def test_the_names_dubbing_imports_are_there():
    from piper import PiperVoice, SynthesisConfig  # noqa: F401
    from piper.download_voices import download_voice
    from piper.phonemize_espeak import ESPEAK_DATA_DIR

    assert Path(ESPEAK_DATA_DIR).is_dir()
    params = list(inspect.signature(download_voice).parameters)
    # ensure_voice() calls download_voice(name, voices_dir), by position.
    assert len(params) >= 2


def test_load_and_synthesize_take_what_dubbing_passes():
    from piper import PiperVoice, SynthesisConfig

    assert "espeak_data_dir" in inspect.signature(PiperVoice.load).parameters
    assert "syn_config" in inspect.signature(PiperVoice.synthesize_wav).parameters
    config = SynthesisConfig(length_scale=1.2)
    config.speaker_id = 3
    assert config.length_scale == 1.2 and config.speaker_id == 3


def test_the_espeak_data_hand_over_still_finds_pipers_folder():
    from voice import espeak_data

    # None only when the folder is unusable; on an English path it is
    # Piper's own folder or a copy of it, and either way it exists.
    found = espeak_data.piper_dir()
    assert found is None or Path(found).is_dir()


@pytest.mark.skipif(not os.environ.get("CLIPS_TEST_PIPER_VOICE"),
                    reason="CLIPS_TEST_PIPER_VOICE names no voice model")
def test_a_real_voice_speaks_and_its_pace_changes_its_length(tmp_path):
    from multilingual import dub

    model = Path(os.environ["CLIPS_TEST_PIPER_VOICE"])
    voices = tmp_path / "voices"
    voices.mkdir()
    for suffix in (".onnx", ".onnx.json"):
        (voices / (model.stem + suffix)).write_bytes(model.with_suffix(suffix).read_bytes())

    def spoken(rate: float) -> float:
        out = tmp_path / f"say_{rate}.wav"
        assert dub._speak("Hola a todos, esto es una prueba.", model.stem, voices, out, rate=rate)
        with wave.open(str(out), "rb") as w:
            assert w.getnchannels() == 1 and w.getframerate() > 0
            return w.getnframes() / w.getframerate()

    normal, slow = spoken(1.0), spoken(1.4)
    assert 0.8 < normal < 6.0
    assert slow > normal * 1.15
