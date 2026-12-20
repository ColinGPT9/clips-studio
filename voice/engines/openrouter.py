"""OpenRouter's speech models, on the person's own OpenRouter key.

One key, many makers' voices (Gemini, ElevenLabs, Microsoft, Grok, HeyGen).
It is the key of Settings > AI (llm/providers/keys.py): there is never a
second copy of it, and this module only reads it. Requests go from this PC
straight to OpenRouter, which bills the person's account and passes the text
on to the voice's maker.

Only these routes are used:

    GET  /models?output_modalities=speech   the live list: what is offered, prices, voices (no key sent)
    POST /audio/speech                      speak, with each character's time where the model gives them

Rules kept here:

- every request is built in one place (_call), which puts the app's
  attribution headers on it (llm/providers/openrouter.py);
- the key goes only in the Authorization header, only to OpenRouter (or the
  stand-in on this PC that CLIPS_STUDIO_OPENROUTER_URL names), never through
  a redirect, and is never logged, printed, returned or put in an error;
- a request that may have been spoken is never sent again: a timeout, a
  server error or an error inside a 200 could otherwise be paid for twice.
  The error then carries `sent`, the characters that may have been billed;
- status() makes no request;
- a long text goes in parts: when a later part fails, the finished ones are
  kept in memory for an hour, so the next try does not pay for them again;
- the built-in voice never stands in for it (voice/__init__.py).

A voice here is "<model>|<voice>", so a line spoken again later keeps the
model it was made with. What each model takes is in openrouter_models.py.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import http.client
import io
import json
import math
import re
import threading
import time
import urllib.error
import urllib.request
import wave
from datetime import date, datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlencode

from voice.base import VoiceError
from voice.engines.openrouter_models import BY_ID, DEFAULT, GEMINI_STYLES, MICROSOFT, MICROSOFT_PLACES, Model

ID = "openrouter"
NAME = "OpenRouter"
SPEECH_TIMEOUT_S = 300.0         # a wav or a timed answer is sent only when it is whole
LIST_TIMEOUT_S = 20.0
MAX_BYTES = 64 * 1024 * 1024
TIMED_MAX_BYTES = 10 * 1024 * 1024   # OpenRouter's cap on the sound of a timed answer
CACHE_S = 6 * 3600.0
FAILED_S = 60.0
AGAIN_WITHIN_S = 10.0            # a longer Retry-After is not waited for
FREE_GAP_S = 3.1                 # OpenRouter's free models: 20 requests a minute
HEYGEN_RATE = 44100              # raw pcm, as OpenRouter's guide gives it
KEEP_S = 3600.0                  # finished parts of a long text that failed
KEEP_BYTES = 64 * 1024 * 1024

NO_KEY = "Add your OpenRouter key in Settings > Voice."
NO_KEY_FIRST = "Add your OpenRouter key in Settings > Voice first."
BAD_KEY = "OpenRouter did not accept your key. Check it in Settings > Voice."
NO_CREDITS = ("Your OpenRouter account does not have enough credits for this. Add credits on OpenRouter, or pick "
              "another voice.")
KEY_LIMIT = "Your OpenRouter key reached its spending limit. Raise it on OpenRouter, or pick another voice."
IN_FLIGHT = "OpenRouter is still finishing your earlier requests. Try again in a minute."
FREE_NOT_NOW = "This free voice can't be used right now. Try again later, or pick another voice."
FREE_USED_UP = "You used up today's free voices on OpenRouter. Try again tomorrow, or pick another voice."
LIMITED = "OpenRouter is busy or your limit was reached. Try again in a minute."
TEXT_REFUSED = "The company behind this voice would not say that text. Change the words, or pick another voice."
NOT_HERE = "This voice is not offered where you are. Pick another voice."
NOT_ALLOWED = "Your OpenRouter account can't use this voice. Pick another one."
PRIVACY = "Your privacy settings on OpenRouter block this voice. Change them there, or pick another voice."
GONE = "OpenRouter no longer offers {name}. Pick another one in Settings > Voice."
VOICE_GONE = "{name} no longer has that voice. Pick another one in Settings > Voice."
NO_LANGUAGE = "{name} does not speak {language}. Pick another voice maker."
VOICE_NO_LANGUAGE = "That voice does not speak {language}. Pick another voice."
DOWN = "{name} isn't answering right now. Try again in a few minutes."
CUT_OFF = ("OpenRouter took too long to answer. Check your OpenRouter activity before trying again: it may have "
           "counted.")
UNREACHABLE = "Could not reach OpenRouter. Check your internet connection."
NO_SPEECH = "OpenRouter did not send speech back."
ELSEWHERE = "OpenRouter sent the request somewhere else, so it was stopped."
TOO_MUCH = "OpenRouter sent far more than was asked for, so it was stopped."

_sleep = time.sleep              # a test makes the waits instant
_clock = time.monotonic
_list_lock = threading.Lock()    # the kept list, never held while asking
_fetch_lock = threading.Lock()   # one request for the list at a time
_list_held: dict[str, tuple[float, dict | None]] = {}   # address -> (when, models; None = it failed)
_free_lock = threading.Lock()
_free_next = [0.0]
_kept_lock = threading.Lock()
_kept_parts: dict[str, tuple[float, bytes, tuple | None]] = {}   # request -> (when, WAV, character times)
_refused_key = [""]              # the mark (_key_mark) of the key OpenRouter refused last

_VOICE = re.compile(r"[A-Za-z0-9 ._:()'-]{1,120}")


# ---- the key and the models --------------------------------------------------------------------

def load_key(data_dir) -> str:
    if data_dir is None:
        return ""
    from llm.providers import keys

    return keys.load_key(data_dir, ID).strip()


def has_key(data_dir) -> bool:
    if data_dir is None:
        return False
    from llm.providers import keys

    return keys.has_key(data_dir, ID)


def _key_mark(key: str) -> str:
    return hashlib.sha256(f"{base_url()}|{key}".encode()).hexdigest() if key else ""


def key_checked() -> None:
    """The key was saved after OpenRouter took it, or removed: an earlier
    refusal no longer counts, not even of the same key."""
    _refused_key[0] = ""


def short_name(model_id: str) -> str:
    """A model's name, readable for one this version does not know too."""
    model = BY_ID.get(model_id)
    return model.name if model else (model_id.rsplit("/", 1)[-1][:80] or "that voice maker")


def chosen_id(settings: dict) -> str:
    """The model picked in Settings ("" saved = the usual one), kept as it is
    when this version does not know it: it is then gone, never quietly
    another model."""
    return str(settings.get("openrouter_model") or "") or DEFAULT


def parts(native: str | None) -> tuple[str, str]:
    """'<model>|<voice>' -> (model, voice)."""
    model, _bar, voice = str(native or "").partition("|")
    return model, voice


def _gone(model_id: str) -> VoiceError:
    return VoiceError(GONE.format(name=short_name(model_id)), "model_gone")


def status(data_dir, settings: dict) -> dict:
    """OpenRouter's row for GET /voice: from the stored key, the saved
    choice, our own table and the list as last read (no request).
    `key_refused`: OpenRouter refused this key the last time it was asked to
    speak. `ready` stays true then, so that trying again stays possible once
    the key works again at OpenRouter."""
    model_id = chosen_id(settings)
    model = BY_ID.get(model_id)
    key = has_key(data_dir)
    if not key:
        code, message = "no_key", NO_KEY
    elif model is None or _known_gone(model_id):
        code, message = "model_gone", GONE.format(name=short_name(model_id))
    else:
        code, message = "ok", ""
    from llm.providers import keys

    return {"ready": code == "ok", "code": code, "message": message, "has_key": key,
            "key_tail": keys.key_tail(data_dir, ID) if key else "",
            "key_refused": bool(_refused_key[0] and _refused_key[0] == _key_mark(load_key(data_dir))),
            "model": model_id, "model_name": short_name(model_id),
            "free": bool(model and model.free), "paid": not (model and model.free),
            "pace": bool(model and model.speed),
            "speed": {"min": model.speed[0], "max": model.speed[1]} if model and model.speed else None,
            "languages": list(model.languages) if model else []}


# ---- talking to OpenRouter -----------------------------------------------------------------------

class _Refused(Exception):
    """OpenRouter's own error: its number, words and details. `inside`: it
    came in a 200 answer, after the voice's maker took the request."""

    def __init__(self, status: int, message: str, meta: dict, headers, inside: bool = False):
        super().__init__(message)
        self.status, self.message, self.meta, self.headers, self.inside = status, message, meta, headers, inside


def base_url() -> str:
    from llm.providers import openrouter

    return openrouter.SPEC.base_url.rstrip("/")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise VoiceError(ELSEWHERE, "refused")


def _opener(url: str) -> urllib.request.OpenerDirector:
    handlers: list = [urllib.request.UnknownHandler(), urllib.request.HTTPDefaultErrorHandler(), _NoRedirect(),
                      urllib.request.HTTPErrorProcessor()]
    if url.startswith("https://"):
        # The system's proxy is used for the real service, as a browser would.
        handlers += [urllib.request.ProxyHandler(), urllib.request.HTTPSHandler()]
    else:
        # The stand-in on this PC: never through a proxy.
        handlers += [urllib.request.ProxyHandler({}), urllib.request.HTTPHandler()]
    opener = urllib.request.OpenerDirector()
    for handler in handlers:
        opener.add_handler(handler)
    return opener


def _error_in(body: bytes, key: str) -> tuple[int | None, str, dict] | None:
    """(code, words, details) of OpenRouter's {"error": {...}}, or None. The
    words are scrubbed of the key and cut to 200 characters."""
    try:
        data = json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        return None
    error = data.get("error") if isinstance(data, dict) else None
    if isinstance(error, str):
        error = {"message": error}
    if not isinstance(error, dict):
        return None
    from core.scrub import redact_secrets

    words = str(error.get("message") or "")
    if key:
        words = words.replace(key, "[redacted]")
    words = " ".join(redact_secrets(words).split())[:200]
    try:
        code = int(error.get("code"))
    except (TypeError, ValueError):
        code = None
    meta = error.get("metadata")
    return code, words, meta if isinstance(meta, dict) else {}


def _body(answer, most: int, deadline: float) -> bytes:
    """At most `most` bytes of an answer, read as they come. TimeoutError
    when they are still coming at the deadline (a plain read() only notices
    silence), IncompleteRead when the answer was cut off."""
    got = bytearray()
    while len(got) < most:
        piece = answer.read1(min(65536, most - len(got)))
        if not piece:
            if answer.length:
                raise http.client.IncompleteRead(bytes(got), answer.length)
            break
        got += piece
        if _clock() > deadline:
            raise TimeoutError("the answer took too long")
    return bytes(got)


def _call(method: str, path: str, *, key: str = "", query: dict | None = None, body: dict | None = None,
          timeout: float = LIST_TIMEOUT_S, sent: int = 0) -> tuple[bytes, str]:
    """One request to OpenRouter: (bytes, content type). The only place here
    that opens a connection, so no request can leave without the app's
    attribution headers. `timeout` is the longest silence; an answer that
    keeps coming may take twice that. _Refused for OpenRouter's own error; VoiceError when
    there is no answer, with `sent` when the request had left."""
    from llm.providers.openrouter import attribution_headers

    url = base_url() + path + (("?" + urlencode(query)) if query else "")
    headers = {**attribution_headers(), "User-Agent": "ClipsKitty"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    deadline = _clock() + 2 * timeout
    try:
        with _opener(url).open(request, timeout=timeout) as answer:
            got = _body(answer, MAX_BYTES + 1, deadline)
            kind = (answer.headers.get("Content-Type") or "").strip().lower()
            answer_headers = answer.headers
    except urllib.error.HTTPError as e:
        try:
            raw = _body(e, 1024 * 1024, deadline)
        except (OSError, http.client.HTTPException):
            raw = b""
        _code, words, meta = _error_in(raw, key) or (None, "", {})
        raise _Refused(e.code, words, meta, e.headers) from None
    except VoiceError:
        raise
    except urllib.error.URLError:
        # Raised while connecting or sending: nothing was spoken yet.
        raise VoiceError(UNREACHABLE, "not_running") from None
    except (OSError, ValueError, http.client.HTTPException):
        # The request had left: the answer was late or cut off.
        raise VoiceError(CUT_OFF if sent else UNREACHABLE, "not_running", sent=sent) from None
    if len(got) > MAX_BYTES:
        raise VoiceError(TOO_MUCH, "refused", sent=sent)
    if "json" in kind:
        inside = _error_in(got, key)
        if inside:
            raise _Refused(inside[0] or 500, inside[1], inside[2], answer_headers, inside=True)
    return got, kind


# ---- the live list ---------------------------------------------------------------------------------

def forget() -> None:
    """Drop the kept list."""
    with _list_lock:
        _list_held.clear()


def _held(base: str) -> tuple[float, dict | None] | None:
    """What was last read, while it still counts."""
    with _list_lock:
        held = _list_held.get(base)
    if held and _clock() - held[0] < (CACHE_S if held[1] is not None else FAILED_S):
        return held
    return None


def _kept() -> dict | None:
    """The list as last read, or None when there is none to go by."""
    held = _held(base_url())
    return held[1] if held else None


def _known_gone(model_id: str) -> bool:
    kept = _kept()
    return kept is not None and model_id not in kept


def live() -> dict[str, dict]:
    """OpenRouter's entries for the models this app offers, {id: entry}:
    one it no longer lists, or whose last day is over, is not there. Kept six
    hours (a failure a minute). No key is sent. VoiceError when OpenRouter
    can't be reached."""
    base = base_url()
    held = _held(base)
    if held is None:
        with _fetch_lock:
            held = _held(base)       # read by another thread meanwhile
            if held is None:
                held = (_clock(), _fetch())
                with _list_lock:
                    _list_held[base] = held
    if held[1] is None:
        raise VoiceError(UNREACHABLE, "not_running")
    return held[1]


def _fetch() -> dict | None:
    try:
        raw, _kind = _call("GET", "/models", query={"output_modalities": "speech"})
        data = json.loads(raw.decode("utf-8", "replace"))
    except (VoiceError, _Refused, ValueError):
        return None
    entries = data.get("data") if isinstance(data, dict) else None
    if not isinstance(entries, list) or not entries:
        return None
    return {e["id"]: e for e in entries
            if isinstance(e, dict) and isinstance(e.get("id"), str) and e["id"] in BY_ID and not _expired(e)}


def _today() -> date:
    return datetime.now(timezone.utc).date()


def _expired(entry: dict) -> bool:
    try:
        return date.fromisoformat(str(entry.get("expiration_date") or "")[:10]) < _today()
    except ValueError:
        return False


# A one-minute voice-over in English: 150 words, about 900 characters.
MINUTE_CHARS = 900
CHARS_A_TOKEN = 4
AUDIO_TOKENS_S = 25              # Google: 25 audio tokens a second


def price(model: Model, entry: dict) -> dict:
    """About what a one-minute voice-over costs (_cost)."""
    return _cost(model, entry, MINUTE_CHARS, 60.0)


def spent(model_id: str, characters: int, seconds: float) -> dict:
    """About what speech just made cost, as price() says it, at the prices
    as last read (no request)."""
    model, entry = BY_ID.get(model_id), (_kept() or {}).get(model_id)
    return _cost(model, entry, characters, seconds) if model and entry else {"kind": "unknown", "cents": None}


def _cost(model: Model, entry: dict, characters: int, seconds: float) -> dict:
    """About what `characters` spoken in `seconds` cost, from OpenRouter's
    listed price: {"kind": "free" | "under_cent" | "cents" | "unknown", "cents"}.
    Unknown whenever the price is missing or not in the shape this model is
    billed by: a wrong guess would be worse than none."""
    unknown = {"kind": "unknown", "cents": None}
    listed = entry.get("pricing")
    if not isinstance(listed, dict):
        return unknown
    amounts: dict[str, float] = {}
    for field, value in listed.items():
        if value is None:
            continue
        try:
            amounts[field] = float(value)
        except (TypeError, ValueError):
            return unknown
        if not math.isfinite(amounts[field]) or amounts[field] < 0:
            return unknown
    if "prompt" not in amounts or "completion" not in amounts:
        return unknown
    if any(v for field, v in amounts.items() if field not in ("prompt", "completion")):
        return unknown
    if not amounts["prompt"] and not amounts["completion"]:
        return {"kind": "free", "cents": 0}
    if model.billing == "audio_tokens":
        if not amounts["completion"]:
            return unknown
        usd = (amounts["completion"] * AUDIO_TOKENS_S * seconds
               + amounts["prompt"] * characters / CHARS_A_TOKEN)
    elif amounts["completion"]:
        return unknown
    else:
        usd = amounts["prompt"] * characters
    cents = usd * 100
    return {"kind": "under_cent", "cents": None} if cents < 1 else {"kind": "cents", "cents": round(cents)}


def models(settings: dict) -> dict:
    """What Settings' picker shows. When OpenRouter can't be reached only
    the chosen model is named, with no price, and `message` says why."""
    chosen = chosen_id(settings)
    message = ""
    entries: dict | None
    try:
        entries = live()
    except VoiceError as e:
        entries, message = None, e.plain
    out = []
    for model in BY_ID.values():
        if (model.id != chosen) if entries is None else (model.id not in entries):
            continue
        out.append({"id": model.id, "name": model.name,
                    "price": price(model, entries[model.id]) if entries is not None else None, "free": model.free,
                    "languages": list(model.languages), "licence_note": model.licence_note,
                    "commercial_ok": model.commercial_ok})
    if entries is not None and chosen not in entries:
        message = GONE.format(name=short_name(chosen))
    return {"models": out, "model": chosen, "default": DEFAULT, "message": message}


# ---- voices ------------------------------------------------------------------------------------------

def voice_parts(model_id: str, voice: str) -> tuple[str, str, str]:
    """(name, place, style) of a voice, from its id and our own table."""
    if model_id == MICROSOFT:
        place = re.fullmatch(r"[a-z]{2,3}-([A-Z]{2})-([A-Za-z]+)(?::.*)?", voice)
        if place:
            return place.group(2), place.group(1), ""
    style = GEMINI_STYLES.get(voice, "") if model_id.startswith("google/") else ""
    return voice[:1].upper() + voice[1:80], "", style


def voice_name(native: str) -> str:
    return voice_parts(*parts(native))[0]


def _speaks(model: Model, voice: str, language: str) -> bool:
    """Whether the voice is one for `language` (only Microsoft's voices each
    belong to one)."""
    return model.id != MICROSOFT or voice.split("-", 1)[0].lower() == language


def language_problem(native: str | None, language: str) -> str:
    """Why a model ("<model>") or a voice of it ("<model>|<voice>") can't
    speak `language` ("" when it can). No request."""
    from multilingual.languages import english_name

    model_id, voice = parts(native)
    model = BY_ID.get(model_id)
    if model is None:
        return GONE.format(name=short_name(model_id))
    if language not in model.languages:
        return NO_LANGUAGE.format(name=model.name, language=english_name(language))
    if voice and not _speaks(model, voice, language):
        return VOICE_NO_LANGUAGE.format(language=english_name(language))
    return ""


def _usable(model_id: str, language: str) -> Model:
    """The model, or VoiceError when it is not ours or does not speak the
    language."""
    model = BY_ID.get(model_id)
    if model is None:
        raise _gone(model_id)
    why = language_problem(model_id, language)
    if why:
        raise VoiceError(why, "no_voice")
    return model


def _listed(model: Model, entry: dict, language: str) -> list[str]:
    found = [v for v in entry.get("supported_voices") or () if isinstance(v, str) and _VOICE.fullmatch(v)
             and _speaks(model, v, language)]
    if model.id == MICROSOFT:
        place = MICROSOFT_PLACES.get(language, "")
        found.sort(key=lambda v: not v.startswith(place + "-"))
    return found


def voices(settings: dict, language: str) -> list[dict]:
    """The chosen model's voices for `language`, from the live list."""
    model_id = chosen_id(settings)
    model = _usable(model_id, language)
    entry = live().get(model_id)
    if entry is None:
        raise _gone(model_id)
    out = []
    for voice in _listed(model, entry, language):
        name, place, style = voice_parts(model_id, voice)
        out.append({"id": f"{ID}:{model_id}|{voice}", "voice": voice, "name": name, "country": place,
                    "quality": style, "language": language, "engine": ID, "ready": True,
                    "commercial_ok": model.commercial_ok})
    return out


def default_voice(settings: dict, language: str) -> str:
    """'<model>|<voice>' that speaks when the person picked none: the
    model's usual voice, or the first one listed when OpenRouter no longer
    lists that. Works without the list too."""
    model_id = chosen_id(settings)
    model = _usable(model_id, language)
    usual = f"{MICROSOFT_PLACES[language]}-Harper:MAI-Voice-2.1" if model_id == MICROSOFT else model.default_voice
    try:
        entries = live()
    except VoiceError:
        return f"{model_id}|{usual}"
    if model_id not in entries:
        raise _gone(model_id)
    listed = _listed(model, entries[model_id], language)
    return f"{model_id}|{usual if usual in listed or not listed else listed[0]}"


def check_voice(native: str, language: str) -> None:
    """VoiceError when a voice can't be used, as far as is known without a
    request: not our model, not its language, not a voice name, or gone from
    the list as last read."""
    model_id, voice = parts(native)
    if _known_gone(model_id):
        raise _gone(model_id)
    model = _usable(model_id, language)
    why = language_problem(native, language)
    if why:
        raise VoiceError(why, "no_voice")
    listed = ((_kept() or {}).get(model_id) or {}).get("supported_voices")
    if not _VOICE.fullmatch(voice) or (listed and voice not in listed):
        raise VoiceError(VOICE_GONE.format(name=model.name), "no_voice")


# ---- speaking ------------------------------------------------------------------------------------------

def clamp_speed(model: Model, speed: float) -> float:
    """The speed a model really speaks at."""
    if not model.speed:
        return 1.0
    return max(model.speed[0], min(model.speed[1], float(speed or 1.0)))


# Characters spoken in a second, on the low side so the length of the sound
# is not underestimated. These four languages put more speech in a character.
_DENSE = ("zh", "ja", "ko", "th")


def part_limit(model: Model, language: str, speed: float, timed: bool) -> int:
    """The most characters of one request: the model's own limit, and what
    fits in 80% of the longest sound it can send (a longer one would be cut
    off, and paid for)."""
    rate = (3.5 if language in _DENSE else 10.0) * clamp_speed(model, speed)
    longest = [model.max_seconds] if model.max_seconds else []
    if timed:
        longest.append(TIMED_MAX_BYTES / model.bytes_per_second)
    return max(1, min([model.part_chars, *(int(rate * 0.8 * s) for s in longest)]))


def _retry_after(headers) -> float | None:
    """Seconds the answer asks to wait, None when it does not say."""
    value = str((headers.get("Retry-After") if headers else "") or "").strip()
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        pass
    try:
        when = parsedate_to_datetime(value)
        return max(0.0, (when - datetime.now(when.tzinfo or timezone.utc)).total_seconds())
    except (TypeError, ValueError):
        return None


def _daily(e: _Refused) -> bool:
    """Whether a 429 is the free models' daily limit."""
    if re.search(r"per[ -]day|daily", e.message, re.I):
        return True
    try:
        left = float(e.headers.get("X-RateLimit-Remaining"))
        reset = float(e.headers.get("X-RateLimit-Reset")) / 1000.0
    except (AttributeError, TypeError, ValueError):
        return False
    return left <= 0 and reset - time.time() > 3600


def _wait_to_ask_again(e: _Refused, model: Model) -> float | None:
    """How long to wait before the one second try, None for no second try.
    Only where nothing can have been spoken."""
    if e.inside:
        return None
    after = _retry_after(e.headers)
    if e.status in (429, 503):
        if model.free:
            return None          # each try counts towards the free allowance
        after = 2.0 if after is None else after
    elif not (e.status == 402 and e.meta.get("limit_source") == "openrouter_in_flight_budget"):
        return None
    return after if after is not None and after <= AGAIN_WITHIN_S else None


def _plain(e: _Refused, model: Model, sent: int) -> VoiceError:
    """OpenRouter's error as the sentence the person reads."""
    words, source = e.message.lower(), str(e.meta.get("limit_source") or "")
    # Refused before a voice's maker took it: nothing can have been billed.
    billed = sent if e.inside or e.status in (408, 500, 502, 504, 524, 529) else 0

    def said(text: str, code: str) -> VoiceError:
        return VoiceError(text, code, sent=billed)

    if e.status == 401:
        return said(BAD_KEY, "bad_key")
    if e.status == 402:
        if source == "openrouter_in_flight_budget":
            return said(IN_FLIGHT, "limited")
        if source == "openrouter_key_limit":
            return said(KEY_LIMIT, "no_credits")
        if model.free and not source:
            return said(FREE_NOT_NOW, "limited")
        return said(NO_CREDITS, "no_credits")
    if e.status == 403:
        if source:
            return said(KEY_LIMIT, "no_credits")
        if e.meta.get("error_type") in ("content_policy_violation", "refusal") or e.meta.get("reasons"):
            return said(TEXT_REFUSED, "refused")
        if re.search(r"\b(region|country|countries)\b", words):
            return said(NOT_HERE, "not_allowed")
        return said(NOT_ALLOWED, "not_allowed")
    if e.status == 404:
        if "privacy" in words or "data policy" in words:
            return said(PRIVACY, "not_allowed")
        return said(GONE.format(name=model.name), "model_gone")
    if e.status == 429 and model.free and _daily(e):
        return said(FREE_USED_UP, "limited")
    if e.status in (429, 503, 529):
        return said(LIMITED, "limited")
    if e.status == 408 or e.status >= 500:
        return said(DOWN.format(name=model.name), "refused")
    return said(f"OpenRouter refused the request: {e.message.rstrip('.') or f'error {e.status}'}.", "refused")


def _free_turn() -> None:
    """Free requests start at least FREE_GAP_S apart, so a dub waits a
    little instead of running into the limit of 20 a minute."""
    with _free_lock:
        wait = _free_next[0] - _clock()
        if wait > 0:
            _sleep(wait)
        _free_next[0] = max(_clock(), _free_next[0]) + FREE_GAP_S


# How OpenRouter says that no host does what a request asks for ("No endpoints
# found that support ..."). A model that is gone or blocked by the person's
# privacy settings is worded without it, and is not asked for again.
_NO_TIMES = re.compile(r"timestamp|granularit|requested parameter|endpoints found that", re.I)


def _ask(key: str, model: Model, body: dict) -> tuple[bytes, str, bool]:
    """One piece of text spoken: (answer, content type, whether character
    times were asked for). At most one second try, only where nothing can
    have been spoken."""
    sent = len(body["input"])
    tried = False
    while True:
        if model.free:
            _free_turn()
        try:
            got, kind = _call("POST", "/audio/speech", key=key, body=body, timeout=SPEECH_TIMEOUT_S, sent=sent)
            _refused_key[0] = ""
            return got, kind, "timestamp_granularities" in body
        except _Refused as e:
            if e.status == 401:
                _refused_key[0] = _key_mark(key)
            if tried:
                raise _plain(e, model, sent) from None
            tried = True
            if e.status == 404 and not e.inside and "timestamp_granularities" in body and _NO_TIMES.search(e.message):
                # No host serves it with times right now: plain sound then.
                body = {k: v for k, v in body.items() if k != "timestamp_granularities"}
                continue
            wait = _wait_to_ask_again(e, model)
            if wait is None:
                raise _plain(e, model, sent) from None
            _sleep(wait)


def _sound(data: bytes, kind: str, model: Model) -> bytes:
    """The sound file in an answer: raw pcm gets its WAV header, anything
    else is as it came (wav.save_answers refuses what is no sound). Only
    what is said to be pcm, or said to be nothing, is taken as raw: another
    file read as samples is loud noise."""
    from voice import wav

    head = kind.split(";")[0].strip()
    if not data or head.startswith("text/") or "json" in head:
        raise VoiceError(NO_SPEECH, "refused")
    if model.ask != "pcm" or head not in ("", "audio/pcm") or wav.says_its_format(data):
        return data
    rate = re.search(r"rate=(\d{4,6})\b", kind)
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(int(rate.group(1)) if rate else HEYGEN_RATE)
        w.writeframes(data[: len(data) - len(data) % 2])
    return out.getvalue()


def _times(value, text: str) -> tuple[list[str], list[float], list[float]] | None:
    """Character times, only when they spell exactly the text sent."""
    if not isinstance(value, list) or not value:
        return None
    chars: list[str] = []
    starts: list[float] = []
    ends: list[float] = []
    for entry in value:
        if not isinstance(entry, dict) or not isinstance(entry.get("text"), str):
            return None
        try:
            start, end = float(entry.get("start")), float(entry.get("end"))
        except (TypeError, ValueError):
            return None
        if not (math.isfinite(start) and math.isfinite(end)):
            return None
        chars.append(entry["text"])
        starts.append(start)
        ends.append(end)
    spelled = "".join(chars)
    if spelled != text:
        if spelled != text.rstrip():
            return None
        # The space a part was cut at may come back without a time.
        chars.append(text[len(spelled):])
        starts.append(ends[-1])
        ends.append(ends[-1])
    return chars, starts, ends


def _possible(times: tuple, seconds: float) -> bool:
    """Whether character times can be those of a sound this long. All equal,
    negative or in milliseconds, they would put every caption at its start
    or its end: Whisper times the line then."""
    first, last = min(times[1]), max(times[2])
    return first > -0.1 and last < seconds + 0.5 and last - first > 0.01


def _request_key(body: dict) -> str:
    return hashlib.sha256(json.dumps([base_url(), body], sort_keys=True).encode()).hexdigest()


def _keep(finished: list[tuple[str, Path, tuple | None]]) -> None:
    """The parts of a long text spoken before one failed, for the next try."""
    now = _clock()
    with _kept_lock:
        for request, path, times in finished:
            try:
                _kept_parts[request] = (now, path.read_bytes(), times)
            except OSError:
                pass             # it is asked for again then
        total = sum(len(part[1]) for part in _kept_parts.values())
        for request, (when, sound, _times_) in list(_kept_parts.items()):
            if now - when > KEEP_S or total > KEEP_BYTES:
                total -= len(sound)
                del _kept_parts[request]


def _take(request: str) -> tuple[bytes, tuple | None] | None:
    """A kept part, given out once: speaking the same text again after it
    worked makes a new take."""
    with _kept_lock:
        part = _kept_parts.pop(request, None)
    return part[1:] if part and _clock() - part[0] <= KEEP_S else None


def _read(answer: bytes, kind: str, text: str, model: Model) -> tuple[bytes, tuple | None]:
    """(sound file, character times or None) of one answer."""
    if "json" not in kind:
        return _sound(answer, kind, model), None
    try:
        data = json.loads(answer.decode("utf-8", "replace"))
        sound = base64.b64decode(str(data["audio"]), validate=False)
    except (ValueError, KeyError, TypeError, binascii.Error):
        # (A download address is never asked for, and never fetched.)
        raise VoiceError(NO_SPEECH, "refused") from None
    return _sound(sound, str(data.get("media_type") or "").lower(), model), _times(data.get("characters"), text)


def speak(data_dir, text: str, language: str, native: str, out: Path, *, speed: float = 1.0,
          timed: bool = False, count: dict | None = None) -> tuple[int, dict | None]:
    """Speak `text` with "<model>|<voice>" into `out` (16-bit PCM WAV).
    Returns (sample rate, alignment): {"characters", "starts", "ends"} of the
    text when `timed` and the model gives them, else None. A VoiceError
    carries `sent`: the characters that may have been billed, those of the
    parts already spoken included. `count` is given the same as "sent" when
    it worked (less than the text when parts of a failed try were used), and
    "requests", how many were made for it."""
    from core.paths import discard
    from voice import wav
    from voice.engines.elevenlabs import parts_of

    key = load_key(data_dir)
    if not key:
        raise VoiceError(NO_KEY_FIRST, "no_key")
    check_voice(native, language)
    model_id, voice = parts(native)
    model = BY_ID[model_id]
    pace = clamp_speed(model, speed)
    timed = bool(timed and model.times)
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    done = requests = 0
    offset = 0.0
    aligned = timed
    chars: list[str] = []
    starts: list[float] = []
    ends: list[float] = []
    made: list[Path] = []
    finished: list[tuple[str, Path, tuple | None]] = []
    try:
        for n, piece in enumerate(parts_of(text, part_limit(model, language, pace, timed))):
            body: dict = {"model": model.id, "input": piece, "voice": voice, "response_format": model.ask}
            if model.speed and abs(pace - 1.0) > 1e-6:
                body["speed"] = round(pace, 3)
            if model.option:
                provider, field = model.option
                body["provider"] = {"options": {provider: {field: model.language_code(language)}}}
            if timed:
                body["timestamp_granularities"] = ["character"]
            request = _request_key(body)
            part = out.with_name(f"{out.name}.{n}.part.wav")
            made.append(part)
            kept = _take(request)
            if kept:
                part.write_bytes(kept[0])
                times, seconds = kept[1], wav.info(part)[1]
            else:
                try:
                    answer, kind, timed = _ask(key, model, body)
                except VoiceError as e:
                    e.sent += done
                    _keep(finished)
                    raise
                done += len(piece)
                requests += 1
                try:
                    sound, times = _read(answer, kind, piece, model)
                    rate, seconds = wav.save_answers([sound], part)
                except (VoiceError, wav.NotAudio):
                    _keep(finished)
                    raise VoiceError(NO_SPEECH, "refused", sent=done) from None
                if times is not None and not _possible(times, seconds):
                    times = None
                if times is not None:
                    # The times count from the speech, not from the silence an
                    # mp3 can start with.
                    late = wav.unstated_delay(sound) / rate
                    times = (times[0], [t + late for t in times[1]], [t + late for t in times[2]])
            finished.append((request, part, times))
            if times is None:
                aligned = False
            elif aligned:
                chars += times[0]
                starts += [offset + t for t in times[1]]
                ends += [offset + t for t in times[2]]
            offset += seconds
        whole = made[0]
        if len(made) > 1:
            whole = out.with_name(f"{out.name}.whole.part.wav")
            pieces = [p.read_bytes() for p in made]
            made.append(whole)
            try:
                wav.save_answers(pieces, whole)
            except wav.NotAudio:
                raise VoiceError(NO_SPEECH, "refused", sent=done) from None
        if wav.is_silent(whole):
            raise VoiceError(NO_SPEECH, "refused", sent=done)
        rate, _seconds = wav.info(whole)
        whole.replace(out)
        if count is not None:
            count.update(sent=done, requests=requests)
    finally:
        for path in made:
            discard(path)
    return rate, ({"characters": chars, "starts": starts, "ends": ends} if aligned and chars else None)
