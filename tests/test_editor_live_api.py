"""Editor suite step KL: the live routes (server/editor_live_api.py).

- The bridge routes need the bridge secret and no Origin at all; without a
  secret they are off. The secret never appears in an answer.
- The page's routes need the session, like every editor route.
- GET /editor/live/{id} says why a change isn't live.
- A refusal is a 409 with its reason and plain sentence; a kittyPatch is
  never taken from the session route.
- create_app wires it all when the engine is given the secret."""

from __future__ import annotations

import threading

import pytest

from kitty_editor import live, registry

SECRET = "b" * 64
SESSION = "s" * 64


@pytest.fixture
def app_env(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from plugins import session
    from server import editor_live_api

    monkeypatch.setattr(session, "matches", lambda secret, given: given == secret)
    data = tmp_path / "data"
    project = registry.save(data, {"schema": registry.SCHEMA, "id": registry.new_id(), "name": "Clip",
                                   "kind": "clip", "state": "ready", "exports": [], "notes": []})
    project_dir = registry.folder(data, project["id"]) / "p" / "Clip"
    project_dir.mkdir(parents=True)
    registry.update(data, project["id"], lambda m: m.update(project_dir=str(project_dir)))
    app = FastAPI()
    bridge = editor_live_api.install(app, data_dir=data, session_secret=SESSION, bridge_secret=SECRET)
    client = TestClient(app, base_url="http://127.0.0.1")
    return client, bridge, project["id"], str(project_dir)


def _bridge(**more):
    return {"X-Clips-Kitty-Bridge": SECRET, **more}


def _session(**more):
    return {"X-Clips-Kitty-Session": SESSION, **more}


def test_the_bridge_needs_its_secret_and_no_origin(app_env):
    client, bridge, pid, _ = app_env
    body = {"shown": None, "live": True, "hold": 0}
    assert client.post("/editor/live/bridge/poll", json=body).status_code == 403
    assert client.post("/editor/live/bridge/poll", json=body,
                       headers={"X-Clips-Kitty-Bridge": "x" * 64}).status_code == 403
    assert client.post("/editor/live/bridge/poll", json=body,
                       headers=_bridge(Origin="http://127.0.0.1:5173")).status_code == 403
    # The session secret doesn't open it.
    assert client.post("/editor/live/bridge/poll", json=body,
                       headers={"X-Clips-Kitty-Bridge": SESSION}).status_code == 403
    ok = client.post("/editor/live/bridge/poll", json=body, headers=_bridge())
    assert ok.status_code == 200 and ok.json() == {"jobs": [], "ai_apps": False}
    for answer in (ok, client.post("/editor/live/bridge/poll", json=body)):
        assert SECRET not in answer.text
    # Step K6: the route carries main's report of the switch to the bridge.
    bridge.set_ai_apps(True)
    told = dict(body, ai_apps=False, outside={"on": True, "reason": "serving"})
    assert client.post("/editor/live/bridge/poll", json=told, headers=_bridge()).json()["ai_apps"] is True
    assert bridge.outside() == {"ai_apps": True, "on": True, "reason": "serving"}
    bridge.set_ai_apps(False)


def test_without_a_secret_live_is_off(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from server import editor_live_api

    monkeypatch.delenv(editor_live_api.ENV, raising=False)
    app = FastAPI()
    assert editor_live_api.install(app, data_dir=tmp_path, session_secret=SESSION) is None
    client = TestClient(app, base_url="http://127.0.0.1")
    assert client.post("/editor/live/bridge/poll", json={}, headers=_bridge()).status_code == 404


def test_the_page_routes_need_the_session(app_env):
    client, bridge, pid, _ = app_env
    assert client.get(f"/editor/live/{pid}").status_code == 403
    assert client.get(f"/editor/live/{pid}", headers=_session(Origin="https://example.com")).status_code == 403
    assert client.get(f"/editor/live/{'0' * 32}", headers=_session()).status_code == 404
    assert client.get("/editor/live/nope", headers=_session()).status_code == 404


def test_why_a_change_is_not_live(app_env):
    client, bridge, pid, path = app_env
    state = lambda: client.get(f"/editor/live/{pid}", headers=_session()).json()  # noqa: E731
    assert state() == {"live": False, "reason": "not_polling"}
    bridge.poll({"shown": None, "live": False}, hold=0)
    assert state() == {"live": False, "reason": "no_live_editor"}
    bridge.poll({"shown": {"project_id": "x" * 32, "path": "D:/o"}, "live": True}, hold=0)
    assert state() == {"live": False, "reason": "not_shown"}
    bridge.poll({"shown": {"project_id": pid, "path": path, "ready": True}, "live": True}, hold=0)
    assert state() == {"live": True, "reason": ""}


def test_refusals_are_409_with_reason_and_sentence(app_env):
    client, bridge, pid, path = app_env
    apply = lambda body: client.post(f"/editor/live/{pid}/apply", json=body, headers=_session())  # noqa: E731
    # Not shown.
    r = apply({"commands": [{"op": "addTextClip"}], "rev": 1})
    assert r.status_code == 409 and r.json()["detail"]["reason"] == "not_live"
    bridge.poll({"shown": {"project_id": pid, "path": path, "ready": True}, "live": True}, hold=0)
    # Off the list, and a kittyPatch from the session route: refused before any job.
    for command in ({"op": "removeTimeline"}, {"op": "kittyPatch", "timelines": []},
                    {"op": "batch", "commands": [{"op": "kittyPatch", "timelines": []}]}):
        r = apply({"commands": [command], "rev": 1})
        assert r.status_code == 409 and r.json()["detail"] == {"reason": "not_allowed",
                                                               "message": live.MESSAGES["not_allowed"]}
    r = apply({"commands": [{"op": "addFont", "family": "F", "path": "C:/Windows/Fonts/arial.ttf"}], "rev": 1})
    assert r.status_code == 409 and r.json()["detail"]["reason"] == "path"
    assert bridge.poll({"shown": {"project_id": pid, "path": path}, "live": True}, hold=0)["jobs"] == []

    # The editor's own refusal, answered by a stand-in main process.
    def main():
        jobs = bridge.poll({"shown": {"project_id": pid, "path": path, "ready": True}, "live": True}, hold=5)["jobs"]
        for job in jobs:
            bridge.done({"job": job["job"], "ok": False, "error": {"code": "conflict", "rev": 12}})

    t = threading.Thread(target=main)
    t.start()
    r = apply({"commands": [{"op": "addTextClip"}, {"op": "setClipSpeed"}], "rev": 3})
    t.join(timeout=10)
    assert r.status_code == 409
    assert r.json()["detail"] == {"reason": "conflict", "message": live.MESSAGES["conflict"], "rev": 12}


def test_an_apply_goes_as_one_batch_and_answers_its_revisions(app_env):
    client, bridge, pid, path = app_env
    bridge.poll({"shown": {"project_id": pid, "path": path, "ready": True}, "live": True}, hold=0)
    seen = []

    def main():
        for _ in range(2):
            jobs = bridge.poll({"shown": {"project_id": pid, "path": path, "ready": True}, "live": True},
                               hold=5)["jobs"]
            for job in jobs:
                seen.append(job)
                if job["method"] == "host.live_read":
                    bridge.done({"job": job["job"], "ok": True, "result": {"rev": 7}})
                else:
                    bridge.done({"job": job["job"], "ok": True,
                                 "result": {"rev_before": 7, "rev_after": 8, "created_id": "c40"}})

    t = threading.Thread(target=main)
    t.start()
    r = client.post(f"/editor/live/{pid}/apply", headers=_session(),
                    json={"commands": [{"op": "addTextClip"}, {"op": "updateClip"}]})
    t.join(timeout=10)
    assert r.status_code == 200 and r.json() == {"rev_before": 7, "rev_after": 8, "created_id": "c40"}
    assert [j["method"] for j in seen] == ["host.live_read", "host.live_apply"]
    assert seen[1]["command"] == {"op": "batch", "commands": [{"op": "addTextClip"}, {"op": "updateClip"}]}
    assert seen[1]["rev"] == 7 and seen[1]["path"] == path


def test_create_app_wires_the_bridge(tmp_path, monkeypatch):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    pytest.importorskip("yaml")
    from fastapi.testclient import TestClient

    from main import BUNDLED_CONFIG, load_config
    from plugins import session
    from server.api import create_app

    monkeypatch.delenv("CLIPS_KITTY_SESSION_SECRET", raising=False)
    monkeypatch.setenv("CLIPS_KITTY_BRIDGE_SECRET", SECRET)
    config = load_config(BUNDLED_CONFIG)
    config["paths"]["data_dir"] = str(tmp_path / "data")
    client = TestClient(create_app(config, tmp_path / "settings.yaml"), base_url="http://127.0.0.1")
    own = session.path(tmp_path / "data").read_text(encoding="utf-8").strip()
    assert client.post("/editor/live/bridge/poll", json={"hold": 0}, headers=_bridge()).json() == {"jobs": [], "ai_apps": False}
    r = client.post(f"/editor/projects/{'0' * 32}/layout/apply_live", headers={"X-Clips-Kitty-Session": own})
    assert r.status_code == 404
