"""AI Chat's microphone: POST /agent/dictate and server/dictation.py.

The route takes a short recording and answers with its words, from this
PC's own Whisper. Here Whisper is stood in for (a fake model that says what
it was given), and so is the decoder where faster-whisper isn't installed:
nothing is transcribed for real. The route is checked through FastAPI's
TestClient on a temporary data folder; nothing listens on the engine's port.

- It needs the session header and an Origin of this PC's own.
- Too big, too long, empty and not-audio recordings are refused in plain words.
- The words come back as text and nothing is written to the data folder.
- The language is always detected: the content language setting is the
  streams' language, not the speaker's.
"""

import io
import struct
import wave

import pytest

from server import dictation


def wav_bytes(seconds: float, rate: int = 16000) -> bytes:
    """A WAV of a quiet tone, `seconds` long."""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        frames = int(seconds * rate)
        w.writeframes(b"".join(struct.pack("<h", (i % 50) * 40) for i in range(frames)))
    return buf.getvalue()


def wav_samples(data: bytes):
    """A decoder stand-in for WAV bytes: 16 kHz-equivalent samples as a list."""
    try:
        with wave.open(io.BytesIO(data), "rb") as w:
            frames = w.getnframes()
            rate = w.getframerate()
    except Exception:
        raise dictation.DictationError("not_audio", "That recording could not be read.") from None
    seconds = frames / rate
    if seconds > dictation.MAX_SECONDS:
        raise dictation.DictationError("too_long", "That recording is too long. Keep it under two minutes.")
    if seconds < 0.1:
        raise dictation.DictationError("empty", "Nothing was recorded.")
    return [0.0] * int(seconds * dictation.SAMPLE_RATE)


class _Seg:
    def __init__(self, text):
        self.text = text


class FakeWhisper:
    def __init__(self, words=(" Make three Shorts", "  from my last stream. ")):
        self.words = list(words)
        self.calls = []

    def transcribe(self, samples, **kwargs):
        self.calls.append({"samples": len(samples), **kwargs})
        return iter(_Seg(w) for w in self.words), None


@pytest.fixture
def fake(monkeypatch):
    whisper = FakeWhisper()
    loads = []

    def loader(device):
        loads.append(device)
        return whisper

    model = dictation._Model(loader=loader, keep_seconds=60)
    monkeypatch.setattr(dictation, "_shared", model)
    monkeypatch.setattr(dictation, "decode", wav_samples)
    whisper.loads = loads
    return whisper


@pytest.fixture
def env(tmp_path, monkeypatch, fake):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    pytest.importorskip("yaml")
    from fastapi.testclient import TestClient

    from main import BUNDLED_CONFIG, load_config
    from plugins import session
    from server.api import create_app

    monkeypatch.delenv("CLIPS_KITTY_SESSION_SECRET", raising=False)
    data_dir = tmp_path / "data"
    config = load_config(BUNDLED_CONFIG)
    config["paths"]["data_dir"] = str(data_dir)
    app = create_app(config, tmp_path / "settings.yaml")
    client = TestClient(app, base_url="http://127.0.0.1")
    secret = session.path(data_dir).read_text(encoding="utf-8").strip()

    class Env:
        pass

    e = Env()
    e.client, e.config, e.data_dir, e.whisper = client, config, data_dir, fake
    e.ok = {"X-Clips-Kitty-Session": secret}

    def post(body: bytes, content_type="audio/wav", **headers):
        return client.post("/agent/dictate", content=body,
                           headers={**e.ok, "Content-Type": content_type, **headers})

    e.post = post
    return e


# ---- who may ask ------------------------------------------------------------------------


def test_refused_without_the_session(env):
    body = wav_bytes(1.0)
    assert env.client.post("/agent/dictate", content=body).status_code == 403
    r = env.client.post("/agent/dictate", content=body, headers={"X-Clips-Kitty-Session": "wrong"})
    assert r.status_code == 403
    assert env.whisper.calls == []


@pytest.mark.parametrize("origin", ["https://example.com", "http://evil.test:8765", "http://127.0.0.1:3000"])
def test_a_web_page_is_refused_even_with_the_session(env, origin):
    assert env.post(wav_bytes(1.0), Origin=origin).status_code == 403
    assert env.whisper.calls == []


def test_the_apps_own_window_may_ask(env):
    for origin in ("http://localhost:5173", "null", "file://"):
        assert env.post(wav_bytes(1.0), Origin=origin).status_code == 200


def test_the_route_hands_the_apps_settings_to_whisper(env, monkeypatch):
    """The speech model for an AMD/Intel card lives in the data folder the
    settings name; dictation must look there, as clip jobs do."""
    seen = {}

    def run(samples, language, device, config=None):
        seen["config"] = config
        return "hello"

    monkeypatch.setattr(dictation._shared, "run", run)
    assert env.post(wav_bytes(1.0)).json() == {"text": "hello"}
    assert seen["config"]["paths"]["data_dir"] == str(env.data_dir)


def test_the_route_is_internal():
    from server import api_stability as st

    assert st.label("POST", "/agent/dictate") == st.INTERNAL


# ---- the words ---------------------------------------------------------------------------


def test_speech_becomes_text_and_nothing_is_kept(env):
    before = set(env.data_dir.rglob("*"))
    r = env.post(wav_bytes(2.0))
    assert r.status_code == 200, r.text
    assert r.json() == {"text": "Make three Shorts from my last stream."}
    call = env.whisper.calls[0]
    assert call["samples"] == 2 * dictation.SAMPLE_RATE
    assert call["beam_size"] == 1 and call["vad_filter"] is True
    assert set(env.data_dir.rglob("*")) == before


def test_the_language_is_always_detected(env):
    """Someone clipping Hindi streams may dictate in English: the content
    language must never be forced on their own speech."""
    env.config["content_language"] = "hi"
    env.post(wav_bytes(1.0))
    env.config["content_language"] = "auto"
    env.post(wav_bytes(1.0))
    assert [c["language"] for c in env.whisper.calls] == [None, None]


def test_the_model_is_loaded_once_for_several_dictations(env):
    for _ in range(3):
        assert env.post(wav_bytes(0.5)).status_code == 200
    assert len(env.whisper.loads) == 1


# ---- the caps ----------------------------------------------------------------------------


def test_too_big_is_refused_before_it_is_read(env):
    r = env.post(b"RIFF" + b"\x00" * (dictation.MAX_BYTES + 10))
    assert r.status_code == 413
    assert r.json()["detail"]["code"] == "too_big"
    assert env.whisper.calls == []


def test_too_long_is_refused(env):
    r = env.post(wav_bytes(dictation.MAX_SECONDS + 5, rate=8000))
    assert r.status_code == 400
    assert r.json()["detail"]["code"] == "too_long"
    assert "two minutes" in r.json()["detail"]["message"]
    assert env.whisper.calls == []


@pytest.mark.parametrize("body, code", [(b"", "empty"), (b"<html>not audio</html>", "not_audio"),
                                         (b"\x89PNG\r\n\x1a\n" + b"\x00" * 64, "not_audio")])
def test_not_a_recording_is_refused(env, body, code):
    r = env.post(body)
    assert r.status_code == 400
    assert r.json()["detail"]["code"] == code
    assert env.whisper.calls == []


def test_a_model_failure_is_a_plain_line(env, monkeypatch):
    def boom(samples, **kwargs):
        raise ValueError("no")

    monkeypatch.setattr(env.whisper, "transcribe", boom)
    r = env.post(wav_bytes(1.0))
    assert r.status_code == 500
    assert r.json()["detail"] == {"message": "The words could not be worked out. Try again.", "code": "failed"}


# ---- the pure parts ----------------------------------------------------------------------


def test_containers_by_their_first_bytes():
    assert dictation.kind_of(wav_bytes(0.2)) == "wav"
    assert dictation.kind_of(b"\x1a\x45\xdf\xa3" + b"\x00" * 20) == "webm"
    assert dictation.kind_of(b"OggS" + b"\x00" * 20) == "ogg"
    assert dictation.kind_of(b"RIFF\x00\x00\x00\x00AVI ") is None
    assert dictation.kind_of(b"") is None


def test_language_codes():
    assert dictation.language_for("hi") == "hi"
    assert dictation.language_for(" ES ") == "es"
    assert dictation.language_for("auto") is None
    assert dictation.language_for(None) is None
    assert dictation.language_for("english please") is None


def test_text_is_joined_tidily():
    assert dictation.join_text([" Hello ", "", "  world\n again "]) == "Hello world again"


def test_the_model_is_let_go_when_idle():
    loads = []
    model = dictation._Model(loader=lambda d: loads.append(d) or FakeWhisper(), keep_seconds=0.5)
    model.run([0.0] * 1600, None, "auto")
    assert model.loaded()
    model._used -= 10
    model.release_if_idle()
    assert not model.loaded()
    model.run([0.0] * 1600, None, "auto")
    assert loads == ["auto", "auto"]


def test_a_failing_gpu_goes_again_on_the_cpu():
    class GpuFails(FakeWhisper):
        def transcribe(self, samples, **kwargs):
            raise RuntimeError("Library cublas64_12.dll is not found")

    loads = []

    def loader(device):
        loads.append(device)
        return GpuFails() if device != "cpu" else FakeWhisper(["ok"])

    model = dictation._Model(loader=loader, keep_seconds=60)
    assert model.run([0.0] * 1600, None, "auto") == "ok"
    assert loads == ["auto", "cpu"]


def test_a_real_wav_decodes_in_memory():
    pytest.importorskip("faster_whisper")
    samples = dictation.decode(wav_bytes(1.5, rate=44100))
    assert abs(len(samples) - int(1.5 * dictation.SAMPLE_RATE)) < 200
