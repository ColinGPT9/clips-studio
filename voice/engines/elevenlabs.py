"""ElevenLabs, on the person's own key (bring your own key).

ElevenLabs is a paid speech service. Clips Kitty has no ElevenLabs account,
key or proxy: the person pastes their own key in Settings > Voice, it is kept
in the app's credential store (core/secrets: Windows DPAPI), and requests go
from this PC straight to ElevenLabs, which bills the person's account.

Only these routes are used:

    GET  /v2/voices                                  the voices on the account
    GET  /v1/models                                  the speech models (Settings' picker)
    POST /v1/text-to-speech/{voice}/with-timestamps  speak, with each character's time

Rules kept here:

- the key is read only in this module, sent only in the `xi-api-key` header,
  and only to https://api.elevenlabs.io (or, for tests and the stand-in, a
  loopback address in CLIPS_STUDIO_ELEVENLABS_URL; any other address there is
  ignored). It is never logged, printed, returned or put in an error;
- a redirect is refused (a server could otherwise send the key elsewhere);
- status() reads only whether a key is stored: GET /voice makes no network
  call. The key is checked with ElevenLabs when it is saved (check_key);
- the built-in voice never stands in for ElevenLabs (voice/__init__.py): a
  missing key, a refused key or an empty account says so.
"""

from __future__ import annotations

import base64
import binascii
import http.client
import json
import os
import re
import socket
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlencode

from voice.base import VoiceError

ID = "elevenlabs"
NAME = "ElevenLabs"
API = "https://api.elevenlabs.io"
ENV_URL = "CLIPS_STUDIO_ELEVENLABS_URL"
KEY_NAME = "voice_key_elevenlabs"
DEFAULT_MODEL = "eleven_multilingual_v2"
RATE = 24000                     # pcm_24000: raw 16-bit mono, allowed on every plan
SPEED_MIN, SPEED_MAX = 0.7, 1.2  # what ElevenLabs' voice_settings.speed takes
TIMEOUT_S = 60.0
MAX_BYTES = 64 * 1024 * 1024
# A request's text: the smallest per-request limit of their current models
# (eleven_v3, 5,000) less a margin. A longer text is spoken in parts.
PART_CHARS = 4800
VOICE_PAGES = 3                  # 300 voices, the editor's list cap
CACHE_S = 600.0

PAID = "ElevenLabs is a paid service. It uses your own ElevenLabs account and credits."
LICENCE_NOTE = ("Videos that earn money need a paid ElevenLabs plan. On the free plan you must credit "
                "ElevenLabs.")
NO_KEY = "Add your ElevenLabs key in Settings > Voice."
NO_KEY_FIRST = "Add your ElevenLabs key in Settings > Voice first."
BAD_KEY = "ElevenLabs did not accept your key. Check it in Settings > Voice."
UNUSUAL = ("ElevenLabs paused free use on your account because it saw unusual activity. Check your account on "
           "ElevenLabs, or pick another voice.")
PICK_VOICE = ("Pick an ElevenLabs voice in Settings > Voice first, so none of your own voices is used without "
              "you choosing it.")
NO_CREDITS = "Your ElevenLabs account is out of credits. Add credits on ElevenLabs, or pick another voice."
NOT_ALLOWED = "Your ElevenLabs plan or key can't use this voice or model."
LIMITED = "ElevenLabs is busy or your plan's limit was reached. Try again in a minute."
NO_VOICE = "That ElevenLabs voice is gone from your account. Pick another."
UNREACHABLE = "Could not reach ElevenLabs. Check your internet connection."
NEEDS_VOICES_READ = ("Your ElevenLabs key can't read your voices. On ElevenLabs, give the key the Voices "
                     "permission (read), then save it again.")
NEEDS_SPEECH = ("Your ElevenLabs key can't make speech. On ElevenLabs, give the key the Text to Speech "
                "permission, then try again.")

_sleep = time.sleep              # a test makes the retry wait instant
_cache_lock = threading.Lock()
_voices_cache: dict[tuple[str, str], tuple[float, list[dict]]] = {}


# ---- the key ------------------------------------------------------------------------------------

def load_key(data_dir) -> str:
    from core import secrets

    if data_dir is None:
        return ""
    payload = secrets.load(Path(data_dir), KEY_NAME) or {}
    return str(payload.get("api_key") or "").strip()


def has_key(data_dir) -> bool:
    from core import secrets

    return data_dir is not None and secrets.has(Path(data_dir), KEY_NAME)


def key_tail(data_dir) -> str:
    """The last four characters, for "Key ending ••••abcd". Nothing for a key
    too short for four characters to be safe to show."""
    key = load_key(data_dir)
    return key[-4:] if len(key) > 8 else ""


def save_key(data_dir, key: str) -> None:
    from core import secrets

    secrets.save(Path(data_dir), KEY_NAME, {"api_key": key.strip()})
    _forget()


def wipe_key(data_dir) -> bool:
    from core import secrets

    _forget()
    return secrets.wipe(Path(data_dir), KEY_NAME)


def _forget() -> None:
    with _cache_lock:
        _voices_cache.clear()


# ---- talking to ElevenLabs -------------------------------------------------------------------

def base_url() -> str:
    """https://api.elevenlabs.io, or the loopback stand-in a test names. An
    override that is not this PC's loopback address is ignored, so it can
    never send the key anywhere else."""
    given = (os.environ.get(ENV_URL) or "").strip()
    if given:
        from voice import net

        try:
            return net.local_base(given)
        except net.NotLocal:
            pass
    return API


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise VoiceError("ElevenLabs sent the request somewhere else, so it was stopped.", "refused")


def _opener(base: str) -> urllib.request.OpenerDirector:
    handlers: list = [urllib.request.UnknownHandler(), urllib.request.HTTPDefaultErrorHandler(), _NoRedirect(),
                      urllib.request.HTTPErrorProcessor()]
    if base.startswith("https://"):
        # The system's proxy is used for the real service, as a browser would.
        handlers += [urllib.request.ProxyHandler(), urllib.request.HTTPSHandler()]
    else:
        # The loopback stand-in: never through a proxy.
        handlers += [urllib.request.ProxyHandler({}), urllib.request.HTTPHandler()]
    opener = urllib.request.OpenerDirector()
    for handler in handlers:
        opener.add_handler(handler)
    return opener


def _detail(body: bytes, key: str = "") -> tuple[str, str]:
    """(code, message) from ElevenLabs' error body
    {"detail": {"type", "code", "message", "status"}}; ("", "") otherwise.
    The message is scrubbed of the key itself, of any long run of hex digits
    (ElevenLabs' older keys are 32 of them) and of anything else that looks
    like a secret, and cut to 200 characters."""
    try:
        data = json.loads(body.decode("utf-8", "replace"))
    except ValueError:
        return "", ""
    detail = data.get("detail") if isinstance(data, dict) else None
    if isinstance(detail, str):
        code, message = "", detail
    elif isinstance(detail, dict):
        code = " ".join(str(detail.get(k) or "") for k in ("code", "status", "type")).lower()
        message = str(detail.get("message") or "")
    else:
        return "", ""
    from core.scrub import redact_secrets

    if key:
        message = message.replace(key, "[redacted]")
    message = re.sub(r"(?i)\b(?:sk_)?[0-9a-f]{32,}\b", "[redacted]", message)
    return code, " ".join(redact_secrets(message).split())[:200]


def _refusal(status: int, code: str, message: str, path: str = "") -> VoiceError:
    """An HTTP error as the plain sentence the person reads. A key limited
    to some permissions (ElevenLabs' scoped keys) is told which one it
    lacks, not that it was refused."""
    if "quota" in code or "credits" in code or status == 402:
        return VoiceError(NO_CREDITS, "no_credits")
    if status in (401, 403) and "missing_permission" in code:
        if path.startswith("/v1/text-to-speech"):
            return VoiceError(NEEDS_SPEECH, "not_allowed")
        if path.startswith("/v2/voices"):
            return VoiceError(NEEDS_VOICES_READ, "not_allowed")
        return VoiceError(NOT_ALLOWED, "not_allowed")
    if status in (401, 403) and "unusual_activity" in code:
        # ElevenLabs' block on free-plan use it thinks is abuse: the key is
        # fine, so "did not accept your key" would send the person the wrong
        # way (review round 3).
        return VoiceError(UNUSUAL, "not_allowed")
    if status == 401:
        return VoiceError(BAD_KEY, "bad_key")
    if status == 403:
        return VoiceError(NOT_ALLOWED, "not_allowed")
    if status == 404 and "voice" in code:
        return VoiceError(NO_VOICE, "no_voice")
    if status == 429:
        return VoiceError(LIMITED, "limited")
    words = message.rstrip(".") if message else f"error {status}"
    return VoiceError(f"ElevenLabs refused the request: {words}.", "refused")


def _call(key: str, method: str, path: str, *, query: dict | None = None, body: dict | None = None,
          timeout: float = TIMEOUT_S, retry: bool = True):
    """One request to ElevenLabs with the person's key; the answer's JSON.
    VoiceError (plain words, never the key) for anything else. A 429 that
    says ElevenLabs is busy or a rate limit is asked once more after two
    seconds (nothing was spoken, so nothing was spent); a concurrency limit
    is not."""
    if not key:
        raise VoiceError(NO_KEY_FIRST, "no_key")
    base = base_url()
    url = base + path + (("?" + urlencode(query)) if query else "")
    headers = {"xi-api-key": key, "Accept": "application/json", "User-Agent": "ClipsKitty"}
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with _opener(base).open(req, timeout=timeout) as resp:
            got = resp.read(MAX_BYTES + 1)
    except urllib.error.HTTPError as e:
        try:
            raw = e.read(1024 * 1024)
        except OSError:
            raw = b""
        code, message = _detail(raw, key)
        if e.code == 429 and retry and ("system_busy" in code or "rate_limit" in code):
            _sleep(2.0)
            return _call(key, method, path, query=query, body=body, timeout=timeout, retry=False)
        raise _refusal(e.code, code, message, path) from None
    except VoiceError:
        raise
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as e:
        reason = getattr(e, "reason", e)
        if isinstance(reason, (TimeoutError, socket.timeout)) or isinstance(e, (TimeoutError, socket.timeout)):
            raise VoiceError("ElevenLabs took too long to answer. Try again.", "not_running") from None
        raise VoiceError(UNREACHABLE, "not_running") from None
    if len(got) > MAX_BYTES:
        raise VoiceError("ElevenLabs sent far more than was asked for, so it was stopped.", "refused")
    try:
        return json.loads(got.decode("utf-8", "replace"))
    except ValueError:
        raise VoiceError("ElevenLabs did not answer the way this version expects.", "refused") from None


def check_key(key: str) -> None:
    """Whether ElevenLabs takes `key` (one cheap read of the voice list,
    which speaks nothing and costs no credits). VoiceError when not."""
    key = (key or "").strip()
    if not key:
        raise VoiceError(NO_KEY_FIRST, "no_key")
    if len(key) > 300 or any(ord(c) < 33 or ord(c) == 127 for c in key):
        raise VoiceError(BAD_KEY, "bad_key")
    _call(key, "GET", "/v2/voices", query={"page_size": 1, "include_total_count": "false"})


# ---- what the layer asks -----------------------------------------------------------------------

def status(data_dir) -> dict:
    """{"ready", "code", "message"} from the stored key alone (no request)."""
    if has_key(data_dir):
        return {"ready": True, "code": "ok", "message": ""}
    return {"ready": False, "code": "no_key", "message": NO_KEY}


def _languages_of(voice: dict) -> set[str]:
    found = set()
    for entry in voice.get("verified_languages") or ():
        if isinstance(entry, dict) and isinstance(entry.get("language"), str):
            found.add(entry["language"].lower()[:3])
    return found


def _account_voices(data_dir, language: str | None) -> list[dict]:
    """ElevenLabs' own entries for the voices on the person's account, those
    it lists as checked in `language` first. Kept ten minutes, so a
    voice-over of many lines asks once."""
    key = load_key(data_dir)
    if not key:
        raise VoiceError(NO_KEY_FIRST, "no_key")
    held_key = (base_url(), key[-6:])
    now = time.monotonic()
    with _cache_lock:
        held = _voices_cache.get(held_key)
    if held and now - held[0] < CACHE_S:
        found = held[1]
    else:
        found, token = [], None
        for _page in range(VOICE_PAGES):
            query = {"page_size": 100, "include_total_count": "false"}
            if token:
                query["next_page_token"] = token
            data = _call(key, "GET", "/v2/voices", query=query)
            page = data.get("voices") if isinstance(data, dict) else None
            found += [v for v in page or () if isinstance(v, dict) and isinstance(v.get("voice_id"), str)
                      and v["voice_id"]]
            token = data.get("next_page_token") if isinstance(data, dict) else None
            if not (isinstance(data, dict) and data.get("has_more") and token):
                break
        with _cache_lock:
            _voices_cache[held_key] = (now, found)
    # Every voice speaks every language of the multilingual models, so a
    # voice ElevenLabs has not checked in `language` is still offered, after
    # the ones it has (fix round 2: an account whose voices list only
    # English would otherwise have no voice for a Spanish voice-over).
    def checked(v: dict) -> bool:
        spoken = _languages_of(v)
        return not language or not spoken or language in spoken

    return sorted(found, key=lambda v: not checked(v))


def voices(data_dir, language: str | None = None) -> list[dict]:
    """The voices on the person's account, those ElevenLabs lists as
    checked in `language` first (every voice is offered)."""
    out = []
    for v in _account_voices(data_dir, language):
        labels = v.get("labels") if isinstance(v.get("labels"), dict) else {}
        out.append({
            "id": f"{ID}:{v['voice_id']}",
            "voice": v["voice_id"],
            "name": str(v.get("name") or v["voice_id"])[:80],
            "country": str(labels.get("accent") or "")[:40],
            "quality": "",
            "language": language or "",
            "engine": ID,
            "ready": True,
            # Whether a video made with it may earn money depends on the
            # person's ElevenLabs plan (the engine's tooltip says so).
            "commercial_ok": None,
            # ElevenLabs' own ready-made voice ("premade"), or one of the
            # person's (cloned, designed, from the library).
            "category": str(v.get("category") or "")[:40],
        })
    return out


def default_voice(data_dir, language: str) -> str | None:
    """The voice used when the person picked none: one of ElevenLabs' own
    ready-made voices, never one of the person's cloned or designed voices
    (review round 3). VoiceError asking them to pick one when the account
    has no ready-made voice."""
    found = _account_voices(data_dir, language)
    if not found:
        return None
    for v in found:
        if str(v.get("category") or "").lower() == "premade":
            return v["voice_id"]
    raise VoiceError(PICK_VOICE, "no_voice")


def models(data_dir) -> list[dict]:
    """The models that speak, for the model picker in Settings."""
    data = _call(load_key(data_dir), "GET", "/v1/models")
    out = []
    for m in data if isinstance(data, list) else ():
        if not isinstance(m, dict) or not isinstance(m.get("model_id"), str):
            continue
        if m.get("can_do_text_to_speech") is False:
            continue
        out.append({"id": m["model_id"], "name": str(m.get("name") or m["model_id"])[:80],
                    "languages": [str(lang.get("language_id")) for lang in m.get("languages") or ()
                                  if isinstance(lang, dict) and lang.get("language_id")][:60]})
    return out


def clamp_speed(speed: float) -> float:
    return max(SPEED_MIN, min(SPEED_MAX, float(speed or 1.0)))


def stitches(model: str | None) -> bool:
    """Whether `model` takes previous_text / next_text (not Eleven v3)."""
    return not str(model or "").lower().startswith("eleven_v3")


_SENTENCE_END = re.compile(r"(?<=[.!?。！？])\s+")


def parts_of(text: str, limit: int) -> list[str]:
    """`text` in pieces of at most `limit` characters, cut at sentence ends
    (else at a space, else anywhere). Joined they are `text` again."""
    if len(text) <= limit:
        return [text]
    out, rest = [], text
    while len(rest) > limit:
        window = rest[:limit]
        cut = max((m.end() for m in _SENTENCE_END.finditer(window)), default=0)
        if cut <= 0:
            cut = window.rfind(" ") + 1
        if cut <= 0:
            cut = limit
        out.append(rest[:cut])
        rest = rest[cut:]
    if rest:
        out.append(rest)
    return out


def speak(data_dir, text: str, language: str, voice: str, out: Path, *, speed: float = 1.0,
          seed: int | None = None, previous_text: str | None = None, next_text: str | None = None,
          model: str | None = None) -> tuple[int, dict | None]:
    """Speak `text` with one of the person's ElevenLabs voices into `out`
    (16-bit mono WAV at 24 kHz). Returns (sample rate, alignment) where the
    alignment is {"characters", "starts", "ends"} for the text as sent (None
    when ElevenLabs sent none). `speed` is held to 0.7..1.2."""
    from voice import wav

    del language  # ElevenLabs reads the language from the text (multilingual models)
    key = load_key(data_dir)
    if not key:
        raise VoiceError(NO_KEY_FIRST, "no_key")
    if not voice or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", voice):
        raise VoiceError(NO_VOICE, "no_voice")
    if not model:
        from voice import settings as voice_settings

        model = voice_settings.load(data_dir).get("elevenlabs_model") or DEFAULT_MODEL
    pcm = bytearray()
    chars: list[str] = []
    starts: list[float] = []
    ends: list[float] = []
    aligned = True
    offset = 0.0
    pieces = parts_of(text, PART_CHARS)
    for n, piece in enumerate(pieces):
        body: dict = {"text": piece, "model_id": model}
        pace = clamp_speed(speed)
        if abs(pace - 1.0) > 1e-6:
            body["voice_settings"] = {"speed": round(pace, 3)}
        if seed is not None:
            body["seed"] = int(seed) % (2 ** 32)
        before = pieces[n - 1] if n > 0 else previous_text
        after = pieces[n + 1] if n + 1 < len(pieces) else next_text
        # Eleven v3 does not take the lines around (ElevenLabs' request
        # stitching is not offered on it): those fields are left out.
        if not stitches(model):
            before = after = None
        if before:
            body["previous_text"] = before[-1000:]
        if after:
            body["next_text"] = after[:1000]
        data = _call(key, "POST", f"/v1/text-to-speech/{voice}/with-timestamps",
                     query={"output_format": f"pcm_{RATE}"}, body=body, timeout=max(TIMEOUT_S, 120.0))
        try:
            audio = base64.b64decode(str((data or {}).get("audio_base64") or ""), validate=False)
        except (binascii.Error, ValueError):
            audio = b""
        audio = audio[: len(audio) - len(audio) % 2]
        if not audio:
            raise VoiceError("ElevenLabs sent no speech back.", "refused")
        alignment = (data or {}).get("alignment")
        got = _alignment(alignment)
        if got is None or "".join(got[0]) != piece:
            aligned = False
        elif aligned:
            chars += got[0]
            starts += [offset + t for t in got[1]]
            ends += [offset + t for t in got[2]]
        pcm += audio
        offset += len(audio) / 2 / RATE
    wav._write(Path(out), [bytes(pcm)], 1, 2, RATE)
    return RATE, ({"characters": chars, "starts": starts, "ends": ends} if aligned and chars else None)


def _alignment(value) -> tuple[list[str], list[float], list[float]] | None:
    if not isinstance(value, dict):
        return None
    chars = value.get("characters")
    starts = value.get("character_start_times_seconds")
    ends = value.get("character_end_times_seconds")
    if not (isinstance(chars, list) and isinstance(starts, list) and isinstance(ends, list)):
        return None
    if not (len(chars) == len(starts) == len(ends)) or not chars:
        return None
    try:
        return [str(c) for c in chars], [float(t) for t in starts], [float(t) for t in ends]
    except (TypeError, ValueError):
        return None
