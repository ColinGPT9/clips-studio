"""OpenRouter's voices on the person's own key (voice/engines/openrouter.py),
and the voice layer around them.

Everything runs against a stand-in OpenRouter on a loopback port
(tests/voice_fakes.py openrouter) with a made-up key: no real key, no
account, no request to OpenRouter. The stand-in holds each request to what
OpenRouter publishes for the model, so this shows the app's side (what it
sends, what it does with each answer), not how the real service behaves.
"""

import base64
import json
import re
import socket
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path

import pytest
from voice_fakes import (
    OR_ERRORS,
    OR_KEY,
    closed_port,
    json_answer,
    mp3_bytes,
    openrouter,
    or_error,
    or_tone,
    use_openrouter,
    wav_bytes,
)

import voice
from llm.providers import keys
from llm.providers import openrouter as provider
from voice import settings as voice_settings
from voice.base import VoiceError, join, split
from voice.engines import kokoro, piper
from voice.engines import openrouter as engine
from voice.engines.openrouter_models import BY_ID, DEFAULT, MODELS

ROOT = Path(__file__).resolve().parent.parent
LIST = "/api/v1/models"
SPEECH = "/api/v1/audio/speech"
GEMINI, V3, FLASH, MICROSOFT, GROK, HEYGEN, FREE = (m.id for m in MODELS)
HEADERS = {"http-referer": "https://colingpt9.github.io/clips-studio/", "x-openrouter-title": "Clips Kitty",
           "x-openrouter-categories": "video-gen,audio-gen"}


def _has_ffmpeg() -> bool:
    from core.binaries import ffmpeg

    try:
        return subprocess.run([ffmpeg(), "-version"], capture_output=True, timeout=30).returncode == 0
    except OSError:
        return False


HAS_FFMPEG = _has_ffmpeg()
needs_ffmpeg = pytest.mark.skipif(not HAS_FFMPEG, reason="an mp3 needs FFmpeg")


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setenv("CLIPS_STUDIO_VOICEBOX_URL", f"http://127.0.0.1:{closed_port()}")
    studio = tmp_path / "no-voicestudio"
    studio.mkdir()
    (studio / "backend.json").write_text(json.dumps({"schema": 1, "url": f"http://127.0.0.1:{closed_port()}"}),
                                         encoding="utf-8")
    monkeypatch.setenv("VOICESTUDIO_USER_DATA", str(studio))
    folder = tmp_path / "data"
    folder.mkdir()
    return folder


@pytest.fixture
def standin(data, monkeypatch):
    with openrouter() as fake:
        use_openrouter(monkeypatch, fake.base)
        yield fake


def choose(data, model=None, key=OR_KEY, **more):
    if key:
        keys.save_key(data, "openrouter", key)
    voice_settings.update(data, engine="openrouter", openrouter_model=model or "", **more)


def say(data, model, text="Hello there.", language="en", timed=True, **more):
    native = engine.default_voice({"openrouter_model": model}, language)
    return engine.speak(data, text, language, native, data / "out.wav", timed=timed, **more)


def refused(data, model, **more) -> VoiceError:
    with pytest.raises(VoiceError) as got:
        say(data, model, **more)
    assert not list(data.glob("*.wav*")), "nothing is left behind"
    return got.value


def answer(standin, *answers):
    """The stand-in answers speech with these, the last one from then on."""
    left = list(answers)
    standin.routes[("POST", SPEECH)] = lambda _body: left.pop(0) if len(left) > 1 else left[0]


def answer_when(standin, test, refusal):
    """The stand-in refuses the speech requests that `test` picks."""
    real = standin.routes[("POST", SPEECH)]

    def speech(body, request):
        return refusal if test(body) else real(body, request)

    speech.wants_request = True
    standin.routes[("POST", SPEECH)] = speech


def row(data) -> dict:
    return next(e for e in voice.status(data)["engines"] if e["id"] == "openrouter")


# ---- what is sent ------------------------------------------------------------------------------------

def _body(model, voice_id, shape, option=None, timed=False):
    out = {"model": model, "input": "Hello there.", "voice": voice_id, "response_format": shape}
    if option:
        out["provider"] = {"options": option}
    if timed:
        out["timestamp_granularities"] = ["character"]
    return out


@pytest.mark.parametrize("language,body", [
    ("en", _body(GEMINI, "Kore", "wav")),
    ("en", _body(V3, "george", "mp3", {"elevenlabs": {"language_code": "en"}}, True)),
    ("tl", _body(V3, "george", "mp3", {"elevenlabs": {"language_code": "fil"}}, True)),
    ("pt", _body(FLASH, "george", "mp3", {"elevenlabs": {"language_code": "pt"}}, True)),
    ("es", _body(MICROSOFT, "es-MX-Harper:MAI-Voice-2.1", "mp3")),
    ("es", _body(GROK, "eve", "mp3", {"xai": {"language": "es-MX"}}, True)),
    ("de", _body(GROK, "eve", "mp3", {"xai": {"language": "de"}}, True)),
    ("pt", _body(HEYGEN, "nadine", "pcm", {"heygen": {"language": "pt"}}, True)),
    ("en", _body(FREE, "nadine", "pcm", {"heygen": {"language": "en"}}, True)),
], ids=lambda v: v if isinstance(v, str) else v["model"].split("/")[1])
def test_each_model_is_asked_exactly_as_it_is_documented(data, standin, language, body):
    if body["response_format"] == "mp3" and not HAS_FFMPEG:
        pytest.skip("an mp3 needs FFmpeg")
    model = body["model"]
    choose(data, model)
    rate, alignment = say(data, model, language=language)
    assert standin.bodies(SPEECH) == [body]
    assert rate == {"wav": 24000, "mp3": 24000, "pcm": 44100}[body["response_format"]]
    with wave.open(str(data / "out.wav"), "rb") as w:
        assert w.getframerate() == rate and w.getsampwidth() == 2
        assert abs(w.getnframes() / rate - 12 * 0.06) < 0.12
    assert (alignment is not None) == BY_ID[model].times
    if alignment:
        assert "".join(alignment["characters"]) == "Hello there."


def test_a_dub_or_a_sample_asks_for_no_word_times(data, standin):
    choose(data, HEYGEN)
    assert say(data, HEYGEN, timed=False)[1] is None
    assert "timestamp_granularities" not in standin.bodies(SPEECH)[0]


@needs_ffmpeg
@pytest.mark.parametrize("model,asked,sent", [(V3, 2.0, 1.2), (V3, 0.5, 0.7), (MICROSOFT, 1.5, 1.5), (GROK, 1.0, None)])
def test_a_speed_is_held_to_the_models_range_and_left_out_at_one(data, standin, model, asked, sent):
    choose(data, model)
    say(data, model, speed=asked)
    assert standin.bodies(SPEECH)[0].get("speed") == sent


@pytest.mark.parametrize("model", [GEMINI, HEYGEN])
def test_a_model_with_no_speed_setting_is_never_sent_one(data, standin, model):
    choose(data, model)
    say(data, model, speed=1.5)
    assert "speed" not in standin.bodies(SPEECH)[0]


def test_every_request_carries_the_apps_attribution_and_the_key_goes_only_where_it_must(data, standin):
    """The key check, the list, speech, and speech asked a second time."""
    from llm.providers.adapters import adapter_for

    adapter_for(provider.SPEC).check_key(provider.SPEC, OR_KEY)
    choose(data, HEYGEN)
    voice.voices(data, "en")
    voice.speak(data, "Hello.", "en")
    busy = [True]
    answer_when(standin, lambda _body: busy and busy.pop(), or_error(429, "Busy.", headers={"Retry-After": "1"}))
    voice.speak(data, "Hello.", "en")
    assert [r["path"] for r in standin.requests] == ["/api/v1/key", LIST, SPEECH, SPEECH, SPEECH]
    for request in standin.requests:
        assert {k: request["headers"].get(k) for k in HEADERS} == HEADERS, request["path"]
        assert OR_KEY not in json.dumps({k: v for k, v in request.items() if k != "headers"})
    assert "authorization" not in standin.requests[1]["headers"], "the public list needs no key"
    assert all(r["headers"]["authorization"] == f"Bearer {OR_KEY}" for r in standin.requests if r["path"] == SPEECH)


def test_the_engine_opens_a_connection_in_one_place_only():
    """That one place adds the headers, so no request can go without them."""
    source = (ROOT / "voice" / "engines" / "openrouter.py").read_text(encoding="utf-8")
    assert source.count(".open(request") == 1 and source.count("urllib.request.Request(") == 1
    call = source[source.index("def _call("):source.index("# ---- the live list")]
    assert "headers = {**attribution_headers()," in call and ".open(request" in call
    assert not re.search(r"urlopen|import requests|HTTPS?Connection|import socket", source)


# ---- answers ---------------------------------------------------------------------------------------------

def test_a_timed_answer_gives_each_words_time(data, standin):
    choose(data, HEYGEN)
    said = voice.speak(data, "Two words.", "en")
    assert said.engine == "openrouter" and said.voice == f"openrouter:{HEYGEN}|nadine"
    assert [(w["word"], w["from"], w["to"]) for w in said.words] == [("Two", 0, 3), ("words.", 4, 10)]
    assert said.words[1]["start"] == pytest.approx(4 * 0.06, abs=0.002)


@pytest.mark.parametrize("times", [None, [], "x", [{"text": "Two"}], [{"text": "Other", "start": 0, "end": 1}],
                                   [{"text": "Two words.", "start": "a", "end": 1}],
                                   [{"text": "Two words.", "start": float("nan"), "end": 1}]])
def test_times_that_do_not_spell_the_text_are_left_to_whisper(data, standin, times):
    choose(data, HEYGEN)
    pcm, _times = or_tone("Two words.", 44100)
    answer(standin, json_answer({"audio": base64.b64encode(pcm).decode(), "media_type": "audio/pcm",
                                 "characters": times}))
    said = voice.speak(data, "Two words.", "en")
    assert said.words is None and said.duration == pytest.approx(0.6, abs=0.01)


def test_a_timed_request_answered_with_plain_sound_is_used_without_times(data, standin):
    choose(data, HEYGEN)
    answer(standin, (200, "audio/pcm", or_tone("Hi there", 44100)[0]))
    assert voice.speak(data, "Hi there", "en").words is None


@pytest.mark.parametrize("kind,rate,odd", [("audio/pcm", 44100, b""), ("audio/pcm;rate=24000", 24000, b""),
                                           ("audio/pcm; rate=48000; channels=1", 48000, b"\x01")])
def test_raw_pcm_is_read_at_the_documented_rate_or_the_one_the_answer_gives(data, standin, kind, rate, odd):
    choose(data, HEYGEN)
    answer(standin, (200, kind, or_tone("Hello there.", rate)[0] + odd))
    said = voice.speak(data, "Hello there.", "en")
    assert said.sample_rate == rate and said.duration == pytest.approx(0.72, abs=0.01)


@pytest.mark.parametrize("model", [GEMINI, HEYGEN])
@pytest.mark.parametrize("got", [
    (200, "text/html", b"<html>Sign in to the wifi</html>"),
    (200, "audio/wav", b""),
    (200, "application/json", b"{}"),
    (200, "application/json", b'{"url": "http://127.0.0.1:1/x.wav"}'),
    (200, "application/json", b"not json"),
    (200, "audio/wav", wav_bytes(0.5, fill=b"\x00\x00")),
], ids=["html", "empty", "no-audio", "url-only", "broken", "silent"])
def test_an_answer_with_no_speech_in_it_says_so_and_counts_as_sent(data, standin, model, got):
    choose(data, model)
    answer(standin, got)
    e = refused(data, model)
    assert (str(e), e.code, e.sent) == ("OpenRouter did not send speech back.", "refused", len("Hello there."))
    assert len(standin.bodies(SPEECH)) == 1


@pytest.mark.parametrize("a,b", [(0, 0), (-5, -4), (0, 600), (120, 720), (7, 7)],
                         ids=["zero", "negative", "milliseconds", "later-milliseconds", "equal"])
def test_impossible_times_are_left_to_whisper(data, standin, a, b):
    choose(data, HEYGEN)
    pcm, _times = or_tone("Two words.", 44100)
    times = [{"text": c, "start": a + (b - a) * n / 10, "end": a + (b - a) * (n + 1) / 10}
             for n, c in enumerate("Two words.")]
    answer(standin, json_answer({"audio": base64.b64encode(pcm).decode(), "media_type": "audio/pcm",
                                 "characters": times}))
    assert voice.speak(data, "Two words.", "en").words is None


@pytest.mark.parametrize("kind,sound", [
    ("application/octet-stream", b"<html>" + b"x" * 5000), ("image/png", b"\x89PNG\r\n\x1a\n" + b"abcd" * 400)])
def test_what_is_not_said_to_be_pcm_is_never_played_as_raw_samples(data, standin, kind, sound):
    choose(data, HEYGEN)
    answer(standin, (200, kind, sound))
    assert refused(data, HEYGEN).args[0] == engine.NO_SPEECH


@needs_ffmpeg
@pytest.mark.parametrize("kind", ["audio/mpeg", "audio/pcm", ""])
@pytest.mark.parametrize("gapless", [True, False])
def test_an_mp3_where_pcm_was_asked_is_read_as_an_mp3(data, standin, kind, gapless):
    choose(data, HEYGEN)
    answer(standin, (200, kind, mp3_bytes(or_tone("Hello there.", 24000)[0], 24000, gapless)))
    rate, _alignment = say(data, HEYGEN, timed=False)
    with wave.open(str(data / "out.wav"), "rb") as w:
        assert rate == 24000 and w.getnframes() / rate == pytest.approx(0.72, abs=0.12)


def test_raw_samples_that_look_like_one_mp3_frame_stay_raw():
    from voice import wav

    assert not wav.says_its_format(b"\xff\xfb\x90\x00" * 2000)
    assert not wav.says_its_format(or_tone("Hello there.", 44100)[0])


@needs_ffmpeg
@pytest.mark.parametrize("rate", [24000, 44100])
@pytest.mark.parametrize("gapless", [True, False])
def test_word_times_follow_the_silence_an_mp3_starts_with(data, standin, rate, gapless):
    """Without the header that says how long it is, the silence stays in the
    sound: the times move with it."""
    choose(data, GROK)
    pcm, times = or_tone("Hello there.", rate)
    answer(standin, json_answer({"audio": base64.b64encode(mp3_bytes(pcm, rate, gapless)).decode(),
                                 "media_type": "audio/mpeg", "characters": times}))
    said = voice.speak(data, "Hello there.", "en", out=data / "out.wav")
    with wave.open(str(data / "out.wav"), "rb") as w:
        frames = w.readframes(w.getnframes())
    first = next(i for i in range(0, len(frames), 2)
                 if abs(int.from_bytes(frames[i:i + 2], "little", signed=True)) > 4000) / 2 / rate
    assert said.words[0]["start"] == pytest.approx(first, abs=0.006)
    assert (first > 0.02) == (not gapless), "the case this is about"


@needs_ffmpeg
def test_the_silence_an_mp3_starts_with_is_small(data):
    """The encoder's silence is taken off when the file says how long it is;
    without that header the sound sits at most 60 ms late."""
    from voice import wav

    pcm, _times = or_tone("Hello there.", 24000)
    starts = {}
    for gapless in (True, False):
        out = data / f"{gapless}.wav"
        rate, _seconds = wav.save_answers([mp3_bytes(pcm, 24000, gapless)], out)
        with wave.open(str(out), "rb") as w:
            frames = w.readframes(w.getnframes())
        first = next(i for i in range(0, len(frames), 2)
                     if abs(int.from_bytes(frames[i:i + 2], "little", signed=True)) > 2000)
        starts[gapless] = first / 2 / rate
    assert starts[True] < 0.005 and starts[False] < 0.060


# ---- every error, its words and how often it is asked ------------------------------------------------------

BUSY = "OpenRouter is busy or your limit was reached. Try again in a minute."
DOWN = "Gemini 3.8 Flash isn't answering right now. Try again in a few minutes."
KEY_LIMIT = "Your OpenRouter key reached its spending limit. Raise it on OpenRouter, or pick another voice."
USED_UP = "You used up today's free voices on OpenRouter. Try again tomorrow, or pick another voice."
# The key's start (voice_fakes.OR_ERRORS) -> code, words, requests, characters that may have been billed.
WORDS = {
    "no-credits-": ("no_credits", "Your OpenRouter account does not have enough credits for this. Add credits on "
                                  "OpenRouter, or pick another voice.", 1, 0),
    "key-limit-": ("no_credits", KEY_LIMIT, 1, 0),
    "in-flight-": ("limited", "OpenRouter is still finishing your earlier requests. Try again in a minute.", 2, 0),
    "budget-": ("no_credits", KEY_LIMIT, 1, 0),
    "refusal-": ("refused", "The company behind this voice would not say that text. Change the words, or pick another "
                            "voice.", 1, 0),
    "region-": ("not_allowed", "This voice is not offered where you are. Pick another voice.", 1, 0),
    "forbidden-": ("not_allowed", "Your OpenRouter account can't use this voice. Pick another one.", 1, 0),
    "gone-": ("model_gone", "OpenRouter no longer offers Gemini 3.8 Flash. Pick another one in Settings > Voice.", 1, 0),
    "privacy-": ("not_allowed", "Your privacy settings on OpenRouter block this voice. Change them there, or pick "
                                "another voice.", 1, 0),
    "refused-": ("refused", "OpenRouter refused the request: Something in the request was wrong.", 1, 0),
    "too-big-": ("refused", "OpenRouter refused the request: Input too large.", 1, 0),
    "daily-": ("limited", BUSY, 2, 0),
    "busy-": ("limited", BUSY, 2, 0),
    "unavailable-": ("limited", BUSY, 2, 0),
    "down-": ("refused", DOWN, 1, 12),
    "bad-gateway-": ("refused", DOWN, 1, 12),
    "overloaded-": ("limited", BUSY, 1, 12),
}


def test_every_error_the_stand_in_knows_is_checked():
    assert set(WORDS) == set(OR_ERRORS)


@pytest.mark.parametrize("start", sorted(WORDS))
def test_each_error_has_its_words_and_is_asked_again_only_where_nothing_was_spoken(data, standin, start):
    code, words, asked, sent = WORDS[start]
    choose(data, GEMINI, key=f"{start}0000000000")
    e = refused(data, GEMINI)
    assert (e.code, str(e), e.sent) == (code, words, sent)
    assert len(standin.bodies(SPEECH)) == asked


def test_a_refused_or_missing_key_says_so_and_is_never_shown(data, standin, caplog, capsys):
    assert refused(data, GEMINI).code == "no_key" and standin.bodies(SPEECH) == []
    choose(data, GEMINI, key="bad-key-123456789")
    e = refused(data, GEMINI)
    assert e.code == "bad_key" and str(e) == "OpenRouter did not accept your key. Check it in Settings > Voice."
    choose(data, GEMINI)
    answer(standin, or_error(400, f"Bad key {OR_KEY} and sk-or-v1-{'ab' * 32} in the request"))
    shown = str(refused(data, GEMINI)) + caplog.text + "".join(capsys.readouterr())
    assert OR_KEY not in shown and "abababab" not in shown


def test_a_refused_key_is_remembered_until_it_is_taken_again(data, standin):
    """ux:orvoice-2: the card still said Ready. `ready` itself stays: the
    editor offers no make for a voice that is not."""
    speaks = standin.routes[("POST", SPEECH)]
    choose(data, HEYGEN)
    assert row(data)["key_refused"] is False
    answer(standin, or_error(402, "no credits"))
    refused(data, HEYGEN)
    assert row(data)["key_refused"] is False, "only a refused key"
    answer(standin, or_error(401, "No auth"))
    refused(data, HEYGEN)
    got = row(data)
    assert got["key_refused"] and got["ready"] and OR_KEY not in json.dumps(got)
    # Another key, and the first one again: still the refused one.
    choose(data, HEYGEN, key="another-made-up-key-1")
    assert row(data)["key_refused"] is False
    choose(data, HEYGEN)
    assert row(data)["key_refused"]
    engine.key_checked()
    assert row(data)["key_refused"] is False
    refused(data, HEYGEN)
    assert row(data)["key_refused"]
    standin.routes[("POST", SPEECH)] = speaks
    say(data, HEYGEN)
    assert row(data)["key_refused"] is False, "it spoke"


@pytest.mark.parametrize("status", [429, 503, 404, 402, 500])
def test_an_error_inside_a_200_is_never_asked_again_and_counts_as_sent(data, standin, status):
    choose(data, HEYGEN)
    meta = {"limit_source": "openrouter_in_flight_budget"} if status == 402 else None
    _status, kind, raw, headers = or_error(status, "Late.", meta, {"Retry-After": "1"})
    answer(standin, (200, kind, raw, headers))
    assert refused(data, HEYGEN).sent == 12
    assert len(standin.bodies(SPEECH)) == 1


@pytest.mark.parametrize("after,asked", [("60", 1), ("11", 1), ("10", 2), ("", 2), ("nonsense", 2)])
def test_a_long_retry_after_means_no_second_try(data, standin, after, asked):
    choose(data, HEYGEN)
    answer(standin, or_error(429, "Busy.", headers={"Retry-After": after} if after else {}))
    assert refused(data, HEYGEN).code == "limited"
    assert len(standin.bodies(SPEECH)) == asked


@pytest.mark.parametrize("got,words", [
    (or_error(429, "Rate limited.", headers={"Retry-After": "1"}), BUSY),
    (or_error(503, "Unavailable."), BUSY),
    (or_error(429, "Rate limit exceeded: free-models-per-day."), USED_UP),
    (or_error(429, "Limited.", headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "99999999999999"}), USED_UP),
    (or_error(402, "Something."), "This free voice can't be used right now. Try again later, or pick another voice."),
], ids=["busy", "unavailable", "daily", "daily-by-header", "402"])
def test_the_free_model_is_never_asked_again(data, standin, got, words):
    choose(data, FREE)
    answer(standin, got)
    assert str(refused(data, FREE)) == words
    assert len(standin.bodies(SPEECH)) == 1


def test_a_404_to_a_timed_request_is_asked_once_more_without_times(data, standin):
    choose(data, HEYGEN)
    no_times = or_error(404, "No endpoints found that support the requested timestamp granularities.")
    answer_when(standin, lambda body: "timestamp_granularities" in body, no_times)
    assert voice.speak(data, "Hi there.", "en").words is None
    assert len(standin.bodies(SPEECH)) == 2
    # At most one second try in all: a 429 to it is final.
    answer(standin, no_times, or_error(429, "Busy."))
    assert refused(data, HEYGEN).code == "limited"
    assert len(standin.bodies(SPEECH)) == 4


@pytest.mark.parametrize("start,code", [("gone-", "model_gone"), ("privacy-", "not_allowed")])
@pytest.mark.parametrize("model", [HEYGEN, FREE])
def test_a_404_about_anything_else_is_not_asked_again(data, standin, model, start, code):
    choose(data, model, key=f"{start}0000000000")
    e = refused(data, model)
    assert (e.code, e.sent) == (code, 0) and len(standin.bodies(SPEECH)) == 1


def test_an_answer_that_drips_is_stopped_at_the_deadline(data, monkeypatch):
    """Each byte ends the silence, so the socket's own time limit never does."""
    choose(data, GEMINI)
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        use_openrouter(monkeypatch, f"http://127.0.0.1:{server.getsockname()[1]}")
        monkeypatch.setattr(engine, "SPEECH_TIMEOUT_S", 0.4)
        engine._list_held[engine.base_url()] = (engine._clock(), None)

        def drip():
            conn, _ = server.accept()
            conn.recv(65536)
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: audio/wav\r\nContent-Length: 1000\r\n\r\n")
            try:
                for _ in range(100):
                    conn.sendall(b"x")
                    time.sleep(0.05)
            except OSError:
                pass
            conn.close()

        threading.Thread(target=drip, daemon=True).start()
        began = time.monotonic()
        e = refused(data, GEMINI)
        assert "it may have counted" in str(e) and e.sent == 12 and time.monotonic() - began < 3


def test_an_answer_shorter_than_it_says_is_cut_off_not_used(data, monkeypatch):
    choose(data, GEMINI)
    sound = wav_bytes(0.5)
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen(1)
        use_openrouter(monkeypatch, f"http://127.0.0.1:{server.getsockname()[1]}")
        engine._list_held[engine.base_url()] = (engine._clock(), None)

        def serve():
            conn, _ = server.accept()
            conn.recv(65536)
            conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: audio/wav\r\nContent-Length: "
                         + str(len(sound) + 1000).encode() + b"\r\n\r\n" + sound)
            conn.close()

        threading.Thread(target=serve, daemon=True).start()
        e = refused(data, GEMINI)
        assert "it may have counted" in str(e) and e.sent == 12


def test_no_connection_costs_nothing(data, monkeypatch):
    choose(data, GEMINI)
    use_openrouter(monkeypatch, f"http://127.0.0.1:{closed_port()}")
    e = refused(data, GEMINI)
    assert (str(e), e.sent) == ("Could not reach OpenRouter. Check your internet connection.", 0)


@pytest.mark.parametrize("hang_up", [False, True])
def test_a_late_or_cut_off_answer_may_have_counted_and_is_never_asked_again(data, monkeypatch, hang_up):
    choose(data, GEMINI)
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        server.listen(5)
        server.settimeout(10)
        use_openrouter(monkeypatch, f"http://127.0.0.1:{server.getsockname()[1]}")
        monkeypatch.setattr(engine, "SPEECH_TIMEOUT_S", 0.5)
        # The list is not asked of it: as if it had just failed.
        engine._list_held[engine.base_url()] = (engine._clock(), None)
        seen = []

        def serve():
            while True:
                try:
                    conn, _ = server.accept()
                except OSError:
                    return
                seen.append(conn)
                conn.recv(65536)
                if hang_up:
                    conn.close()

        threading.Thread(target=serve, daemon=True).start()
        e = refused(data, GEMINI)
        assert "it may have counted" in str(e) and e.code == "not_running" and e.sent == 12
        assert len(seen) == 1
        seen[0].close()


def test_a_redirect_reaches_nobody_else(data, standin):
    choose(data, GEMINI)
    with openrouter() as other:
        for status in (302, 307):
            answer(standin, (status, "text/plain", b"", {"Location": f"{other.base}{SPEECH}"}))
            refused(data, GEMINI)
        assert other.requests == []


# ---- long texts ----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("model,language,timed,limit", [
    (GEMINI, "en", False, 1500), (GEMINI, "th", False, 1500), (V3, "en", True, 4800), (V3, "en", False, 4800),
    (V3, "ja", True, 1835), (MICROSOFT, "en", False, 3000), (MICROSOFT, "th", False, 1680), (HEYGEN, "en", True, 951),
    (HEYGEN, "zh", True, 332), (HEYGEN, "en", False, 4800)])
def test_a_request_never_holds_more_than_its_sound_can_carry(model, language, timed, limit):
    assert engine.part_limit(BY_ID[model], language, 1.0, timed) == limit


def test_a_slower_voice_makes_the_parts_shorter():
    assert engine.part_limit(BY_ID[MICROSOFT], "th", 0.5, False) == 840
    assert engine.part_limit(BY_ID[MICROSOFT], "en", 0.5, False) == 2400


def test_long_thai_is_spoken_in_parts(data, standin):
    choose(data, GEMINI)
    text = "\u0e2a\u0e27\u0e31\u0e2a\u0e14\u0e35 " * 400
    say(data, GEMINI, text=text, language="th")
    sent = [b["input"] for b in standin.bodies(SPEECH)]
    assert len(sent) == 2 and "".join(sent) == text and max(map(len, sent)) <= 1500


LONG = " ".join(f"Sentence number {n} is here." for n in range(60))


def test_word_times_go_on_across_the_parts(data, standin):
    choose(data, HEYGEN)
    said = voice.speak(data, LONG, "en")
    sent = standin.bodies(SPEECH)
    assert len(sent) == 2 and "".join(b["input"] for b in sent) == LONG
    assert [w["word"] for w in said.words] == LONG.split()
    for w in said.words:
        assert LONG[w["from"]:w["to"]] == w["word"]
        assert w["start"] == pytest.approx(w["from"] * 0.06, abs=0.01)


def test_a_second_part_that_fails_counts_the_first_one_too(data, standin):
    choose(data, HEYGEN)
    answer_when(standin, lambda body: not body["input"].startswith("Sentence number 0 "), or_error(400, "No."))
    e = refused(data, HEYGEN, text=LONG)
    assert e.sent == len(standin.bodies(SPEECH)[0]["input"]) > 0


def test_finished_parts_are_not_paid_for_again_on_the_next_try(data, standin):
    choose(data, HEYGEN)
    real = standin.routes[("POST", SPEECH)]
    answer_when(standin, lambda body: not body["input"].startswith("Sentence number 0 "), or_error(502, "No."))
    with pytest.raises(VoiceError) as failed:
        voice.speak(data, LONG, "en")
    first, second = (b["input"] for b in standin.bodies(SPEECH))
    assert failed.value.sent == len(LONG)
    standin.routes[("POST", SPEECH)] = real
    said = voice.speak(data, LONG, "en")
    assert [b["input"] for b in standin.bodies(SPEECH)] == [first, second, second]
    assert said.sent == len(second), "only what was sent now is counted"
    assert [w["word"] for w in said.words] == LONG.split()
    assert all(w["start"] == pytest.approx(w["from"] * 0.06, abs=0.01) for w in said.words)
    assert voice.speak(data, LONG, "en").sent == len(LONG), "once it worked, asking again makes a new take"


def test_kept_parts_end_after_an_hour_and_have_a_limit(tmp_path, monkeypatch):
    now = [1000.0]
    monkeypatch.setattr(engine, "_clock", lambda: now[0])
    monkeypatch.setattr(engine, "_kept_parts", {})
    part = tmp_path / "a.wav"
    part.write_bytes(b"x" * 100)
    engine._keep([("a", part, None)])
    now[0] += engine.KEEP_S + 1
    assert engine._take("a") is None
    monkeypatch.setattr(engine, "KEEP_BYTES", 250)
    engine._keep([(name, part, None) for name in "abc"])
    assert engine._take("a") is None and engine._take("c") == (b"x" * 100, None) and engine._take("c") is None


def test_free_requests_start_three_seconds_apart(monkeypatch):
    now, waits = [100.0], []

    def sleep(s):
        waits.append(round(s, 2))
        now[0] += s

    monkeypatch.setattr(engine, "_clock", lambda: now[0])
    monkeypatch.setattr(engine, "_free_next", [0.0])
    monkeypatch.setattr(engine, "_sleep", sleep)
    for _ in range(3):
        engine._free_turn()
    assert waits == [3.1, 3.1]
    now[0] += 60
    engine._free_turn()
    assert len(waits) == 2, "after a pause there is nothing to wait for"


def test_only_the_free_model_waits_its_turn(data, standin, monkeypatch):
    turns = []
    monkeypatch.setattr(engine, "_free_turn", lambda: turns.append(1))
    choose(data, HEYGEN)
    say(data, HEYGEN)
    assert turns == []
    say(data, FREE)
    assert turns == [1]


# ---- the list: models, prices, voices ---------------------------------------------------------------------------

def test_the_list_is_short_checked_and_has_todays_prices(data, standin):
    got = engine.models(voice_settings.load(data))
    assert [(m["name"], m["price"]["kind"], m["price"]["cents"]) for m in got["models"]] == [
        ("Gemini 3.8 Flash", "cents", 1), ("ElevenLabs v3", "cents", 7), ("ElevenLabs Flash", "cents", 4),
        ("Microsoft MAI Voice", "cents", 2), ("Grok Voice", "cents", 1), ("HeyGen Voice Turbo", "under_cent", None),
        ("HeyGen Voice Turbo (free)", "free", 0)]
    assert (got["model"], got["default"], got["message"]) == (DEFAULT, DEFAULT, "")
    assert all(m["licence_note"] for m in got["models"])
    assert [m["id"] for m in got["models"] if m["commercial_ok"] is False] == [FREE]
    assert not any(m["commercial_ok"] for m in got["models"]), "nobody's terms promise it"
    for m in got["models"]:
        assert m["id"] == FREE or re.fullmatch(
            r"Check with (Google|ElevenLabs|Microsoft|xAI|HeyGen) whether you may use it in videos that earn money\.",
            m["licence_note"]), m
    engine.models(voice_settings.load(data))
    assert len(standin.requests) == 1, "kept for six hours"
    assert standin.requests[0]["query"] == {"output_modalities": ["speech"]}


def test_what_speech_cost_is_worked_out_from_the_list_as_last_read(data, standin):
    assert engine.spent("elevenlabs/eleven-v3", 900, 60)["kind"] == "unknown", "no list read: no guess, no request"
    assert standin.requests == []
    engine.live()
    asked = len(standin.requests)
    assert engine.spent("elevenlabs/eleven-v3", 900, 60) == {"kind": "cents", "cents": 7}
    assert engine.spent("elevenlabs/eleven-v3", 20, 60) == {"kind": "under_cent", "cents": None}
    # Gemini is billed by the length of the sound.
    assert engine.spent("google/gemini-3.8-flash-tts", 900, 600) == {"kind": "cents", "cents": 14}
    assert engine.spent(FREE, 900, 60) == {"kind": "free", "cents": 0}
    assert engine.spent("nobody/unknown", 900, 60)["kind"] == "unknown" and len(standin.requests) == asked


def test_a_price_follows_openrouters_list(data, standin):
    standin.entries[GEMINI]["pricing"] = {"prompt": "0.000001", "completion": "0.000018"}
    standin.entries[V3]["pricing"] = {"prompt": "0", "completion": "0"}
    prices = {m["id"]: m["price"] for m in engine.models(voice_settings.load(data))["models"]}
    assert prices[GEMINI] == {"kind": "cents", "cents": 3} and prices[V3]["kind"] == "free"


@pytest.mark.parametrize("pricing", [None, {}, {"prompt": "-1", "completion": "0"}, {"prompt": "x", "completion": "0"},
                                     {"prompt": "0.00001"}, {"prompt": "0.00001", "completion": "0.00001"},
                                     {"prompt": "0.00001", "completion": "0", "request": "0.01"},
                                     {"prompt": "nan", "completion": "0"}, {"prompt": "inf", "completion": "0"}])
def test_an_odd_price_is_not_guessed(pricing):
    assert engine.price(BY_ID[V3], {"pricing": pricing}) == {"kind": "unknown", "cents": None}


def test_a_model_openrouter_dropped_or_ended_is_gone_from_the_list(data, standin):
    standin.lists["data"][:] = [m for m in standin.lists["data"] if m["id"] != GROK]
    standin.entries[HEYGEN]["expiration_date"] = "2026-01-01"
    standin.entries[V3]["expiration_date"] = "2999-01-01"
    choose(data, GROK)
    got = engine.models(voice_settings.load(data))
    offered = [m["id"] for m in got["models"]]
    assert GROK not in offered and HEYGEN not in offered and V3 in offered
    gone = "OpenRouter no longer offers Grok Voice. Pick another one in Settings > Voice."
    assert got["message"] == gone and got["model"] == GROK, "said, and not swapped for another"
    listed = voice.voices(data, "en")
    assert (listed["voices"], listed["default"], listed["message"], listed["code"]) == ([], None, gone, "model_gone")
    assert (row(data)["ready"], row(data)["code"], row(data)["message"]) == (False, "model_gone", gone)
    for voice_id in (None, f"openrouter:{GROK}|eve"):
        with pytest.raises(VoiceError, match="no longer offers Grok Voice"):
            voice.speak(data, "Hello.", "en", voice=voice_id)
    assert standin.bodies(SPEECH) == []


def test_without_the_list_the_chosen_model_is_still_named_and_still_speaks(data, standin):
    standin.routes[("GET", LIST)] = or_error(500, "Down.")
    choose(data, HEYGEN)
    got = engine.models(voice_settings.load(data))
    assert [(m["id"], m["price"]) for m in got["models"]] == [(HEYGEN, None)]
    assert got["message"] == "Could not reach OpenRouter. Check your internet connection."
    assert voice.voices(data, "en")["message"] == got["message"]
    assert voice.speak(data, "Hello.", "en").voice.endswith("|nadine")
    assert len([r for r in standin.requests if r["path"] == LIST]) == 1, "a failure is kept a minute"


def test_a_saved_model_this_version_does_not_know_never_becomes_another(data, standin):
    choose(data, "future/model-9")
    assert voice_settings.load(data)["openrouter_model"] == "future/model-9"
    assert "no longer offers model-9" in voice.voices(data, "en")["message"]
    assert row(data)["code"] == "model_gone"
    with pytest.raises(VoiceError, match="no longer offers model-9"):
        voice.speak(data, "Hello.", "en")
    assert standin.bodies(SPEECH) == []


@pytest.mark.parametrize("model", [m.id for m in MODELS])
def test_the_default_shown_is_the_voice_that_speaks(data, standin, model):
    choose(data, model)
    for language in BY_ID[model].languages:
        shown = voice.voices(data, language)
        assert shown["default"] == voice.route(data, language).voice_id, language
        assert shown["default"] in [v["id"] for v in shown["voices"]], language
    # The same once the usual voice is gone from the list.
    entry = standin.entries[model]
    usual = engine.parts(split(shown["default"])[1])[1]
    entry["supported_voices"] = [v for v in entry["supported_voices"] if v != usual]
    engine.forget()
    again = voice.voices(data, language)["default"]
    assert again and again != shown["default"] and again == voice.route(data, language).voice_id


def test_voices_are_named_for_a_person(data, standin):
    choose(data, GEMINI)
    kore = next(v for v in voice.voices(data, "en")["voices"] if v["voice"] == "Kore")
    assert (kore["name"], kore["quality"], kore["id"]) == ("Kore", "Firm", f"openrouter:{GEMINI}|Kore")
    choose(data, MICROSOFT)
    spanish = voice.voices(data, "es")["voices"]
    assert (spanish[0]["name"], spanish[0]["country"]) == ("Alejo", "MX")
    assert {v["country"] for v in spanish} == {"MX", "ES"}, "only voices of the language"
    choose(data, FREE)
    assert {v["commercial_ok"] for v in voice.voices(data, "en")["voices"]} == {False}


def test_ids_with_slashes_and_colons_survive(data):
    for voice_id in (f"openrouter:{FREE}|nadine", f"openrouter:{MICROSOFT}|en-US-Harper:MAI-Voice-2.1"):
        assert join(*split(voice_id)) == voice_id and split(voice_id)[0] == "openrouter"
        voice_settings.update(data, voices={"en": voice_id})
        assert voice_settings.load(data)["voices"]["en"] == voice_id
    assert engine.parts(split(voice_id)[1]) == (MICROSOFT, "en-US-Harper:MAI-Voice-2.1")


@pytest.mark.parametrize("native", ["not/ours|x", f"{GEMINI}|", f"{GEMINI}|../../x", f"{GEMINI}|{'a' * 121}", ""])
def test_a_voice_id_nobody_offers_sends_nothing(data, standin, native):
    choose(data)
    with pytest.raises(VoiceError):
        engine.speak(data, "Hi.", "en", native, data / "x.wav")
    assert standin.bodies(SPEECH) == []


# ---- the voice layer -------------------------------------------------------------------------------------------------

def test_status_makes_no_request_and_describes_the_chosen_model(data, standin):
    assert (row(data)["ready"], row(data)["code"], row(data)["has_key"]) == (False, "no_key", False)
    choose(data, GROK)
    got = row(data)
    assert got["ready"] and got["cloud"] and got["paid"] and not got["free"] and got["pace"]
    assert (got["model_name"], got["speed"]) == ("Grok Voice", {"min": 0.7, "max": 1.5})
    assert "ko" in got["languages"] and "th" not in got["languages"]
    choose(data, FREE)
    got = row(data)
    assert got["free"] and not got["paid"] and not got["pace"] and got["speed"] is None
    assert OR_KEY not in json.dumps(voice.status(data)) and standin.requests == []


def test_the_key_is_the_one_of_settings_ai_and_never_a_second_copy(data, standin):
    choose(data, HEYGEN)
    voice.speak(data, "Hello.", "en")
    stored = [p.name for p in (data / "credentials").iterdir()]
    assert len(stored) == 1 and "ai_key_openrouter" in stored[0]


def test_the_built_in_voice_never_stands_in(data, standin, monkeypatch):
    monkeypatch.setattr(kokoro, "readiness", lambda: (True, ""))
    monkeypatch.setattr(piper, "installed", lambda: True)
    voice_settings.update(data, engine="openrouter", fallback_to_builtin=True)
    with pytest.raises(VoiceError) as got:
        voice.route(data, "en")
    assert got.value.code == "no_key"
    with pytest.raises(VoiceError):
        voice.check_dub(data, ["en"])
    listed = voice.voices(data, "en")
    assert listed["voices"] == [] and listed["code"] == "no_key"


def test_a_language_the_model_does_not_speak_is_dubbed_by_nobody_else(data, standin, monkeypatch):
    monkeypatch.setattr(kokoro, "readiness", lambda: (False, "missing"))
    monkeypatch.setattr(piper, "installed", lambda: False)
    choose(data, GROK)
    why = "Grok Voice does not speak Urdu. Pick another voice maker."
    assert voice.voices(data, "ur")["message"] == why
    assert voice.default_voice_problem("ur", f"openrouter:{GROK}|eve") == why
    with pytest.raises(VoiceError, match="does not speak Urdu"):
        voice.dub_plan(data, "ur")
    assert not voice.can_dub(data, "ur") and voice.can_dub(data, "ko") and voice.dubbing_available(data)
    assert standin.requests == []


def test_a_microsoft_voice_of_another_language_is_not_used(data, standin):
    choose(data, MICROSOFT)
    english = f"openrouter:{MICROSOFT}|en-US-Harper:MAI-Voice-2.1"
    assert voice.default_voice_problem("es", english) == "That voice does not speak Spanish. Pick another voice."
    with pytest.raises(VoiceError, match="does not speak Spanish"):
        voice.route(data, "es", english)


def test_another_models_stored_voice_waits_for_its_model(data, standin):
    """After a switch to the free model, an ElevenLabs default would still
    speak, and cost money."""
    paid, free = f"openrouter:{V3}|sarah", f"openrouter:{FREE}|bram"
    choose(data, V3, voices={"en": paid})
    assert voice.route(data, "en").voice_id == paid
    voice_settings.update(data, openrouter_model=FREE)
    assert voice.route(data, "en").voice_id == f"openrouter:{FREE}|nadine" == voice.voices(data, "en")["default"]
    voice_settings.update(data, openrouter_model=V3)
    assert voice.route(data, "en").voice_id == paid
    voice_settings.update(data, openrouter_model=FREE, voices={"en": free})
    assert voice.route(data, "en").voice_id == free
    # A voice named outright keeps its own model.
    assert voice.route(data, "en", paid).voice_id == paid


def test_a_stored_voice_openrouter_dropped_is_said_not_swapped(data, standin):
    choose(data, GROK, voices={"en": f"openrouter:{GROK}|ara"})
    standin.entries[GROK]["supported_voices"] = ["eve", "rex"]
    listed = voice.voices(data, "en")
    assert listed["default"] is None and len(listed["voices"]) == 2
    assert listed["message"] == "Grok Voice no longer has that voice. Pick another one in Settings > Voice."
    with pytest.raises(VoiceError, match="no longer has that voice"):
        voice.route(data, "en")


def test_is_paid_covers_the_free_voice_too(data):
    assert voice.is_paid(data, "en", f"openrouter:{FREE}|nadine")
    voice_settings.update(data, engine="openrouter")
    assert voice.paid_service(data, "en") == "openrouter" and voice.paid_service(data, "en", "kokoro:af_heart") == ""


def test_switching_between_the_two_services_keeps_the_voice_before_them(data):
    voice_settings.update(data, engine="voicestudio")
    voice_settings.update(data, engine="elevenlabs")
    voice_settings.update(data, engine="openrouter")
    assert voice_settings.load(data)["engine_before"] == "voicestudio"
    assert voice_settings.without_elevenlabs(data) is None
    assert voice_settings.without_cloud(data, "openrouter") == "voicestudio"


def test_a_sample_is_made_once(data, standin):
    choose(data, HEYGEN)
    first = voice.preview(data, "en")
    assert voice.preview(data, "en") == first and len(standin.bodies(SPEECH)) == 1
    assert voice.preview(data, "es") != first
    assert voice.preview(data, "en", f"openrouter:{FREE}|nadine") != first


def test_a_sample_asked_for_four_times_at_once_is_made_once(data, standin):
    choose(data, HEYGEN)
    real = standin.routes[("POST", SPEECH)]

    def slow(body, request):
        time.sleep(0.3)
        return real(body, request)

    slow.wants_request = True
    standin.routes[("POST", SPEECH)] = slow
    got = []

    def ask():
        try:
            got.append(voice.preview(data, "en"))
        except Exception as e:
            got.append(e)

    threads = [threading.Thread(target=ask) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(got) == 4 and len({str(g) for g in got}) == 1 and got[0].is_file()
    assert len(standin.bodies(SPEECH)) == 1


def test_a_dub_sentence_is_spoken_once_and_counted(data, standin, tmp_path):
    choose(data, HEYGEN)
    speaker, piper_voice = voice.dub_plan(data, "es")
    assert piper_voice is None and speaker.paced is False and speaker.paid_name == "OpenRouter"
    assert speaker.say("Hola a todos.", tmp_path / "a.wav") and speaker.paid_chars == 13
    assert not speaker.say("\u266a \u266a ...", tmp_path / "b.wav") and speaker.failed == ""
    assert len(standin.bodies(SPEECH)) == 1, "music notes are not sent"
    answer(standin, or_error(500, "Down."))
    assert not speaker.say("Hasta.", tmp_path / "c.wav")
    assert speaker.failed == "HeyGen Voice Turbo isn't answering right now. Try again in a few minutes."
    assert speaker.paid_chars == 13 + 6, "it may have been billed"
    assert speaker.paid_free is False
    choose(data, FREE)
    assert voice.dub_plan(data, "es")[0].paid_free is True, "the job log says Free"


# ---- the address ------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("given,base", [
    ("http://127.0.0.1:8945", "http://127.0.0.1:8945"), ("http://localhost:8945/api/v1", "http://127.0.0.1:8945"),
    ("https://evil.example", "https://openrouter.ai"), ("http://192.168.1.5:9000", "https://openrouter.ai"),
    ("http://user@127.0.0.1:1", "https://openrouter.ai"), ("http://127.0.0.1:1@evil.example", "https://openrouter.ai"),
    ("http://127.0.0.1.evil.example:80", "https://openrouter.ai"), ("", "https://openrouter.ai")])
def test_a_stand_in_address_is_taken_only_on_this_pc(monkeypatch, given, base):
    monkeypatch.setenv(provider.ENV_URL, given)
    assert provider._address() == base


def test_the_real_address_is_the_default():
    code = ("import os, sys; os.environ.pop('CLIPS_STUDIO_OPENROUTER_URL', None); "
            "from llm.providers import catalog, openrouter as o; "
            "assert o.SPEC.base_url == 'https://openrouter.ai/api/v1', o.SPEC.base_url; "
            "assert o.SPEC.oauth['auth_url'] == 'https://openrouter.ai/auth'; "
            "assert not [m for m in sys.modules if m.split('.')[0] == 'voice']")
    r = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr
