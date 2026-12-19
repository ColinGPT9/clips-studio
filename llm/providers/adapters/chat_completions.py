"""OpenAI-compatible chat completions: OpenRouter, xAI, Meta, and any future
provider that speaks it (a new one is a ProviderSpec, not new code)."""

import json

from llm.base import ChatTurn, ToolCall
from llm.providers.base import LLMError, ModelInfo, ProviderSpec
from llm.providers.http import CONTEXT_TOO_SMALL, send

# How long an answer may run, as the Anthropic adapter has always said and
# Ollama's num_predict does locally. Without it a model stuck repeating itself
# runs to the provider's own limit: one OpenRouter request of a two-hour
# stream's scoring was still going after twenty minutes. Room enough for a
# reasoning model's thinking and the answer (gpt-oss used ~3,300 on a chunk).
GENERATE_MAX_TOKENS = 8192
# AI Chat's turns write whole HyperFrames compositions as tool arguments, and
# a reasoning model's thinking counts toward the same limit: 4,096 cut a
# tracked Three.js animation from GPT-6.3 Astra off every time, and the app
# then dropped the half-written page. A provider that refuses this much is
# asked again with the old limit.
CHAT_MAX_TOKENS = 32768
CHAT_FALLBACK_TOKENS = 4096

# The response format each (provider, model) turned out to accept. A model
# that refuses a strict schema is asked for plain JSON next time straight away,
# instead of failing the same way on every chunk of a long video.
_working_format: dict[tuple[str, str], int] = {}


def _formats(json_mode: bool, schema: dict | None) -> list[dict | None]:
    formats: list[dict | None] = []
    if schema:
        formats.append({"type": "json_schema",
                        "json_schema": {"name": "clips_kitty", "strict": True, "schema": schema}})
    if json_mode or schema:
        formats.append({"type": "json_object"})
    formats.append(None)
    return formats


def generate(spec: ProviderSpec, key: str, model: str, prompt: str, *,
             json_mode: bool = False, schema: dict | None = None, least_tokens: int = 0) -> str:
    """`least_tokens` (a local server only): the fewest tokens `prompt` can
    come to; 0 works it out from its length."""
    formats = _formats(json_mode, schema)
    start = _working_format.get((spec.id, model), 0) if len(formats) > 1 else 0
    last: LLMError | None = None
    for index in range(min(start, len(formats) - 1), len(formats)):
        body: dict = {"model": model, "max_tokens": GENERATE_MAX_TOKENS,
                      "messages": [{"role": "user", "content": prompt}]}
        if formats[index]:
            body["response_format"] = formats[index]
        try:
            data = _send_generate(spec, key, body)
        except LLMError as e:
            # Only a refusal of the format is worth another try with a looser
            # one. The prompt asks for the same JSON either way, and every
            # caller parses defensively.
            if formats[index] is None or e.kind not in ("rejected", "model_unavailable"):
                raise
            last = e
            continue
        if spec.local:
            _check_room(spec, data, least_tokens or _least_tokens(len(prompt), CHARS_PER_TOKEN),
                        json_wanted=len(formats) > 1, looser_left=index == 0 and bool(schema))
        if formats[index] and formats[index].get("type") == "json_schema" and index + 1 < len(formats) \
                and _choice(spec, data).get("finish_reason") == "length":
            # Held to the schema, the model ran to the output limit: stuck
            # where the schema and what it wanted to write disagree, writing
            # whitespace (measured: 28,000 spaces in one answer). A looser
            # format next, now and for this model from then on.
            last = LLMError("bad_response", f"The {spec.label} model ran out of room in the strict format.")
            _working_format[(spec.id, model)] = index + 1
            continue
        _working_format[(spec.id, model)] = index
        return _text(spec, data)
    raise last or LLMError("rejected", f"{spec.label} refused every way of asking for this answer.")


def _send_generate(spec: ProviderSpec, key: str, body: dict) -> dict:
    try:
        return send(spec, key, "POST", "/chat/completions", json_body=spec.body_extras(body))
    except LLMError as e:
        # A local server may cap the output limit below what is asked; asked
        # again with the old limit, as chat already does. Cloud: unchanged.
        if not (spec.local and _limit_refused(e)):
            raise
        return send(spec, key, "POST", "/chat/completions",
                    json_body=spec.body_extras({**body, "max_tokens": CHAT_FALLBACK_TOKENS}))


# ---- a local server's context length ------------------------------------------
#
# Ollama's /v1 (4,096 by default) doesn't refuse a prompt that is too long: it
# drops part of it and answers 200. Measured: an 8,478-token prompt became
# 2,051, the model never saw the tool list, and said so with confidence. The
# only sign is usage.prompt_tokens. English is 3 to 5 characters a token and
# other languages fewer, so a count below these can't be the whole prompt.
CHARS_PER_TOKEN = 6
# Looser with tools: some chat templates write the list more compactly.
CHARS_PER_TOKEN_TOOLS = 8
# A short prompt fits anywhere; only a long one is worth judging.
CHECKED_CHARS = 8000

TOOLS_CUT = ("The model didn't get everything Clips Kitty sent it, so it can't use AI Chat's tools. Press Test "
             "in Settings > Advanced settings to see why.")
RAN_ON = "The model kept writing without finishing its answer. Try again, or pick another model."


def _least_tokens(chars: int, per_token: int) -> int:
    return chars // per_token if chars >= CHECKED_CHARS else 0


def _usage(data: dict, name: str) -> int:
    usage = data.get("usage")
    value = usage.get(name) if isinstance(usage, dict) else 0
    return value if isinstance(value, int) else 0


def _prompt_cut(data: dict, least: int) -> bool:
    return 0 < _usage(data, "prompt_tokens") < least


def _check_room(spec: ProviderSpec, data: dict, least: int, json_wanted: bool = False,
                looser_left: bool = False) -> None:
    """Raise when a local model's context was too short: the prompt was cut,
    or the answer stopped before the limit it was given with nothing usable
    (no text, or half a JSON answer). `looser_left`: the strict format was
    used and a looser one is still to be tried, which is the fix for a model
    that ran on to the limit."""
    if _prompt_cut(data, least):
        raise LLMError("bad_response", CONTEXT_TOO_SMALL)
    choice = _choice(spec, data)
    message = choice.get("message") or {}
    if choice.get("finish_reason") != "length":
        return
    written = _usage(data, "completion_tokens")
    # Up to the output limit: more room for the prompt would not help. Less
    # than that: the context ran out.
    if written >= CHAT_FALLBACK_TOKENS or (looser_left and not written):
        if not looser_left and not _content(message.get("content")).strip():
            raise LLMError("bad_response", RAN_ON)
    elif not _content(message.get("content")).strip() or (json_wanted and written):
        raise LLMError("bad_response", CONTEXT_TOO_SMALL)


def forget_format(provider: str, model: str = "") -> None:
    """Ask a (provider, model) for the strictest format again next time: its
    server may have been swapped behind the same address."""
    for key in [k for k in _working_format if k[0] == provider and (not model or k[1] == model)]:
        _working_format.pop(key, None)


def chat(spec: ProviderSpec, key: str, model: str, messages: list[dict], tools: list[dict]) -> ChatTurn:
    body: dict = {"model": model, "max_tokens": CHAT_MAX_TOKENS, "messages": [_message(m) for m in messages]}
    if tools:
        body["tools"] = tools
    try:
        data = send(spec, key, "POST", "/chat/completions", json_body=spec.body_extras(body))
    except LLMError as e:
        if not _limit_refused(e):
            raise
        body = {**body, "max_tokens": CHAT_FALLBACK_TOKENS}
        data = send(spec, key, "POST", "/chat/completions", json_body=spec.body_extras(body))
    choice = _choice(spec, data)
    message = choice.get("message") or {}
    if spec.local:
        _check_room(spec, data, 0)
        if not message.get("tool_calls") and _prompt_cut(data, _least_tokens(
                len(json.dumps(body["messages"])) + len(json.dumps(tools or [])), CHARS_PER_TOKEN_TOOLS)):
            raise LLMError("bad_response", TOOLS_CUT)
    if choice.get("finish_reason") == "length" and message.get("tool_calls"):
        # A tool call cut off mid-way has half its arguments: running it would
        # fail with a message about the wrong thing ("Give exactly one of...").
        raise LLMError("bad_response", f"The {spec.label} model's answer ran out of room before it finished. "
                                       "Ask again, or pick a model that writes longer answers.")
    calls = []
    for call in message.get("tool_calls") or []:
        fn = call.get("function") or {}
        calls.append(ToolCall(
            id=str(call.get("id") or fn.get("name") or ""),
            name=str(fn.get("name") or ""),
            arguments=_arguments(fn.get("arguments")),
        ))
    return ChatTurn(text=_content(message.get("content")), tool_calls=calls)


def list_models(spec: ProviderSpec, key: str) -> list[ModelInfo]:
    data = send(spec, key, "GET", spec.models_path)
    entries = data.get("data") if isinstance(data.get("data"), list) else data.get("models") or []
    models = [m for m in (spec.model_filter(e) for e in entries if isinstance(e, dict)) if m]
    return sorted(models, key=lambda m: m.name.lower())


def check_key(spec: ProviderSpec, key: str) -> str:
    return check_key_generic(spec, key, list_models)


def check_key_generic(spec: ProviderSpec, key: str, lister) -> str:
    """Shared by every adapter: the provider's own key check where it has one,
    otherwise listing the models, which needs a working key everywhere."""
    if spec.key_check_path:
        body = send(spec, key, "GET", spec.key_check_path)
        if not spec.key_check_ok(body):
            raise LLMError("invalid_key", f"{spec.label} says this key is blocked or disabled.")
        return f"{spec.label} accepted the key."
    count = len(lister(spec, key))
    return f"{spec.label} accepted the key: {count} model(s) available."


# ---- shapes -------------------------------------------------------------


def _message(m: dict) -> dict:
    role = m.get("role")
    if role == "assistant":
        out: dict = {"role": "assistant", "content": m.get("content") or None}
        if m.get("tool_calls"):
            out["tool_calls"] = [
                {"id": c["id"], "type": "function",
                 "function": {"name": c["name"], "arguments": json.dumps(c.get("arguments") or {})}}
                for c in m["tool_calls"]
            ]
        return out
    if role == "tool":
        return {"role": "tool", "tool_call_id": m.get("tool_call_id", ""), "content": str(m.get("content") or "")}
    return {"role": role, "content": str(m.get("content") or "")}


def _limit_refused(error: LLMError) -> bool:
    """The provider refused the output limit itself (some cap max_tokens below
    what AI Chat asks for)."""
    text = str(getattr(error, "message", "") or error).lower()
    return "max_tokens" in text or "max tokens" in text or "maximum context" in text or "max_completion_tokens" in text


def _choice(spec: ProviderSpec, data: dict) -> dict:
    choices = data.get("choices") or []
    if not choices or not isinstance(choices[0], dict):
        raise LLMError("bad_response", f"{spec.label} sent back an answer Clips Kitty couldn't read.")
    return choices[0]


def _text(spec: ProviderSpec, data: dict) -> str:
    choice = _choice(spec, data)
    text = _content((choice.get("message") or {}).get("content"))
    if not text.strip():
        if choice.get("finish_reason") == "length":
            raise LLMError("bad_response", f"The {spec.label} model ran out of room before answering. "
                                           "A model with a larger output limit will do better.")
        raise LLMError("bad_response", f"{spec.label} sent back an empty answer.")
    return text


def _content(content) -> str:
    if isinstance(content, list):  # some providers answer in parts
        return "".join(str(p.get("text") or "") for p in content if isinstance(p, dict))
    return str(content or "")


def _arguments(raw) -> dict:
    if isinstance(raw, dict):
        return raw
    try:
        value = json.loads(raw or "{}")
        return value if isinstance(value, dict) else {}
    except (TypeError, ValueError):
        return {}
