"""The Local server backend (#363) against a stand-in OpenAI-compatible server
on 127.0.0.1 (tests/fakes/openai_standin.py), through the real socket, the
real http.send local path and the real address rule. Not LM Studio."""

import json as _json
import socket
import sys
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "fakes"))

from openai_standin import KEY, StandIn

from llm.providers import http, keys
from llm.providers import local_server as ls
from llm.providers.adapters import chat_completions
from llm.providers.base import LLMError
from llm.registry import create_backend


@pytest.fixture
def data(tmp_path, monkeypatch):
    monkeypatch.setattr(http, "sleep", lambda s: None)
    monkeypatch.setattr(ls, "OWN_PORTS", set())
    chat_completions._working_format.clear()
    folder = tmp_path / "data"
    folder.mkdir()
    return folder


@pytest.fixture
def standin():
    servers = []

    def start(mode="good", **kw):
        s = StandIn(mode, **kw).start()
        servers.append(s)
        return s

    yield start
    for s in servers:
        s.stop()


def closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def point(data, address, model="standin-7b-instruct"):
    ls.update(data, address=address, model=model)
    return create_backend({"backend": f"local_server/{model}", "data_dir": str(data)})


def test_registry_builds_the_local_backend_and_ollama_is_unchanged(data):
    from llm.ollama_backend import OllamaBackend

    backend = create_backend({"backend": "local_server/x", "data_dir": str(data)})
    assert isinstance(backend, ls.LocalServerBackend) and backend.name == "local_server/x"
    ollama = create_backend({"backend": "ollama/gemma:7b", "ollama_host": "http://127.0.0.1:11434"})
    assert isinstance(ollama, OllamaBackend)
    from llm.providers.catalog import PROVIDERS

    assert "local_server" not in PROVIDERS


def test_good_server_answers_json_and_tools(data, standin):
    s = standin("good")
    backend = point(data, s.address)
    text = backend.generate("pick clips", json_mode=True, schema={"type": "object"})
    assert '"clips"' in text
    turn = backend.chat([{"role": "user", "content": "Call say_ok."}],
                        [{"type": "function", "function": {"name": "say_ok", "parameters": {"type": "object"}}}])
    assert [c.name for c in turn.tool_calls] == ["say_ok"]
    # No key saved: no Authorization header at all. No proxy: the stand-in got it.
    assert all(r["auth"] is None for r in s.requests)


def test_key_sent_as_bearer_when_saved(data, standin):
    s = standin("needs_key")
    backend = point(data, s.address)
    with pytest.raises(LLMError) as e:
        backend.generate("x")
    assert e.value.message == http.KEY_NEEDED  # none is saved
    keys.save_key(data, "local_server", "another-key")
    with pytest.raises(LLMError) as e:
        backend.generate("x")
    assert e.value.message == http.KEY_REFUSED
    keys.save_key(data, "local_server", KEY)
    assert backend.generate("x")
    assert s.requests[-1]["auth"] == f"Bearer {KEY}"


def test_not_running_is_said_at_once_with_one_attempt(data, monkeypatch):
    slept = []
    monkeypatch.setattr(http, "sleep", slept.append)
    port = closed_port()
    backend = point(data, f"http://127.0.0.1:{port}")
    with pytest.raises(LLMError) as e:
        backend.generate("x", json_mode=True)
    assert e.value.kind == "network"
    assert e.value.message == http.NOT_RUNNING
    assert slept == []
    # A job's error is kept, and can end up in a problem report.
    assert "127.0.0.1" not in e.value.message and str(port) not in e.value.message
    for word in ("internet", "credit", "Settings →"):
        assert word not in e.value.message


def test_redirect_is_never_followed(data, standin):
    s = standin("redirect")
    backend = point(data, s.address)
    with pytest.raises(LLMError) as e:
        backend.generate("x")
    assert e.value.message == http.REDIRECTED
    assert len(s.requests) == 1


def test_slow_server_says_too_slow_once(data, standin, monkeypatch):
    s = standin("slow", slow_seconds=2.0)
    monkeypatch.setattr(ls, "SPEC", ls.SPEC.__class__(**{**ls.SPEC.__dict__, "timeout": 0.5}))
    backend = point(data, s.address)
    with pytest.raises(LLMError) as e:
        backend.generate("x")
    assert e.value.message == http.TOO_SLOW
    assert len(s.requests) == 1


def test_listing_models_gives_up_soon_with_its_own_words(data, standin, monkeypatch):
    """Nothing loads to list the models: 15 seconds, not an answer's minutes."""
    assert http.LOCAL_LIST_SECONDS == 15 < ls.SPEC.timeout
    monkeypatch.setattr(http, "LOCAL_LIST_SECONDS", 0.3)
    s = standin("slow")
    ls.update(data, address=s.address, model="standin-small")
    assert ls.run_test(data)["summary"] == http.LIST_TOO_SLOW
    assert len(s.requests) == 1


def test_small_context_is_named(data, standin):
    s = standin("small_context")
    backend = point(data, s.address)
    with pytest.raises(LLMError) as e:
        backend.generate("x", json_mode=True)
    assert e.value.message == http.CONTEXT_TOO_SMALL


# ---- a context length that is too short ------------------------------------------

LONG = "[00:10] and then we went back to the start of the map, honestly\n" * 200


def test_a_prompt_cut_without_an_error_is_an_error(data, standin):
    backend = point(data, standin("cuts").address)
    with pytest.raises(LLMError) as e:
        backend.generate(LONG, json_mode=True, schema={"type": "object"})
    assert e.value.message == http.CONTEXT_TOO_SMALL
    # A short prompt, and a count that fits a long one, are left alone.
    assert backend.generate("pick clips", json_mode=True)
    assert point(data, standin("good").address).generate(LONG, json_mode=True)


@pytest.mark.parametrize("mode", ["full", "half_json"])
def test_an_answer_with_no_room_left_names_the_context_not_the_cloud(data, standin, mode):
    s = standin(mode)
    with pytest.raises(LLMError) as e:
        point(data, s.address).generate("x", json_mode=True, schema={"type": "object"})
    assert e.value.message == http.CONTEXT_TOO_SMALL
    assert len(s.requests) == 1


def _answers(monkeypatch, content, completion):
    bodies = []

    def fake(method, url, *, json=None, **kw):
        bodies.append(json)
        return http.LocalAnswer(200, {}, _json.dumps({
            "choices": [{"message": {"content": content}, "finish_reason": "length"}],
            "usage": {"prompt_tokens": 100, "completion_tokens": completion}}).encode())

    monkeypatch.setattr(http, "local_transport", fake)
    return bodies


def test_running_on_to_the_output_limit_is_not_called_a_short_context(data, monkeypatch):
    bodies = _answers(monkeypatch, "   ", 8192)
    backend = point(data, "http://127.0.0.1:1234")
    with pytest.raises(LLMError) as e:
        backend.generate("x", json_mode=True, schema={"type": "object"})
    assert e.value.message == chat_completions.RAN_ON
    # The strict format was given up for the looser one first, as for a cloud model.
    assert [b["response_format"]["type"] for b in bodies] == ["json_schema", "json_object"]


def test_a_cloud_provider_keeps_its_own_words_and_is_never_judged_by_usage(monkeypatch):
    from llm.providers.catalog import get

    spec = get("openrouter")
    reply = {"choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 5}}
    monkeypatch.setattr(chat_completions, "send", lambda *a, **k: reply)
    assert chat_completions.generate(spec, "k", "m", LONG) == "{}"
    reply["choices"][0] = {"message": {"content": ""}, "finish_reason": "length"}
    with pytest.raises(LLMError) as e:
        chat_completions.generate(spec, "k", "m", LONG)
    assert "larger output limit" in e.value.message


def test_ai_chat_says_so_when_its_tool_list_was_cut(data, standin):
    pytest.importorskip("fastapi")
    from server.local_server_api import chat_turn

    messages, tools = chat_turn()
    backend = point(data, standin("cuts").address)
    with pytest.raises(LLMError) as e:
        backend.chat(messages, tools)
    assert e.value.message == chat_completions.TOOLS_CUT


def test_the_tests_prompt_is_longer_than_4096_tokens_and_inside_8192():
    assert ls._TEST_LEAST_TOKENS > 4096
    # 3 characters a token is the worst case measured for text like this.
    assert len(ls._test_prompt()) / 3 < 8192 - 500


# ---- limits, the key, the saved file ----------------------------------------------


def test_a_trickling_answer_ends_at_the_time_limit(data, standin, monkeypatch):
    s = standin("trickle")
    monkeypatch.setattr(ls, "SPEC", ls.SPEC.__class__(**{**ls.SPEC.__dict__, "timeout": 1.0}))
    backend = point(data, s.address)
    began = time.monotonic()
    with pytest.raises(LLMError) as e:
        backend.generate("x")
    assert e.value.message == http.TOO_SLOW
    assert time.monotonic() - began < 4
    assert s.hung_up.wait(5)  # the connection is closed, not left running


@pytest.mark.parametrize("key", ["lmpass12", "my-lmstudio-pass", "abc"])
def test_the_key_echoed_by_the_server_is_taken_out(data, standin, key):
    keys.save_key(data, "local_server", key)
    with pytest.raises(LLMError) as e:
        point(data, standin("echo_key").address).generate("x")
    assert e.value.message.startswith(http.REFUSED) and key not in e.value.message


def test_a_lost_settings_file_is_refused_not_sent_to_the_default_address(data, monkeypatch):
    sent = []
    monkeypatch.setattr(http, "local_transport", lambda *a, **k: sent.append(a))
    backend = point(data, "http://192.168.1.20:1234")
    for text in ("{not json", "[]", "{}"):
        (data / ls.FILE).write_text(text, encoding="utf-8")
        with pytest.raises(LLMError) as e:
            backend.generate("x")
        assert e.value.kind == "not_configured" and e.value.message == ls.NOT_SET_UP
    (data / ls.FILE).unlink()
    with pytest.raises(LLMError):
        backend.generate("x")
    assert sent == []


def test_json_in_the_wrong_shape_stops_the_job_too(data, standin):
    pytest.importorskip("numpy")
    from analysis.highlights import score_windows
    from core.models import Segment

    backend = point(data, standin("wrong_shape").address)
    segments = [Segment(start=i * 5.0, end=i * 5.0 + 5, text=f"line {i}") for i in range(20)]
    with pytest.raises(LLMError) as e:
        score_windows(segments, backend, [(0.0, 20.0), (30.0, 60.0)], batch=1)
    assert e.value.message == ls.NO_JSON.format(model="standin-7b-instruct")


@pytest.mark.parametrize("text, usable", [
    ('{"clips": []}', True),                                             # really no clips
    ('ok: {"clips": [{"start": 1, "end": "9", "score": 5}]}', True),     # words missing: callers manage
    ('{"clips": [{"title": "x"}]}', False),
    ('{"clips": "none"}', False),
    ('{"clip": []}', False),
    ('[{"start": 1}]', False),
])
def test_what_counts_as_a_usable_answer(text, usable):
    assert ls._readable_json(text, ls._TEST_SCHEMA) is usable


def test_server_errors_retried_three_times(data, monkeypatch):
    calls = []

    def fake(method, url, **kw):
        calls.append(url)
        return http.LocalAnswer(503, {}, b'{"error": {"message": "loading model"}}')

    monkeypatch.setattr(http, "local_transport", fake)
    backend = point(data, "http://127.0.0.1:1234")
    with pytest.raises(LLMError) as e:
        backend.generate("x")
    assert len(calls) == 3 and e.value.message == http.SERVER_ERROR.format(status=503)
    assert calls[0] == "http://127.0.0.1:1234/v1/chat/completions"


def test_answer_over_the_cap_is_stopped(data, monkeypatch, standin):
    s = standin("good")
    monkeypatch.setattr(http, "LOCAL_MAX_BYTES", 100)
    backend = point(data, s.address)
    with pytest.raises(LLMError) as e:
        backend.generate("x")
    assert e.value.message == http.TOO_BIG


def test_json_object_refused_falls_back_like_lm_studio(data, standin):
    s = standin("no_json_object")
    backend = point(data, s.address)
    assert '"clips"' in backend.generate("x", json_mode=True, schema={"type": "object"})


def test_generate_max_tokens_refusal_retried_lower_local_only(data, monkeypatch):
    bodies = []

    def fake(method, url, *, json=None, **kw):
        bodies.append(json)
        if json["max_tokens"] > 4096:
            return http.LocalAnswer(400, {}, b'{"error": {"message": "max_tokens must be at most 4096"}}')
        return http.LocalAnswer(200, {}, b'{"choices": [{"message": {"content": "ok"}}]}')

    monkeypatch.setattr(http, "local_transport", fake)
    backend = point(data, "http://127.0.0.1:1234")
    assert backend.generate("x") == "ok"
    assert [b["max_tokens"] for b in bodies] == [8192, 4096]


def test_four_unreadable_answers_stop_the_job_and_a_readable_one_resets(data, standin):
    s = standin("prose")
    backend = point(data, s.address)
    for _ in range(3):
        backend.generate("x", json_mode=True)
    s.mode = "good"
    backend.generate("x", json_mode=True)  # resets
    s.mode = "prose"
    for _ in range(3):
        backend.generate("x", json_mode=True)
    with pytest.raises(LLMError) as e:
        backend.generate("x", json_mode=True)
    assert e.value.message == ls.NO_JSON.format(model="standin-7b-instruct")
    # Plain text answers never count.
    fresh = point(data, s.address)
    for _ in range(6):
        fresh.generate("x")


def test_clip_picking_runs_on_the_stand_in(data, standin):
    pytest.importorskip("numpy")
    from analysis.highlights import score_windows
    from core.models import Segment

    s = standin("good")
    backend = point(data, s.address)
    segments = [Segment(start=i * 5.0, end=i * 5.0 + 5, text=f"line {i} of the stream") for i in range(20)]
    scored = score_windows(segments, backend, [(10.0, 40.0)])
    assert scored and scored[0].score == 82


def test_clip_picking_with_prose_fails_the_job_plainly(data, standin):
    pytest.importorskip("numpy")
    from analysis.highlights import score_windows
    from core.models import Segment

    s = standin("prose")
    backend = point(data, s.address)
    segments = [Segment(start=i * 5.0, end=i * 5.0 + 5, text=f"line {i}") for i in range(20)]
    with pytest.raises(LLMError) as e:
        score_windows(segments, backend, [(0.0, 20.0), (30.0, 60.0)], batch=1)
    assert "can't pick clips" in e.value.message


def test_server_killed_mid_run_says_not_running_and_builds_no_other_backend(data, standin, monkeypatch):
    from llm.ollama_backend import OllamaBackend
    from llm.providers.cloud_backend import CloudBackend

    built = []
    monkeypatch.setattr(OllamaBackend, "__init__", lambda self, *a, **k: built.append("ollama"))
    monkeypatch.setattr(CloudBackend, "__init__", lambda self, *a, **k: built.append("cloud"))
    s = standin("good")
    backend = point(data, s.address)
    backend.generate("x", json_mode=True)
    s.stop()
    with pytest.raises(LLMError) as e:
        backend.generate("x", json_mode=True)
    assert e.value.kind == "network" and "Couldn't reach a local server" in e.value.message
    assert built == []


def test_ai_chat_run_cloud_calls_a_tool_on_the_stand_in(data, standin):
    from server.agent import run_cloud

    s = standin("good")
    backend = point(data, s.address)
    ran = []

    def call_tool(name, arguments):
        ran.append(name)
        return "done", None

    tools = [{"name": "queue_status", "description": "What is queued.",
              "inputSchema": {"type": "object", "properties": {}}}]
    try:
        run_cloud("What's in the queue?", [], tools, call_tool, backend)
    except Exception:
        pass  # the stand-in calls the tool on every turn; only the call matters here
    assert ran and ran[0] == "queue_status"


# ---- the Test button -------------------------------------------------------------


def messages(result):
    return [(s["id"], s["ok"], s["message"]) for s in result["steps"]]


def test_test_button_all_green(data, standin):
    s = standin("good")
    ls.update(data, address=s.address, model="standin-7b-instruct")
    result = ls.run_test(data)
    assert result["ok"] is True and result["summary"] == ls.ALL_OK
    assert messages(result) == [
        ("reachable", True, ls.REACHABLE.format(where=f"127.0.0.1:{s.port}")),
        ("models", True, "Found 2 models."),
        ("json", True, ls.JSON_OK.format(model="standin-7b-instruct")),
        ("tools", True, ls.TOOLS_OK.format(model="standin-7b-instruct")),
    ]
    assert ls.tools_known(data, "standin-7b-instruct") is True


def test_test_button_no_tools(data, standin):
    s = standin("no_tools")
    ls.update(data, address=s.address, model="standin-small")
    result = ls.run_test(data)
    assert result["ok"] is False and result["summary"] == ls.JSON_ONLY
    assert result["steps"][3] == {"id": "tools", "ok": False, "message": ls.NO_TOOLS.format(model="standin-small")}
    assert ls.tools_known(data, "standin-small") is False


def test_test_button_prose(data, standin):
    s = standin("prose")
    ls.update(data, address=s.address, model="standin-small")
    result = ls.run_test(data)
    assert result["steps"][2]["message"] == ls.NO_JSON.format(model="standin-small")
    assert result["summary"] == ls.NO_JSON.format(model="standin-small")
    assert result["steps"][3]["ok"] is False


def test_test_button_not_running(data):
    port = closed_port()
    ls.update(data, address=f"http://127.0.0.1:{port}", model="m")
    result = ls.run_test(data)
    assert messages(result) == [("reachable", False, http.NOT_RUNNING_AT.format(where=f"127.0.0.1:{port}"))]


def test_test_button_small_context(data, standin):
    s = standin("small_context")
    ls.update(data, address=s.address, model="standin-small")
    assert ls.run_test(data)["steps"][2]["message"] == http.CONTEXT_TOO_SMALL


def test_test_button_when_the_prompt_is_cut(data, standin):
    """Ollama's /v1 at 4,096: every answer is a 200, and the Test said all was well."""
    pytest.importorskip("fastapi")
    from server.local_server_api import chat_turn

    s = standin("cuts")
    ls.update(data, address=s.address, model="standin-small")
    result = ls.run_test(data, chat=chat_turn())
    assert result["ok"] is False and result["summary"] == http.CONTEXT_TOO_SMALL
    assert messages(result)[2:] == [("json", False, http.CONTEXT_TOO_SMALL), ("tools", False, ls.TOOLS_SHORT)]
    assert ls.context_short(data, "standin-small") is True
    assert ls.tools_known(data, "standin-small") is None  # not "this model can't"
    s.mode = "good"
    assert ls.run_test(data, chat=chat_turn())["ok"] is True
    assert ls.context_short(data, "standin-small") is False


def test_test_button_sends_ai_chats_whole_tool_list(data, standin):
    from server.agent import box_tools, tool_specs
    pytest.importorskip("fastapi")
    from server.local_server_api import chat_turn
    from server.mcp import TOOLS

    s = standin("good")
    ls.update(data, address=s.address, model="standin-small")
    assert ls.run_test(data, chat=chat_turn())["ok"] is True
    assert s.requests[-1]["body"]["tools"] == tool_specs(box_tools(TOOLS, False))


def test_test_summary_when_already_in_use(data, standin):
    s = standin("good")
    ls.update(data, address=s.address, model="standin-small")
    assert ls.run_test(data, in_use="standin-small")["summary"] == ls.ALL_OK_IN_USE
    assert ls.run_test(data, in_use="standin-7b-instruct")["summary"] == ls.ALL_OK


def test_test_button_empty_and_missing_model(data, standin):
    s = standin("empty")
    ls.update(data, address=s.address, model="standin-small")
    assert ls.run_test(data)["summary"] == ls.NO_MODELS
    s2 = standin("good")
    ls.update(data, address=s2.address, model="gone-model")
    assert ls.run_test(data)["summary"] == ls.MODEL_GONE.format(model="gone-model")


def test_a_server_whose_model_names_cannot_be_used_is_not_called_empty(data, standin):
    s = standin("path_names")
    ls.update(data, address=s.address)
    out = ls.run_test(data)
    assert out["summary"] == ls.BAD_NAMES and "--alias" in ls.BAD_NAMES
    assert [(step["id"], step["ok"]) for step in out["steps"]] == [("reachable", True), ("models", False)]


def test_test_button_key_refused(data, standin):
    s = standin("needs_key")
    ls.update(data, address=s.address, model="standin-small")
    # Said in the section itself, so it points "above", not at Settings.
    assert ls.run_test(data)["summary"] == ls.KEY_NEEDED_HERE
    keys.save_key(data, "local_server", "another-key")
    assert ls.run_test(data)["summary"] == http.KEY_REFUSED
    keys.save_key(data, "local_server", KEY)
    assert ls.run_test(data)["ok"] is True


def test_test_button_public_address(data):
    ls.save(data, {"address": "http://8.8.8.8:1234", "model": "m"})
    assert ls.run_test(data)["summary"] == ls.NOT_ALLOWED


def test_store_survives_junk_and_keeps_defaults(data):
    (data / ls.FILE).write_text("{not json", encoding="utf-8")
    assert ls.load(data)["address"] == ls.DEFAULT_ADDRESS
    ls.save(data, {"address": "http://127.0.0.1:1", "model": "bad model name!", "tested": {"x": "y"}})
    saved = ls.load(data)
    assert saved["model"] == "" and saved["tested"] == {}


def _finalists():
    from core.models import ClipCandidate

    return [ClipCandidate(start=0.0, end=20.0, score=80, hook="first"),
            ClipCandidate(start=30.0, end=50.0, score=70, hook="second")]


def _steps_after_picking(llm):
    """The two steps that can manage without the AI: the order and the titles."""
    from analysis import fusion, metadata
    from core.models import Segment

    segments = [Segment(start=0.0, end=20.0, text="one"), Segment(start=30.0, end=50.0, text="two")]
    return [lambda: fusion._rerank(_finalists(), segments, llm),
            lambda: metadata.generate_metadata_batch(_finalists(), segments, "Stream", llm),
            lambda: metadata.generate_metadata(_finalists()[0], segments, "Stream", llm)]


def test_a_server_gone_after_the_moments_were_picked_stops_the_job(data, standin):
    pytest.importorskip("numpy")
    s = standin("good")
    backend = point(data, s.address)
    s.stop()
    for step in _steps_after_picking(backend):
        with pytest.raises(LLMError) as e:
            step()
        assert "Couldn't reach a local server" in e.value.message


def test_an_unusable_order_or_title_and_every_other_ai_still_go_on(data, standin):
    pytest.importorskip("numpy")
    from llm.base import LLMBackend

    class Gone(LLMBackend):  # Ollama and the cloud: as they were
        name = "ollama/gemma:7b"

        def generate(self, prompt, *, json_mode=False):
            raise LLMError("network", "gone")

    for llm in (point(data, standin("prose").address), Gone()):
        for step in _steps_after_picking(llm):
            assert step()


def test_section_sentences_point_above():
    """Inside the Local server section a sentence names the place by "above";
    a job and AI Chat keep "Settings > Advanced settings"."""
    for job_said in (http.KEY_NEEDED, http.MODEL_NOT_FOUND, http.NOT_OPENAI, ls.NAME_NOT_FOUND):
        here = ls.said_here(job_said)
        assert "Settings > Advanced settings" in job_said and "Settings" not in here and "above" in here
    assert ls.said_here("anything else") == "anything else"
    assert ls.found(1) == "Found 1 model." and ls.found(3) == "Found 3 models."
    assert "Open LM Studio" not in http.NOT_RUNNING_AT  # never a nudge to install one
