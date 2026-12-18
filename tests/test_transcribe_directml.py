"""Which engine transcribes, now that AMD and Intel cards have one (#227, #296).

transcription/transcriber._load_model: when core/gpu.gpu_backend() says
DirectML (an AMD/Intel card, or the path forced), Whisper large-v3-turbo runs
there (transcription/dml_whisper.py). NVIDIA's CUDA path, an explicit cpu or
cuda, and a PC with no card are exactly as before. The card and the engine
are stand-ins here; the real engine is checked on the developer's RTX 3060.
"""

import sys
import types
from pathlib import Path

import pytest

# The DirectML engine needs numpy, which CI's light install lacks.
pytest.importorskip("numpy")

from core import dml
from transcription import transcriber

AMD = ("directml", "AMD Radeon RX 9060 XT", 1)
NVIDIA_DML = ("directml", "NVIDIA GeForce RTX 3060", 0)


@pytest.fixture
def pc(monkeypatch, tmp_path):
    """pc(backend, forced=False, files=True, starts=True, cuda_works=True):
    a PC; returns the list of engines made, in order."""
    made = []
    dml._reset()
    folder = tmp_path / "whisper-onnx"
    monkeypatch.setenv("CLIPS_KITTY_WHISPER_ONNX_DIR", str(folder))
    monkeypatch.delenv("CLIPS_KITTY_DML_METACOMMANDS", raising=False)

    def apply(backend, forced=False, files=True, starts=True, cuda_works=True):
        from core import gpu
        from transcription import dml_whisper

        class WhisperModel:
            def __init__(self, name, device="cpu", compute_type="auto"):
                if device == "cuda" and not cuda_works:
                    raise RuntimeError("CUDA driver version is insufficient")
                made.append(("ct2", device, Path(name).name))
                self.model = types.SimpleNamespace(device=device)

        monkeypatch.setitem(sys.modules, "faster_whisper", types.SimpleNamespace(WhisperModel=WhisperModel))
        monkeypatch.setattr(transcriber, "_cuda12_blas", lambda: ".")
        monkeypatch.setattr(gpu, "gpu_backend", lambda config=None: backend)
        monkeypatch.setattr(gpu, "backend_preference", lambda config=None: "directml" if forced else "auto")
        monkeypatch.setattr(dml_whisper, "missing_files", lambda f: [] if files else ["encoder.onnx"])

        def make_model(f, index, no_metacommands=False, **_k):
            if not starts:
                raise RuntimeError("DirectML did not start on adapter 1")
            made.append(("dml", index, str(f), no_metacommands))
            return types.SimpleNamespace(model=types.SimpleNamespace(device="directml"))

        monkeypatch.setattr(dml_whisper, "make_model", make_model)
        return made

    yield apply
    dml._reset()


def test_an_amd_card_transcribes_large_v3_turbo_on_directml(pc, capsys, tmp_path):
    made = pc(AMD)
    model = transcriber._load_model("auto", "auto")
    assert made == [("dml", 1, str(tmp_path / "whisper-onnx"), True)]        # no CUDA attempt at all
    assert model.model.device == "directml"
    assert "GPU (DirectML) active on AMD Radeon RX 9060 XT" in capsys.readouterr().out


def test_without_the_model_files_it_says_so_and_uses_the_cpu_as_before(pc, capsys, tmp_path):
    made = pc(AMD, files=False)
    transcriber._load_model("auto", "auto")
    assert made == [("ct2", "cpu", "small")]
    out = capsys.readouterr().out
    assert str(tmp_path / "whisper-onnx") in out and "1.9 GB" in out and "CPU" in out


def test_directml_that_will_not_start_falls_back_to_the_cpu(pc, capsys):
    made = pc(AMD, starts=False)
    transcriber._load_model("auto", "auto")
    assert made == [("ct2", "cpu", "small")]
    assert "DirectML could not start" in capsys.readouterr().out


def test_an_nvidia_card_keeps_ctranslate2_cuda_when_it_runs(pc):
    made = pc(NVIDIA_DML)                       # PyTorch's CUDA is unusable, CTranslate2's is fine
    transcriber._load_model("auto", "auto")
    assert made == [("ct2", "cuda", "large-v3-turbo")]


def test_an_nvidia_card_whose_cuda_fails_uses_directml_instead_of_the_cpu(pc):
    made = pc(NVIDIA_DML, cuda_works=False)
    transcriber._load_model("auto", "auto")
    assert [m[0] for m in made] == ["dml"]


def test_forcing_directml_on_nvidia_goes_straight_to_directml(pc, monkeypatch):
    made = pc(NVIDIA_DML, forced=True)
    monkeypatch.setenv("CLIPS_KITTY_DML_METACOMMANDS", "1")
    transcriber._load_model("auto", "auto")
    assert made == [("dml", 0, made[0][2], False)]


@pytest.mark.parametrize("backend", [("cuda", "NVIDIA GeForce RTX 3060", 0), ("cpu", "no GPU", None)])
def test_cuda_and_cpu_backends_are_untouched(pc, backend):
    made = pc(backend)
    transcriber._load_model("auto", "auto")
    assert made == [("ct2", "cuda", "large-v3-turbo")]       # today's rule: CTranslate2 decides


@pytest.mark.parametrize("size,device", [("auto", "cpu"), ("auto", "cuda"), ("small", "auto"), ("medium", "auto")])
def test_an_explicit_device_or_another_model_size_never_uses_directml(pc, size, device):
    made = pc(AMD)
    transcriber._load_model(size, device)
    assert all(m[0] == "ct2" for m in made)


def test_the_folder_setting_is_used_when_no_env_overrides(pc, monkeypatch, tmp_path):
    made = pc(AMD)
    monkeypatch.delenv("CLIPS_KITTY_WHISPER_ONNX_DIR")
    transcriber._load_model("auto", "auto", {"whisper": {"onnx_dir": str(tmp_path / "set")}})
    assert made[0][2] == str(tmp_path / "set")


# ---- a card that fails partway -------------------------------------------------------------


class Segment:
    def __init__(self, start, text):
        self.start, self.end, self.text, self.words = start, start + 1.0, text, []


class Info:
    duration, language = 2.0, "en"


def _model(device, fail=None):
    def run():
        yield Segment(0.0, "first words from the " + device)
        if fail:
            raise fail

    return types.SimpleNamespace(model=types.SimpleNamespace(device=device),
                                 transcribe=lambda *a, **k: (run(), Info()))


def test_a_directml_failure_mid_run_finishes_on_the_cpu_and_is_remembered(tmp_path, monkeypatch, capsys):
    dml._reset()
    models = [_model("directml", fail=dml.DirectMLError("DirectML failed (887A0005 device removed)")),
              _model("cpu")]
    asked = []

    def load(size, device, config=None):
        asked.append(device)
        return models.pop(0)

    monkeypatch.setattr(transcriber, "_load_model", load)
    segments = transcriber.transcribe(tmp_path / "v.mp4", "vid", tmp_path, model_size="auto", device="auto",
                                      config={})
    assert asked == ["auto", "cpu"] and [s.text for s in segments] == ["first words from the cpu"]
    assert "transcribing again on the CPU" in capsys.readouterr().out
    assert "887A0005" in dml.failed("transcription")
    assert (tmp_path / "vid.json").exists()
    dml._reset()


def test_after_a_failure_the_rest_of_the_run_does_not_try_directml_again(pc, capsys):
    made = pc(AMD, cuda_works=False)
    dml.mark_failed("transcription", "DirectML failed (device removed)")
    transcriber._load_model("auto", "auto")
    assert made == [("ct2", "cpu", "small")]
    assert "not using DirectML again" in capsys.readouterr().out


def test_a_cancel_during_a_directml_run_is_not_retried(tmp_path, monkeypatch):
    from core import cancel

    monkeypatch.setattr(transcriber, "_load_model",
                        lambda *a, **k: _model("directml", fail=cancel.CancelledError("cancelled")))
    with pytest.raises(cancel.CancelledError):
        transcriber.transcribe(tmp_path / "v.mp4", "vid", tmp_path, model_size="auto", device="auto")


# ---- core/dml additions ------------------------------------------------------------------------


def test_directml_provider_options_are_added_to_the_device():
    assert dml.providers(2) == [(dml.PROVIDER, {"device_id": 2}), dml.CPU]
    assert dml.providers(1, {"disable_metacommands": "True"}) == [
        (dml.PROVIDER, {"device_id": 1, "disable_metacommands": "True"}), dml.CPU]


def test_dictation_finishes_on_the_cpu_when_directml_fails(monkeypatch):
    from server import dictation

    dml._reset()
    loads = []

    class Model:
        def __init__(self, device):
            self.device = device

        def transcribe(self, *a, **k):
            if self.device == "directml":
                raise dml.DirectMLError("DirectML failed (out of memory)")
            return iter([types.SimpleNamespace(text="hello")]), None

    def loader(device):
        loads.append(device)
        return Model("directml" if device == "auto" else "cpu")

    m = dictation._Model(loader=loader, keep_seconds=0.01)
    assert m.run([0.0] * 16000, None, "auto") == "hello"
    assert loads == ["auto", "cpu"] and dml.failed("transcription")
    dml._reset()


def test_dictation_finds_the_model_in_a_custom_data_folder_like_clip_jobs(pc, monkeypatch, tmp_path):
    """With the data folder moved (paths.data_dir), dictation must use the
    speech model kept there, not look in the default folder and fall back to
    the processor."""
    from server import dictation
    from transcription import dml_whisper

    made = pc(AMD)
    monkeypatch.delenv("CLIPS_KITTY_WHISPER_ONNX_DIR", raising=False)
    config = {"paths": {"data_dir": str(tmp_path / "elsewhere")}}
    inner = dml_whisper.make_model

    def make_model(folder, index, **kw):
        inner(folder, index, **kw)
        return types.SimpleNamespace(
            model=types.SimpleNamespace(device="directml"),
            transcribe=lambda *a, **k: (iter([types.SimpleNamespace(text="hello")]), None))

    monkeypatch.setattr(dml_whisper, "make_model", make_model)
    model = dictation._Model(keep_seconds=0.01)
    assert model.run([0.0] * 16000, None, "auto", config) == "hello"
    folder = tmp_path / "elsewhere" / "models" / "whisper-onnx" / "large-v3-turbo"
    assert [m[:3] for m in made] == [("dml", 1, str(folder))]


def test_the_missing_model_log_points_to_settings_only_where_the_download_is_offered(pc, capsys, monkeypatch,
                                                                                     tmp_path):
    monkeypatch.delenv("CLIPS_KITTY_WHISPER_ONNX_DIR", raising=False)
    config = {"paths": {"data_dir": str(tmp_path / "data")}}
    pc(AMD, files=False)
    transcriber._load_model("auto", "auto", config)
    assert "download them in Settings, under Setup" in capsys.readouterr().out


def test_an_nvidia_card_whose_cuda_fails_is_not_told_to_download_in_settings(pc, capsys, monkeypatch, tmp_path):
    """Settings never offers the download to an NVIDIA card, so the log must
    not send anyone there."""
    monkeypatch.delenv("CLIPS_KITTY_WHISPER_ONNX_DIR", raising=False)
    config = {"paths": {"data_dir": str(tmp_path / "data")}}
    made = pc(NVIDIA_DML, cuda_works=False, files=False)
    transcriber._load_model("auto", "auto", config)
    out = capsys.readouterr().out
    assert made == [("ct2", "cpu", "small")]
    assert "aren't there yet" in out and "Settings" not in out


def test_a_folder_of_ones_own_is_not_told_to_download_in_settings(pc, capsys):
    pc(AMD, files=False)                         # the fixture sets CLIPS_KITTY_WHISPER_ONNX_DIR
    transcriber._load_model("auto", "auto")
    assert "Settings" not in capsys.readouterr().out
