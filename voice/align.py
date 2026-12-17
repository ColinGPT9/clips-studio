"""When each word of a script is said in the speech made from it.

No voice engine here reports word times (Kokoro's runtime can place sounds,
not words; Voicebox and the OpenAI-style route send only the audio). The app
already has a tool that does: its Whisper transcription. So the finished WAV
is transcribed like any video's sound, and what Whisper heard is snapped
onto the script's own words: the captions then show the words as written,
at the moments they are spoken.

    words(wav, text, data_dir=..., language="en") -> [{"word", "start", "end"}, ...]

`snap` is the pure half (no Whisper, no numpy), so it is tested everywhere.
"""

from __future__ import annotations

import shutil
import unicodedata
import uuid
from difflib import SequenceMatcher
from pathlib import Path


def _key(word: str) -> str:
    """A word as it is compared: letters and digits only, case folded."""
    text = unicodedata.normalize("NFKC", word).casefold()
    return "".join(c for c in text if unicodedata.category(c)[0] in "LNM")


def _spread(words: list[str], start: float, end: float) -> list[tuple[float, float]]:
    """`words` laid across start..end, each given time by its length."""
    if not words:
        return []
    end = max(end, start)
    weights = [max(1, len(_key(w))) for w in words]
    total = float(sum(weights))
    out, at = [], start
    for weight in weights:
        span = (end - start) * weight / total
        out.append((at, at + span))
        at += span
    return out


def snap(script: str, heard: list[dict], duration: float) -> list[dict]:
    """The script's words with times taken from the words Whisper heard.

    `heard` is [{"word", "start", "end"}, ...] in order. Words Whisper heard
    the same (ignoring case and punctuation) take its times. Where it heard
    something else (a number read out, a name spelled differently, a word it
    missed), the script's words there share the time between their
    neighbours. Every script word comes back, in order, and times never run
    backwards or past `duration`."""
    words = script.split()
    if not words:
        return []
    duration = max(0.0, float(duration or 0.0))
    heard = [h for h in heard
             if isinstance(h, dict) and isinstance(h.get("start"), (int, float))
             and isinstance(h.get("end"), (int, float)) and _key(str(h.get("word", "")))]
    if not heard:
        return [{"word": w, "start": round(a, 3), "end": round(b, 3)}
                for w, (a, b) in zip(words, _spread(words, 0.0, duration))]

    a_keys = [_key(w) for w in words]
    b_keys = [_key(str(h["word"])) for h in heard]
    times: list[tuple[float, float] | None] = [None] * len(words)
    matcher = SequenceMatcher(None, a_keys, b_keys, autojunk=False)
    for tag, a0, a1, b0, b1 in matcher.get_opcodes():
        if tag == "equal" or (tag == "replace" and a1 - a0 == b1 - b0):
            for i, j in zip(range(a0, a1), range(b0, b1)):
                times[i] = (float(heard[j]["start"]), float(heard[j]["end"]))
        elif tag == "replace":
            # A different number of words (a number read out as three words):
            # they share the stretch Whisper heard in their place.
            spread = _spread(words[a0:a1], float(heard[b0]["start"]), float(heard[b1 - 1]["end"]))
            for i, span in zip(range(a0, a1), spread):
                times[i] = span
    # Words Whisper has nothing for: the gap between their timed neighbours.
    i = 0
    while i < len(words):
        if times[i] is not None:
            i += 1
            continue
        j = i
        while j < len(words) and times[j] is None:
            j += 1
        before = times[i - 1][1] if i > 0 else 0.0
        after = times[j][0] if j < len(words) else max(duration, before)
        for k, span in zip(range(i, j), _spread(words[i:j], before, max(after, before))):
            times[k] = span
        i = j

    out, last = [], 0.0
    limit = duration if duration > 0 else float("inf")
    for word, (start, end) in zip(words, times):
        start = min(max(start, last), limit)
        end = min(max(end, start), limit)
        out.append({"word": word, "start": round(start, 3), "end": round(end, 3)})
        last = end
    return out


def words(wav_path: Path, text: str, *, data_dir, language: str | None = None, model_size: str = "auto",
          device: str = "auto", online: dict | None = None) -> list[dict]:
    """Word times for speech made from `text`, through the app's own
    transcription (transcription/transcriber.py), snapped to the script.

    Each call transcribes under a name of its own in a scratch folder that is
    removed afterwards: the transcriber keeps its results by name, and two
    takes of the same script must never share one. `model_size` and `device`
    are the app's Whisper settings (config["whisper"]). `online` is the
    transcriber's online-service setting; POST /voice/speak always leaves it
    None, so spoken sound is timed on this PC and sent nowhere."""
    from core import progress
    from transcription.transcriber import transcribe
    from voice import wav as wav_files

    wav_path = Path(wav_path)
    _rate, duration = wav_files.info(wav_path)
    scratch = Path(data_dir) / "voice" / "align" / uuid.uuid4().hex
    # Whisper's progress reports would otherwise be shown as the transcription
    # of whatever video is being clipped at this moment.
    before = getattr(progress._local, "tags", None)
    progress.set_thread_tags(stage="voice")
    try:
        segments = transcribe(wav_path, f"voice_{uuid.uuid4().hex}", scratch, model_size=model_size,
                              device=device, language=language, online=online)
    finally:
        progress.set_thread_tags(**(before or {}))
        shutil.rmtree(scratch, ignore_errors=True)
    heard = [w for seg in segments for w in (seg.words or [])]
    return snap(text, heard, duration)


def _own_word(char: str) -> bool:
    """A character that is a word by itself in writing that puts no spaces
    between words (Chinese, Japanese): each is timed on its own."""
    return unicodedata.east_asian_width(char) in ("W", "F") and unicodedata.category(char)[0] == "L"


def from_characters(characters: list[str], starts: list[float], ends: list[float],
                    duration: float | None = None) -> list[dict]:
    """Word times from a speech service's character times (ElevenLabs'
    alignment): [{"word", "start", "end", "from", "to"}], `from` and `to`
    the word's first character and one past its last in the text the
    characters spell. Whitespace parts words; a Chinese or Japanese character
    is a word by itself. A word starts at its first character's start and
    ends at its last character's end; times never run backwards or past
    `duration`. Pure: no Whisper."""
    out: list[dict] = []
    current: dict | None = None
    at = 0
    for char, a, b in zip(characters, starts, ends):
        char = str(char)
        here, at = at, at + len(char)
        if not char.strip():
            current = None
            continue
        if current is None or _own_word(char) or _own_word(current["word"][-1]):
            current = {"word": char, "start": float(a), "end": float(b), "from": here, "to": at}
            out.append(current)
        else:
            current["word"] += char
            current["end"] = float(b)
            current["to"] = at
    limit = float(duration) if duration and duration > 0 else float("inf")
    last = 0.0
    for word in out:
        start = min(max(word["start"], last), limit)
        end = min(max(word["end"], start), limit)
        word["start"], word["end"] = round(start, 3), round(end, 3)
        last = end
    return out


def offsets(text: str, words: list[dict]) -> list[dict]:
    """`words` (snap's: the script's words in order) with `from` and `to`:
    where each is in `text`, in characters. A word not found where it should
    be (never, for snap's own words) is placed after the one before."""
    out, at = [], 0
    for word in words:
        token = str(word.get("word") or "")
        found = text.find(token, at) if token else -1
        if found < 0:
            found = at
        out.append({**word, "from": found, "to": found + len(token)})
        at = found + len(token)
    return out


def tighten(words: list[dict], wav_path, *, frame_ms: int = 5, quiet: float = 0.03,
            gap_ms: int = 80, late_ms: int = 150) -> list[dict]:
    """Whisper's word edges made to sit on the sound itself (design review
    C2): after a pause Whisper starts the next word where the last one
    ended, in the silence, so its caption would show up to most of a second
    early. A word whose start falls in silence starts at the first sound
    after it (before its own end); one that starts on the sound of the word
    before starts where its own sound starts after a pause inside its span;
    a word whose end runs into silence ends
    at its last sound. Inside connected speech Whisper starts most words
    about a tenth of a second early, on the tail of the word before (fix
    round 1: 100 to 250 ms measured): such a word starts where the sound
    rises again after the dip between the two words (_dip_onset). Steady
    sound with no dip keeps Whisper's times. Standard library only."""
    import wave
    from array import array

    try:
        with wave.open(str(wav_path), "rb") as w:
            rate, width, channels = w.getframerate(), w.getsampwidth(), w.getnchannels()
            raw = w.readframes(w.getnframes())
    except (OSError, EOFError, wave.Error):
        return words
    if width != 2 or not rate:
        return words
    samples = array("h", raw[: len(raw) - len(raw) % 2])
    import sys

    if sys.byteorder == "big":
        samples.byteswap()
    step = max(1, int(rate * frame_ms / 1000)) * channels
    energy = [max((abs(x) for x in samples[i:i + step]), default=0) for i in range(0, len(samples), step)]
    peak = max(energy, default=0)
    if not peak:
        return words
    loud = [e > quiet * peak for e in energy]
    seconds = frame_ms / 1000.0

    def frame(t: float) -> int:
        return max(0, min(len(loud) - 1, int(t / seconds)))

    # Where sound starts after a real pause (at least `gap_ms` of silence):
    # inside a word that is rare, between words after a pause it is the word.
    need = max(1, int(gap_ms / frame_ms))
    onsets, run = [], need
    for i, on in enumerate(loud):
        if on and run >= need:
            onsets.append(i)
        run = 0 if on else run + 1

    level = _levels(samples, rate, channels, frame_ms)
    out, last = [], 0.0
    for n, word in enumerate(words):
        start, end = float(word["start"]), float(word["end"])
        a, b = frame(start), frame(max(start, end))
        # The word's own sound after a pause inside its span (Whisper started
        # it on the tail of the word before, or in the pause); else, when it
        # starts in silence, the first sound after.
        hit = next((i for i in onsets if a < i <= b), None)
        if hit is None:
            # Whisper started it late: its sound began after a pause just
            # before (within `late_ms`, and after the word before began).
            early = max(frame(last) + 1, a - int(late_ms / frame_ms))
            hit = next((i for i in reversed(onsets) if early <= i <= a), None)
        if hit is None and n > 0:
            hit = _dip_onset(level, start, end, last, seconds)
        if hit is None and not loud[a]:
            hit = next((i for i in range(a, b + 1) if loud[i]), None)
        if hit is not None:
            start = hit * seconds
        if not loud[b]:
            hit = next((i for i in range(b, frame(start) - 1, -1) if loud[i]), None)
            if hit is not None:
                end = (hit + 1) * seconds
        start = max(start, last)
        end = max(end, start)
        out.append({**word, "start": round(start, 3), "end": round(end, 3)})
        last = start
    return out


def _levels(samples, rate: int, channels: int, frame_ms: int) -> list[float]:
    """The sound's loudness (root mean square over twice `frame_ms`) at the
    middle of each `frame_ms` frame."""
    import math

    step = max(1, int(rate * frame_ms / 1000)) * channels
    out = []
    for i in range(0, len(samples), step):
        chunk = samples[max(0, i - step // 2): i - step // 2 + 2 * step] or samples[i:i + 1]
        out.append(math.sqrt(sum(x * x for x in chunk) / max(1, len(chunk))))
    return out


# Measured (fix round 1) on separately spoken Kokoro words joined with 0 and
# 30 ms between them, through large-v3-turbo and small: Whisper starts a word
# inside connected speech about 120 ms before its sound. The dip nearest that
# point wins; a dip must fall below 70% of the sound on both sides of it.
_DIP_EXPECT_S = 0.12
_DIP_PULL = 0.1
_DIP_DEPTH = 0.7
_DIP_SIDE_S = 0.08


def _dip_onset(level: list[float], start: float, end: float, last: float, seconds: float) -> int | None:
    """The frame where a word Whisper starts at `start` (inside connected
    speech) really starts: the sound's rise after the deepest dip near
    where Whisper's early start points, before 70% of the word's span and
    at least 40 ms after the word before starts. None when there is no dip
    (steady sound): Whisper's time stays."""
    n = len(level)
    if not n:
        return None
    peak = max(level) or 1.0
    side = max(1, int(_DIP_SIDE_S / seconds))
    lo = max(int((start - 0.04) / seconds), int(last / seconds) + int(0.04 / seconds), 1)
    hi = min(int((start + 0.25) / seconds), int((start + (max(end, start) - start) * 0.6) / seconds), n - 2)
    best = None
    for i in range(lo, hi + 1):
        if level[i] > min(level[max(0, i - 2): i + 3]):
            continue
        ref = min(max(level[max(0, i - side): i]), max(level[i + 1: i + 1 + side]))
        if ref < 0.05 * peak:
            continue
        ratio = level[i] / ref
        if ratio >= _DIP_DEPTH:
            continue
        cost = ratio + _DIP_PULL * abs(i * seconds - (start + _DIP_EXPECT_S)) / 0.1
        if best is None or cost < best[0]:
            best = (cost, i)
    if best is None:
        return None
    i = best[1]
    rise = level[i] + 0.1 * (max(level[i: i + side]) - level[i])
    while i + 1 < n and level[i] <= rise:
        i += 1
    return i
