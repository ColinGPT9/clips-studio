"""Cloud AI on the user's own key: the promises that matter.

- Local stays the default and is called exactly as before.
- Every OpenRouter request carries the app's attribution headers.
- The key goes in a header, never into a message, and nothing runs without it.
- A failing provider is reported in plain words, never swapped for another.

No test here touches the network: llm/providers/http.transport is faked.
"""

from pathlib import Path

import pytest

from llm.base import LLMBackend, generate_json
from llm.providers import http, keys, openrouter
from llm.providers.base import LLMError
from llm.providers.catalog import PROVIDERS
from llm.providers.cloud_backend import CloudBackend
from llm.registry import create_backend
from llm.spec import is_local, parse_spec

KEY = "sk-or-v1-" + "a1b2c3d4" * 8
ATTRIBUTION = {
    "HTTP-Referer": "https://colingpt9.github.io/clips-studio/",
    "X-OpenRouter-Title": "Clips Kitty",
    "X-OpenRouter-Categories": "video-gen,audio-gen",
}


class Response:
    def __init__(self, status=200, body=None, headers=None):
        self.status_code = status
        self._body = body if body is not None else {}
        self.headers = headers or {}
        self.text = str(self._body)

    def json(self):
        return self._body


class Transport:
    """Answers by path, in order when a path has a list of answers."""

    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    def __call__(self, method, url, **kw):
        self.calls.append({"method": method, "url": url, **kw})
        for path, answer in self.answers.items():
            if url.endswith(path):
                if isinstance(answer, list):
                    return answer.pop(0) if len(answer) > 1 else answer[0]
                return answer
        raise AssertionError(f"unexpected request {method} {url}")


def reply(text):
    return Response(200, {"choices": [{"message": {"content": text}, "finish_reason": "stop"}]})


@pytest.fixture
def fake(monkeypatch):
    def install(answers):
        transport = Transport(answers)
        monkeypatch.setattr(http, "transport", transport)
        return transport

    waits = []
    monkeypatch.setattr(http, "sleep", waits.append)
    install.waits = waits
    return install


@pytest.fixture
def backend(tmp_path):
    keys.save_key(tmp_path, "openrouter", KEY)
    return CloudBackend(PROVIDERS["openrouter"], "meta/muse-spark-1.3", tmp_path)


# ---- specs and the registry --------------------------------------------------


def test_a_spec_keeps_the_models_own_slashes():
    assert parse_spec("openrouter/meta/muse-spark-1.3") == ("openrouter", "meta/muse-spark-1.3")
    assert parse_spec("ollama/gemma:7b") == ("ollama", "gemma:7b")
    assert parse_spec("gemma:7b") == ("ollama", "gemma:7b")
    assert is_local("") and is_local("gemma:7b") and not is_local("openrouter/x/y")


def test_local_stays_ollama_and_cloud_needs_a_known_provider(tmp_path):
    from llm.ollama_backend import OllamaBackend

    assert isinstance(create_backend({"backend": "ollama/gemma:7b"}), OllamaBackend)
    cloud = create_backend({"backend": "openrouter/meta/muse-spark-1.3", "data_dir": str(tmp_path)})
    assert isinstance(cloud, CloudBackend) and cloud.name == "openrouter/meta/muse-spark-1.3"
    with pytest.raises(ValueError):
        create_backend({"backend": "nobody/model", "data_dir": str(tmp_path)})
    with pytest.raises(ValueError):
        create_backend({"backend": "openrouter/meta/muse-spark-1.3"})  # nowhere to read a key from


def test_a_backend_without_schemas_is_called_exactly_as_before():
    seen = []

    class Local(LLMBackend):
        name = "local"

        def generate(self, prompt, *, json_mode=False):
            seen.append((prompt, json_mode))
            return "{}"

    generate_json(Local(), "p", {"type": "object"})
    assert seen == [("p", True)]


# ---- OpenRouter attribution --------------------------------------------------


def test_every_openrouter_request_carries_the_attribution(fake, backend):
    transport = fake({
        "/chat/completions": [Response(503, {"error": {"message": "busy"}}), reply('{"clips": []}')],
        "/models/user": Response(200, {"data": []}),
        "/key": Response(200, {"data": {"label": "x"}}),
    })
    backend.generate("p", json_mode=True, schema={"type": "object"})  # includes a retry
    backend.chat([{"role": "user", "content": "hi"}], [])
    spec = PROVIDERS["openrouter"]
    openrouter_adapter = backend._adapter
    openrouter_adapter.list_models(spec, KEY)
    openrouter_adapter.check_key(spec, KEY)

    assert len(transport.calls) == 5
    for call in transport.calls:
        for header, value in ATTRIBUTION.items():
            assert call["headers"].get(header) == value, (call["url"], header)
        assert KEY not in call["url"]
        assert call["headers"]["Authorization"] == f"Bearer {KEY}"


def test_openrouter_models_carry_their_maker_and_price_per_million():
    entry = {"id": "anthropic/claude-sonnet-5", "name": "Anthropic: Claude Sonnet 5", "context_length": 200000,
             "architecture": {"output_modalities": ["text"]},
             "supported_parameters": ["structured_outputs", "tools"],
             "pricing": {"prompt": "0.000003", "completion": "0.000015"}}
    info = openrouter.model_info(entry)
    assert (info.vendor, info.price, info.context) == ("anthropic", (3.0, 15.0), 200000)
    assert info.as_dict()["price"] == {"input": 3.0, "output": 15.0}
    routed = openrouter.model_info({**entry, "id": "openrouter/auto", "pricing": {"prompt": "-1", "completion": "-1"}})
    assert routed.price is None  # "varies" is not a price


def test_the_attribution_is_the_apps_identity_and_the_right_category():
    assert openrouter.attribution_headers() == ATTRIBUTION
    assert PROVIDERS["openrouter"].extra_headers() == ATTRIBUTION


def test_nothing_else_in_the_engine_talks_to_openrouter():
    root = Path(__file__).resolve().parent.parent
    skip = {"tests", "web", "build", "release", "node_modules", "vendor", ".venv", "venv"}
    offenders = []
    for path in root.rglob("*.py"):
        parts = set(path.relative_to(root).parts)
        if parts & skip or ("providers" in path.parts and "llm" in path.parts):
            continue
        if "openrouter.ai" in path.read_text(encoding="utf-8", errors="ignore"):
            offenders.append(str(path.relative_to(root)))
    assert offenders == []


# ---- requests and answers ----------------------------------------------------


def test_a_schema_asks_for_strict_json_on_capable_providers_only(fake, backend):
    transport = fake({"/chat/completions": reply('{"clips": []}')})
    assert backend.generate("p", json_mode=True, schema={"type": "object"}) == '{"clips": []}'
    body = transport.calls[0]["json"]
    assert body["response_format"]["type"] == "json_schema"
    assert body["response_format"]["json_schema"]["strict"] is True
    assert body["provider"] == {"require_parameters": True}
    assert body["messages"] == [{"role": "user", "content": "p"}]


def test_a_model_that_refuses_a_schema_is_asked_for_plain_json_and_remembered(fake, tmp_path):
    keys.save_key(tmp_path, "openrouter", KEY)
    b = CloudBackend(PROVIDERS["openrouter"], "some/other-model", tmp_path)
    transport = fake({"/chat/completions": [
        Response(400, {"error": {"message": "response_format json_schema is not supported"}}),
        reply('{"clips": []}'),
        reply('{"clips": []}'),
    ]})
    b.generate("p", json_mode=True, schema={"type": "object"})
    b.generate("p", json_mode=True, schema={"type": "object"})
    formats = [c["json"].get("response_format", {}).get("type") for c in transport.calls]
    assert formats == ["json_schema", "json_object", "json_object"]


def test_tool_calls_come_back_as_calls(fake, backend):
    fake({"/chat/completions": Response(200, {"choices": [{"message": {
        "content": None,
        "tool_calls": [{"id": "call_1", "type": "function",
                        "function": {"name": "queue_video", "arguments": '{"url": "u"}'}}],
    }}]})})
    turn = backend.chat([{"role": "user", "content": "clip u"}],
                        [{"type": "function", "function": {"name": "queue_video", "parameters": {}}}])
    assert [(c.id, c.name, c.arguments) for c in turn.tool_calls] == [("call_1", "queue_video", {"url": "u"})]


# ---- failures ------------------------------------------------------------------


@pytest.mark.parametrize("status,body,kind", [
    (401, {"error": {"code": 401, "message": "No auth credentials found"}}, "invalid_key"),
    (402, {"error": {"code": 402, "message": "Insufficient credits"}}, "no_credits"),
    (404, {"error": {"message": "No endpoints found"}}, "model_unavailable"),
    (400, {"error": {"message": "bad"}}, "rejected"),
])
def test_failures_are_named_in_plain_words(fake, backend, status, body, kind):
    fake({"/chat/completions": Response(status, body)})
    with pytest.raises(LLMError) as err:
        backend.generate("p")
    assert err.value.kind == kind
    assert KEY not in err.value.message and "OpenRouter" in err.value.message


def test_a_busy_provider_is_retried_honouring_retry_after_then_reported(fake, backend):
    fake({"/chat/completions": Response(429, {"error": {"message": "slow down"}}, {"Retry-After": "7"})})
    with pytest.raises(LLMError) as err:
        backend.generate("p")
    assert err.value.kind == "rate_limited"
    assert fake.waits == [7.0, 7.0]  # three tries, two waits


def test_a_model_stuck_in_the_schema_is_asked_for_plain_json_and_remembered(fake, tmp_path):
    """Measured: Gemma 4 held to a strict schema wrote 28,000 spaces to the
    output limit. A cut-off answer in the schema is asked again in plain JSON
    mode, and that model is asked that way from then on."""
    from llm.providers.adapters import chat_completions

    keys.save_key(tmp_path, "openrouter", KEY)
    stuck = Response(200, {"choices": [{"message": {"content": '{"clips": [{"start": 1, ' + " " * 500},
                                        "finish_reason": "length"}]})
    calls = fake({"/chat/completions": [stuck, reply('{"clips": []}'), reply('{"clips": []}')]}).calls
    chat_completions._working_format.pop(("openrouter", "google/gemma-stuck"), None)
    llm = CloudBackend(PROVIDERS["openrouter"], "google/gemma-stuck", tmp_path)
    assert llm.generate("p", json_mode=True, schema={"type": "object"}) == '{"clips": []}'
    assert [c["json"]["response_format"]["type"] for c in calls] == ["json_schema", "json_object"]
    llm.generate("p", json_mode=True, schema={"type": "object"})
    assert calls[-1]["json"]["response_format"]["type"] == "json_object"


def test_every_request_caps_how_long_the_answer_may_run(fake, backend):
    """Measured: with no cap, one OpenRouter scoring request of a two-hour
    stream was still going after twenty minutes."""
    from llm.providers.adapters import chat_completions

    calls = fake({"/chat/completions": reply("{}")}).calls
    backend.generate("p", json_mode=True)
    backend.chat([{"role": "user", "content": "hi"}], [])
    assert calls[0]["json"]["max_tokens"] == chat_completions.GENERATE_MAX_TOKENS
    assert calls[1]["json"]["max_tokens"] == chat_completions.CHAT_MAX_TOKENS


def test_ai_chat_turns_have_room_for_a_whole_animation(fake, backend):
    """GPT-6.3 Astra's tracked Three.js animation (its thinking counts too) was
    cut off at 4,096 tokens every time."""
    from llm.providers.adapters import chat_completions

    calls = fake({"/chat/completions": reply("ok")}).calls
    backend.chat([{"role": "user", "content": "hi"}], [])
    assert calls[0]["json"]["max_tokens"] == chat_completions.CHAT_MAX_TOKENS >= 32768


def test_a_provider_that_refuses_the_chat_limit_is_asked_again_with_the_old_one(fake, backend):
    from llm.providers.adapters import chat_completions

    calls = fake({"/chat/completions": [
        Response(400, {"error": {"message": "max_tokens is too large: 32768. This model supports at most 8192"}}),
        reply("ok"),
    ]}).calls
    turn = backend.chat([{"role": "user", "content": "hi"}], [])
    assert turn.text == "ok"
    assert [c["json"]["max_tokens"] for c in calls] == [chat_completions.CHAT_MAX_TOKENS,
                                                       chat_completions.CHAT_FALLBACK_TOKENS]


def test_a_tool_call_cut_off_by_the_limit_says_so_instead_of_running_half(fake, backend):
    fake({"/chat/completions": Response(200, {"choices": [{"finish_reason": "length", "message": {
        "content": None,
        "tool_calls": [{"id": "c1", "type": "function",
                        "function": {"name": "add_animation", "arguments": '{"html": "<html><body><div'}}],
    }}]})})
    with pytest.raises(LLMError) as err:
        backend.chat([{"role": "user", "content": "animate"}],
                     [{"type": "function", "function": {"name": "add_animation", "parameters": {}}}])
    assert err.value.kind == "bad_response"
    assert "ran out of room" in err.value.message and KEY not in err.value.message


def test_a_free_models_limit_says_so_and_names_the_paid_version(fake, tmp_path):
    """Measured: a two-hour stream stopped at its first request on
    gemma-4-31b-it:free with "rate limiting your key", which reads like the
    key's fault. A paid model keeps the plain message."""
    keys.save_key(tmp_path, "openrouter", KEY)
    fake({"/chat/completions": Response(429, {"error": {"message": "free-models-per-min"}})})
    free = CloudBackend(PROVIDERS["openrouter"], "google/gemma-4-31b-it:free", tmp_path)
    with pytest.raises(LLMError) as err:
        free.generate("p")
    assert err.value.kind == "rate_limited"
    assert "free version" in err.value.message and "(google/gemma-4-31b-it)" in err.value.message
    paid = CloudBackend(PROVIDERS["openrouter"], "google/gemma-4-31b-it", tmp_path)
    with pytest.raises(LLMError) as err:
        paid.generate("p")
    assert "free version" not in err.value.message


def test_a_busy_upstream_provider_is_named_and_the_key_not_blamed(fake, backend):
    """Measured: Gemma 3 4B's only provider on OpenRouter (DeepInfra) answered
    429 "Provider returned error" to every request; the key was fine."""
    fake({"/chat/completions": Response(429, {"error": {
        "code": 429, "message": "Provider returned error", "metadata": {"provider_name": "DeepInfra"}}})})
    with pytest.raises(LLMError) as err:
        backend.generate("p")
    assert err.value.kind == "rate_limited"
    assert err.value.message.startswith("DeepInfra, which runs this model for OpenRouter, is busy")
    assert "your key is fine" in err.value.message


def test_openrouter_names_its_preferred_models_for_the_card():
    preferred = PROVIDERS["openrouter"].public()["preferred"]
    assert preferred == {"text": "google/gemma-4-26b-a4b-it", "stt": "openai/whisper-large-v3-turbo",
                         "text_family": "google/gemma"}
    assert not preferred["text"].endswith(":free")
    assert preferred["stt"] in PROVIDERS["openrouter"].stt["models"]   # known to return word timings


def test_an_error_inside_a_200_is_still_an_error(fake, backend):
    fake({"/chat/completions": Response(200, {"error": {"code": 402, "message": "out of credit"}})})
    with pytest.raises(LLMError) as err:
        backend.generate("p")
    assert err.value.kind == "no_credits"


def test_a_network_failure_says_so(fake, backend, monkeypatch):
    import requests

    def down(*a, **k):
        raise requests.ConnectionError(f"failed to reach https://openrouter.ai?key={KEY}")

    monkeypatch.setattr(http, "transport", down)
    with pytest.raises(LLMError) as err:
        backend.generate("p")
    assert err.value.kind == "network" and KEY not in err.value.message


def test_without_a_key_nothing_is_sent(fake, tmp_path):
    transport = fake({})
    b = CloudBackend(PROVIDERS["openrouter"], "meta/muse-spark-1.3", tmp_path)
    with pytest.raises(LLMError) as err:
        b.generate("p")
    assert err.value.kind == "not_configured"
    assert transport.calls == []


def test_the_backend_never_carries_the_key(backend):
    assert KEY not in repr(backend) and KEY not in str(vars(backend))


# ---- nothing falls back ------------------------------------------------------


def test_a_cloud_model_is_never_swapped_for_a_local_one(monkeypatch):
    pytest.importorskip("numpy", reason="core.pipeline imports numpy, which CI does not install")
    from core import pipeline

    def no_ollama_lookup(*a, **k):
        raise AssertionError("a cloud model must not be checked against Ollama")

    monkeypatch.setattr("llm.manager.installed_models", no_ollama_lookup)
    cfg = {"backend": "openrouter/meta/muse-spark-1.3", "ollama_host": "http://x"}
    assert pipeline._with_usable_model(cfg) is cfg


def test_preflight_with_a_cloud_model_checks_the_key_not_ollama(tmp_path, monkeypatch):
    import requests

    from core import preflight

    def no_ollama(*a, **k):
        raise AssertionError("Ollama is not needed with a cloud model")

    monkeypatch.setattr(requests, "get", no_ollama)
    cfg = {"llm": {"backend": "openrouter/meta/muse-spark-1.3", "data_dir": str(tmp_path)},
           "paths": {"data_dir": str(tmp_path)}}
    missing = preflight.check_cloud_ai("openrouter", "meta/muse-spark-1.3", tmp_path)
    assert not missing.ok and missing.blocking and "API key" in missing.fix
    keys.save_key(tmp_path, "openrouter", KEY)
    names = {c.name: c for c in preflight.run(cfg).checks}
    assert "ollama" not in names and names["ai"].ok


# ---- keys stay secret ----------------------------------------------------------


def test_no_provider_key_ships_with_the_app():
    """Bring your own key means there is no key of ours anywhere to find."""
    import re
    import subprocess

    root = Path(__file__).resolve().parent.parent
    tracked = subprocess.run(["git", "ls-files"], cwd=root, capture_output=True, text=True).stdout.split()
    if not tracked:
        pytest.skip("not a git checkout")
    key_shaped = re.compile(r"\b(sk-(?:or-v1-|proj-|ant-)?[A-Za-z0-9_\-]{24,}|xai-[A-Za-z0-9]{24,}|AIza[0-9A-Za-z_\-]{30,})")
    found = []
    for name in tracked:
        if name.startswith(("tests/", "web/", "whop-app/")) or name.endswith((".lock", "-lock.json", ".png", ".jpg", ".ico", ".svg")):
            continue
        path = root / name
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        found += [f"{name}: {m[:12]}…" for m in key_shaped.findall(text)]
    assert found == []


@pytest.mark.parametrize("key", [
    "sk-or-v1-" + "0123456789abcdef" * 4,
    "sk-proj-" + "Ab3_-" * 12,
    "sk-ant-api03-" + "Xy7_-" * 12,
    "xai-" + "Qr9" * 20,
    "AIza" + "Sy" * 18,
    "M3ta" + "k9Zq" * 12,
    "sk-" + "0a1b2c3d" * 4,  # DeepSeek and Qwen (Alibaba Cloud Model Studio) keys
])
def test_every_providers_key_format_is_scrubbed(key):
    from core.scrub import redact_secrets
    from server.feedback import redact

    line = f"request failed with key {key} (Authorization: Bearer {key})"
    assert key not in redact_secrets(line)
    assert key not in redact(line)


def test_a_bug_report_names_the_cloud_model_and_nothing_else(monkeypatch):
    pytest.importorskip("requests")
    from server import feedback

    def no_ollama(*a, **k):
        raise AssertionError("not asked about a cloud model")

    monkeypatch.setattr(feedback.requests, "get", no_ollama)
    info = feedback._model_info({"llm": {"backend": "openrouter/meta/muse-spark-1.3"}})
    assert info == {"model": "meta/muse-spark-1.3", "backend": "openrouter", "local": False}


# ---- the Ask Clips Kitty box on OpenRouter -------------------------------------


def test_a_chat_with_tools_routes_only_to_providers_that_take_tools(fake, backend):
    transport = fake({"/chat/completions": reply("ok")})
    backend.chat([{"role": "user", "content": "list my videos"}],
                 [{"type": "function", "function": {"name": "list_videos", "parameters": {}}}])
    assert transport.calls[0]["json"]["provider"] == {"require_parameters": True}


def test_a_chat_without_tools_is_routed_as_before(fake, backend):
    transport = fake({"/chat/completions": reply("ok")})
    backend.chat([{"role": "user", "content": "hi"}], [])
    assert "provider" not in transport.calls[0]["json"]


def test_no_endpoints_for_tool_use_is_said_plainly(fake, backend):
    fake({"/chat/completions": Response(404, {"error": {
        "code": 404, "message": "No endpoints found that support tool use. To learn more about provider "
                                "routing, visit: https://openrouter.ai/docs/provider-routing"}})})
    with pytest.raises(LLMError) as caught:
        backend.chat([{"role": "user", "content": "hi"}],
                     [{"type": "function", "function": {"name": "list_videos", "parameters": {}}}])
    assert caught.value.kind == "model_unavailable"
    assert "Uses tools" in caught.value.message
    assert "endpoints" not in caught.value.message



def test_no_endpoints_for_the_required_parameters_is_the_tools_case(fake, backend):
    # With provider.require_parameters, OpenRouter words the same 404 this way.
    fake({"/chat/completions": Response(404, {"error": {
        "code": 404, "message": "No endpoints found that can handle the requested parameters. To learn more "
                                "about provider routing, visit: https://openrouter.ai/docs/provider-routing"}})})
    with pytest.raises(LLMError) as caught:
        backend.chat([{"role": "user", "content": "hi"}],
                     [{"type": "function", "function": {"name": "list_videos", "parameters": {}}}])
    assert caught.value.kind == "model_unavailable"
    assert "Uses tools" in caught.value.message


def test_a_plain_404_still_says_the_model_is_not_offered(fake, backend):
    fake({"/chat/completions": Response(404, {"error": {"message": "No such model"}})})
    with pytest.raises(LLMError) as caught:
        backend.chat([{"role": "user", "content": "hi"}], [])
    assert caught.value.kind == "model_unavailable"
    assert "Uses tools" not in caught.value.message
