"""Stand-ins for the voices the voice layer can use (editor suite step V1,
and the voice-over tool): a fake Voicebox, a fake OpenAI-style speech server
(VoiceStudio) and a fake ElevenLabs, each on a free loopback port for one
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
