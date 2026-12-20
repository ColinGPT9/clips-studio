"""What every voice engine shares: the error a person reads, and voice ids.

A voice id says which engine speaks it, so a choice made once (in the
dubbing dialog, or as a default in Settings → Voice) keeps meaning the same
voice whatever engine is picked later:

    en_US-lessac-medium      a Piper voice, written as it always was
    fr_FR-upmc-medium#1      speaker 1 inside a Piper voice
    kokoro:af_heart          a built-in Kokoro voice
    voicebox:<profile id>    a voice in the person's own Voicebox
    voicestudio:<voice id>   a voice in the person's own VoiceStudio
    custom:<voice id>        a voice of another local voice app
    elevenlabs:<voice id>    a voice on the person's own ElevenLabs account
    openrouter:<model>|<voice>   a voice of an OpenRouter model, on their own OpenRouter key
"""

from __future__ import annotations

PREFIXES = ("kokoro", "voicebox", "voicestudio", "custom", "elevenlabs", "openrouter")


class VoiceError(RuntimeError):
    """Speech could not be made. The message is written for the person
    using the app, in plain words, and is shown as it is.

    `code` lets the UI tell the cases apart without reading the words:
    "not_running" (the chosen voice app is closed), "files_missing" (the
    built-in voice's files are not there), "not_local" (an address that is
    not this PC), "no_voice" (nothing can speak this language or voice),
    "refused" (the voice app answered with an error) and "failed".
    ElevenLabs adds "no_key" (no key saved), "bad_key" (ElevenLabs refused
    the key), "no_credits" (the account is out of credits), "not_allowed"
    (the plan or key can't use that voice or model) and "limited" (busy, or
    the plan's limit reached). OpenRouter has the same, and "model_gone" (it
    no longer offers the chosen model).

    `sent` is how many characters a paid service may have counted although
    the speech failed (OpenRouter only; 0 everywhere else)."""

    def __init__(self, message: str, code: str = "failed", sent: int = 0):
        super().__init__(message)
        self.code = code
        self.sent = int(sent)
        self.plain = str(message)


def split(voice_id: str | None) -> tuple[str, str]:
    """'kokoro:af_heart' -> ('kokoro', 'af_heart'); a Piper id (or anything
    with no known prefix) -> ('piper', the id unchanged); nothing -> ('', '')."""
    if not voice_id or not isinstance(voice_id, str):
        return "", ""
    head, sep, rest = voice_id.partition(":")
    if sep and head in PREFIXES:
        return head, rest
    return "piper", voice_id


def join(engine: str, native: str) -> str:
    return native if engine == "piper" else f"{engine}:{native}"
