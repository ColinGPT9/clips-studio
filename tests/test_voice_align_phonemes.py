"""The built-in voice's own word times (voice/align.from_phonemes and
settle, fix round 2): the model's phoneme times grouped into the script's
words, then moved onto the sound. Pure: no model, no Whisper."""

from __future__ import annotations

import math
import wave

import pytest

from voice import align


def _timings(line: str, step: float = 0.05, start: float = 0.1):
    """[(phoneme, start, end)] for a reading, `step` seconds a character
    (spaces and stress marks too, as the model gives them time)."""
    out, at = [], start
    for c in line:
        out.append((c, round(at, 3), round(at + step, 3)))
        at += step
    return out


def test_words_espeak_reads_as_one_group_still_get_their_own_times():
    # "of the" is one sound group in the line ("ʌvðə"); each word read alone.
    text = "hours of the game"
    line = "ˈaʊɚz ʌvðə ɡˈeɪm"
    each = ["ˈaʊɚz", "ʌv", "ðə", "ɡˈeɪm"]
    got = align.from_phonemes(text, each, _timings(line))
    assert [w["word"] for w in got] == text.split()
    # "hours" starts at its stress mark (the line's first token), "the"
    # inside the group, "game" at its own first letter.
    assert got[0]["start"] == pytest.approx(0.1)
    assert got[2]["start"] == pytest.approx(0.1 + 0.05 * line.index("ð"))
    assert got[3]["start"] == pytest.approx(0.1 + 0.05 * line.index("ɡ"))


def test_a_number_read_as_several_words_and_a_reduced_word_are_matched():
    text = "In 2026 for a win"
    line = "ɪn tˈuː θˈaʊzənd twˈɛnti sˈɪks fɚɹə wˈɪn"
    each = ["ˈɪn", "tˈuː θˈaʊzənd twˈɛnti sˈɪks", "fɔːɹ", "ˈeɪ", "wˈɪn"]
    got = align.from_phonemes(text, each, _timings(line))
    starts = [w["start"] for w in got]
    assert starts == sorted(starts)
    assert got[1]["start"] == pytest.approx(0.1 + 0.05 * line.index("t"))
    assert got[4]["start"] == pytest.approx(0.1 + 0.05 * line.rindex("w"))
    # "for" and "a" were read differently in the line: they stay between
    # their neighbours.
    assert got[1]["end"] <= got[2]["start"] <= got[3]["start"] <= got[4]["start"]


def test_too_little_found_or_no_times_gives_none():
    assert align.from_phonemes("one two three", ["zzz", "qqq", "xxx"], _timings("wʌn tuː θɹiː")) is None
    assert align.from_phonemes("one two", ["wʌn", "tuː"], []) is None
    assert align.from_phonemes("one two", ["wʌn"], _timings("wʌn tuː")) is None


def _wav(path, spans, total, rate=24000):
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


def test_settle_moves_a_word_after_a_pause_onto_its_sound_and_others_by_the_lag(tmp_path):
    # Sound 0.05-0.80 (two words run together), a pause, then 1.00-1.60.
    wav = _wav(tmp_path / "s.wav", [(0.05, 0.80), (1.00, 1.60)], 1.8)
    words = [{"word": "run", "start": 0.08, "end": 0.40}, {"word": "together", "start": 0.40, "end": 0.83},
             {"word": "then", "start": 1.035, "end": 1.62}]
    got = align.settle(words, wav)
    assert got[0]["start"] == pytest.approx(0.05, abs=0.006)        # the line's first sound
    assert got[1]["start"] == pytest.approx(0.40 - 0.035, abs=0.001)  # inside speech: the measured lag
    assert got[2]["start"] == pytest.approx(1.00, abs=0.006)        # after the pause: its own sound
    assert all(w["end"] >= w["start"] for w in got)


def test_settle_never_runs_backwards_and_keeps_a_missing_file_as_it_is(tmp_path):
    wav = _wav(tmp_path / "c.wav", [(0.0, 1.0)], 1.0)
    words = [{"word": "a", "start": 0.30, "end": 0.31}, {"word": "b", "start": 0.31, "end": 0.32}]
    got = align.settle(words, wav)
    assert got[1]["start"] >= got[0]["start"]
    assert align.settle(words, tmp_path / "missing.wav") == words
