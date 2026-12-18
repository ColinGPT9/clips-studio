"""ElevenLabs on the person's own key (voice/engines/elevenlabs.py), and the
voice layer's strict routing for the voice-over tool (voice/__init__.py).

Everything runs against a stand-in ElevenLabs on a loopback port
(tests/voice_fakes.py elevenlabs) with a made-up key: no real key, no
account, no paid request. What the stand-in proves is the engine's side (the
key header, the paging, PCM to WAV, character times to word times, each
error to its plain sentence), not ElevenLabs' own behaviour.

- the key is sent only in xi-api-key, only to ElevenLabs' address (or a
  loopback stand-in), and never appears in a message, a log or an answer;
- GET /voice makes no network call;
- the built-in voice never stands in for ElevenLabs, nor (strict) for a
  closed voice app.
"""

import json
import socket
import wave

import pytest
from voice_fakes import EL_KEY, closed_port, el_speech, elevenlabs, voicebox

import voice
from voice import align
from voice.base import VoiceError
from voice.engines import elevenlabs as el
from voice.engines import kokoro, piper


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setenv("CLIPS_STUDIO_VOICEBOX_URL", f"http://127.0.0.1:{closed_port()}")
    studio = tmp_path / "no-voicestudio"
    studio.mkdir()
    (studio / "backend.json").write_text(json.dumps({"schema": 1, "url": f"http://127.0.0.1:{closed_port()}"}),
                                         encoding="utf-8")
    monkeypatch.setenv("VOICESTUDIO_USER_DATA", str(studio))
    monkeypatch.setattr(el, "_sleep", lambda s: None)
    el._forget()
    folder = tmp_path / "data"
    folder.mkdir()
    return folder


@pytest.fixture
def standin(monkeypatch):
    with elevenlabs() as fake:
        monkeypatch.setenv(el.ENV_URL, fake.base)
        yield fake


def _builtin(monkeypatch):
    spoken = []
    monkeypatch.setattr(kokoro, "readiness", lambda: (True, ""))
    monkeypatch.setattr(piper, "installed", lambda: True)

    def kokoro_speak(text, language, voice_name, out, speed=1.0, seed=None, timed=None):
        spoken.append(("kokoro", text))
        out.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(out), "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(24000)
            w.writeframes(b"\x00\x10" * 12000)
        return 24000

    monkeypatch.setattr(kokoro, "speak", kokoro_speak)
    return spoken


# ---- the key ------------------------------------------------------------------------------------

def test_the_key_is_checked_with_a_free_read_and_sent_only_in_its_header(data, standin):
    el.check_key(EL_KEY)
    (request,) = standin.requests
    assert (request["method"], request["path"]) == ("GET", "/v2/voices")
    assert request["headers"]["xi-api-key"] == EL_KEY
    assert request["query"]["page_size"] == ["1"]
    assert EL_KEY not in json.dumps({k: v for k, v in request.items() if k != "headers"})


@pytest.mark.parametrize("key,code,words", [
    ("bad-key-123456789", "bad_key", "did not accept your key"),
    ("", "no_key", "Add your ElevenLabs key"),
    ("with space inside", "bad_key", "did not accept your key"),
])
def test_a_key_that_does_not_work_says_so_and_never_shows_the_key(data, standin, key, code, words, caplog, capsys):
    with pytest.raises(VoiceError) as got:
        el.check_key(key)
    assert got.value.code == code and words in str(got.value)
    shown = str(got.value) + caplog.text + "".join(capsys.readouterr())
    assert not key or key not in shown


def test_the_key_is_kept_in_the_credential_store_and_only_its_tail_is_shown(data):
    assert not el.has_key(data) and el.key_tail(data) == ""
    el.save_key(data, f"  {EL_KEY}  ")
    assert el.has_key(data) and el.load_key(data) == EL_KEY and el.key_tail(data) == "-000"
    stored = list((data / "credentials").iterdir())
    assert len(stored) == 1 and EL_KEY.encode() not in stored[0].read_bytes()
    assert el.wipe_key(data) and not el.has_key(data)


def test_status_reads_only_the_stored_key(data, standin):
    assert el.status(data) == {"ready": False, "code": "no_key", "message": el.NO_KEY}
    el.save_key(data, EL_KEY)
    assert el.status(data)["ready"] is True
    row = next(e for e in voice.status(data)["engines"] if e["id"] == "elevenlabs")
    assert row["has_key"] and row["key_tail"] == "-000" and row["paid"] and row["cloud"]
    assert EL_KEY not in json.dumps(voice.status(data))
    assert standin.requests == []                   # GET /voice: no network call


def test_a_stand_in_address_is_taken_only_on_this_pc(monkeypatch):
    for address in ("https://evil.example", "http://192.168.1.5:9000", "http://user@127.0.0.1:1"):
        monkeypatch.setenv(el.ENV_URL, address)
        assert el.base_url() == el.API
    monkeypatch.setenv(el.ENV_URL, "http://127.0.0.1:8903")
    assert el.base_url() == "http://127.0.0.1:8903"


def test_a_redirect_is_refused_so_the_key_goes_nowhere_else(data, monkeypatch):
    with elevenlabs({("GET", "/v2/voices"): (302, "text/plain", b"", {"Location": "http://127.0.0.1:1/steal"})}) as fake:
        monkeypatch.setenv(el.ENV_URL, fake.base)
        with pytest.raises(VoiceError, match="somewhere else"):
            el.check_key(EL_KEY)


# ---- voices and models --------------------------------------------------------------------------

def test_the_voices_are_read_page_by_page_and_sorted_by_language(data, standin):
    el.save_key(data, EL_KEY)
    found = el.voices(data, "en")
    assert [v["id"] for v in found] == ["elevenlabs:v-rachel", "elevenlabs:v-adam", "elevenlabs:v-any"]
    assert len([r for r in standin.requests if r["path"] == "/v2/voices"]) == 2
    # Checked in Spanish (or not checked at all) first; Adam, checked only in
    # English, still offered: the multilingual models speak it with any voice.
    assert [v["name"] for v in el.voices(data, "es")] == ["Rachel", "Any Language", "Adam"]     # kept 10 minutes
    assert len(standin.requests) == 2
    assert found[0]["country"] == "american" and found[0]["commercial_ok"] is None


def test_the_models_that_speak(data, standin):
    el.save_key(data, EL_KEY)
    assert [m["id"] for m in el.models(data)] == ["eleven_multilingual_v2", "eleven_flash_v2_5"]


# ---- speaking -------------------------------------------------------------------------------------

def test_speech_is_a_24_khz_wav_with_word_times_from_the_character_times(data, standin, tmp_path):
    el.save_key(data, EL_KEY)
    text = "Hello there, friend."
    rate, alignment = el.speak(data, text, "en", "v-rachel", tmp_path / "out.wav")
    with wave.open(str(tmp_path / "out.wav"), "rb") as w:
        assert (w.getframerate(), w.getnchannels(), w.getsampwidth()) == (24000, 1, 2)
        assert abs(w.getnframes() / 24000 - len(text) * 0.06) < 0.01
    assert rate == 24000 and "".join(alignment["characters"]) == text
    body = standin.bodies("/v1/text-to-speech/v-rachel/with-timestamps")[0]
    assert body == {"text": text, "model_id": "eleven_multilingual_v2"}
    assert standin.requests[-1]["query"]["output_format"] == ["pcm_24000"]
    words = align.from_characters(alignment["characters"], alignment["starts"], alignment["ends"])
    assert [(w["word"], w["from"], w["to"]) for w in words] == [("Hello", 0, 5), ("there,", 6, 12), ("friend.", 13, 20)]
    assert words[1]["start"] == pytest.approx(6 * 0.06) and words[1]["end"] == pytest.approx(12 * 0.06)


def test_speed_is_held_to_what_elevenlabs_takes(data, standin, tmp_path):
    el.save_key(data, EL_KEY)
    el.speak(data, "Fast.", "en", "v-adam", tmp_path / "a.wav", speed=1.8)
    el.speak(data, "Slow.", "en", "v-adam", tmp_path / "b.wav", speed=0.5)
    bodies = standin.bodies("/v1/text-to-speech/v-adam/with-timestamps")
    assert [b["voice_settings"]["speed"] for b in bodies] == [1.2, 0.7]


def test_a_long_text_is_spoken_in_parts_and_its_times_joined(data, standin, tmp_path, monkeypatch):
    el.save_key(data, EL_KEY)
    text = ("One sentence here. " * 6).strip()
    el.speak(data, text, "en", "v-adam", tmp_path / "long.wav")
    assert len(standin.bodies("/v1/text-to-speech/v-adam/with-timestamps")) == 1
    pieces = el.parts_of(text, 40)
    assert "".join(pieces) == text and all(len(p) <= 40 for p in pieces) and len(pieces) > 1
    monkeypatch.setattr(el, "PART_CHARS", 40)
    _rate, joined = el.speak(data, text, "en", "v-adam", tmp_path / "parts.wav")
    bodies = standin.bodies("/v1/text-to-speech/v-adam/with-timestamps")[1:]
    assert [b["text"] for b in bodies] == pieces and bodies[1].get("previous_text") == pieces[0]
    assert "".join(joined["characters"]) == text
    assert joined["starts"] == sorted(joined["starts"])
    with wave.open(str(tmp_path / "parts.wav"), "rb") as w:
        assert abs(w.getnframes() / 24000 - joined["ends"][-1]) < 0.01


@pytest.mark.parametrize("key,voice_id,code,words", [
    ("no-credits-000000", "v-rachel", "no_credits", "out of credits"),
    ("forbidden-0000000", "v-rachel", "not_allowed", "can't use this voice or model"),
    (EL_KEY, "v-gone", "no_voice", "gone from your account"),
    ("bad-key-000000000", "v-rachel", "bad_key", "did not accept your key"),
])
def test_each_refusal_is_its_own_plain_sentence(data, standin, tmp_path, key, voice_id, code, words, caplog, capsys):
    el.save_key(data, key)
    with pytest.raises(VoiceError) as got:
        el.speak(data, "Hi.", "en", voice_id, tmp_path / "x.wav")
    assert got.value.code == code and words in str(got.value)
    assert key not in str(got.value) + caplog.text + "".join(capsys.readouterr())
    assert not (tmp_path / "x.wav").exists()


def test_a_key_without_the_voices_permission_is_told_which_it_needs(data, standin, tmp_path):
    with pytest.raises(VoiceError) as got:
        el.check_key("scoped-00000000000")
    assert got.value.code == "not_allowed" and "Voices permission" in str(got.value)
    assert "did not accept" not in str(got.value)
    el.save_key(data, "scoped-00000000000")
    el.speak(data, "Hi.", "en", "v-rachel", tmp_path / "x.wav")   # speaking needs no voice list
    assert (tmp_path / "x.wav").exists()


def test_eleven_v3_is_not_sent_the_lines_around(data, standin, tmp_path):
    el.save_key(data, EL_KEY)
    el.speak(data, "Two.", "en", "v-adam", tmp_path / "a.wav", previous_text="One.", next_text="Three.",
             model="eleven_v3")
    el.speak(data, "Two.", "en", "v-adam", tmp_path / "b.wav", previous_text="One.", next_text="Three.",
             model="eleven_multilingual_v2")
    v3, v2 = standin.bodies("/v1/text-to-speech/v-adam/with-timestamps")
    assert "previous_text" not in v3 and "next_text" not in v3
    assert v2["previous_text"] == "One." and v2["next_text"] == "Three."


def test_busy_is_asked_once_more_then_said(data, standin, tmp_path):
    el.save_key(data, "busy-000000000000")
    with pytest.raises(VoiceError) as got:
        el.speak(data, "Hi.", "en", "v-rachel", tmp_path / "x.wav")
    assert got.value.code == "limited"
    assert len(standin.bodies("/v1/text-to-speech/v-rachel/with-timestamps")) == 2


def test_no_answer_is_said_plainly(data, monkeypatch, tmp_path):
    # A port held bound but not listening: refused, and no other test's
    # stand-in can take it meanwhile.
    with socket.socket() as held:
        held.bind(("127.0.0.1", 0))
        monkeypatch.setenv(el.ENV_URL, f"http://127.0.0.1:{held.getsockname()[1]}")
        el.save_key(data, EL_KEY)
        with pytest.raises(VoiceError) as got:
            el.speak(data, "Hi.", "en", "v-rachel", tmp_path / "x.wav")
    assert got.value.code == "not_running" and "Could not reach ElevenLabs" in str(got.value)


# ---- word times from character times --------------------------------------------------------------

def test_character_times_become_word_times():
    chars = list("Hi, you!")
    starts = [n * 0.1 for n in range(len(chars))]
    ends = [(n + 1) * 0.1 for n in range(len(chars))]
    words = align.from_characters(chars, starts, ends)
    assert [(w["word"], w["from"], w["to"]) for w in words] == [("Hi,", 0, 3), ("you!", 4, 8)]
    assert words[0]["start"] == 0.0 and words[1]["end"] == pytest.approx(0.8)


def test_chinese_and_japanese_characters_are_each_a_word():
    text = "你好 world"
    chars = list(text)
    words = align.from_characters(chars, [n * 0.1 for n in range(len(chars))], [(n + 1) * 0.1 for n in range(len(chars))])
    assert [w["word"] for w in words] == ["你", "好", "world"]
    assert [(w["from"], w["to"]) for w in words] == [(0, 1), (1, 2), (3, 8)]


def test_word_times_never_run_backwards_or_past_the_end():
    words = align.from_characters(list("a b c"), [0.5, 0, 0.2, 0, 3.0], [0.6, 0, 0.1, 0, 4.0], duration=2.0)
    assert [w["start"] for w in words] == [0.5, 0.6, 2.0]
    assert all(w["end"] >= w["start"] for w in words) and words[-1]["end"] == 2.0


def test_offsets_place_snapped_words_in_the_text():
    text = "Well,  that went  fine."
    found = align.offsets(text, align.snap(text, [], 2.0))
    assert [text[w["from"]:w["to"]] for w in found] == ["Well,", "that", "went", "fine."]


# ---- the layer: never standing in, strict routing ------------------------------------------------

def test_through_the_layer_elevenlabs_speech_carries_its_word_times(data, standin, monkeypatch):
    _builtin(monkeypatch)
    el.save_key(data, EL_KEY)
    spoken = voice.speak(data, "Two words.", language="en", voice="elevenlabs:v-adam", strict=True)
    assert spoken.engine == "elevenlabs" and spoken.voice == "elevenlabs:v-adam" and spoken.sample_rate == 24000
    assert [(w["word"], w["from"], w["to"]) for w in spoken.words] == [("Two", 0, 3), ("words.", 4, 10)]


def test_the_persons_elevenlabs_default_is_their_first_voice(data, standin, monkeypatch):
    _builtin(monkeypatch)
    el.save_key(data, EL_KEY)
    voice.settings.update(data, engine="elevenlabs")
    assert voice.route(data, "en").voice_id == "elevenlabs:v-rachel"
    voice.settings.update(data, voices={"en": "elevenlabs:v-adam"})
    assert voice.route(data, "en").voice_id == "elevenlabs:v-adam"


@pytest.mark.parametrize("strict", [False, True])
def test_the_built_in_voice_never_stands_in_for_elevenlabs(data, monkeypatch, strict):
    spoken = _builtin(monkeypatch)
    voice.settings.update(data, engine="elevenlabs", fallback_to_builtin=True)
    with pytest.raises(VoiceError) as got:
        voice.speak(data, "Hello.", language="en", strict=strict)
    assert got.value.code == "no_key" and "Add your ElevenLabs key" in str(got.value)
    listed = voice.voices(data, "en")
    assert listed["voices"] == [] and listed["code"] == "no_key"
    assert spoken == []


def test_a_closed_voice_app_says_so_for_a_voice_over_even_with_standing_in_allowed(data, monkeypatch):
    spoken = _builtin(monkeypatch)
    for engine in ("voicebox", "voicestudio"):
        voice.settings.update(data, engine=engine, fallback_to_builtin=True)
        assert voice.speak(data, "Hello.", language="en").engine == "kokoro"     # a dub: stood in, as before
        with pytest.raises(VoiceError) as got:
            voice.speak(data, "Hello.", language="en", strict=True)
        assert got.value.code == "not_running"
    assert len(spoken) == 2


def test_an_open_voicebox_speaks_a_voice_over(data, monkeypatch):
    _builtin(monkeypatch)
    with voicebox() as fake:
        monkeypatch.setenv("CLIPS_STUDIO_VOICEBOX_URL", fake.base)
        voice.settings.update(data, engine="voicebox")
        spoken = voice.speak(data, "Hello there.", language="en", strict=True)
    assert spoken.engine == "voicebox" and spoken.words is None      # timed by this PC's Whisper later


def test_dubbing_with_elevenlabs_needs_a_key_and_is_fitted_by_tempo(data, standin, monkeypatch, tmp_path):
    monkeypatch.setattr(kokoro, "readiness", lambda: (False, "missing"))
    monkeypatch.setattr(piper, "installed", lambda: False)
    voice.settings.update(data, engine="elevenlabs")
    assert not voice.dubbing_available(data) and not voice.can_dub(data, "en")
    el.save_key(data, EL_KEY)
    assert voice.dubbing_available(data) and voice.can_dub(data, "en")
    speaker = voice.dub_speaker(data, "en")
    assert speaker is not None and speaker.paced is False     # never a second paid take to fit a slot
    assert speaker.say("A dubbed sentence.", tmp_path / "dub.wav")
    assert (tmp_path / "dub.wav").stat().st_size > 44


def test_a_dub_job_stops_when_the_elevenlabs_key_is_refused(data, standin, monkeypatch):
    _builtin(monkeypatch)
    voice.settings.update(data, engine="elevenlabs")
    el.save_key(data, "bad-key-000000000")
    with pytest.raises(VoiceError) as got:
        voice.check_dub(data, ["en"])
    assert got.value.code == "bad_key"


def test_the_stand_in_speech_is_what_the_engine_reads():
    pcm, alignment = el_speech("abc")
    assert len(pcm) == int(3 * 0.06 * 24000) * 2 and alignment["characters"] == ["a", "b", "c"]


# ---- Whisper's word edges onto the sound (design review C2) ----------------------------------------

def _bursts(path, spans, total, rate=24000):
    """A WAV with a tone in each (start, end) of `spans`, silence elsewhere."""
    import math

    frames = bytearray()
    for n in range(int(total * rate)):
        t = n / rate
        on = any(a <= t < b for a, b in spans)
        frames += int(8000 * math.sin(2 * math.pi * 220 * t) if on else 0).to_bytes(2, "little", signed=True)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(frames))
    return path


def test_whisper_word_edges_are_moved_onto_the_sound(tmp_path):
    wav = _bursts(tmp_path / "b.wav", [(0.10, 0.50), (1.20, 1.60), (2.30, 2.80)], 3.0)
    # Whisper's way after pauses: each word starts where the last one ended,
    # and one starts late.
    heard = [{"word": "one", "start": 0.0, "end": 0.9}, {"word": "two", "start": 0.9, "end": 1.7},
             {"word": "three", "start": 2.36, "end": 2.9}]
    got = align.tighten(heard, wav)
    assert [w["start"] for w in got] == pytest.approx([0.10, 1.20, 2.30], abs=0.006)
    assert got[0]["end"] == pytest.approx(0.50, abs=0.006)


def test_continuous_sound_keeps_whispers_times(tmp_path):
    wav = _bursts(tmp_path / "c.wav", [(0.0, 2.0)], 2.0)
    heard = [{"word": "all", "start": 0.2, "end": 0.7}, {"word": "one", "start": 0.7, "end": 1.4}]
    assert align.tighten(heard, wav) == heard


def test_inside_connected_speech_an_early_start_moves_to_the_word_after_the_dip(tmp_path):
    # Two words with only a 20 ms dip between them (no pause): Whisper starts
    # the second one 120 ms early, on the tail of the first (fix round 1).
    wav = _bursts(tmp_path / "d.wav", [(0.0, 0.60), (0.62, 1.30)], 1.4)
    heard = [{"word": "first", "start": 0.0, "end": 0.50}, {"word": "second", "start": 0.50, "end": 1.30}]
    got = align.tighten(heard, wav)
    assert got[0]["start"] == 0.0
    assert got[1]["start"] == pytest.approx(0.62, abs=0.017)        # within one frame at 60 fps


# ---- fix round 2 ---------------------------------------------------------------------------------------

def test_a_stop_consonants_hold_inside_a_word_is_not_its_start(tmp_path):
    # "practice": sound, a 90 ms silent hold (the k), then "-tice". Whisper
    # starts the word on its sound; the hold must not move it.
    wav = _bursts(tmp_path / "k.wav", [(0.0, 0.40), (0.42, 0.70), (0.79, 1.10)], 1.2)
    heard = [{"word": "of", "start": 0.0, "end": 0.40}, {"word": "practice", "start": 0.42, "end": 1.10}]
    got = align.tighten(heard, wav)
    assert got[1]["start"] == pytest.approx(0.42, abs=0.017)


def test_elevenlabs_offers_every_voice_for_a_language_checked_ones_first(data, standin):
    el.save_key(data, EL_KEY)
    listed = el.voices(data, "es")
    assert listed                                    # never empty only because no voice was checked in Spanish
    ids = [v["voice"] for v in el.voices(data, "en")]
    assert sorted(ids) == sorted(v["voice"] for v in listed)


def test_elevenlabs_error_text_never_carries_a_key():
    import json as _json

    older = "0123456789abcdef0123456789abcdef"
    body = _json.dumps({"detail": {"message": f"Bad request for key {older} and sk_{'a' * 48}"}}).encode()
    _code, message = el._detail(body)
    assert older not in message and "sk_" not in message and "[redacted]" in message
    _code, message = el._detail(_json.dumps({"detail": "echo my-own-key-123"}).encode(), "my-own-key-123")
    assert "my-own-key-123" not in message


# ---- fix round 3 ---------------------------------------------------------------------------------------

def test_with_no_voice_picked_a_ready_made_voice_speaks_never_a_cloned_one(data, standin, monkeypatch):
    import voice_fakes

    _builtin(monkeypatch)
    el.save_key(data, EL_KEY)
    voice.settings.update(data, engine="elevenlabs")
    cloned_first = [dict(voice_fakes.EL_VOICES[2], verified_languages=[{"language": "fr"}]), *voice_fakes.EL_VOICES[:2]]
    monkeypatch.setattr(voice_fakes, "EL_VOICES", cloned_first)
    el._forget()
    assert el.voices(data, "fr")[0]["voice"] == "v-any"            # listed first for French...
    assert voice.route(data, "fr").voice_id == "elevenlabs:v-rachel"   # ...but never used unpicked
    assert voice.voices(data, "fr")["default"] == "elevenlabs:v-rachel"
    monkeypatch.setattr(voice_fakes, "EL_VOICES", cloned_first[:1])
    el._forget()
    with pytest.raises(VoiceError) as got:
        voice.route(data, "fr")
    assert got.value.code == "no_voice" and str(got.value) == el.PICK_VOICE
    # Picked by the person, their own voice speaks.
    assert voice.route(data, "fr", "elevenlabs:v-any").voice_id == "elevenlabs:v-any"


def test_elevenlabs_blocking_unusual_activity_is_not_called_a_bad_key(data, standin, monkeypatch):
    _builtin(monkeypatch)
    el.save_key(data, "unusual-000000000")
    with pytest.raises(VoiceError) as got:
        voice.speak(data, "Hello.", language="en", voice="elevenlabs:v-rachel", strict=True)
    assert got.value.code == "not_allowed" and str(got.value) == el.UNUSUAL
    assert "key" not in str(got.value)


def test_a_dub_counts_the_characters_it_sent_to_elevenlabs(data, standin, monkeypatch, tmp_path):
    _builtin(monkeypatch)
    el.save_key(data, EL_KEY)
    speaker = voice.dub_speaker(data, "en", "elevenlabs:v-rachel")
    assert speaker.paid_chars == 0
    assert speaker.say("Hello there.", tmp_path / "a.wav") and speaker.say("Bye.", tmp_path / "b.wav")
    assert speaker.paid_chars == len("Hello there.") + len("Bye.")
    built_in = voice.dub_speaker(data, "en", "kokoro:af_heart")
    assert built_in.say("Free.", tmp_path / "c.wav") and built_in.paid_chars == 0


def test_is_paid_names_elevenlabs_without_contacting_it(data, monkeypatch):
    monkeypatch.setenv(el.ENV_URL, f"http://127.0.0.1:{closed_port()}")
    assert not voice.is_paid(data, "en")
    assert voice.is_paid(data, "en", "elevenlabs:v-rachel")
    voice.settings.update(data, engine="elevenlabs")
    assert voice.is_paid(data, "xx") and not voice.is_paid(data, "en", "kokoro:af_heart")
