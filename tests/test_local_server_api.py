"""Settings > Advanced settings > Local server over HTTP (#363), and where it
meets the rest of the app: GET /ai, the AI card's activate, AI Chat's picker
and check, preflight and the job check. A stand-in server on 127.0.0.1."""

import socket
import sys
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

sys.path.insert(0, str(Path(__file__).resolve().parent / "fakes"))

from fastapi import FastAPI
from fastapi.testclient import TestClient
from openai_standin import KEY, StandIn

from core.state import StateDB
from llm.providers import http, keys
from llm.providers import local_server as ls
from llm.providers.adapters import chat_completions
from llm.providers.base import LLMError
from server import agent_box, ai_api, local_server_api

SECRET = "s" * 43
OK = {"X-Clips-Kitty-Session": SECRET}
SETTINGS = "# quick setup\nmodel: gemma:7b\nchannel: \n"


def closed_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Env:
    def __init__(self, tmp_path, monkeypatch):
        monkeypatch.setattr(http, "sleep", lambda s: None)
        monkeypatch.setattr(ls, "OWN_PORTS", set())
        chat_completions._working_format.clear()
        self.data = tmp_path / "data"
        self.data.mkdir()
        self.settings = tmp_path / "settings.yaml"
        self.settings.write_text(SETTINGS, encoding="utf-8")
        self.config = {"llm": {"backend": "ollama/gemma:7b", "data_dir": str(self.data),
                               "ollama_host": f"http://127.0.0.1:{closed_port()}"}}
        self.db = lambda: StateDB(tmp_path / "state.db")
        app = FastAPI()
        ai_api.install(app, config=self.config, db=self.db, data_dir=self.data, settings_path=self.settings)
        local_server_api.install(app, config=self.config, db=self.db, data_dir=self.data,
                                 settings_path=self.settings, session_secret=SECRET,
                                 ai_status=app.state.ai_status)
        self.client = TestClient(app, base_url="http://127.0.0.1")
        self.servers = []

    def standin(self, mode="good"):
        s = StandIn(mode).start()
        self.servers.append(s)
        return s

    def get(self, path):
        return self.client.get(path, headers=OK)

    def put(self, path, body):
        return self.client.put(path, json=body, headers=OK)

    def post(self, path, body):
        return self.client.post(path, json=body, headers=OK)

    def model_line(self) -> str:
        return next(line for line in self.settings.read_text(encoding="utf-8").splitlines()
                    if line.startswith("model:"))


@pytest.fixture
def env(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch)
    yield e
    for s in e.servers:
        s.stop()


ROUTES = [("get", "/ai/local-server", None), ("put", "/ai/local-server", {"address": "127.0.0.1:1"}),
          ("put", "/ai/local-server/key", {"api_key": "x"}), ("delete", "/ai/local-server/key", None),
          ("get", "/ai/local-server/models", None), ("post", "/ai/local-server/test", {}),
          ("post", "/ai/local-server/use", {"on": True})]


@pytest.mark.parametrize("method, path, body", ROUTES)
def test_every_route_needs_the_session_and_the_apps_origin(env, method, path, body):
    kw = {"json": body} if body is not None else {}
    assert getattr(env.client, method)(path, **kw).status_code == 403
    assert getattr(env.client, method)(path, headers={**OK, "Origin": "https://example.com"}, **kw).status_code == 403


def test_defaults_and_ai_card_untouched(env):
    view = env.get("/ai/local-server").json()
    assert view["address"] == "http://127.0.0.1:1234" and view["model"] == "" and view["in_use"] is False
    status = env.client.get("/ai").json()
    assert status["active"] == {"provider": "ollama", "model": "gemma:7b", "local": True}
    assert status["local_server"] == {"label": "Local server", "model": "", "in_use": False}
    assert "local_server" not in [p["id"] for p in status["providers"]]


def test_public_address_refused_and_not_saved(env):
    r = env.put("/ai/local-server", {"address": "8.8.8.8:1234"})
    assert r.status_code == 400 and r.json()["detail"] == ls.NOT_ALLOWED
    assert env.get("/ai/local-server").json()["address"] == "http://127.0.0.1:1234"


def test_bad_model_name_refused(env):
    r = env.put("/ai/local-server", {"model": "bad name\nmodel: x"})
    assert r.status_code == 400 and r.json()["detail"] == ls.BAD_MODEL_NAME


def test_key_never_comes_back(env):
    r = env.put("/ai/local-server/key", {"api_key": KEY})
    assert r.status_code == 200
    assert KEY not in r.text and r.json()["has_key"] is True and r.json()["key_tail"] == KEY[-4:]
    for path in ("/ai/local-server", "/ai"):
        assert KEY not in env.client.get(path, headers=OK).text
    assert env.put("/ai/local-server/key", {"api_key": " "}).json()["detail"] == local_server_api.ENTER_KEY
    assert env.client.delete("/ai/local-server/key", headers=OK).json()["has_key"] is False


def test_models_test_and_use_on_then_off(env):
    s = env.standin("good")
    env.put("/ai/local-server", {"address": s.address, "model": "standin-7b-instruct"})
    models = env.get("/ai/local-server/models").json()["models"]
    assert [m["id"] for m in models] == ["standin-7b-instruct", "standin-small"]
    result = env.post("/ai/local-server/test", {}).json()
    assert result["ok"] is True and result["summary"] == ls.ALL_OK

    on = env.post("/ai/local-server/use", {"on": True}).json()
    assert on["active"] == {"provider": "local_server", "model": "standin-7b-instruct", "local": False,
                            "server": True}
    assert env.model_line() == "model: local_server/standin-7b-instruct"
    assert env.config["llm"]["backend"] == "local_server/standin-7b-instruct"
    assert ls.load(env.data)["previous_backend"] == "ollama/gemma:7b"

    # Changing the model while in use: the app's model follows.
    env.put("/ai/local-server", {"model": "standin-small"})
    assert env.config["llm"]["backend"] == "local_server/standin-small"

    off = env.post("/ai/local-server/use", {"on": False}).json()
    assert off["active"]["provider"] == "ollama" and off["active"]["model"] == "gemma:7b"
    assert env.model_line() == "model: gemma:7b"


def test_turning_off_goes_back_to_a_cloud_choice_only_while_its_key_is_there(env):
    env.put("/ai/local-server", {"address": "http://127.0.0.1:1234", "model": "m"})
    env.config["llm"]["backend"] = "openrouter/some/model"
    env.post("/ai/local-server/use", {"on": True})
    keys.save_key(env.data, "openrouter", "sk-or-v1-" + "ab" * 32)
    assert env.post("/ai/local-server/use", {"on": False}).json()["active"]["provider"] == "openrouter"
    env.post("/ai/local-server/use", {"on": True})
    keys.wipe_key(env.data, "openrouter")
    assert env.post("/ai/local-server/use", {"on": False}).json()["active"]["provider"] == "ollama"


def test_turning_on_needs_a_model(env):
    r = env.post("/ai/local-server/use", {"on": True})
    assert r.status_code == 400 and r.json()["detail"] == ls.PICK_MODEL


def test_ai_card_choice_turns_it_off_and_activate_cannot_turn_it_on(env):
    env.put("/ai/local-server", {"model": "m"})
    env.post("/ai/local-server/use", {"on": True})
    r = env.client.post("/ai/activate", json={"provider": "local_server", "model": "m"})
    assert r.status_code == 400
    env.client.post("/ai/activate", json={"provider": "ollama", "model": "gemma:7b"})
    assert env.get("/ai/local-server").json()["in_use"] is False
    assert env.client.get("/ai").json()["local_server"]["in_use"] is False


def test_models_route_when_nothing_runs(env):
    port = closed_port()
    env.put("/ai/local-server", {"address": f"http://127.0.0.1:{port}"})
    r = env.get("/ai/local-server/models")
    assert r.status_code == 409 and r.json()["detail"] == http.NOT_RUNNING_AT.format(where=f"127.0.0.1:{port}")


def test_changing_the_address_says_the_model_is_not_there(env):
    s = env.standin("good")
    env.put("/ai/local-server", {"address": s.address, "model": "standin-small"})
    env.post("/ai/local-server/use", {"on": True})
    assert env.get("/ai/local-server/models").json()["notice"] == ""
    env.put("/ai/local-server", {"model": "other-model"})
    assert env.get("/ai/local-server/models").json()["notice"] == ls.MODEL_GONE.format(model="other-model")
    # Said, never swapped for another model.
    assert env.config["llm"]["backend"] == "local_server/other-model"


def test_another_host_or_port_forgets_the_key_and_the_tests(env):
    address = "http://127.0.0.1:1234"
    env.put("/ai/local-server", {"address": address, "model": "m"})
    env.put("/ai/local-server/key", {"api_key": KEY})
    ls.record_test(env.data, address, "m", True, True)
    # The same server written another way, and another model: both are kept.
    for same in ({"address": "localhost:1234/v1"}, {"address": "http://127.0.0.1:1234/"}, {"model": "n"}):
        view = env.put("/ai/local-server", same).json()
        assert view["has_key"] is True and view["tested"]["m"]["json"] is True
    # A refused address changes nothing.
    assert env.put("/ai/local-server", {"address": "http://8.8.8.8:1234"}).status_code == 400
    assert env.get("/ai/local-server").json()["has_key"] is True
    for other in ("http://127.0.0.1:1235", "http://192.168.1.20:1235"):
        view = env.put("/ai/local-server", {"address": other}).json()
        assert view["has_key"] is False and view["tested"] == {} and not keys.load_key(env.data, "local_server")
        env.put("/ai/local-server/key", {"api_key": KEY})
        ls.record_test(env.data, other, "m", True, True)


def test_a_test_that_ends_after_the_address_changed_is_not_kept(env, monkeypatch):
    s = env.standin("needs_key")
    env.put("/ai/local-server", {"address": s.address, "model": "standin-small"})
    env.put("/ai/local-server/key", {"api_key": KEY})
    real = chat_completions.generate

    def moved_meanwhile(*a, **kw):
        env.put("/ai/local-server", {"address": "http://127.0.0.1:1"})
        env.put("/ai/local-server/key", {"api_key": "the-new-servers-key"})
        return real(*a, **kw)

    monkeypatch.setattr(chat_completions, "generate", moved_meanwhile)
    assert env.post("/ai/local-server/test", {}).json()["ok"] is True
    assert env.get("/ai/local-server").json()["tested"] == {}
    assert {r["auth"] for r in s.requests} == {f"Bearer {KEY}"}  # never the other server's key


def test_a_local_name_is_not_looked_up_to_show_the_section_and_not_found_is_said(env, monkeypatch):
    ls.save(env.data, {"address": "http://studio-pc.local:1234", "model": "m"})
    asked = []

    def gone(name, port):
        asked.append(name)
        raise socket.gaierror(11001, "getaddrinfo failed")

    monkeypatch.setattr(ls, "resolver", gone)
    view = env.get("/ai/local-server").json()
    assert view["loopback"] is False and asked == []
    r = env.get("/ai/local-server/models")
    assert r.status_code == 400 and r.json()["detail"] == ls.NAME_NOT_FOUND_HERE
    assert env.post("/ai/local-server/test", {}).json()["summary"] == ls.NAME_NOT_FOUND_HERE
    with pytest.raises(LLMError) as e:
        ls.LocalServerBackend("m", env.data).generate("x")
    assert e.value.message == ls.NAME_NOT_FOUND and e.value.kind == "network"
    # Found, but only at a public address: that is what "not allowed" means.
    monkeypatch.setattr(ls, "resolver", lambda n, p: ["8.8.8.8"])
    assert env.post("/ai/local-server/test", {}).json()["summary"] == ls.NOT_ALLOWED


def test_models_left_out_for_their_names_are_said(env):
    s = env.standin("path_names")
    env.put("/ai/local-server", {"address": s.address})
    out = env.get("/ai/local-server/models").json()
    assert out == {"models": [], "notice": ls.BAD_NAMES, "note": ""}
    s2 = env.standin("some_bad_names")
    env.put("/ai/local-server", {"address": s2.address})
    out = env.get("/ai/local-server/models").json()
    assert len(out["models"]) == 2 and out["notice"] == "" and out["note"] == ls.SOME_BAD_NAMES


def test_saving_the_key_asks_for_ai_chats_list_again(env):
    s = env.standin("needs_key")
    env.put("/ai/local-server", {"address": s.address, "model": "standin-small"})
    picker = box(env)

    def group():
        return next(g for g in picker.groups() if g["id"] == "local_server")

    assert group()["message"] and not group()["models"]
    env.put("/ai/local-server/key", {"api_key": KEY})
    assert group()["models"] and not group()["message"]


def test_summary_while_in_use_does_not_say_turn_it_on(env):
    s = env.standin("good")
    env.put("/ai/local-server", {"address": s.address, "model": "standin-small"})
    env.post("/ai/local-server/use", {"on": True})
    assert env.post("/ai/local-server/test", {}).json()["summary"] == ls.ALL_OK_IN_USE


@pytest.mark.parametrize("model", ["m:", "a/b:", ":"])
def test_a_model_name_settings_yaml_cannot_hold_is_refused(env, model):
    yaml = pytest.importorskip("yaml")
    r = env.put("/ai/local-server", {"model": model})
    assert r.status_code == 400 and r.json()["detail"] == ls.BAD_MODEL_NAME
    assert not ls.valid_model("m\n")
    for good in ("a:b", "org/m@q4", "-m", "@m", "m+x", "gemma4:e4b"):
        assert ls.valid_model(good)
        assert yaml.safe_load(f"model: local_server/{good}\n")["model"] == f"local_server/{good}"


def test_the_pages_own_port_in_development_is_refused(env, monkeypatch):
    monkeypatch.setenv("ELECTRON_RENDERER_URL", "http://localhost:5280")
    r = env.put("/ai/local-server", {"address": "http://127.0.0.1:5280"})
    assert r.status_code == 400 and r.json()["detail"] == ls.OWN_PORT


# ---- AI Chat's picker and check (server/agent_box.py) -----------------------------


def box(env):
    return agent_box.Box(config=env.config, db=env.db, data_dir=env.data,
                         ollama_host=env.config["llm"]["ollama_host"], list_models=lambda pid: [])


def test_picker_lists_the_server_and_never_self_picks_it(env):
    s = env.standin("good")
    ls.update(env.data, address=s.address, model="standin-7b-instruct")
    b = box(env)
    groups = b.groups()
    server = next(g for g in groups if g["id"] == "local_server")
    assert server["local"] is False
    assert [m["spec"] for m in server["models"]] == ["local_server/standin-7b-instruct", "local_server/standin-small"]
    assert server["models"][0]["note"] == agent_box.LOCAL_SERVER_UNTESTED
    # Not the app's model, not the box's choice: never the default by itself.
    assert not b.default(groups).startswith("local_server/")


def test_no_tools_server_model_is_kept_and_refused_never_swapped_for_ollama(env):
    s = env.standin("no_tools")
    ls.update(env.data, address=s.address, model="standin-small")
    ls.run_test(env.data)
    env.config["llm"]["backend"] = "local_server/standin-small"
    b = box(env)
    groups = b.groups()
    groups[0]["models"] = [{"spec": "ollama/gemma4:e4b", "name": "gemma4:e4b", "tools": True, "note": ""}]
    assert b.default(groups) == "local_server/standin-small"
    checked = b.check()
    assert checked["ready"] is False and checked["settings"] == "local_server"
    assert checked["reason"] == ls.NO_TOOLS.format(model="standin-small")


def test_check_ready_and_not_running(env):
    s = env.standin("good")
    ls.update(env.data, address=s.address, model="standin-7b-instruct")
    b = box(env)
    assert b.check("local_server/standin-7b-instruct")["ready"] is True
    s.stop()
    env.servers.remove(s)
    checked = b.check("local_server/standin-7b-instruct")
    assert checked["ready"] is False and "Couldn't reach a local server" in checked["reason"]


def test_picker_follows_a_new_test_result_and_a_stopped_server_at_once(env):
    s = env.standin("good")
    ls.update(env.data, address=s.address, model="standin-small")
    b = box(env)
    assert all(m["tools"] for m in b._server_group()["models"])
    asked = len(s.requests)
    b._server_group()
    assert len(s.requests) == asked  # the list itself is kept
    ls.record_test(env.data, s.address, "standin-small", True, False)
    small = next(m for m in b._server_group()["models"] if m["name"] == "standin-small")
    assert small["tools"] is False
    s.stop()
    env.servers.remove(s)
    assert b._server_group()["message"] == http.NOT_RUNNING


def test_check_refuses_a_model_whose_context_is_too_short(env):
    s = env.standin("cuts")
    ls.update(env.data, address=s.address, model="standin-small")
    ls.run_test(env.data)
    checked = box(env).check("local_server/standin-small")
    assert checked["ready"] is False and checked["reason"] == http.CONTEXT_TOO_SMALL


# ---- preflight and the job check --------------------------------------------------


def test_preflight_branch(env):
    from core import preflight

    s = env.standin("good")
    ls.update(env.data, address=s.address, model="standin-small")
    ok = preflight.check_local_server("standin-small", env.data)
    assert ok.ok and ok.detail == "Local server · standin-small"
    ls.update(env.data, address=f"http://127.0.0.1:{closed_port()}")
    down = preflight.check_local_server("standin-small", env.data)
    assert not down.ok and "Advanced settings" in down.fix


def test_job_check_stops_before_download_and_skips_like_ollamas(env):
    from server.jobs import Worker

    class DB:
        def shorts_made(self, vid):
            return False

    ls.update(env.data, address=f"http://127.0.0.1:{closed_port()}", model="m")
    cfg = {"backend": "local_server/m", "data_dir": str(env.data)}
    with pytest.raises(LLMError) as e:
        Worker._check_local_server(DB(), "vid", cfg, {})
    assert e.value.kind == "network" and "127.0.0.1" not in e.value.message
    (env.data / ls.FILE).write_text("{broken", encoding="utf-8")
    with pytest.raises(LLMError) as e:
        Worker._check_local_server(DB(), "vid", cfg, {})
    assert e.value.message == ls.NOT_SET_UP
    Worker._check_local_server(DB(), "vid", cfg, {"pipeline": "x"})  # a plugin pipeline: no model needed
    Worker._check_local_server(DB(), "vid", {"backend": "ollama/gemma:7b"}, {})  # Ollama: untouched


def test_models_activate_refuses_a_local_server_tag(tmp_path):
    pytest.importorskip("yaml")
    pytest.importorskip("numpy")
    pytest.importorskip("yt_dlp")
    import shutil

    from main import BUNDLED_CONFIG, load_config
    from server.api import create_app

    root = Path(__file__).resolve().parent.parent
    settings = tmp_path / "settings.yaml"
    shutil.copy(root / "config" / "settings.yaml", settings)
    config = load_config(BUNDLED_CONFIG)
    config["paths"]["data_dir"] = str(tmp_path / "data")
    config["llm"]["ollama_host"] = f"http://127.0.0.1:{closed_port()}"  # Ollama lists nothing
    client = TestClient(create_app(config, settings), base_url="http://127.0.0.1")
    before = settings.read_text(encoding="utf-8")
    r = client.post("/models/activate", json={"tag": "local_server/m"})
    assert r.status_code == 400
    assert settings.read_text(encoding="utf-8") == before


# ---- AI Chat's own pick and the switch ---------------------------------------


def _on(env, s):
    env.put("/ai/local-server", {"address": s.address, "model": "standin-7b-instruct"})
    assert env.post("/ai/local-server/use", {"on": True}).status_code == 200


def test_the_switch_moves_ai_chat_from_a_hand_picked_model_and_back(env):
    b = box(env)
    b.choose("ollama/gemma4:e4b")
    _on(env, env.standin("good"))
    assert b.current() == "local_server/standin-7b-instruct"
    assert b.check()["model"] == "local_server/standin-7b-instruct"
    # A restart: nothing of it is only in memory.
    assert box(env).current() == "local_server/standin-7b-instruct"
    env.post("/ai/local-server/use", {"on": False})
    assert b.current() == "ollama/gemma4:e4b"


@pytest.mark.parametrize("leave", [
    lambda env: env.post("/ai/local-server/use", {"on": False}),
    lambda env: env.client.post("/ai/activate", json={"provider": "ollama", "model": "gemma:7b"}),
])
@pytest.mark.parametrize("picked_before_turning_on", [True, False])
def test_leaving_the_server_takes_ai_chat_off_a_server_model_picked_by_hand(env, leave, picked_before_turning_on):
    b = box(env)
    if picked_before_turning_on:
        b.choose("local_server/standin-small")
    _on(env, env.standin("good"))
    if not picked_before_turning_on:
        b.choose("local_server/standin-small")
        assert b.current() == "local_server/standin-small"
    assert leave(env).status_code == 200
    assert b.current() == "ollama/gemma:7b"


def test_ai_chats_own_pick_still_counts_while_the_server_is_on_until_the_next_time(env):
    b = box(env)
    _on(env, env.standin("good"))
    b.choose("ollama/gemma4:e4b")
    env.put("/ai/local-server", {"model": "standin-small"})
    assert b.current() == "ollama/gemma4:e4b"
    b.choose("local_server/standin-7b-instruct")
    env.put("/ai/local-server", {"model": "standin-7b-instruct"})
    assert b.current() == "local_server/standin-7b-instruct"
    env.put("/ai/local-server", {"model": "standin-small"})
    assert b.current() == "local_server/standin-small"
    b.choose("ollama/gemma4:e4b")
    env.post("/ai/local-server/use", {"on": False})
    env.post("/ai/local-server/use", {"on": True})
    assert b.current() == "local_server/standin-small"


def test_an_emptied_address_is_refused_with_its_own_words(env):
    r = env.put("/ai/local-server", {"address": "  "})
    assert r.status_code == 400 and r.json()["detail"] == ls.BAD_ADDRESS
