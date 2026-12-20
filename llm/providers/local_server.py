"""Settings > Advanced settings > Local server (LM Studio and others), #363.

An OpenAI-compatible server the person already runs on this PC or their
home network: LM Studio, Jan, llama.cpp's llama-server, KoboldCpp, or
Ollama's own /v1. Clips Kitty installs, downloads and starts nothing: it only
connects to what is already there.

It is used exactly like a cloud provider (the chat_completions adapter,
CloudBackend's shape), with three differences:

- the address is checked here before every request: only loopback and
  private-network addresses, and the request goes to the IP that passed the
  check (never the typed text), so a name can't move it somewhere else;
- http.send's local path: no proxy, no redirects, a size cap, no retries when
  nothing answers, and sentences about a local server, not the internet;
- an answer that isn't the JSON asked for, four times in a row, stops the job
  with a plain sentence instead of keeping neutral clips;
- a prompt the server cut short to fit its context length is an error, not an
  answer (chat_completions._check_room).

The choice is `llm.backend = "local_server/<model>"`, written by the
section's switch only. The rest (address, model, the last Test per model,
the backend that was in use before) is one small JSON file in the data
folder: an installed build never receives new settings.yaml keys. The
optional key is in the app's credential store (llm/providers/keys.py).
"""

from __future__ import annotations

import copy
import ipaddress
import json
import os
import re
import socket
import threading
import time
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urlsplit

from llm.base import ChatTurn, LLMBackend
from llm.providers import keys
from llm.providers.adapters import chat_completions
from llm.providers.base import LLMError, ModelInfo, ProviderSpec
from llm.spec import LOCAL_SERVER

FILE = "local_server.json"
DEFAULT_ADDRESS = "http://127.0.0.1:1234"
MAX_MODELS = 500
# A model id goes into the `model:` line of settings.yaml unquoted.
# Not ending in ":", which YAML reads as a key: the app could not start.
MODEL_ID = re.compile(r"[A-Za-z0-9._:/@+-]{0,199}[A-Za-z0-9._/@+-]\Z")
# Four unreadable JSON answers in a row (two window batches with their retry).
NO_JSON_LIMIT = 4
# The server is gone, not answering in time, failing, or refusing the key: no
# later question would go better. Not an answer that only can't be used.
OUT_KINDS = ("not_configured", "invalid_key", "provider_down", "network")

DEFAULTS: dict = {"address": DEFAULT_ADDRESS, "model": "", "previous_backend": "", "tested": {}}

PRIVACY = "Runs on your own computer or network. Nothing is sent to Clips Kitty or a cloud service."

# ---- the sentences people see (the UI translates them by their English) ----

NOT_SET_UP = "Enter your local server's address and pick a model first."
NOT_ALLOWED = ("Only a server on this computer or your home network can be used here. For cloud AI, use "
               "the AI card above.")
NAME_NOT_FOUND = ("Your local server's computer wasn't found on your network. Check that it is on and that its "
                  "name in Settings > Advanced settings is right, or use its IP address instead.")
NOT_HTTP = "Use an address that starts with http://, like http://127.0.0.1:1234."
BAD_ADDRESS = ("That doesn't look like a server address. Enter the one your server app shows, like "
               "http://127.0.0.1:1234.")
OWN_PORT = "That address is Clips Kitty itself. Enter the address your server app shows."
BAD_MODEL_NAME = "This model name can't be used. Rename it in your local server, or pick another."
PICK_MODEL = "Pick a model first."
REACHABLE = "Your local server is answering at {where}."
MODELS_FOUND = "Found {n} models."
MODEL_FOUND = "Found 1 model."
NO_MODELS = "Your server is running but lists no models. Load or download a model in your server app first."
# The server does list models, but every name is one MODEL_ID refuses.
BAD_NAMES = ("Your server is running, but Clips Kitty can't use its model names. Rename the model in your "
             "server app with only letters, numbers, dots, dashes and underscores. For llama-server, "
             "start it with --alias and a short name.")
SOME_BAD_NAMES = ("Some of your server's models are not in this list: their names have spaces or other "
                  "characters Clips Kitty can't use.")
MODEL_GONE = "Your server doesn't list {model} any more. Pick a model from the list."
JSON_OK = "Clip picking will work with {model}."
NO_JSON = ("{model} didn't answer in the way Clips Kitty needs, so it can't pick clips. Try a bigger or "
           "newer model.")
TOOLS_OK = "AI Chat can use {model}."
NO_TOOLS = ("AI Chat can't use {model}. Clip picking can still use it. For AI Chat, pick a model your "
            "server app marks for tool use.")
ALL_OK = 'Everything works. Turn on "Use for clip picking and AI Chat" to use it.'
ALL_OK_IN_USE = "Everything works. Clip picking and AI Chat use this model."
TOOLS_SHORT = "AI Chat needs a longer context length too."
JSON_ONLY = "Works for clip picking, not for AI Chat."

# The same sentences as a job and AI Chat say them, but said inside the Local
# server section itself: there "in Settings > Advanced settings" points at the
# place the person already is.
KEY_NEEDED_HERE = ('Your local server needs a key and none is saved. Tick "This server needs a key" above and '
                   "enter it.")
MODEL_NOT_FOUND_HERE = "Your local server doesn't have this model. Pick a model from the list above."
NOT_OPENAI_HERE = ("Something answered there, but not like an OpenAI-compatible server. Check the address and "
                   "port above.")
NAME_NOT_FOUND_HERE = ("Your local server's computer wasn't found on your network. Check that it is on and that "
                       "the name in the address above is right, or use its IP address instead.")


def found(n: int) -> str:
    """How many models the server lists, said the way people say it."""
    return MODEL_FOUND if n == 1 else MODELS_FOUND.format(n=n)


def said_here(message: str) -> str:
    """A sentence for the Local server section: one that sends people to
    Settings > Advanced settings says "above" instead."""
    from llm.providers import http

    return {
        http.KEY_NEEDED: KEY_NEEDED_HERE,
        http.MODEL_NOT_FOUND: MODEL_NOT_FOUND_HERE,
        http.NOT_OPENAI: NOT_OPENAI_HERE,
        NAME_NOT_FOUND: NAME_NOT_FOUND_HERE,
    }.get(message, message)

SPEC = ProviderSpec(
    id=LOCAL_SERVER,
    label="Local server",
    adapter="chat_completions",
    base_url="",
    key_label="Server key",
    key_url="",
    pricing_url="",
    privacy=PRIVACY,
    local=True,
    timeout=600,
    tier=1,
)

# Ports that are Clips Kitty's own on this PC (the engine, the remote-render
# gateway, the page's own server in development): a loopback address on one of
# them is refused, so the key and the transcript never go to the app's own API
# by a mistyped port. Filled in when the engine starts (main.py) and by
# server/local_server_api.py. The editor's port is not here: it is a new
# random one at every start, known to the app window alone.
OWN_PORTS: set[int] = set()

_lock = threading.Lock()


class NotAllowed(ValueError):
    """The address can't be used; str(e) is the sentence to show, and `kind`
    the LLMError kind it is for a job."""

    kind = "not_configured"


class NameNotFound(NotAllowed):
    """A .local name no computer on the network answers to now."""

    kind = "network"


# ---- the address rule --------------------------------------------------------


@dataclass(frozen=True)
class Target:
    ip: str              # the checked IP the request goes to
    port: int
    path: str            # "/v1" unless the person typed one
    host_header: str     # "" for an IP; "<name>:<port>" for a .local name
    where: str           # how the person wrote it, host:port, for sentences

    @property
    def base(self) -> str:
        host = f"[{self.ip}]" if ":" in self.ip else self.ip
        return f"http://{host}:{self.port}{self.path}"

    @property
    def loopback(self) -> bool:
        return ipaddress.ip_address(self.ip).is_loopback


_V4_ALLOWED = [ipaddress.ip_network(n) for n in ("127.0.0.0/8", "10.0.0.0/8", "172.16.0.0/12",
                                                  "192.168.0.0/16")]


def _allowed_ip(ip: ipaddress._BaseAddress) -> bool:
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            ip = ip.ipv4_mapped
        else:
            return ip == ipaddress.IPv6Address("::1")
    return any(ip in net for net in _V4_ALLOWED)


def _resolve(name: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(name, port, type=socket.SOCK_STREAM)
    # In Windows' own order: the address most likely to answer comes first.
    return list(dict.fromkeys(str(info[4][0]).split("%")[0] for info in infos))


# Replaced in tests: no test looks a name up for real.
resolver = _resolve


def _read_address(address: str) -> tuple[str, int, str]:
    """(host, port, path) as typed, or NotAllowed. Nothing is looked up: the
    host is an allowed IP ("localhost" is 127.0.0.1) or a *.local name."""
    text = (address or "").strip()
    if not text:
        raise NotAllowed(NOT_SET_UP)
    if "\\" in text or any(ord(c) < 33 or ord(c) == 127 for c in text):
        raise NotAllowed(BAD_ADDRESS)
    if "://" not in text:
        text = "http://" + text
    try:
        parts = urlsplit(text)
        port = parts.port
    except ValueError:  # a port that isn't one, a broken [IPv6]
        raise NotAllowed(BAD_ADDRESS) from None
    if "@" in parts.netloc or parts.username is not None or parts.password is not None:
        raise NotAllowed(NOT_ALLOWED)
    raw_host = parts.hostname or ""
    if "%" in raw_host or "%" in parts.netloc:
        raise NotAllowed(NOT_ALLOWED)  # IPv6 zone ids
    host = raw_host.lower()
    if host.endswith("."):
        host = host[:-1]
    if not host:
        raise NotAllowed(BAD_ADDRESS)
    port = 80 if port is None else port
    if not 1 <= port <= 65535:
        raise NotAllowed(BAD_ADDRESS)
    if host != "localhost" and not _is_local_name(host):
        try:
            ip = ipaddress.ip_address(host)
        except ValueError:
            raise NotAllowed(NOT_ALLOWED) from None
        if not _allowed_ip(ip):
            raise NotAllowed(NOT_ALLOWED)
    # Last, so https://openrouter.ai is told where cloud AI goes, not to use http.
    if parts.scheme.lower() != "http":
        raise NotAllowed(NOT_HTTP)
    return host, port, parts.path.rstrip("/") or "/v1"


def _is_local_name(host: str) -> bool:
    return host.endswith(".local") and len(host) > len(".local")


def _plain_ip(host: str) -> str:
    """`host` ("localhost" or an IP) as the one IP a request goes to."""
    ip = ipaddress.ip_address("127.0.0.1" if host == "localhost" else host)
    return str(getattr(ip, "ipv4_mapped", None) or ip)


def server_id(address: str) -> tuple[str, int] | None:
    """Which server an address means (host and port), without looking a name
    up; None when it can't be used. The saved key and the Test results belong
    to one server."""
    try:
        host, port, _path = _read_address(address)
    except NotAllowed:
        return None
    return (host if _is_local_name(host) else _plain_ip(host)), port


def on_this_pc(address: str) -> bool | None:
    """Whether the address is this PC, for the section's privacy line; None
    when it can't be used. Nothing is looked up: the section must not wait for
    a computer that is off."""
    server = server_id(address)
    if server is None:
        return None
    return not _is_local_name(server[0]) and ipaddress.ip_address(server[0]).is_loopback


def server_base(address: str) -> Target:
    """Where `address` points, checked, or NotAllowed with the sentence.

    Accepts "127.0.0.1:1234", "http://localhost:1234", "http://[::1]:8080/v1",
    "http://192.168.1.20:1234", "http://studio-pc.local:1234". Refuses https,
    a user name, anything that isn't a plain IP, "localhost" or a *.local
    name, and any address outside loopback and the private ranges.
    """
    host, port, path = _read_address(address)
    where = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
    host_header = ""
    if _is_local_name(host):
        try:
            found = resolver(host, port)
        except (OSError, UnicodeError):
            found = []
        if not found:
            raise NameNotFound(NAME_NOT_FOUND)
        # Windows also answers a PC's name with its fe80:: and public IPv6
        # addresses. Only an allowed one is ever used: the request goes to
        # that IP, never to the name.
        ips = []
        for value in found:
            try:
                ip = ipaddress.ip_address(value)
            except ValueError:
                continue
            if _allowed_ip(ip):
                ips.append(ip)
        if not ips:
            raise NotAllowed(NOT_ALLOWED)
        ip_text = _plain_ip(str(ips[0]))
        host_header = f"{host}:{port}"
    else:
        ip_text = _plain_ip(host)  # "localhost" is never looked up
    target = Target(ip=ip_text, port=port, path=path, host_header=host_header, where=where)
    if target.loopback and port in OWN_PORTS:
        raise NotAllowed(OWN_PORT)
    return target


def spec_for(target: Target) -> ProviderSpec:
    """The provider spec for one request: the checked IP in the address, the
    typed name only in the Host header."""
    header = {"Host": target.host_header} if target.host_header else {}
    return replace(SPEC, base_url=target.base, extra_headers=lambda: dict(header))


# ---- the store -----------------------------------------------------------


def _path(data_dir) -> Path:
    return Path(data_dir) / FILE


def _clean(value) -> dict:
    out = copy.deepcopy(DEFAULTS)
    if not isinstance(value, dict):
        return out
    if isinstance(value.get("address"), str):
        out["address"] = value["address"].strip()[:300]
    model = value.get("model")
    if isinstance(model, str) and (not model or MODEL_ID.match(model)):
        out["model"] = model
    prev = value.get("previous_backend")
    if isinstance(prev, str) and len(prev) <= 300 and "\n" not in prev:
        out["previous_backend"] = prev.strip()
    tested = value.get("tested")
    if isinstance(tested, dict):
        for name, result in list(tested.items())[:MAX_MODELS]:
            if isinstance(name, str) and MODEL_ID.match(name) and isinstance(result, dict):
                tools = result.get("tools")
                out["tested"][name] = {"json": result.get("json") is True,
                                       "tools": tools if isinstance(tools, bool) else None,
                                       "short": result.get("short") is True,
                                       "at": float(result.get("at") or 0)}
    return out


def _read(data_dir) -> dict | None:
    """What is saved, or None when there is no file or it can't be read."""
    if data_dir is None:
        return None
    try:
        value = json.loads(_path(data_dir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return _clean(value) if isinstance(value, dict) and isinstance(value.get("address"), str) else None


def load(data_dir) -> dict:
    return _read(data_dir) or copy.deepcopy(DEFAULTS)


def save(data_dir, value: dict) -> dict:
    merged = _clean(value)
    path = _path(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    part.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(part, path)
    return merged


def update(data_dir, **changes) -> dict:
    with _lock:
        current = load(data_dir)
        for key, value in changes.items():
            if value is not None and key in current:
                current[key] = value
        return save(data_dir, current)


def record_test(data_dir, address: str, model: str, json_ok: bool, tools: bool | None, short: bool = False) -> dict:
    """`address` is the one that was tested: when the person has moved to
    another server since, the result says nothing about it and is not kept.
    `short`: the model's context length was too short, which the person can
    change, so it is not the same as "this model can't"."""
    with _lock:
        current = load(data_dir)
        if server_id(current["address"]) != server_id(address):
            return current
        current["tested"][model] = {"json": json_ok, "tools": tools, "short": short, "at": time.time()}
        return save(data_dir, current)


def tools_known(data_dir, model: str) -> bool | None:
    """What the last Test said about AI Chat for `model`: True, False, or
    None when it hasn't been tested."""
    result = load(data_dir)["tested"].get(model)
    return None if result is None else result.get("tools")


def context_short(data_dir, model: str) -> bool:
    """Whether the last Test found `model`'s context length too short."""
    return bool((load(data_dir)["tested"].get(model) or {}).get("short"))


def valid_model(model: str) -> bool:
    return bool(MODEL_ID.match(model or ""))


def target_for(data_dir) -> Target:
    """Where the section's address points: the default until one is saved."""
    return server_base(load(data_dir)["address"])


def target_in_use(data_dir) -> Target:
    """Where a job or AI Chat goes. A lost or unreadable settings file is
    refused: the default address would be a server nobody chose."""
    saved = _read(data_dir)
    if saved is None:
        raise NotAllowed(NOT_SET_UP)
    return server_base(saved["address"])


def reachable(target: Target, seconds: float = 2.0) -> bool:
    """Whether something accepts a connection at the checked address."""
    try:
        with socket.create_connection((target.ip, target.port), timeout=seconds):
            return True
    except OSError:
        return False


# ---- the backend -------------------------------------------------------------


_JSON_TYPES = {"array": list, "object": dict, "string": str}


def _readable_json(text: str, schema: dict | None = None) -> bool:
    """Whether the answer holds JSON the caller can use: with a `schema`, an
    object with its required fields, and a list whose entries have theirs
    ({"foo": 1} is JSON, but no clip can be read from it). An empty list is a
    real answer: no clips."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        start, end = text.find("["), text.rfind("]")
        if start < 0 or end <= start:
            return False
    try:
        value = json.loads(text[start:end + 1])
    except ValueError:
        return False
    properties = (schema or {}).get("properties") or {}
    if not properties:
        return True
    if not isinstance(value, dict):
        return False
    for name in schema.get("required") or []:
        rule = properties.get(name) or {}
        expected = _JSON_TYPES.get(rule.get("type"), object)
        if name not in value or not isinstance(value[name], expected):
            return False
        if expected is list and value[name] and not any(_has_numbers(v, rule.get("items")) for v in value[name]):
            return False
    return True


def _has_numbers(entry, rule: dict | None) -> bool:
    """Whether one list entry has the numbers its rule requires (a clip's
    start, end, score). Its words may be missing: the callers manage without."""
    properties = (rule or {}).get("properties") or {}
    needed = [n for n in ("start", "end", "score") if n in properties]
    if not needed:
        return True
    if not isinstance(entry, dict):
        return False
    try:
        return all(float(entry[n]) == float(entry[n]) for n in needed)
    except (KeyError, TypeError, ValueError):
        return False


class LocalServerBackend(LLMBackend):
    supports_schema = True

    def __init__(self, model: str, data_dir):
        self.model = model
        self.data_dir = data_dir
        self._unreadable = 0
        self._count_lock = threading.Lock()

    def _keyed(self) -> tuple[ProviderSpec, str]:
        # The address is read and checked at the moment of the request, as a
        # cloud backend reads its key: a .local name is looked up again and
        # pinned to the IP that passed, every time.
        if not self.model or self.data_dir is None:
            raise LLMError("not_configured", NOT_SET_UP)
        try:
            target = target_in_use(self.data_dir)
        except NotAllowed as e:
            raise LLMError(e.kind, str(e)) from None
        return spec_for(target), keys.load_key(self.data_dir, LOCAL_SERVER)

    def generate(self, prompt: str, *, json_mode: bool = False, schema: dict | None = None) -> str:
        spec, key = self._keyed()
        text = chat_completions.generate(spec, key, self.model, prompt, json_mode=json_mode, schema=schema)
        if json_mode or schema:
            with self._count_lock:
                if _readable_json(text, schema):
                    self._unreadable = 0
                else:
                    self._unreadable += 1
                    if self._unreadable >= NO_JSON_LIMIT:
                        raise LLMError("bad_response", NO_JSON.format(model=self.model))
        return text

    def stops_job(self, error: Exception) -> bool:
        # Without this, a server closed after the moments were picked gave
        # finished clips titled with their first words, and nothing said why.
        return isinstance(error, LLMError) and error.kind in OUT_KINDS

    def chat(self, messages: list[dict], tools: list[dict]) -> ChatTurn:
        spec, key = self._keyed()
        return chat_completions.chat(spec, key, self.model, messages, tools)

    @property
    def name(self) -> str:
        return f"{LOCAL_SERVER}/{self.model}"

    def __repr__(self) -> str:
        return f"LocalServerBackend({self.name})"


# ---- listing and testing -------------------------------------------------------


def list_models(data_dir, target: Target | None = None) -> list[ModelInfo]:
    return listed_models(data_dir, target)[0]


def listed_models(data_dir, target: Target | None = None, key: str | None = None) -> tuple[list[ModelInfo], int]:
    """The models that can be used, and how many more the server lists under a
    name that can't (llama-server's can be the model file's whole path).
    `key`: the one saved for `target`, when the caller has read it already."""
    target = target or target_for(data_dir)
    key = keys.load_key(data_dir, LOCAL_SERVER) if key is None else key
    models = chat_completions.list_models(spec_for(target), key)
    usable = [m for m in models if valid_model(m.id)]
    return usable[:MAX_MODELS], len(models) - len(usable)


_TEST_SCHEMA = {
    "type": "object",
    "properties": {"clips": {"type": "array", "items": {
        "type": "object",
        "properties": {"start": {"type": "number"}, "end": {"type": "number"},
                       "score": {"type": "number"}, "title": {"type": "string"}},
        "required": ["start", "end", "score", "title"], "additionalProperties": False}}},
    "required": ["clips"],
    "additionalProperties": False,
}

_TEST_TOOL = [{"type": "function", "function": {
    "name": "say_ok", "description": "Say that everything is fine.",
    "parameters": {"type": "object", "properties": {}, "required": []}}}]


_TEST_LINES = 160
# The fewest tokens _test_prompt can come to, over 4,096 on purpose: its lines
# are about 35 tokens each (25 short everyday words, commas and a time), and
# no tokenizer gets one under 27. A server that counted fewer cut it.
_TEST_LEAST_TOKENS = _TEST_LINES * 27


def _test_prompt() -> str:
    """Longer than a 4,096-token context, the usual default, and well inside
    8,192, which is what a real chunk needs: a server loaded with a short
    context is found here rather than in the middle of a job. The first line
    is new each time, so no server can answer from what it kept."""
    lines = []
    for i in range(_TEST_LINES):
        minute, second = divmod(i * 7, 60)
        lines.append(f"[{minute:02d}:{second:02d}] and then we went back to the start of the map, "
                     f"which is where the whole thing really started to go wrong for us, honestly")
    return (f"Test {time.time_ns()}. You pick the best short clips from a stream transcript. Answer with JSON only, in the shape "
            '{"clips": [{"start": seconds, "end": seconds, "score": 0-100, "title": "..."}]}. '
            "Pick one clip.\n\nTranscript:\n" + "\n".join(lines))


_TEST_CHAT = [{"role": "system", "content": "You can call tools. When asked to call one, call it."},
              {"role": "user", "content": "Call say_ok."}]


def run_test(data_dir, model: str = "", *, in_use: str = "", chat: tuple | None = None) -> dict:
    """The Test button: reachable, models, clip picking (JSON), AI Chat
    (tools). Returns {ok, steps: [{id, ok, message}], summary}.

    `in_use` is the model the app uses from this server now, if any. `chat` is
    (messages, tools) of a real AI Chat turn, from the route: its tool list is
    most of what a short context has no room for."""
    settings = load(data_dir)
    model = (model or settings["model"]).strip()
    # Read once, with the address: one saved for another server while this
    # runs must not go to this one.
    key = keys.load_key(data_dir, LOCAL_SERVER)
    steps: list[dict] = []

    def done(summary: str) -> dict:
        ok = bool(steps) and all(s["ok"] for s in steps) and len(steps) == 4
        for step in steps:
            step["message"] = said_here(step["message"])
        return {"ok": ok, "steps": steps, "summary": said_here(summary)}

    try:
        target = server_base(settings["address"])
    except NotAllowed as e:
        steps.append({"id": "reachable", "ok": False, "message": str(e)})
        return done(str(e))
    chat_completions.forget_format(LOCAL_SERVER, model)
    from llm.providers import http

    if not reachable(target):
        message = http.NOT_RUNNING_AT.format(where=target.where)
        steps.append({"id": "reachable", "ok": False, "message": message})
        return done(message)
    try:
        listed, unusable = listed_models(data_dir, target, key)
    except LLMError as e:
        steps.append({"id": "reachable", "ok": False, "message": e.message})
        return done(e.message)
    steps.append({"id": "reachable", "ok": True, "message": REACHABLE.format(where=target.where)})

    if not listed:
        message = BAD_NAMES if unusable else NO_MODELS
        steps.append({"id": "models", "ok": False, "message": message})
        return done(message)
    if not model:
        steps.append({"id": "models", "ok": False, "message": PICK_MODEL})
        return done(PICK_MODEL)
    if not valid_model(model):
        steps.append({"id": "models", "ok": False, "message": BAD_MODEL_NAME})
        return done(BAD_MODEL_NAME)
    if model not in {m.id for m in listed}:
        message = MODEL_GONE.format(model=model)
        steps.append({"id": "models", "ok": False, "message": message})
        return done(message)
    steps.append({"id": "models", "ok": True, "message": found(len(listed))})

    spec, address = spec_for(target), settings["address"]
    json_ok = short = False
    try:
        answer = chat_completions.generate(spec, key, model, _test_prompt(), json_mode=True, schema=_TEST_SCHEMA,
                                           least_tokens=_TEST_LEAST_TOKENS)
        json_ok = _readable_json(answer, _TEST_SCHEMA)
        message = JSON_OK.format(model=model) if json_ok else NO_JSON.format(model=model)
    except LLMError as e:
        short = e.message == http.CONTEXT_TOO_SMALL
        message = NO_JSON.format(model=model) if e.kind == "rejected" else e.message
    steps.append({"id": "json", "ok": json_ok, "message": message})
    if not json_ok and not reachable(target, 1.0):
        record_test(data_dir, address, model, False, None)
        return done(message)
    if short:
        # AI Chat's tool list is longer still: asking would only say it can't
        # use tools, which is not what's wrong.
        steps.append({"id": "tools", "ok": False, "message": TOOLS_SHORT})
        record_test(data_dir, address, model, False, None, short=True)
        return done(message)

    tools_ok: bool | None = False
    chat_messages, tools = chat or (_TEST_CHAT, _TEST_TOOL)
    names = {t["function"]["name"] for t in tools}
    try:
        turn = chat_completions.chat(spec, key, model, chat_messages, tools)
        tools_ok = any(c.name in names for c in turn.tool_calls)
        tool_message = TOOLS_OK.format(model=model) if tools_ok else NO_TOOLS.format(model=model)
    except LLMError as e:
        if e.message == http.CONTEXT_TOO_SMALL:
            tools_ok, short, tool_message = None, True, e.message
        elif e.kind in ("rejected", "model_unavailable") or e.message == chat_completions.TOOLS_CUT:
            # The clip-picking prompt fitted, so nothing was cut here: the
            # server left the tool list out, as it does for a model that has
            # no place for one.
            tool_message = NO_TOOLS.format(model=model)
        else:
            tools_ok, tool_message = None, e.message
    steps.append({"id": "tools", "ok": bool(tools_ok), "message": tool_message})
    record_test(data_dir, address, model, json_ok, tools_ok, short=short)

    if json_ok and tools_ok:
        summary = ALL_OK_IN_USE if in_use == model else ALL_OK
    elif json_ok:
        summary = JSON_ONLY
    else:
        summary = steps[2]["message"]
    return done(summary)
