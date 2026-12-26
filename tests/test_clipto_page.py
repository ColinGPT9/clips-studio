"""What the Watched channels page shows of Clipto Mining and asks for
(server/clipto_page.py, server/clipto_api.py): the box that turns it on, the
browser, signing in, one channel's list, and adding a campaign by hand. The
sites are the stand-ins on 127.0.0.1; the desktop app is played here."""

import json
import re
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fakes.campaign_sites_standin import CampaignSites, campaign
from fakes.content_rewards_standin import ContentRewards
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.state import StateDB
from server import clipto_api, clipto_page
from server import woopsocial_service as woop
from server.clipto_bridge import Bridge, BrowserError

SECRET = "s" * 40
HEAD = {"X-Clips-Kitty-Session": SECRET}
UI = Path(__file__).resolve().parent.parent / "ui" / "src" / "renderer" / "src"


class Desktop(Bridge):
    """The desktop app and the person at it: what the PC has, and how the
    browser answers."""

    def __init__(self):
        super().__init__()
        self.pc = {"here": True, "installed": {"chrome": True, "msedge": True}, "blocked": {"chrome": False, "msedge": False},
                   "normal": "msedge", "signin_open": False}
        self.jobs, self.answers = [], {}
        self.knows = {"chrome": False, "msedge": False}

    def status(self):
        return json.loads(json.dumps(self.pc))

    def wait_here(self, seconds):
        return self.pc["here"]

    def call(self, name, browser, /, *, wait=0.0, **args):
        self.jobs.append((name, browser, args))
        if reason := self.answers.get(name):
            raise BrowserError(reason)
        if name == "sign_in":
            self.pc["signin_open"] = True
            return {"started": True}
        if name == "check_sign_in":
            return {"signed_in": self.knows[browser]}
        return {"works": True}

    def done(self, name):
        return [(b, a) for n, b, a in self.jobs if n == name]


class Watcher:
    """The watched channels' thread, as far as the page knows it."""

    woken = 0

    def wake(self):
        self.woken += 1


class Told:
    def __init__(self):
        self.events = []

    def publish(self, event):
        self.events.append(event)


@pytest.fixture
def world(tmp_path, monkeypatch):
    monkeypatch.setattr(clipto_page, "WINDOW_EVERY_S", 0.01)
    monkeypatch.setattr("campaigns.lookup.Lookup._handle", lambda self, channel: "")
    with CampaignSites() as sites, ContentRewards(sites=sites) as cr:
        for name, value in {**sites.env(), **cr.env()}.items():
            monkeypatch.setenv(name, value)
        yield World(tmp_path, sites, cr, monkeypatch)


class World:
    def __init__(self, folder, sites, cr, monkeypatch):
        self.dir, self.sites, self.cr = folder, sites, cr
        self.db = StateDB(folder / "state.db")
        self.told, self.desktop, self.watcher, self.app = Told(), Desktop(), Watcher(), FastAPI()
        self.clipto = clipto_api.install(self.app, db=lambda: StateDB(folder / "state.db"), data_dir=folder,
                                         session_secret=SECRET, broadcaster=self.told, app_version="9.9", watcher=self.watcher)
        self.clipto._bridge = self.desktop
        self.clipto.look.web.every = 0.0
        self.http = TestClient(self.app, base_url="http://127.0.0.1:8765")

    def ask(self, method, path, body=None, status=200):
        answer = self.http.request(method, path, json=body, headers=HEAD)
        assert answer.status_code == status, answer.text
        return answer.json()

    def woop(self):
        woop.save_key(self.dir, "k" * 40)
        woop.save_settings(self.db, {"enabled": True})

    def watch(self, name="Moonpetal", platform="twitch", places=("youtube", "tiktok"), **more):
        return self.db.insert_watch(platform, more.pop("key", name.lower()), name=name,
                                    publish=json.dumps({"mode": "auto", "platforms": list(places)}), **more)

    def signed_in(self):
        self.db.set_clipto_signin("site", "ok")
        self.db.set_clipto_signin("api", "ok")


def _until(check, seconds=10.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.02)
    return False


# ---- the browser ------------------------------------------------------------------------------


def test_the_normal_browser_first_then_chrome_then_edge(world):
    pc = world.desktop.pc
    assert world.ask("GET", "/clipto/status")["browser"] == "msedge"
    pc["normal"] = ""
    assert world.ask("GET", "/clipto/status")["browser"] == "chrome"
    pc["normal"], pc["blocked"]["chrome"] = "chrome", True
    assert world.ask("GET", "/clipto/status")["browser"] == "msedge"
    pc["installed"] = {"chrome": False, "msedge": False}
    said = world.ask("GET", "/clipto/status")
    assert said["browser"] == "" and said["browsers"] == [] and said["problem"] == "Chrome or Edge has to be installed."
    pc["here"] = False
    assert world.ask("GET", "/clipto/status")["problem"] == "Clipto Mining needs the Clips Kitty desktop app."


def test_a_pc_that_blocks_it_is_noticed_before_the_switch(world):
    world.woop()
    world.signed_in()
    watch = world.watch()
    world.desktop.answers["try"] = "blocked"
    assert world.ask("POST", "/clipto/try")["problem"] == "This PC doesn't let apps use Edge. Pick Chrome."
    said = world.ask("PUT", f"/watches/{watch}/clipto", {"on": True, "agreed": True}, 409)
    assert said["detail"] == "This PC doesn't let apps use Edge. Pick Chrome."
    world.desktop.answers["check_sign_in"] = "blocked"
    world.ask("PATCH", "/clipto/settings", {"browser": "chrome"})
    assert world.ask("POST", "/clipto/try")["problem"] == "This PC doesn't let apps use a browser."
    assert world.db.get_watch(watch)["clipto"] == ""


@pytest.mark.parametrize("site", ["content_rewards", "vyro"])
def test_a_browser_picked_in_the_box_is_the_apps_only_once_signed_in(world, site):
    """It is the same for every channel, and those that run have to go on."""
    _connected(world)
    world.signed_in()
    world.db.set_clipto_signin("vyro", "ok")
    world.db.set_clipto_browser("chrome")
    edge, before = {"site": site, "browser": "msedge"}, {"site": "ok", "api": "ok", "vyro": "ok"}

    def closed():
        world.desktop.pc["signin_open"] = False
        assert _until(lambda: not world.ask("GET", "/clipto/status")["window_open"])
        return world.db.clipto_browser(), world.db.clipto_signin()

    world.clipto.page(8765)._works.clear()
    said = world.ask("GET", "/clipto/status?browser=msedge")
    assert (said["browser"], said["signed_in"], [s["state"] for s in said["sites"]]) == ("msedge", False, ["", ""])
    assert world.ask("POST", "/clipto/try", {"browser": "msedge"}) == {"problem": ""} and world.desktop.done("try") == [("msedge", {})]
    said = world.ask("POST", "/clipto/sign-in", edge)
    assert said["browser"] == "msedge" and world.desktop.done("sign_in")[-1][0] == "msedge"
    assert closed() == ("chrome", before)       # closed without signing in
    assert world.ask("GET", "/clipto/status")["browser"] == "chrome"
    world.desktop.knows["msedge"] = True
    world.ask("POST", "/clipto/sign-in", edge)
    assert closed() == ("msedge", {"site": "ok", "api": "ok", "vyro": "ended"} if site == "content_rewards" else {"site": "", "api": "ok", "vyro": "ok"})
    # The box has no React test harness: read in its source, as test_ui_steps.py does.
    assert "clipto.chooseBrowser" not in FILES[1].read_text(encoding="utf-8")


def test_another_browser_is_started_once_and_sign_in_does_not_wait_for_the_box(world):
    """Picking it looks at its sign-in; the box's own try waits for that and starts nothing more."""
    world.desktop.answers["try"] = "timeout"
    world.ask("PATCH", "/clipto/settings", {"browser": "chrome"})
    assert _until(lambda: world.desktop.done("check_sign_in") and world.ask("POST", "/clipto/try")["problem"] == "")
    # The button stays: a press while the browser starts for the first time was lost.
    box = FILES[1].read_text(encoding="utf-8")
    pick = box[box.index("setStatus(await clipto.status(0, b))"):]
    assert "await check()" not in pick[:pick.index("/>")] and "void check()" in pick[:pick.index("/>")]


def test_the_box_asks_until_the_picked_browser_was_looked_at():
    """Going back while the other browser still starts: the check of this one
    comes after that, later than the box's own try."""
    box = FILES[1].read_text(encoding="utf-8")
    # One site is enough to be signed in, and Vyro's window can still be open.
    assert "const waiting = status !== null && (status.window_open || !status.signed_in)" in box
    assert "seen?.browser === fresh.browser ? fresh : seen" in box


def test_the_press_waits_for_a_first_start_that_is_running(world):
    waits = []
    call = world.desktop.call
    world.desktop.call = lambda name, browser, /, *, wait=0.0, **a: (waits.append((name, wait)), call(name, browser, **a))[1]
    world.ask("POST", "/clipto/sign-in")
    assert waits == [("sign_in", 180)]          # longer than a check and a try before it may take


def test_stop_on_the_queue_says_that_a_campaigns_next_video_still_runs():
    source = (UI / "pages" / "Queue.tsx").read_text(encoding="utf-8")
    assert "mining ? ` ${t(\"With Clipto Mining on, a campaign's next new video still runs by itself.\")}` : ''" in source


def test_a_chosen_browser_that_was_uninstalled(world):
    world.woop()
    _connected(world)
    world.signed_in()
    watch = world.watch()
    world.db.set_clipto_browser("chrome")
    world.desktop.pc["installed"]["chrome"] = False
    said = world.ask("GET", "/clipto/status")
    assert (said["browser"], said["problem"], said["signed_in"]) == ("msedge", "", False)      # Chrome's sign-in isn't Edge's
    world.ask("PUT", f"/watches/{watch}/clipto", {"on": True, "agreed": True}, 409)
    assert world.db.clipto_browser() == "chrome" and world.db.clipto_signin()["site"] == "ok"  # only looked at
    world.desktop.knows["msedge"] = True
    world.ask("POST", "/clipto/sign-in")
    assert world.desktop.done("sign_in")[-1][0] == "msedge" and world.db.clipto_browser() == "msedge"
    world.desktop.pc["signin_open"] = False
    assert _until(lambda: world.ask("GET", "/clipto/status")["signed_in"])
    world.desktop.pc.update(here=False, installed={"chrome": False, "msedge": False})
    assert world.ask("GET", "/clipto/status")["browser"] == "msedge"       # the desktop app isn't there to say


def test_the_page_keeps_asking_while_the_desktop_app_is_slow(world):
    world.desktop.pc["here"] = False
    assert world.ask("GET", "/clipto/status")["here"] is False
    box = FILES[1].read_text(encoding="utf-8")
    assert "while (live.current && looking(seen)) seen = await clipto.status(5)" in box
    fold = FILES[0].read_text(encoding="utf-8")
    assert "useEffect(() => (on ? needBrowser() : undefined), [on])" in fold and "if (status.problem && !wait)" in fold


def test_another_browser_has_a_sign_in_of_its_own(world):
    world.signed_in()
    world.desktop.knows["chrome"] = True
    said = world.ask("PATCH", "/clipto/settings", {"browser": "chrome"})
    assert said["browser"] == "chrome" and said["signin"]["api"] == "ok"
    assert _until(lambda: world.desktop.done("check_sign_in"))
    assert _until(lambda: world.ask("GET", "/clipto/status")["signed_in"])
    world.ask("PATCH", "/clipto/settings", {"browser": "msedge"})
    assert _until(lambda: len(world.desktop.done("check_sign_in")) == 2)
    assert world.ask("GET", "/clipto/status")["signin"] == {"site": "", "api": "ok"}


# ---- signing in ----------------------------------------------------------------------------------


def _person_agrees(world, address, choose="write"):
    """The person on Content Rewards' own page, then back at our callback."""
    back = world.cr.approve(address, choose=choose)
    return world.http.get(back.split("8765", 1)[1])


def _closed(world):
    looks = len(world.desktop.done("check_sign_in"))
    world.desktop.pc["signin_open"] = False
    assert _until(lambda: len(world.desktop.done("check_sign_in")) > looks and not world.ask("GET", "/clipto/status")["window_open"])


def _connected(world):
    """The person let Clips Kitty connect, and closed the window."""
    world.ask("POST", "/clipto/sign-in")
    assert _person_agrees(world, world.desktop.done("sign_in")[0][1]["address"]).status_code == 200
    _closed(world)


def test_one_window_two_stops(world):
    world.desktop.knows["msedge"] = True
    said = world.ask("POST", "/clipto/sign-in")
    assert said["window_open"] and not said["signed_in"]
    [(browser, args)] = world.desktop.done("sign_in")
    assert browser == "msedge" and args["address"].startswith(world.cr.env()["CLIPS_KITTY_TEST_CR_ID_URL"] + "/oauth2/authorize?")
    page = _person_agrees(world, args["address"])
    assert page.status_code == 200 and f"url={world.sites.cr_url}" in page.text       # on to the site itself
    said = world.ask("GET", "/clipto/status")
    assert said["signin"] == {"site": "", "api": "ok"} and not said["signed_in"]       # both halves count
    assert world.ask("POST", "/clipto/sign-in", None, 409)["detail"] == "Close the sign-in window to go on."
    assert not world.desktop.done("check_sign_in")
    world.desktop.pc["signin_open"] = False
    assert _until(lambda: world.ask("GET", "/clipto/status")["signed_in"])
    text = json.dumps(world.told.events) + page.text
    assert not any(token in text for token in [*world.cr.access, *world.cr.refresh])


def test_from_the_close_on_the_row_says_that_it_looks(world):
    go, call = threading.Event(), world.desktop.call
    world.desktop.call = lambda name, *a, **k: (name != "check_sign_in" or go.wait(10)) and call(name, *a, **k)
    said = world.ask("POST", "/clipto/sign-in")
    assert said["window_open"] and not said["checking"]
    time.sleep(0.1)
    assert not world.ask("GET", "/clipto/status")["checking"]       # the window is still open
    world.desktop.pc["signin_open"] = False
    assert _until(lambda: world.ask("GET", "/clipto/status")["checking"])
    go.set()
    assert _until(lambda: not world.ask("GET", "/clipto/status")["window_open"])
    assert not world.ask("GET", "/clipto/status")["checking"]
    world.desktop.pc["signin_open"] = True
    assert not world.ask("POST", "/clipto/sign-in")["checking"]     # the next window starts anew


def test_the_missing_half_is_asked_alone(world):
    _connected(world)
    assert not world.ask("GET", "/clipto/status")["signed_in"]     # closed without signing in
    world.ask("POST", "/clipto/sign-in")
    assert world.desktop.done("sign_in")[1][1]["address"] == world.sites.cr_url
    _closed(world)
    world.db.set_clipto_signin("site", "ok")
    world.db.set_clipto_signin("api", "ended")
    assert world.ask("GET", "/clipto/status")["signed_out"]
    world.ask("POST", "/clipto/sign-in")
    assert "/oauth2/authorize?" in world.desktop.done("sign_in")[2][1]["address"]


def test_both_halves_that_ran_out_take_one_window(world):
    """Only the site's half was known to be over. The other one came out at the
    next link, with nobody there."""
    _connected(world)
    world.cr.end_connections()
    world.cr.expire_tokens()
    world.db.set_clipto_signin("site", "ended")
    assert world.ask("GET", "/clipto/status")["signin"] == {"site": "ended", "api": "ok"}
    world.desktop.knows["msedge"] = True
    world.ask("POST", "/clipto/sign-in")
    address = world.desktop.done("sign_in")[1][1]["address"]
    assert "/oauth2/authorize?" in address
    assert f"url={world.sites.cr_url}" in _person_agrees(world, address).text       # and on to the site
    _closed(world)
    assert world.ask("GET", "/clipto/status")["signed_in"]


def test_the_site_that_cant_be_asked_does_not_end_the_connection(world, monkeypatch):
    _connected(world)
    monkeypatch.setenv("CLIPS_KITTY_TEST_CR_MCP_URL", "http://127.0.0.1:9")
    world.ask("POST", "/clipto/sign-in")
    assert world.db.clipto_signin()["api"] == "ok" and world.desktop.done("sign_in")[1][1]["address"] == world.sites.cr_url


@pytest.mark.parametrize("choose, words", [("read", "choose Read and write"), ("deny", "nothing changed")])
def test_a_sign_in_that_is_not_enough(world, choose, words):
    world.ask("POST", "/clipto/sign-in")
    page = _person_agrees(world, world.desktop.done("sign_in")[0][1]["address"], choose)
    assert page.status_code == 400 and words in page.text and "http-equiv" not in page.text
    # The box says it too once the window is closed, until the next try.
    world.desktop.pc["signin_open"] = False
    assert _until(lambda: not world.ask("GET", "/clipto/status")["window_open"])
    said = world.ask("GET", "/clipto/status")
    assert said["signin"]["api"] == "" and words in said["said"] and "Read and write" in said["said"]
    assert world.ask("POST", "/clipto/sign-in")["said"] == ""


def test_a_made_up_callback_changes_nothing(world):
    page = world.http.get("/clipto/callback?state=guess&code=guess")
    assert page.status_code == 400 and world.db.clipto_signin()["api"] == ""
    assert world.ask("GET", "/clipto/status")["said"] == ""


def test_the_site_down_is_said(world, monkeypatch):
    monkeypatch.setenv("CLIPS_KITTY_TEST_CR_ID_URL", "http://127.0.0.1:9")
    assert world.ask("POST", "/clipto/sign-in", None, 409)["detail"].startswith("Can't reach Content Rewards")
    assert not world.desktop.done("sign_in")


# ---- the switch ----------------------------------------------------------------------------------


def test_what_has_to_be_there_first(world):
    watch = world.watch(places=())
    clips = world.watch(platform="twitch_clips", name="Other")
    on = {"on": True, "agreed": True}
    assert world.ask("GET", f"/watches/{clips}/clipto")["cannot"] == "Clipto Mining doesn't work with Twitch clips."
    assert world.ask("PUT", f"/watches/{clips}/clipto", on, 409)
    recordings = world.watch(platform="folder", key="recordings", name="My recordings")
    refused = world.ask("PUT", f"/watches/{recordings}/clipto", on, 409)["detail"]
    assert refused == "Clipto Mining works with channels, not with folders."
    assert world.ask("PUT", f"/watches/{watch}/clipto", on, 409)["detail"] == "Connect WoopSocial first."
    world.woop()
    assert world.ask("PUT", f"/watches/{watch}/clipto", on, 409)["detail"].startswith("Choose where this channel's clips go")
    world.db.set_watch(watch, publish=json.dumps({"platforms": ["youtube"]}))
    assert world.ask("PUT", f"/watches/{watch}/clipto", on, 409)["detail"] == "Sign in to Content Rewards or Vyro first."
    world.signed_in()
    world.ask("PUT", f"/watches/{watch}/clipto", {"on": True}, 400)          # not without the box's OK
    assert world.db.get_watch(watch)["clipto"] == ""
    assert world.ask("PUT", f"/watches/{watch}/clipto", {**on, "without": "normal"})["on"]
    row = world.db.get_watch(watch)
    assert (row["clipto"], row["clipto_without"]) == ("on", "normal")
    assert world.ask("PUT", "/watches/99/clipto", on, 404)


def test_the_one_ok_starts_watching_also_beside_other_channels(world):
    """A new install: nothing is watched yet, and an ordinary channel was
    added first. It used to stay "paused" then, and nothing was ever clipped."""
    from server import automation

    world.woop()
    world.signed_in()
    world.watch("Other")
    mine = world.watch(enabled=0)
    on = {"on": True, "agreed": True}
    assert not automation.is_enabled(world.db)
    world.ask("PUT", f"/watches/{mine}/clipto", {"without": "normal"})
    assert not automation.is_enabled(world.db)          # only the one OK does it
    world.ask("PUT", f"/watches/{mine}/clipto", on)
    assert automation.is_enabled(world.db) and world.db.get_watch(mine)["enabled"] and world.watcher.woken
    # The box says so before the OK, in both places that open it.
    box = FILES[1].read_text(encoding="utf-8")
    assert "{!watching && (" in box and "switch on 'Watch channels'. Other channels on this page" in box
    assert "watching={automation.enabled}" in FILES[0].read_text(encoding="utf-8")
    assert "watching={status?.enabled !== false}" in (UI / "pages" / "Watch.tsx").read_text(encoding="utf-8")


def test_every_route_needs_the_desktop_app(world):
    watch = world.watch()
    for method, path in (("GET", "/clipto/status"), ("PATCH", "/clipto/settings"), ("POST", "/clipto/try"),
                         ("POST", "/clipto/sign-in"), ("GET", "/clipto/campaigns"), ("POST", "/clipto/campaigns/add"),
                         ("GET", f"/watches/{watch}/clipto"), ("PUT", f"/watches/{watch}/clipto"),
                         ("POST", f"/watches/{watch}/clipto/stop"), ("POST", f"/watches/{watch}/clipto/forget")):
        assert world.http.request(method, path, json={}).status_code == 403, path
    assert not world.desktop.jobs and not world.sites.log


# ---- by campaign ------------------------------------------------------------------------------------

ONE = "$4,000 Moonpetal Clipping Campaign"


def _campaigns(world):
    return [world.sites.add(c) for c in (
        campaign(ONE, description="Clips from Moonpetal's streams. https://www.twitch.tv/moonpetal"),
        campaign("Brindle Fox Pool", brand="Brindle Fox", kind="pool"),
        campaign("Quillfeather Clips", brand="Quillfeather", application=True),
        campaign("Harbourlight Clips", description="Clips from https://www.youtube.com/@harbourlight"))]


def test_a_typed_name_and_the_persons_own_creators_first(world):
    _campaigns(world)
    world.db.conn.execute("INSERT INTO creators (display_name, aliases, created_at) VALUES ('Brindle Fox', '[]', '')")
    world.db.conn.commit()
    shown = world.ask("GET", "/clipto/campaigns")
    assert shown["campaigns"][0]["name"] == "Brindle Fox Pool" and shown["problem"] == ""
    assert shown["campaigns"][0]["pool"] is None          # the short lists don't say, so the page doesn't either
    assert [c["name"] for c in world.ask("GET", "/clipto/campaigns?q=moonp")["campaigns"]] == [ONE]
    lists = [p for p in world.sites.asked("cr") if not p.startswith("/c/campaigns/")]
    assert len(lists) == len(set(lists))                                     # once an hour, however much is typed
    assert not any(p.startswith("/c/campaigns/") for p in world.sites.asked("cr"))      # and no campaign's page
    assert not re.search(r"budget|cents|\$\d", json.dumps({**shown, "campaigns": [
        {k: v for k, v in c.items() if k != "name"} for c in shown["campaigns"]]}))


def test_a_person_who_asks_gets_an_answer_from_now(world):
    """A campaign that opened after the list was read an hour ago, by its name and by its link."""
    _campaigns(world)
    now = [time.time()]
    world.clipto.look.now = lambda: now[0]
    world.ask("GET", "/clipto/campaigns")
    world.clipto.page(8765)._clock = lambda: now[0]
    asked = lambda: [p for p in world.sites.asked("cr") if not p.startswith("/c/campaigns/")]       # noqa: E731
    before = len(asked())
    new = world.sites.add(campaign("Tidewalker Clips", description="Clips from https://www.twitch.tv/tidewalker"))
    now[0] += 60
    assert world.ask("GET", "/clipto/campaigns?q=tidewalker")["campaigns"] == [] and len(asked()) == before      # read a minute ago
    now[0] += 90
    assert world.ask("GET", "/clipto/campaigns")["campaigns"] and len(asked()) == before      # only opened: once an hour, as before
    assert [c["name"] for c in world.ask("GET", "/clipto/campaigns?q=tidewalker")["campaigns"]] == ["Tidewalker Clips"]
    again = len(asked())
    assert again > before
    for typed in ("tide", "tidew", "tidewalker cl"):
        world.ask("GET", f"/clipto/campaigns?q={typed}")
    assert len(asked()) == again                # not at every letter
    # Its page was read before it opened, and is read again at the press.
    link = f"{world.sites.cr_url}/c/campaigns/{new['uuid']}"
    new["status"] = "paused"
    assert world.ask("POST", "/clipto/campaigns/add", {"campaign": link}, status=409)
    new["status"] = "active"
    assert world.ask("POST", "/clipto/campaigns/add", {"campaign": link})["channel"] == {"platform": "twitch", "channel": "tidewalker"}


def test_typing_while_the_lists_are_still_being_read_reads_none_twice(world):
    _campaigns(world)
    world.clipto.look.web.every = 0.2       # between two pages of a site
    opened = threading.Thread(target=world.ask, args=("GET", "/clipto/campaigns"))
    opened.start()
    _until(lambda: world.sites.asked("cr"))
    assert [c["name"] for c in world.ask("GET", "/clipto/campaigns?q=moonp")["campaigns"]] == [ONE]
    opened.join()
    lists = [p for p in world.sites.asked("cr") if not p.startswith("/c/campaigns/")]
    assert len(lists) == len(set(lists))


def test_a_site_that_cant_be_reached_answers_from_the_list_there_is(world):
    one, *_ = _campaigns(world)
    now = [time.time()]
    world.clipto.look.now = lambda: now[0]
    link = f"{world.sites.cr_url}/c/campaigns/{one['uuid']}"
    world.ask("GET", "/clipto/campaigns?q=moonp")
    world.ask("POST", "/clipto/campaigns/add", {"campaign": link})
    world.clipto.page(8765)._clock = lambda: now[0]
    now[0] += 600
    world.sites.down.update(dict.fromkeys(("/llms.txt", "/c/discover/clipping.md", "/reach", f"/c/campaigns/{one['uuid']}"), 0))
    asked = len(world.sites.log)
    for typed in ("moonp", "moonpet", "moonpetal"):
        shown = world.ask("GET", f"/clipto/campaigns?q={typed}")
        assert [c["name"] for c in shown["campaigns"]] == [ONE] and shown["problem"] == ""
    assert len(world.sites.log) == asked + 3            # each list once more, not at every letter
    assert world.ask("POST", "/clipto/campaigns/add", {"campaign": link})["name"] == ONE


def test_the_lists_are_read_only_when_the_window_is_opened(world):
    watch = world.watch()
    world.ask("GET", f"/watches/{watch}/clipto")
    world.ask("GET", "/clipto/status")
    assert world.sites.log == []
    world.sites.down.update(dict.fromkeys(("/llms.txt", "/c/discover/clipping.md", "/reach"), 0))
    assert world.ask("GET", "/clipto/campaigns")["problem"].startswith("Can't reach Content Rewards")


def test_a_campaign_goes_to_its_creators_channel(world):
    one, *_ = _campaigns(world)
    other, mine = world.watch("Somebody Else"), world.watch("Moonpetal")
    link = f"{world.sites.cr_url}/c/campaigns/{one['uuid']}"
    assert world.ask("GET", f"/clipto/campaigns?q={urllib.parse.quote(link)}")["campaigns"][0]["uuid"] == one["uuid"]
    assert world.ask("POST", "/clipto/campaigns/add", {"campaign": link}) == {"watch_id": mine, "name": ONE}
    world.ask("POST", "/clipto/campaigns/add", {"campaign": link, "watch_id": mine})
    [kept] = world.ask("GET", f"/watches/{mine}/clipto")["links"]
    assert kept["uuid"] == one["uuid"] and world.db.get_watch(other)["clipto_links"] == "[]"
    assert world.ask("POST", f"/watches/{mine}/clipto/forget", {"campaign": link})["links"] == []


def test_a_creator_who_is_not_watched_yet(world):
    one, pool, apply, tube = _campaigns(world)
    add = "/clipto/campaigns/add"
    assert world.ask("POST", add, {"campaign": one["uuid"]})["channel"] == {"platform": "twitch", "channel": "moonpetal"}
    assert world.ask("POST", add, {"campaign": tube["uuid"]})["channel"] == {"platform": "youtube", "channel": "harbourlight"}
    assert world.ask("POST", add, {"campaign": pool["uuid"]})["channel"] is None          # the person says whose it is
    channel = world.watch("Brindle Two")
    assert world.ask("POST", add, {"campaign": pool["uuid"], "watch_id": channel})["watch_id"] == channel


def test_a_campaign_is_kept_before_there_is_anywhere_to_post(world):
    """The box that opens next says "Connect WoopSocial first"; the campaign isn't to blame."""
    one, *_ = _campaigns(world)
    channel = world.watch(places=())
    assert world.ask("POST", "/clipto/campaigns/add", {"campaign": one["uuid"], "watch_id": channel})["watch_id"] == channel
    said = world.ask("GET", f"/watches/{channel}/clipto")
    assert said["cannot"] == "Connect WoopSocial first." and [c["uuid"] for c in said["links"]] == [one["uuid"]]


def test_the_channel_on_its_other_page_is_found_without_a_link_to_it(world):
    fox = world.sites.add(campaign("Brindle Fox Clips", description="Clips from the streams.", reach={
        "slug": "Brindle-Fox", "powered_by": "Brindle Fox", "requirements": ["Clip the streams."], "links": ["https://www.twitch.tv/brindlefox"]}))
    world.ask("GET", "/clipto/campaigns?q=brindle")
    assert world.ask("POST", "/clipto/campaigns/add", {"campaign": fox["uuid"]})["channel"] == {"platform": "twitch", "channel": "brindlefox"}


def test_a_folder_never_gets_a_campaign(world):
    c = world.sites.add(campaign("Moonpetal Clipping"))
    for platform, words in (("folder", "not with folders"), ("twitch_clips", "Twitch clips")):
        watch = world.watch(name=platform, platform=platform)
        said = world.ask("POST", "/clipto/campaigns/add", {"campaign": c["uuid"], "watch_id": watch}, 409)
        assert words in said["detail"] and world.db.get_watch(watch)["clipto_links"] in ("", "[]")


def test_picking_a_refused_campaign_looks_at_it_again_and_an_id_takes_it_back(world):
    c = world.sites.add(campaign("Moonpetal Clipping"))
    watch = world.watch()
    cid = world.db.keep_site_campaign("content_rewards", c["uuid"], c["name"], method="content_rewards")
    world.db.set_campaign(cid, join_state="refused")
    world.ask("POST", "/clipto/campaigns/add", {"campaign": c["uuid"], "watch_id": watch})
    assert world.db.get_campaign(cid)["join_state"] == "joining"
    assert world.ask("POST", f"/watches/{watch}/clipto/forget", {"campaign": c["uuid"]})["links"] == []


def test_one_the_app_cannot_do_says_why(world):
    _, _, apply, _ = _campaigns(world)
    logo = world.sites.add(campaign("Copperline Logo", description="The Copperline watermark must be visible for the whole clip."))
    over = world.sites.add(campaign("Old Harbour", status="paused"))
    tiktok = world.sites.add(campaign("Only TikTok", platforms=["tiktok"]))
    watch = world.watch(places=["youtube"])
    add = "/clipto/campaigns/add"
    for one, why in ((apply, "You have to apply for this campaign."), (over, "This campaign is over."),
                     (tiktok, "It doesn't take the places you post to.")):
        assert world.ask("POST", add, {"campaign": one["uuid"], "watch_id": watch}, 409)["detail"] == why
    for not_one in ("https://example.com/c/campaigns/" + apply["uuid"], "hello"):
        assert world.ask("POST", add, {"campaign": not_one}, 409)["detail"] == "That isn't a campaign on Content Rewards or Vyro."
    # A pasted one that isn't there names no creator, so the answer doesn't either.
    gone = "00000000-0000-4000-8000-000000000000"
    assert world.ask("POST", add, {"campaign": gone}, 409)["detail"] == "This campaign isn't open."
    assert world.db.get_watch(watch)["clipto_links"] == "[]"
    # What its rules ask for is up to the person.
    assert world.ask("POST", add, {"campaign": logo["uuid"], "watch_id": watch})["watch_id"] == watch


def test_the_watcher_starts_at_once_and_does_not_wait_for_its_next_round(world):
    world.woop()
    world.signed_in()
    watch, woken = world.watch(), []
    for path, body in (("", {"on": True, "agreed": True}), ("", {"on": False}), ("/stop", None)):
        world.ask("PUT" if body else "POST", f"/watches/{watch}/clipto{path}", body)
        woken.append(world.watcher.woken)
    assert woken == [1, 2, 3]


# ---- what became of it ----------------------------------------------------------------------------------


def test_the_list_of_what_happened(world):
    d, watch = world.db, world.watch()
    c = d.keep_site_campaign("content_rewards", "a" * 8, "A round", join_state="joined")
    d.insert_watch_item("v1", watch_id=watch, title="First", url="https://www.twitch.tv/videos/1", clipto_state="campaign", clipto_campaign_id=c)
    d.insert_watch_item("v2", watch_id=watch, title="Second", clipto_state="skipped", clipto_note="You have to apply for this campaign.")
    d.insert_watch_item("v3", watch_id=watch, title="Third", clipto_state="normal", clipto_note="No open campaign for this creator.")
    d.insert_watch_item("v4", watch_id=watch, title="Fourth", clipto_state="ended", clipto_note="The campaign ended.")
    for i, (status, more) in enumerate((("awaiting_confirmation", {}), ("confirmed", {}), ("rejected", {"confirmation_note": "Too dark"}),
                                        ("failed", {"status_reason": "Content Rewards refused this link"}), ("waiting_url", {}),
                                        ("ready", {"status_reason": "Link your TikTok account on Content Rewards"}), ("ready", {}),
                                        ("awaiting_confirmation", {"status_reason": "Check Vyro: it may have gone in"}))):
        row = d.insert_submission(campaign_id=c, video_id="v1", start_s=i, end_s=i + 1, platform="youtube", method="content_rewards")
        d.set_submission(row[0] if isinstance(row, tuple) else row, status=status, post_url=f"https://youtu.be/{i}", **more)
    said = world.ask("GET", f"/watches/{watch}/clipto")
    assert said["in"] == 3
    got = [(e["what"], e["detail"]) for e in said["happened"]]
    for one in (("joined", ""), ("skipped", "You have to apply for this campaign."), ("normal", "No open campaign for this creator."), ("in", ""), ("approved", ""),
                ("refused", "Too dark"), ("failed", "Content Rewards refused this link"),
                ("waits", "Link your TikTok account on Content Rewards"), ("unsure", "Check Vyro: it may have gone in")):
        assert one in got
    assert sum(what == "waits" for what, _ in got) == 1      # one that is just on its way says nothing
    assert sum(what == "in" for what, _ in got) == 3
    assert not any(detail == "The campaign ended." for _, detail in got)     # the campaign's own line says it
    assert all(abs(e["at"] - time.time()) < 120 for e in said["happened"])
    assert {e["title"] for e in said["happened"] if e.get("platform")} == {"First"}     # which video a link is of
    # What only the person can do, for the title and one Windows notification.
    assert said["accounts"] == world.ask("GET", "/clipto/status")["accounts"] == ["Link your TikTok account on Content Rewards"]
    assert world.ask("GET", f"/watches/{world.watch('Somebody Else')}/clipto")["accounts"] == []


def test_the_channels_boxes_are_read_one_after_the_other(world, monkeypatch):
    """The page asks for all of them at once. Side by side they hinder each other."""
    watches, now, most, real = [world.watch(f"Creator {n}") for n in range(5)], [], [], clipto_page.Page.happened

    def happened(page, d, watch_id):
        now.append(watch_id)
        most.append(len(now))
        time.sleep(0.05)
        now.remove(watch_id)
        return real(page, d, watch_id)

    monkeypatch.setattr(clipto_page.Page, "happened", happened)
    asked = [threading.Thread(target=world.ask, args=("GET", f"/watches/{watch}/clipto")) for watch in watches]
    for one in asked:
        one.start()
    for one in asked:
        one.join()
    assert most == [1] * 5


# ---- the page's own code -----------------------------------------------------------------------------------

FILES = [UI / "components" / "watch" / n for n in ("CliptoMining.tsx", "CliptoBox.tsx", "AddCampaign.tsx")]


def test_every_text_goes_through_t():
    for path in FILES:
        source = path.read_text(encoding="utf-8")
        shown = re.findall(r"(?<![=\w])>\s*([A-Z][A-Za-z' ]{3,}[a-z.:?])\s*</", source)
        assert [s for s in shown if s.strip() != "Content Rewards:"] == [], path.name
        for name, value in re.findall(r'\b(title|aria-label|placeholder)="([^"]+)"', source):
            assert value.startswith("https://"), (path.name, name, value)
        assert "—" not in source and "credit" not in source.lower()


def test_a_campaigns_new_channel_is_added_switched_off():
    """After Cancel in the box that opens next, nothing of it may be posted."""
    source = (UI / "pages" / "Watch.tsx").read_text(encoding="utf-8")
    body = source[source.index("const addCampaignChannel"):]
    assert "choices.options, undefined, false)" in body[:body.index("return added.id")]


def test_two_channels_never_share_one_choice():
    """Radio buttons with one name untick each other across the whole page."""
    source = FILES[1].read_text(encoding="utf-8")
    assert "const group = useId()" in source and "name={group}" in source


def test_a_channel_with_the_switch_off_asks_nothing():
    source = FILES[0].read_text(encoding="utf-8")
    assert "const wanted = open || watch.clipto === true || watch.clipto_stopping === true" in source
    assert "if (wanted) void load()" in source


def test_the_routes_load_nothing_until_one_is_used():
    import subprocess
    import sys

    code = ("import sys; sys.path.insert(0, '.')\nfrom fastapi import FastAPI\nfrom server import clipto_api\n"
            "clipto_api.install(FastAPI())\n"
            "bad = [m for m in sys.modules if m.startswith(('server.clipto', 'campaigns')) and m != 'server.clipto_api']\n"
            "assert not bad, bad")
    root = Path(__file__).resolve().parent.parent
    done = subprocess.run([sys.executable, "-c", code], cwd=root, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
