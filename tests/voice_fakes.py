"""Stand-ins for the voices the voice layer can use (editor suite step V1,
and the voice-over tool): a fake Voicebox, a fake OpenAI-style speech server
(VoiceStudio), a fake ElevenLabs and a fake OpenRouter, each on a free loopback port for one
test (or a fixed one: scripts/voice_standins.py). Standard library only.
Nothing here is a real service, and no real key is ever used.

Every request is recorded (method, path, headers, JSON body), so a test can
say exactly what the engine asked for, and that it asked for nothing else.
"""

from __future__ import annotations

import io
import json
import socket
import threading
import wave
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs


def wav_bytes(seconds: float = 0.25, rate: int = 24000, channels: int = 1, fill: bytes = b"\x00\x10") -> bytes:
    """A PCM WAV of one repeated sample; the default is loud enough to be
    sound (b"\x00\x00" is silence)."""
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(fill * int(rate * seconds) * channels)
    return out.getvalue()


def closed_port() -> int:
    """A loopback port nothing is listening on right now."""
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Fake:
    """A local HTTP server answering from `routes`:
    {(method, path): (status, content type, bytes) or a function(body) -> that}."""

    def __init__(self, routes: dict, port: int = 0):
        self.routes = dict(routes)
        self.requests: list[dict] = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def _serve(self):
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b""
                try:
                    body = json.loads(raw.decode("utf-8")) if raw else None
                except ValueError:
                    body = raw
                path, _q, query = self.path.partition("?")
                fake.requests.append({"method": self.command, "path": path,
                                      "headers": {k.lower(): v for k, v in self.headers.items()}, "body": body,
                                      "query": parse_qs(query)})
                answer = fake.routes.get((self.command, path))
                if answer is None:
                    # A route with a part that changes ("/v1/text-to-speech/*/with-timestamps").
                    answer = next((v for (m, pattern), v in fake.routes.items() if m == self.command
                                   and "*" in pattern and _matches(pattern, path)), None)
                if callable(answer):
                    answer = answer(body, fake.requests[-1]) if getattr(answer, "wants_request", False) \
                        else answer(body)
                if answer is None:
                    answer = (404, "application/json", b'{"detail":"Not Found"}')
                status, kind, data = answer[:3]
                extra = answer[3] if len(answer) > 3 else {}
                self.send_response(status)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                for k, v in extra.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            do_GET = do_POST = do_PUT = do_DELETE = _serve

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.server.daemon_threads = True
        self.port = self.server.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def seen(self) -> list[tuple[str, str]]:
        return [(r["method"], r["path"]) for r in self.requests]

    def bodies(self, path: str) -> list:
        return [r["body"] for r in self.requests if r["path"] == path]

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=5)


def _matches(pattern: str, path: str) -> bool:
    head, _star, tail = pattern.partition("*")
    return path.startswith(head) and path.endswith(tail) and len(path) > len(head) + len(tail) \
        and "/" not in path[len(head):len(path) - len(tail)]


def _json(data, status: int = 200):
    return (status, "application/json", json.dumps(data).encode("utf-8"))


PROFILES = [
    {"id": "p-heart", "name": "Heart", "description": None, "language": "en", "voice_type": "preset",
     "preset_engine": "kokoro", "preset_voice_id": "af_heart", "default_engine": "kokoro",
     "created_at": "2026-11-01T00:00:00", "updated_at": "2026-11-01T00:00:00"},
    {"id": "p-dora", "name": "Dora", "description": None, "language": "es", "voice_type": "preset",
     "preset_engine": "kokoro", "preset_voice_id": "ef_dora", "default_engine": "kokoro",
     "created_at": "2026-11-01T00:00:00", "updated_at": "2026-11-01T00:00:00"},
    {"id": "p-me", "name": "My own voice", "description": None, "language": "en", "voice_type": "cloned",
     "preset_engine": None, "preset_voice_id": None, "default_engine": "chatterbox",
     "created_at": "2026-11-01T00:00:00", "updated_at": "2026-11-01T00:00:00"},
    {"id": "p-tada", "name": "Tada voice", "description": None, "language": "en", "voice_type": "cloned",
     "preset_engine": None, "preset_voice_id": None, "default_engine": "tada",
     "created_at": "2026-11-01T00:00:00", "updated_at": "2026-11-01T00:00:00"},
]
MODELS = {"models": [
    {"model_name": "kokoro", "display_name": "Kokoro", "downloaded": True},
    {"model_name": "chatterbox-tts", "display_name": "Chatterbox", "downloaded": False},
    {"model_name": "tada-1b", "display_name": "TADA", "downloaded": True},
]}


@contextmanager
def voicebox(changes: dict | None = None, port: int = 0):
    """A fake Voicebox (v0.5.0's four routes). `changes` replaces routes."""
    routes = {
        ("GET", "/"): _json({"message": "voicebox API", "version": "0.5.0"}),
        ("GET", "/profiles"): _json(PROFILES),
        ("GET", "/models/status"): _json(MODELS),
        ("POST", "/generate/stream"): (200, "audio/wav", wav_bytes()),
    }
    routes.update(changes or {})
    fake = Fake(routes, port=port)
    try:
        yield fake
    finally:
        fake.close()


@contextmanager
def openai_server(changes: dict | None = None, port: int = 0):
    """A fake OpenAI-style speech server with VoiceStudio's voice list."""
    routes = {
        ("POST", "/v1/audio/speech"): (200, "audio/wav", wav_bytes()),
        ("GET", "/v1/audio/voices"): _json({"voices": [
            {"voice_id": "alloy", "id": "alloy", "name": "Alloy", "type": "openai_alias"},
            {"voice_id": "v-1", "id": "v-1", "name": "Narrator", "type": "profile", "language": "en"},
            {"voice_id": "v-2", "id": "v-2", "name": "Narradora", "type": "profile", "language": "es"},
        ], "engines": []}),
    }
    routes.update(changes or {})
    fake = Fake(routes, port=port)
    try:
        yield fake
    finally:
        fake.close()


json_answer = _json


# ---- ElevenLabs ---------------------------------------------------------------------------------

# The only key the stand-in takes. Made up: never a real one.
EL_KEY = "test-key-not-real-000"
EL_VOICES = [
    {"voice_id": "v-rachel", "name": "Rachel", "category": "premade", "labels": {"accent": "american"},
     "verified_languages": [{"language": "en"}, {"language": "es"}]},
    {"voice_id": "v-adam", "name": "Adam", "category": "premade", "labels": {"accent": "british"},
     "verified_languages": [{"language": "en"}]},
    {"voice_id": "v-any", "name": "Any Language", "category": "cloned", "labels": {}},
]
EL_MODELS = [
    {"model_id": "eleven_multilingual_v2", "name": "Eleven Multilingual v2", "can_do_text_to_speech": True,
     "languages": [{"language_id": "en", "name": "English"}]},
    {"model_id": "eleven_flash_v2_5", "name": "Eleven Flash v2.5", "can_do_text_to_speech": True, "languages": []},
    {"model_id": "eleven_english_sts_v2", "name": "Speech to speech", "can_do_text_to_speech": False},
]
SECONDS_PER_CHAR = 0.06


def _el_error(status: int, code: str, message: str):
    return _json({"detail": {"type": "error", "code": code, "message": message, "status": code}}, status)


def _el_key_problem(request: dict):
    """The answer for a key the stand-in does not take, by its value:
    bad-key-... 401, anything else unknown 401 too."""
    key = request["headers"].get("xi-api-key", "")
    if not key:
        return _el_error(401, "missing_api_key", "No API key.")
    if key == EL_KEY or key.startswith(("no-credits-", "busy-", "forbidden-", "scoped-", "unusual-")):
        return None
    return _el_error(401, "invalid_api_key", f"Invalid API key {key}")   # it echoes the key: never shown


def el_speech(text: str, rate: int = 24000) -> tuple[bytes, dict]:
    """PCM of a tone, SECONDS_PER_CHAR a character, and its alignment."""
    import math

    count = int(len(text) * SECONDS_PER_CHAR * rate)
    pcm = b"".join(int(8000 * math.sin(2 * math.pi * 220 * n / rate)).to_bytes(2, "little", signed=True)
                   for n in range(count))
    starts = [round(n * SECONDS_PER_CHAR, 3) for n in range(len(text))]
    ends = [round((n + 1) * SECONDS_PER_CHAR, 3) for n in range(len(text))]
    return pcm, {"characters": list(text), "character_start_times_seconds": starts,
                 "character_end_times_seconds": ends}


@contextmanager
def elevenlabs(changes: dict | None = None, port: int = 0):
    """A fake ElevenLabs: its voice list (paged by 2), its models and speech
    with timestamps. Keys: EL_KEY works; "no-credits-..." lists voices but
    can't speak (402); "busy-..." can't speak (429 system_busy);
    "forbidden-..." is refused (403); "scoped-..." can speak but not read the
    voice list (401 missing_permissions); "unusual-..." lists voices but its
    speech is blocked (401 detected_unusual_activity); anything else is
    refused (401)."""
    import base64

    def voices(_body, request):
        problem = _el_key_problem(request)
        if problem:
            return problem
        if request["headers"].get("xi-api-key", "").startswith("scoped-"):
            return _el_error(401, "missing_permissions", "The API key is missing the permission voices_read.")
        query = request.get("query", {})
        start = int(query.get("next_page_token", ["0"])[0] or 0)
        size = min(2, int(query.get("page_size", ["100"])[0] or 100))
        page = EL_VOICES[start:start + size]
        more = start + size < len(EL_VOICES)
        return _json({"voices": page, "has_more": more, "next_page_token": str(start + size) if more else None})

    def models(_body, request):
        return _el_key_problem(request) or _json(EL_MODELS)

    def speech(body, request):
        problem = _el_key_problem(request)
        if problem:
            return problem
        key = request["headers"].get("xi-api-key", "")
        if key.startswith("no-credits-"):
            return _el_error(402, "insufficient_credits", "You have 0 credits.")
        if key.startswith("busy-"):
            return _el_error(429, "system_busy", "Busy.")
        if key.startswith("forbidden-"):
            return _el_error(403, "voice_access_denied", "No.")
        if key.startswith("unusual-"):
            return _el_error(401, "detected_unusual_activity", "Unusual activity detected. Free Tier usage disabled.")
        voice = request["path"].split("/")[3]
        if voice not in {v["voice_id"] for v in EL_VOICES}:
            return _el_error(404, "voice_not_found", "Voice not found.")
        text = str((body or {}).get("text") or "")
        pcm, alignment = el_speech(text)
        return _json({"audio_base64": base64.b64encode(pcm).decode(), "alignment": alignment,
                      "normalized_alignment": alignment})

    for fn in (voices, models, speech):
        fn.wants_request = True
    routes = {
        ("GET", "/v2/voices"): voices,
        ("GET", "/v1/models"): models,
        ("POST", "/v1/text-to-speech/*/with-timestamps"): speech,
    }
    routes.update(changes or {})
    fake = Fake(routes, port=port)
    try:
        yield fake
    finally:
        fake.close()


# ---- OpenRouter ----------------------------------------------------------------------------------

# The only key the stand-in gives out or takes as it is. Made up: never a real one.
OR_KEY = "test-openrouter-key-not-real-000"
OR_LISTS = Path(__file__).resolve().parent / "fakes" / "openrouter_speech.json"
OR_RATES = {"wav": 24000, "pcm": 44100, "mp3": 24000}
# Keys that start like this get the answer OpenRouter documents for it:
# (status, message, metadata, headers).
OR_ERRORS = {
    "no-credits-": (402, "Insufficient credits.", {}, {}),
    "key-limit-": (402, "Key limit exceeded.", {"limit_source": "openrouter_key_limit"}, {}),
    "in-flight-": (402, "Earlier requests are still settling.", {"limit_source": "openrouter_in_flight_budget"},
                   {"Retry-After": "1"}),
    "budget-": (403, "Budget reached.", {"limit_source": "openrouter_workspace_budget"}, {}),
    "refusal-": (403, "The provider refused.", {"error_type": "content_policy_violation"}, {}),
    "region-": (403, "This model is not available in your region.", {}, {}),
    "forbidden-": (403, "No access.", {}, {}),
    "gone-": (404, "No endpoints found for this model.", {}, {}),
    "privacy-": (404, "No endpoints found matching your data policy.", {}, {}),
    "refused-": (400, "Something in the request was wrong.", {}, {}),
    "too-big-": (413, "Input too large.", {}, {}),
    "daily-": (429, "Rate limit exceeded: free-models-per-day.", {}, {}),
    "busy-": (429, "Rate limited.", {}, {"Retry-After": "1"}),
    "unavailable-": (503, "No provider is available.", {}, {"Retry-After": "1"}),
    "down-": (500, "Internal error.", {}, {}),
    "bad-gateway-": (502, "Provider error.", {}, {}),
    "overloaded-": (529, "Provider overloaded.", {}, {}),
}


def or_error(status: int, message: str, meta: dict | None = None, headers: dict | None = None, code: int | None = None):
    """OpenRouter's error shape."""
    return (status, "application/json", json.dumps({"error": {"code": code or status, "message": message,
                                                              "metadata": meta or {}}}).encode("utf-8"),
            headers or {})


def or_tone(text: str, rate: int) -> tuple[bytes, list[dict]]:
    """PCM of a tone, SECONDS_PER_CHAR a character, and OpenRouter's
    character times for it."""
    from array import array

    step = max(1, rate // 440)
    count = int(len(text) * SECONDS_PER_CHAR * rate)
    pcm = array("h", [8000 if (n // step) % 2 else -8000 for n in range(step * 2)]) * (count // (step * 2) + 1)
    return pcm[:count].tobytes(), [{"text": c, "start": round(n * SECONDS_PER_CHAR, 3),
                                    "end": round((n + 1) * SECONDS_PER_CHAR, 3)} for n, c in enumerate(text)]


def _pcm_wav(pcm: bytes, rate: int) -> bytes:
    out = io.BytesIO()
    with wave.open(out, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return out.getvalue()


def mp3_bytes(pcm: bytes, rate: int, gapless: bool = True) -> bytes:
    """An mp3 FFmpeg makes of `pcm`; `gapless` False leaves out the header
    that tells a player how much silence the encoder put first."""
    import subprocess
    import tempfile

    from core.binaries import ffmpeg

    # A file, not a pipe: FFmpeg goes back to fill that header in at the end.
    with tempfile.TemporaryDirectory() as folder:
        out = Path(folder) / "speech.mp3"
        subprocess.run([ffmpeg(), "-v", "error", "-f", "s16le", "-ar", str(rate), "-ac", "1", "-i", "pipe:0",
                        "-b:a", "128k", "-write_xing", "1" if gapless else "0", str(out)],
                       input=pcm, capture_output=True, timeout=120, check=True)
        return out.read_bytes()


@contextmanager
def openrouter(changes: dict | None = None, port: int = 0, speaker=None):
    """A fake OpenRouter: its speech model list (the real one's entries for
    the models the app offers, and one it does not), the key check, signing
    in, and speech. A request is held to what OpenRouter publishes for the
    model (voices, response_format, speed, timestamps), so a wrong one is
    refused as the real service documents it.

    `speaker(text, voice, rate) -> (16-bit mono PCM, character times or
    None)` makes the speech; a tone without one. Keys: OR_KEY works, one
    starting like OR_ERRORS' names gets that error for speech, anything else
    is a 401."""
    import base64
    from urllib.parse import urlsplit

    lists = json.loads(OR_LISTS.read_text(encoding="utf-8"))
    entries = {m["id"]: m for m in lists["data"]}

    def key_of(request) -> str:
        return request["headers"].get("authorization", "").removeprefix("Bearer ")

    def known(key: str) -> bool:
        return key == OR_KEY or key.startswith(tuple(OR_ERRORS))

    def key_check(_body, request):
        if not known(key_of(request)):
            return or_error(401, f"No auth credentials found for {key_of(request)}")    # it echoes the key
        return _json({"data": {"label": "stand-in", "usage": 0, "limit": None}})

    def models(_body, request):
        if request["query"].get("output_modalities") == ["speech"]:
            return _json({"data": lists["data"]})
        return _json({"data": []})

    def text_models(_body, request):
        if not known(key_of(request)):
            return or_error(401, "No auth credentials found")
        return _json({"data": [{"id": "google/gemma-4-26b-a4b-it", "name": "Google: Gemma 4 26B",
                                "context_length": 131072, "architecture": {"output_modalities": ["text"]},
                                "supported_parameters": ["response_format", "structured_outputs", "tools"],
                                "pricing": {"prompt": "0.00000004", "completion": "0.00000022"}}]})

    def sign_in(_body, request):
        back = (request["query"].get("callback_url") or [""])[0]
        if urlsplit(back).hostname not in ("localhost", "127.0.0.1"):
            return or_error(400, "callback_url is not on this PC")
        return (302, "text/plain", b"", {"Location": f"{back}?code=stand-in-code"})

    def exchange(body, _request):
        if (body or {}).get("code") != "stand-in-code":
            return or_error(403, "Invalid code")
        return _json({"key": OR_KEY})

    def speech(body, request):
        key = key_of(request)
        if not known(key):
            return or_error(401, f"No auth credentials found for {key}")
        for start, (status, message, meta, headers) in OR_ERRORS.items():
            if key.startswith(start):
                return or_error(status, message, meta, headers)
        body = body if isinstance(body, dict) else {}
        entry = entries.get(body.get("model"))
        if entry is None:
            return or_error(404, "No endpoints found for this model.")
        rules = lists["parameters"][entry["id"]]
        shape = body.get("response_format", "pcm")
        timed = body.get("timestamp_granularities")
        text = body.get("input")
        if timed and "timestamp_granularities" not in rules:
            return or_error(404, "No endpoints found that support the requested timestamp granularities.")
        if shape not in rules["response_format"]["values"]:
            return or_error(400, f"response_format {shape} is not supported.")
        if body.get("voice") not in entry["supported_voices"]:
            return or_error(400, "Unknown voice.")
        if "speed" in body and not ("speed" in rules and rules["speed"]["min"] <= body["speed"] <= rules["speed"]["max"]):
            return or_error(400, "speed is not supported.")
        if not isinstance(text, str) or not text.strip() or len(text) > 5000:
            return or_error(400, "input is empty or too long.")
        rate = OR_RATES[shape]
        pcm, times = (speaker or (lambda t, _v, r: or_tone(t, r)))(text, body["voice"], rate)
        sound = {"pcm": lambda: pcm, "wav": lambda: _pcm_wav(pcm, rate), "mp3": lambda: mp3_bytes(pcm, rate)}[shape]()
        kind = {"pcm": "audio/pcm", "wav": "audio/wav", "mp3": "audio/mpeg"}[shape]
        if timed:
            if len(sound) > 10 * 1024 * 1024:
                return or_error(400, "Timed audio is over 10 MiB.")
            return _json({"audio": base64.b64encode(sound).decode(), "media_type": kind,
                          **({"characters": times} if times else {})})
        return (200, kind, sound)

    for fn in (key_check, models, text_models, sign_in, exchange, speech):
        fn.wants_request = True
    routes = {
        ("GET", "/api/v1/key"): key_check,
        ("GET", "/api/v1/models"): models,
        ("GET", "/api/v1/models/user"): text_models,
        ("GET", "/auth"): sign_in,
        ("POST", "/api/v1/auth/keys"): exchange,
        ("POST", "/api/v1/audio/speech"): speech,
    }
    routes.update(changes or {})
    fake = Fake(routes, port=port)
    fake.entries = entries           # a test may change a price or drop a model
    fake.lists = lists
    try:
        yield fake
    finally:
        fake.close()


def use_openrouter(monkeypatch, base: str) -> None:
    """Point the app's OpenRouter at a stand-in for one test (the app reads
    CLIPS_STUDIO_OPENROUTER_URL once, when it starts)."""
    from dataclasses import replace

    from llm.providers import catalog
    from llm.providers import openrouter as provider
    from voice.engines import openrouter as engine

    spec = replace(provider.SPEC, base_url=f"{base}/api/v1", oauth={**provider.SPEC.oauth, "auth_url": f"{base}/auth"})
    monkeypatch.setattr(provider, "SPEC", spec)
    monkeypatch.setitem(catalog.PROVIDERS, "openrouter", spec)
    monkeypatch.setattr(engine, "_sleep", lambda s: None)
    monkeypatch.setattr(engine, "_free_next", [0.0])
    engine.forget()
