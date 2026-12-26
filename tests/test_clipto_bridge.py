"""The engine's end of the way to Clipto Mining's background browser
(server/clipto_bridge.py, server/clipto_api.py): one job at a time, answers
matched to their job, a plain reason for everything that was not done, and
nothing imported while it is not used."""

from __future__ import annotations

import json
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from server import clipto_bridge
from server.clipto_bridge import Bridge, BrowserError

ROOT = Path(__file__).resolve().parent.parent
MAIN = ROOT / "ui" / "src" / "main" / "campaignBrowser.ts"
SECRET = "b" * 64
VIEW = {"installed": {"chrome": True, "msedge": True}, "normal": "chrome", "blocked": {"msedge": True}, "signin_open": False}


class Desktop:
    """The desktop app: fetches each job and answers with `answer(job)`."""

    def __init__(self, bridge, answer):
        self.bridge, self.answer, self.jobs, self.on = bridge, answer, [], True
        bridge.poll(VIEW, hold=0)
        self.thread = threading.Thread(target=self.run, daemon=True)

    def run(self):
        while self.on:
            job = self.bridge.poll(VIEW, hold=0.1)["job"]
            if job:
                self.jobs.append(job)
                answer = self.answer(job)
                if answer is not None:
                    self.bridge.done({"job": job["job"], **answer})

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *_exc):
        self.on = False
        self.thread.join(5)


def test_a_job_goes_out_and_its_result_comes_back(capsys):
    bridge = Bridge()
    with Desktop(bridge, lambda job: {"ok": True, "result": {"joined": True, "already": False}}) as desktop:
        assert bridge.call("join", "chrome", uuid="u-1", name="A secret page name") == {"joined": True, "already": False}
        assert bridge.call("read", "msedge", uuid="u-2")
    [first, second] = desktop.jobs
    assert first == {"job": first["job"], "name": "join", "browser": "chrome", "limit_s": 90,
                     "args": {"uuid": "u-1", "name": "A secret page name"}}
    assert first["job"] != second["job"] and second["limit_s"] == 75
    # The log says what and how, and nothing of the page.
    said = capsys.readouterr().out
    assert "Clipto Mining: join: ok" in said and "secret" not in said and "u-1" not in said


@pytest.mark.parametrize("error,reason", [("signed_out", "signed_out"), ("robot_check", "robot_check"),
                                          ("<b>words from a page</b>", "changed"), (None, "changed")])
def test_a_job_not_done_says_why_in_known_words(error, reason):
    bridge = Bridge()
    with Desktop(bridge, lambda job: {"ok": False, "error": error}), pytest.raises(BrowserError) as e:
        bridge.call("read", "chrome", uuid="u")
    assert e.value.reason == reason


def test_nobody_there_is_said_at_once_and_a_late_answer_is_dropped(monkeypatch):
    monkeypatch.setitem(clipto_bridge.LIMITS, "read", 0.1)
    monkeypatch.setattr(clipto_bridge, "GRACE_S", 0.1)
    bridge = Bridge()
    with pytest.raises(BrowserError) as e:
        bridge.call("read", "chrome", uuid="u")
    assert e.value.reason == "no_app" and bridge.status()["here"] is False
    late = []
    with Desktop(bridge, lambda job: late.append(job["job"])):
        with pytest.raises(BrowserError) as e:
            bridge.call("read", "chrome", uuid="u")
    assert e.value.reason == "timeout" and len(late) == 1
    assert bridge.done({"job": late[0], "ok": True, "result": {}}) is False
    # A job nobody fetched is not handed out after its time.
    with pytest.raises(BrowserError):
        bridge.call("read", "chrome", uuid="u")
    assert bridge.poll(VIEW, hold=0) == {"job": None}
    # The answer to an old job is not taken for the next one.
    with Desktop(bridge, lambda job: bridge.done({"job": late[0], "ok": True, "result": {"old": 1}}) or
                 {"ok": True, "result": {"new": 1}}):
        monkeypatch.setitem(clipto_bridge.LIMITS, "read", 5)
        assert bridge.call("read", "chrome", uuid="u") == {"new": 1}


def test_one_job_at_a_time():
    bridge, go = Bridge(), threading.Event()
    with Desktop(bridge, lambda job: go.wait(5) and {"ok": True, "result": {"n": job["args"]["n"]}}) as desktop:
        got = []
        first = threading.Thread(target=lambda: got.append(bridge.call("read", "chrome", n=1)))
        first.start()
        while not desktop.jobs:
            time.sleep(0.01)
        with pytest.raises(BrowserError) as e:
            bridge.call("read", "chrome", n=2)
        assert e.value.reason == "busy"
        second = threading.Thread(target=lambda: got.append(bridge.call("read", "chrome", wait=5, n=3)))
        second.start()
        go.set()
        first.join(5)
        second.join(5)
        assert [job["args"]["n"] for job in desktop.jobs] == [1, 3]
    assert sorted(g["n"] for g in got) == [1, 3]        # which thread says so first is nobody's promise


def test_what_the_pc_has_is_forgotten_when_the_app_is_gone():
    now = [100.0]
    bridge = Bridge(clock=lambda: now[0])
    assert bridge.wait_here(0) is False
    bridge.poll(VIEW, hold=0)
    assert bridge.wait_here(0) is True
    assert bridge.status() == {"here": True, "installed": {"chrome": True, "msedge": True}, "normal": "chrome",
                               "blocked": {"chrome": False, "msedge": True}, "signin_open": False}
    now[0] += clipto_bridge.SEEN_S + 1
    assert bridge.status() == {"here": False, "installed": {"chrome": False, "msedge": False}, "normal": "",
                               "blocked": {"chrome": False, "msedge": False}, "signin_open": False}


def test_each_site_has_its_own_time_and_its_own_rests():
    bridge = Bridge()
    with Desktop(bridge, lambda job: {"ok": False, "error": "robot_check"} if "robot" in job["args"].get("uuid", "") else
                 {"ok": True, "result": {}}) as desktop:
        bridge.call("submit_page", "chrome", site="vyro", uuid="a")
        bridge.call("submit_page", "chrome", uuid="a")
        assert [job["limit_s"] for job in desktop.jobs] == [240, 90]

        def why(**args) -> str:
            try:
                bridge.call("read", "chrome", **args)
            except BrowserError as e:
                return e.reason
            return ""

        # Two robot checks on one site: that site rests, the other goes on.
        assert [why(site="vyro", uuid=u) for u in ("robot 1", "robot 1", "robot 2", "a")] == \
            ["robot_check", "resting", "robot_check", "resting"]
        assert why(uuid="a") == "" and why(uuid="robot 1") == "robot_check"
        bridge.call("sign_in", "chrome", site="vyro")
        assert why(site="vyro", uuid="a") == "" and why(uuid="robot 1") == "resting"


def test_how_long_a_campaign_still_rests_can_be_asked():
    now = [1000.0]
    bridge = Bridge(clock=lambda: now[0])
    assert bridge.rest_left("vyro", "a") == 0
    bridge._checked("vyro", "a")
    now[0] += 600
    assert (bridge.rest_left("vyro", "a"), bridge.rest_left("vyro", "b"), bridge.rest_left("content_rewards", "a")) == (3000, 0, 0)
    bridge._checked("vyro", "b")        # a second one within the hour: the whole site
    assert bridge.rest_left("vyro", "a") == bridge.rest_left("vyro", "c") == 6 * 3600
    now[0] += 6 * 3600
    assert bridge.rest_left("vyro", "a") == 0 and not bridge._rests("vyro", "a")


def test_a_long_job_is_no_sign_that_the_app_is_gone():
    """A slow page takes longer than SEEN_S, and the desktop app asks for nothing meanwhile."""
    now, seen = [100.0], []
    bridge = Bridge(clock=lambda: now[0])

    def slow(job):
        now[0] += clipto_bridge.SEEN_S + 30
        seen.append(bridge.status())
        return {"ok": True, "result": {}}

    with Desktop(bridge, slow):
        assert bridge.call("read", "chrome", uuid="u") == {}
    assert seen[0]["here"] is True and seen[0]["installed"]["chrome"] is True
    now[0] += clipto_bridge.SEEN_S + 1
    assert bridge.status()["here"] is False


def test_a_job_that_does_not_exist_is_a_mistake_here():
    for name, browser in (("pay", "chrome"), ("join", "firefox"), ("submit_page_vyro", "chrome")):
        with pytest.raises(ValueError):
            Bridge().call(name, browser)


def test_both_ends_know_the_same_jobs_and_reasons():
    source = MAIN.read_text(encoding="utf-8")
    limits = source[source.index("export const LIMITS"):]
    limits = dict(re.findall(r"(\w+): (\d+)", limits[:limits.index("\n}")]))
    assert {k: int(v) for k, v in limits.items()} == clipto_bridge.LIMITS
    reasons = source[source.index("export type Reason ="):source.index("export class Stop")]
    assert set(re.findall(r"'(\w+)'", reasons)) == set(clipto_bridge.REASONS)
    assert "BROWSERS: readonly Browser[] = ['chrome', 'msedge']" in source and clipto_bridge.BROWSERS == ("chrome", "msedge")


# ---- the routes -------------------------------------------------------------------------------------------


@pytest.fixture
def routes():
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from server import clipto_api

    def make(secret):
        app = FastAPI()
        return clipto_api.install(app, bridge_secret=secret), TestClient(app, base_url="http://127.0.0.1")

    return make


def test_only_the_desktop_app_reaches_the_bridge(routes):
    clipto, client = routes(SECRET)
    given = {"X-Clips-Kitty-Bridge": SECRET}
    for path, body in (("poll", {"hold": 0}), ("done", {"job": "x", "ok": False})):
        path = f"/clipto/bridge/{path}"
        assert client.post(path, json=body).status_code == 403
        assert client.post(path, json=body, headers={"X-Clips-Kitty-Bridge": "x" * 64}).status_code == 403
        assert client.post(path, json=body, headers={**given, "Origin": "http://127.0.0.1"}).status_code == 403
        assert client.post(path, json=body, headers=given).status_code == 200
    assert clipto.bridge.status()["here"] is True
    # The secret missing on the engine's side: off, not open.
    _clipto, client = routes("")
    assert client.post("/clipto/bridge/poll", json={"hold": 0}, headers={"X-Clips-Kitty-Bridge": ""}).status_code == 404


def test_a_job_over_the_routes(routes):
    clipto, client = routes(SECRET)
    given = {"X-Clips-Kitty-Bridge": SECRET}
    assert client.post("/clipto/bridge/poll", json={**VIEW, "hold": 0}, headers=given).json() == {"job": None}
    got = []
    caller = threading.Thread(target=lambda: got.append(clipto.bridge.call("check_sign_in", "chrome")))
    caller.start()
    job = client.post("/clipto/bridge/poll", json={**VIEW, "hold": 5}, headers=given).json()["job"]
    assert job["name"] == "check_sign_in" and job["args"] == {}
    answer = {"job": job["job"], "ok": True, "result": {"signed_in": True}}
    assert client.post("/clipto/bridge/done", json=answer, headers=given).json() == {"taken": True}
    assert client.post("/clipto/bridge/done", json=answer, headers=given).json() == {"taken": False}
    caller.join(5)
    assert got == [{"signed_in": True}]


def test_unused_nothing_of_it_is_imported():
    pytest.importorskip("fastapi")
    script = ("import sys, json\nfrom fastapi import FastAPI\nfrom server import clipto_api\n"
              f"c = clipto_api.install(FastAPI(), bridge_secret={SECRET!r})\n"
              "print(json.dumps(sorted(m for m in sys.modules if 'clipto' in m)))\n"
              "c.bridge\nprint('server.clipto_bridge' in sys.modules)")
    done = subprocess.run([sys.executable, "-c", script], cwd=ROOT, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    before, after = done.stdout.splitlines()[-2:]
    assert json.loads(before) == ["server.clipto_api"] and after == "True"
