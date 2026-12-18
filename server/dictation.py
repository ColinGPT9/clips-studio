"""AI Chat's microphone: a short recording turned into text on this PC.

POST /agent/dictate (server/api.py) hands this module the bytes the window
recorded (WebM/Ogg with Opus from the window's MediaRecorder, or a WAV) and
gets back the words. The app's own local Whisper does it, always, whatever
the transcription setting says: the sound is never sent to an online
service. Nothing is written to disk; the recording is decoded in memory and
dropped when the answer is made.

    text_from_audio(data, language="auto", device="auto") -> "the words"

Which model: the bundled ones only (core/binaries.whisper_model), picked by
transcription/transcriber._load_model's "auto" rule: large-v3-turbo on an
NVIDIA GPU (well under a second for a sentence), small on the CPU. A short
dictation never triggers a model download.

The model stays loaded for a few minutes after a dictation, so the next one
answers at once, and is then let go: a GPU busy with clipping should not
carry it for longer than it is used.
"""

from __future__ import annotations

import io
import re
import threading
import time

# Caps for one recording. The window stops by itself at RECORD_SECONDS; the
# engine allows a little over that for the recorder's own rounding.
RECORD_SECONDS = 120
MAX_SECONDS = RECORD_SECONDS + 10
MAX_BYTES = 12 * 1024 * 1024
SAMPLE_RATE = 16000          # what Whisper reads
KEEP_LOADED_SECONDS = 300

_LANGUAGE = re.compile(r"\A[a-z]{2,3}\Z")


class DictationError(Exception):
    """A recording that can't be turned into text, with a plain line to show
    and a code: too_big, too_long, not_audio, empty or failed."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


def kind_of(data: bytes) -> str | None:
    """The container the bytes are in, by their first bytes: "wav", "webm"
    or "ogg". None for anything else (the route refuses it unread)."""
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WAVE":
        return "wav"
    if data[:4] == b"\x1a\x45\xdf\xa3":
        return "webm"
    if data[:4] == b"OggS":
        return "ogg"
    return None


def language_for(setting) -> str | None:
    """Whisper's language from the content language setting: a code like
    "hi" as it is, "auto" (or anything that is not a code) for detection."""
    value = str(setting or "auto").strip().lower()
    return value if _LANGUAGE.match(value) else None


def check(data: bytes) -> str:
    """The container, or DictationError for bytes the route won't decode."""
    if not data:
        raise DictationError("empty", "Nothing was recorded.")
    if len(data) > MAX_BYTES:
        raise DictationError("too_big", "That recording is too big. Keep it under two minutes.")
    kind = kind_of(data)
    if kind is None:
        raise DictationError("not_audio", "That isn't a recording the app can read.")
    return kind


def decode(data: bytes):
    """16 kHz mono samples (numpy float32) from the recording, in memory."""
    try:
        from faster_whisper.audio import decode_audio

        samples = decode_audio(io.BytesIO(data), sampling_rate=SAMPLE_RATE)
    except Exception:
        raise DictationError("not_audio", "That recording could not be read.") from None
    seconds = len(samples) / SAMPLE_RATE
    if seconds > MAX_SECONDS:
        raise DictationError("too_long", "That recording is too long. Keep it under two minutes.")
    if seconds < 0.1:
        raise DictationError("empty", "Nothing was recorded.")
    return samples


def join_text(pieces) -> str:
    """Whisper's segments as one line: spaces tidied, nothing else changed."""
    return " ".join(" ".join(str(p or "").split()) for p in pieces if str(p or "").strip()).strip()


class _Model:
    """One loaded Whisper model, shared by dictations, let go when idle."""

    def __init__(self, loader=None, keep_seconds: float = KEEP_LOADED_SECONDS):
        self._loader = loader
        self._keep = keep_seconds
        self._lock = threading.Lock()
        self._model = None
        self._device = None
        self._used = 0.0
        self._timer: threading.Timer | None = None

    def _load(self, device: str, config: dict | None = None):
        if self._loader is not None:
            return self._loader(device)
        from transcription.transcriber import _load_model

        # The app's settings, as clip jobs pass them: the speech model for an
        # AMD/Intel card is found in the data folder they name.
        return _load_model("auto", device, config)

    def run(self, samples, language: str | None, device: str, config: dict | None = None) -> str:
        with self._lock:
            if self._model is None or self._device != device:
                self._model = None
                self._model = self._load(device, config)
                self._device = device
            try:
                segments, _info = self._model.transcribe(
                    samples, language=language, beam_size=1, vad_filter=True,
                    condition_on_previous_text=False, word_timestamps=False)
                text = join_text(seg.text for seg in segments)
            except RuntimeError as e:
                # A GPU that loads can still fail at the first encode
                # (transcriber.transcribe does the same): once more on the CPU.
                from core.dml import DirectMLError
                from transcription.transcriber import _GPU_LIBRARY_ERROR

                if isinstance(e, DirectMLError):
                    # The card failed on DirectML (AMD/Intel): the same, on the CPU.
                    from core import dml

                    dml.mark_failed("transcription", str(e)[:200])
                elif device == "cuda" or not _GPU_LIBRARY_ERROR.search(str(e)):
                    raise
                self._model = self._load("cpu")
                self._device = device
                segments, _info = self._model.transcribe(
                    samples, language=language, beam_size=1, vad_filter=True,
                    condition_on_previous_text=False, word_timestamps=False)
                text = join_text(seg.text for seg in segments)
            self._used = time.monotonic()
            self._schedule_release()
            return text

    def _schedule_release(self) -> None:
        if self._timer is not None:
            self._timer.cancel()
        self._timer = threading.Timer(self._keep, self.release_if_idle)
        self._timer.daemon = True
        self._timer.start()

    def release_if_idle(self) -> None:
        with self._lock:
            if self._model is not None and time.monotonic() - self._used >= self._keep - 0.5:
                self._model = None
                self._device = None

    def loaded(self) -> bool:
        return self._model is not None


_shared = _Model()


def text_from_audio(data: bytes, *, language=None, device: str = "auto", model: _Model | None = None,
                    config: dict | None = None) -> str:
    """The words in a recording, by this PC's own Whisper. DictationError
    for a recording that is refused; other errors are the model's. `config`
    is the app's settings (where the AMD/Intel speech model is kept)."""
    check(data)
    samples = decode(data)
    dev = str(device or "auto").strip().lower()
    if dev not in ("auto", "cuda", "cpu"):
        dev = "auto"
    return (model or _shared).run(samples, language_for(language), dev, config)
