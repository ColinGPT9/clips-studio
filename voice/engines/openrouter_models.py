"""The OpenRouter speech models Clips Kitty offers: a short, checked list.

Every fact here was read in a document (OpenRouter's speech guide and model
lists, and each maker's own pages; December 2026), never guessed: how the
model is asked, which of the app's languages it speaks, how much text one
request may hold. What changes from day to day (whether OpenRouter still
offers it, its price, its voices) is read from OpenRouter's live list by
voice/engines/openrouter.py. A model OpenRouter adds is not offered until
someone checks it and adds a row here.

Standard library only, and no request is made here.
"""

from __future__ import annotations

from dataclasses import dataclass

# The app's languages (multilingual/languages.py), as each maker's own
# language list has them.
_ALL = ("en", "es", "pt", "fr", "de", "hi", "id", "ja", "ru", "ar", "zh", "vi", "tl", "tr", "ur", "bn", "th", "ko",
        "it", "hu")


def _without(*codes: str) -> tuple[str, ...]:
    return tuple(c for c in _ALL if c not in codes)


@dataclass(frozen=True)
class Model:
    id: str                                   # OpenRouter's id
    name: str                                 # as the person reads it
    languages: tuple[str, ...]
    default_voice: str                        # "" = by language (Microsoft)
    ask: str                                  # response_format: mp3, wav or pcm
    part_chars: int                           # the longest text of one request
    licence_note: str                         # may its speech earn money
    speed: tuple[float, float] | None = None  # the range it takes; None = no speed setting
    times: bool = False                       # says when each character is spoken
    max_seconds: float | None = None          # the longest sound one request makes
    bytes_per_second: int = 16000             # of the sound it sends (mp3 taken as 128 kbit/s)
    billing: str = "characters"               # or "audio_tokens" (billed by the length of the sound)
    option: tuple[str, str] | None = None     # (provider, field) that takes the language
    language_codes: tuple[tuple[str, str], ...] = ()  # where the maker's code is not the app's
    commercial_ok: bool | None = None         # None = not known

    @property
    def free(self) -> bool:
        return self.id.endswith(":free")

    def language_code(self, language: str) -> str:
        return dict(self.language_codes).get(language, language)


# No maker's published terms plainly say yes for speech bought through
# OpenRouter (whose own terms leave it to each maker's), so each line says whom
# to ask. Google's: it "won't claim ownership" of what is made. Microsoft's
# page: it "holds full licensing rights for commercial use", of a preview.
_CHECK = "Check with {} whether you may use it in videos that earn money."
_ELEVENLABS = {"default_voice": "george", "ask": "mp3", "part_chars": 4800, "speed": (0.7, 1.2), "times": True,
               "option": ("elevenlabs", "language_code"), "language_codes": (("tl", "fil"),),
               "licence_note": _CHECK.format("ElevenLabs")}
_HEYGEN = {"default_voice": "nadine", "ask": "pcm", "part_chars": 4800, "times": True, "bytes_per_second": 88200,
           "option": ("heygen", "language"), "languages": _without("ur", "bn")}

# Microsoft's voices each belong to one place: the one used for a language
# when the person picked none (the app's Spanish is Latin American and its
# Portuguese Brazilian).
MICROSOFT = "microsoft/mai-voice-2.1"
MICROSOFT_PLACES = {"en": "en-US", "es": "es-MX", "pt": "pt-BR", "fr": "fr-FR", "de": "de-DE", "hi": "hi-IN",
                    "id": "id-ID", "ru": "ru-RU", "zh": "zh-CN", "vi": "vi-VN", "tr": "tr-TR", "th": "th-TH",
                    "ko": "ko-KR", "it": "it-IT", "hu": "hu-HU"}

MODELS: tuple[Model, ...] = (
    Model("google/gemini-3.8-flash-tts", "Gemini 3.8 Flash", _without("ur"), "Kore", "wav", 1500,
          _CHECK.format("Google"),
          # 16,384 output tokens at 25 a second.
          max_seconds=655, bytes_per_second=48000, billing="audio_tokens"),
    Model("elevenlabs/eleven-v3", "ElevenLabs v3", _ALL, **_ELEVENLABS),
    Model("elevenlabs/eleven-flash-v2.5", "ElevenLabs Flash", _without("ur", "bn", "th"), **_ELEVENLABS),
    Model(MICROSOFT, "Microsoft MAI Voice", tuple(MICROSOFT_PLACES), "", "mp3", 3000,
          _CHECK.format("Microsoft"),
          speed=(0.5, 2.0), max_seconds=600),
    Model("x-ai/grok-voice-tts-1.0", "Grok Voice", _without("tl", "ur", "th", "hu"), "eve", "mp3", 4800,
          _CHECK.format("xAI"), speed=(0.7, 1.5), times=True, option=("xai", "language"),
          language_codes=(("es", "es-MX"), ("pt", "pt-BR"), ("ar", "ar-SA"))),
    Model("heygen/heygen-voice-1-turbo", "HeyGen Voice Turbo", licence_note=_CHECK.format("HeyGen"), **_HEYGEN),
    Model("heygen/heygen-voice-1-turbo:free", "HeyGen Voice Turbo (free)",
          licence_note="Free to try. Not for videos that earn money.", commercial_ok=False, **_HEYGEN),
)
BY_ID = {m.id: m for m in MODELS}
DEFAULT = MODELS[0].id

# Google's own word for each of Gemini's voices.
GEMINI_STYLES = {
    "Zephyr": "Bright", "Puck": "Upbeat", "Charon": "Informative", "Kore": "Firm", "Fenrir": "Excitable",
    "Leda": "Youthful", "Orus": "Firm", "Aoede": "Breezy", "Callirrhoe": "Easy-going", "Autonoe": "Bright",
    "Enceladus": "Breathy", "Iapetus": "Clear", "Umbriel": "Easy-going", "Algieba": "Smooth", "Despina": "Smooth",
    "Erinome": "Clear", "Algenib": "Gravelly", "Rasalgethi": "Informative", "Laomedeia": "Upbeat",
    "Achernar": "Soft", "Alnilam": "Firm", "Schedar": "Even", "Gacrux": "Mature", "Pulcherrima": "Forward",
    "Achird": "Friendly", "Zubenelgenubi": "Casual", "Vindemiatrix": "Gentle", "Sadachbia": "Lively",
    "Sadaltager": "Knowledgeable", "Sulafat": "Warm",
}
