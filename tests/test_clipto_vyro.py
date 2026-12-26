"""Clipto Mining on Vyro, on the engine's side (server/clipto_vyro.py and
Vyro's part of server/clipto.py and clipto_page.py): from a watched channel's
new video to its links in, how many links go in, what becomes of one nobody
saw the end of, and that neither site stops the other.

The browser is played on the stand-in's own data (tests/test_vyro_browser.py
has the real one). Creators, brands and pages are invented."""

import json
import os
import time
from collections import Counter
from pathlib import Path, PureWindowsPath

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
pytest.importorskip("requests")

import clipto_desk
from campaign_fake import link
from clipto_desk import Ended, Killer, moonpetal
from clipto_rig import CampaignPublisher, Rig
from fakes.clipto_world import World
from fakes.vyro_standin import PROBLEMS, campaign
from test_clipto_joined import HOUR, Joined
from test_clipto_page import world as page_world  # noqa: F401

from campaigns import lookup
from core.state import StateDB
from server import clipto, clipto_vyro
from server import clipto_links as cl
from server.clipto_bridge import BrowserError

CHANNEL = "https://www.twitch.tv/moonpetal"
BRIEF = [("Content to use", [CHANNEL]), ("Hashtags", ["#one #two #three #four #five #VyroPartner"])]
SAYS = {"already": "already", "platform": "refused", "not_allowed": "refused", "profile": "refused", "blocker": "refused",
        "wrong_account": "account", "limit": "limit", "limit_new": "limit", "process": "again", "locked": "closed"}


def night(title="Moonpetal Night Clips", **more):
    return campaign(title, brief=more.pop("brief", BRIEF), **more)


class Vyro:
    """The background browser on Vyro: what ui/src/main/vyro.ts answers."""

    def __init__(self, vyro, clock):
        self.vyro, self.clock = vyro, clock
        self.asked, self.pressed, self.fail, self.knows, self.ends = [], [], {}, True, ""
        self.lists: list = []       # answers of `links`, before the real ones
        self.said: dict | None = None       # what the form answers, whatever became of the link

    def __call__(self, job, browser="chrome", /, *, wait=0.0, site="vyro", uuid="", name="", **given):
        assert site == "vyro"
        self.asked.append(job)
        if said := self.fail.get(job):
            raise BrowserError(said.pop(0) if isinstance(said, list) else said)
        if job == "check_sign_in":
            return {"signed_in": self.knows}
        c, v = self.vyro.campaigns[uuid], self.vyro
        if name != c["now"]:
            raise BrowserError("changed")
        if c["locked"] or c["region"]:
            raise BrowserError("ended" if c["locked"] else "region")
        if job == "join":
            self._end("before")
            if uuid not in v.joined:
                v.joins.append(uuid)
                v.joined.add(uuid)
            self._end("after")
            return {"joined": True, "already": False}
        if job == "read":
            lines, links = [c["now"], c["brand"]], []
            for label, said in c["brief"]:
                lines += [label, *said]
                links += [{"url": s, "text": s, "under": label.lower()} for s in said if s.startswith("https://")]
            return {"joined": uuid in v.joined, "lines": lines, "links": links, "icons": c["icons"] if c["named"] else []}
        if job == "links":
            if self.lists:
                return self.lists.pop(0)
            words = {"Pending": "waiting", "In review": "waiting", "Earning": "approved", "Not approved": "refused"}
            return {"complete": True, "why": "", "posts": [{"url": p["url"], "state": words[p["state"]], "note": p["note"]}
                                                           for p in v.posts.get(uuid, []) if p["at"] <= time.time()]}
        assert job == "submit_page" and set(given) == {"url", "platform", "account", "file"} and uuid in v.joined
        self.pressed.append(given)
        self._end("before")
        kind = c["answer"]
        if kind == "needs_file":
            return {"state": "needs_file", "text": ""}
        v.submit({"id": uuid, "url": given["url"], "account": given["account"]})
        self._end("after")
        if self.said:
            return self.said
        return {"state": SAYS.get(kind, "in" if not kind else "unknown"), "text": PROBLEMS.get(kind, "")}

    def _end(self, when):
        if self.ends == when:
            self.ends = ""
            raise Ended

    def judge(self, url, state, note=""):
        for one in (p for posts in self.vyro.posts.values() for p in posts if p["url"] == url):
            one.update(state=state, note=note)


class Both(clipto_desk.Browser):
    """One browser for the two sites."""

    vyro: Vyro

    def call(self, job, browser, /, **args):
        return self.vyro(job, browser, **args) if args.get("site") == "vyro" else super().call(job, browser, **args)


class Desk(Joined):
    def __init__(self, tmp_path, monkeypatch, world, *, signed_in=("cr", "vyro"), **publish):
        monkeypatch.setattr(clipto_desk, "Browser", Both)
        self.v = Vyro(world.sites.vyro, lambda: self.now)
        super().__init__(tmp_path, monkeypatch, world, **publish)
        self.browser.vyro = self.v
        if "vyro" in signed_in:
            self.sign_in(vyro="ok")
        if "cr" not in signed_in:
            self.sign_in(site="", api="")

    def sign_in(self, **halves):
        for half, value in halves.items():
            self.run(lambda d, h=half, x=value: d.set_clipto_signin(h, x))

    def links_in(self) -> Counter:
        return Counter(s["url"] for s in self.world.sites.vyro.submissions)

    def once_on_vyro(self, clips=(0, 60)) -> None:
        got = self.outside()
        assert len(self.world.sites.vyro.joins) == 1 and len(self.jobs()) == 1 and not got["joins"] and not got["links"]
        assert got["posts"] == {(f"#ad Moment {n}", p): 1 for n in clips for p in ("youtube", "tiktok")}
        assert len(self.links_in()) == 2 * len(clips) and set(self.links_in().values()) == {1}


@pytest.fixture
def world():
    with World(person=False, publish_after=0) as world:
        yield world


def happened(desk, what="") -> list:
    return [e for e in desk.view()["happened"] if not what or e["what"] == what]


# ---- from a new video to its links ----------------------------------------------------------------


@pytest.mark.parametrize("signed_in", [("cr", "vyro"), ("vyro",)], ids=["both sites", "Vyro alone"])
def test_a_creator_with_a_campaign_only_on_vyro(tmp_path, monkeypatch, world, signed_in):
    one = world.sites.vyro.add(night())
    desk = Desk(tmp_path, monkeypatch, world, signed_in=signed_in, max_posts=1)
    desk.post()
    desk.whole()
    desk.once_on_vyro(clips=(0,))
    row = desk.campaign()
    assert (row["site"], row["site_id"], row["method"], row["join_state"]) == ("vyro", one["id"], "browser", "joined")
    [text] = {p["content"][0]["text"] for p in world.woop.posts.values()}
    tags = [w for w in text.split() if w.startswith("#")]
    assert tags[:7] == ["#ad", "#VyroPartner", "#one", "#two", "#three", "#four", "#five"]
    assert Counter(e["what"] for e in happened(desk)) == {"in": 2, "joined": 1}
    assert happened(desk, "joined")[0]["address"] == world.sites.vyro.url + "/campaigns/" + one["id"]
    # Judged, and seen without anybody asking.
    first, second = desk.links_in()
    desk.v.judge(first, "Earning")
    desk.v.judge(second, "Not approved", "The caption misses the name.")
    desk.until(8 * HOUR, every=HOUR / 2)
    assert Counter(e["what"] for e in happened(desk)) == {"in": 2, "joined": 1, "approved": 1, "refused": 1}
    assert happened(desk, "refused")[0]["detail"] == "The caption misses the name."
    desk.once_on_vyro(clips=(0,))
    if signed_in == ("vyro",):
        assert not world.sites.log and desk.browser.asked == []      # Content Rewards never hears of them


def test_somebody_who_uses_content_rewards_only(tmp_path, monkeypatch, world):
    world.sites.add(moonpetal())
    world.sites.vyro.add(night())
    desk = Desk(tmp_path, monkeypatch, world, signed_in=("cr",))
    desk.post()
    desk.whole()
    desk.until(8 * HOUR, every=HOUR / 2)
    desk.once()
    assert not world.sites.vyro.log and not desk.v.asked
    assert "VyroPartner" not in json.dumps([p["content"] for p in world.woop.posts.values()])


@pytest.mark.parametrize("pay,site", [("$9,000", "vyro"), ("$10", "content_rewards")])
def test_a_creator_on_both_sites_goes_to_the_better_paid_one(tmp_path, monkeypatch, world, pay, site):
    world.sites.add(moonpetal())
    world.sites.vyro.add(night(pay=pay))
    desk = Desk(tmp_path, monkeypatch, world, max_posts=1)
    desk.run(desk.runner.home.look.refresh)     # both lists are known: a first hit ends the first reading
    desk.post()
    desk.whole()
    assert desk.campaign()["site"] == site and len(desk.run(lambda d: d.conn.execute("SELECT * FROM campaign_submissions").fetchall())) == 2
    assert (len(world.sites.vyro.joins), len(world.sites.joins)) == ((1, 0) if site == "vyro" else (0, 1))
    assert ("#VyroPartner" in next(iter(world.woop.posts.values()))["content"][0]["text"]) == (site == "vyro")


def test_this_very_video_under_content_to_use_is_enough(tmp_path, monkeypatch, world):
    world.sites.vyro.add(night("Season Five Clips", brand="Copperline", brief=[("Content to use", ["https://www.twitch.tv/videos/123456"])]))
    desk = Desk(tmp_path, monkeypatch, world, max_posts=1)
    desk.run(lambda d: d.list_clipto_pages([]))
    # Its title says nothing of the creator, so only somebody who picked it gets there.
    picked = world.sites.vyro.url + "/campaigns/" + next(iter(world.sites.vyro.campaigns))
    desk.set(clipto_links=json.dumps([picked]))
    desk.post()
    desk.whole()
    desk.once_on_vyro(clips=(0,))


# ---- once, wherever the engine ends ------------------------------------------------------------------


def _ended_at(folder, monkeypatch, at: int, after: bool) -> bool:
    folder.mkdir()
    with World(person=False, publish_after=0) as world:
        world.sites.vyro.add(night())
        killer = Killer(monkeypatch)
        desk = Desk(folder, monkeypatch, world, max_posts=1)
        desk.post()
        killer.count, killer.at, killer.after = 0, at, after
        ended = False
        try:
            desk.whole()
        except Ended:
            ended = True
        killer.alive()
        if ended:
            desk.restart()
            desk.browser.vyro = desk.v
            for _ in range(2):
                desk.whole()
            desk.until(HOUR, every=300)
        desk.once_on_vyro(clips=(0,))
    monkeypatch.undo()
    return ended


STEP = int(os.environ.get("CLIPTO_EVERY_WRITE") or 9)


@pytest.mark.parametrize("after", [False, True], ids=["before", "after"])
@pytest.mark.parametrize("part", range(3))
def test_ended_anywhere_on_the_whole_way(tmp_path, monkeypatch, part, after):
    at, ran = 1 + part * STEP, 0
    while _ended_at(tmp_path / str(at), monkeypatch, at, after):
        ran, at = ran + 1, at + 3 * STEP
    assert ran >= 1


@pytest.mark.parametrize("when", ["before", "after"])
@pytest.mark.parametrize("state", ["looking", "posting"])
def test_ended_while_the_browser_presses(tmp_path, monkeypatch, world, state, when):
    world.sites.vyro.add(night())
    desk = Desk(tmp_path, monkeypatch, world, max_posts=1)
    desk.post()
    if state == "posting":
        desk.round(16 * 60)
        desk.round(60)
        desk.work()
        assert not desk.links_in()
    desk.v.ends = when
    with pytest.raises(Ended):
        desk.whole()
    desk.restart()
    for _ in range(2):
        desk.whole()
    desk.until(HOUR, every=300)
    desk.once_on_vyro(clips=(0,))


# ---- one site doesn't stop the other --------------------------------------------------------------------


@pytest.mark.parametrize("why", ["signed_out", "offline", "robot_check", "changed", "timeout"])
def test_vyro_in_trouble_and_the_other_goes_on(tmp_path, monkeypatch, world, why):
    world.sites.add(moonpetal())
    world.sites.vyro.add(night(pay="$9,000"), night("Moonpetal Day Clips", pay="$9,000"))
    desk = Desk(tmp_path, monkeypatch, world)
    desk.v.fail = {"read": why, "check_sign_in": why}
    desk.post()
    desk.whole()
    desk.once()
    assert desk.v.asked.count("read") <= (1 if why in ("signed_out", "offline") else 4)
    assert desk.run(lambda d: d.clipto_signin())["vyro"] == ("ended" if why == "signed_out" else "ok")


@pytest.mark.parametrize("why", ["signed_out", "offline", "robot_check", "changed"])
def test_content_rewards_in_trouble_and_vyro_goes_on(tmp_path, monkeypatch, world, why):
    world.sites.add(moonpetal())
    world.sites.vyro.add(night(pay="$10"))
    desk = Desk(tmp_path, monkeypatch, world, max_posts=1)
    desk.browser.fail = {"read": why, "check_sign_in": why}
    desk.post()
    desk.whole()
    desk.once_on_vyro(clips=(0,))


@pytest.mark.parametrize("job", ["read", "join"])
def test_the_line_names_the_campaign_a_robot_check_is_about(tmp_path, monkeypatch, world, job):
    one = world.sites.vyro.add(night())
    desk = Desk(tmp_path, monkeypatch, world, max_posts=1)
    desk.v.fail = {job: "robot_check"}
    desk.post()
    desk.round(16 * 60)
    doing = desk.view()["doing"]
    assert doing["text"].startswith("Vyro wants to see that a person is there.")
    assert (doing["campaign"], doing["address"]) == (one["title"], world.sites.vyro.url + "/campaigns/" + one["id"])
    desk.v.fail = {}
    if job == "join":
        world.sites.vyro.joined.add(one["id"])      # the person did it
    desk.round(HOUR)
    assert desk.item()["clipto_state"] == "campaign" and len(world.sites.vyro.joins) == (job == "read")


def test_signed_out_of_vyro_and_nothing_else_there_is(tmp_path, monkeypatch, world):
    world.sites.vyro.add(night())
    desk = Desk(tmp_path, monkeypatch, world, max_posts=1)
    desk.sign_in(vyro="ended")
    desk.v.knows = False
    desk.post()
    desk.whole()
    assert desk.item()["clipto_state"] == "looking" and desk.item()["clipto_note"] == "Vyro signed you out."
    assert "read" not in desk.v.asked and not desk.jobs()
    desk.v.knows = True         # the page is looked at now and then, and knows them again
    desk.until(2 * HOUR, every=300)
    desk.work()
    desk.until(HOUR / 2, every=60)
    desk.once_on_vyro(clips=(0,))
    desk.sign_in(vyro="ended")
    desk.v.knows = False
    desk.post("v2")
    desk.until(50 * HOUR, every=HOUR / 2)
    assert (desk.item("v2")["clipto_state"], desk.item("v2")["clipto_note"]) == ("skipped", "Vyro couldn't be asked in time.")


def test_an_older_video_that_waits_says_why_in_the_list(tmp_path, monkeypatch, world):
    """Vyro takes 5 links a day. A newer video of the channel is done meanwhile."""
    from server import automation

    one = world.sites.vyro.add(night())
    desk = Desk(tmp_path, monkeypatch, world, signed_in=("vyro",), max_posts=1)
    desk.post()
    desk.whole()
    first = desk.now
    cid = desk.campaign()["id"]
    assert desk.item()["publish_state"] == "done" and one["id"] in world.sites.vyro.joined

    def four_more(d):
        for n in range(4):
            row = d.insert_submission(campaign_id=cid, video_id="other", start_s=n, end_s=n + 1, platform="youtube", method="browser")
            d.set_submission(row[0] if isinstance(row, tuple) else row, status="confirmed", post_url=link("youtube", 70 + n),
                             sending_started_at=first - 60 * n, sent_by="app", next_attempt_at=first + 10 ** 6)

    desk.run(four_more)
    desk.post("v2")
    desk.round(16 * 60)
    desk.run(lambda d: d.insert_watch_item("v3", watch_id=desk.watch, title="Newer", state="skipped", clipto_state="skipped",
                                           clipto_note="The campaign ended."))

    def shown():
        return desk.run(lambda d: automation.view_item(d, next(i for i in d.watch_items(watch_id=desk.watch) if i["video_id"] == "v2"), None))

    assert desk.item("v2")["clipto_state"] == "looking"
    assert (shown()["clipto"], shown()["reason"]) == ("looking", clipto_vyro.FULL_TODAY)
    # The line above the list is about the one that waits, not about the newer one, and says when there is room.
    doing = desk.view()["doing"]
    assert doing["text"] == clipto_vyro.FULL_TODAY and first + 23 * HOUR < doing["at"] <= first + 24 * HOUR + 60
    room = doing["at"]
    desk.until(room - 60 - desk.now, every=600)
    assert desk.item("v2")["clipto_state"] == "looking"
    desk.round(65)
    assert desk.item("v2")["clipto_state"] == "campaign" and shown()["reason"] == ""


def test_a_video_that_is_just_looked_up_says_nothing_twice(tmp_path, monkeypatch, world):
    from server import automation

    world.sites.vyro.add(night())
    desk = Desk(tmp_path, monkeypatch, world, max_posts=1)
    desk.v.fail = {"read": "busy"}
    desk.post()
    desk.round(16 * 60)
    row = desk.run(lambda d: automation.view_item(d, d.watch_items(watch_id=desk.watch)[0], None))
    assert desk.item()["clipto_note"] == clipto.LOOKING and (row["clipto"], row["reason"]) == ("looking", "")


def test_a_campaign_that_opened_on_vyro_just_before_the_video(tmp_path, monkeypatch, world):
    desk = Desk(tmp_path, monkeypatch, world, signed_in=("vyro",), max_posts=1)
    desk.post("v0")
    desk.round(16 * 60)
    read = desk.now
    one = world.sites.vyro.add(night())
    desk.now += 10 * 60
    desk.post()
    desk.round(16 * 60)
    assert desk.item()["reason"] == "No open campaign for this creator."
    desk.until(read + HOUR + 180 - desk.now, every=60)
    assert desk.item()["clipto_state"] == "campaign" and world.sites.vyro.joins == [one["id"]] and desk.item("v0")["state"] == "skipped"


# ---- is it still open ---------------------------------------------------------------------------------------


def waiting_to_post(tmp_path, monkeypatch, world):
    desk = Desk(tmp_path, monkeypatch, world, max_posts=1)
    desk.post()
    desk.round(16 * 60)
    desk.round(60)
    return desk


@pytest.mark.parametrize("how", ["locked", "gone"])
def test_a_campaign_that_closes_ends_after_two_readings(tmp_path, monkeypatch, world, how):
    one = world.sites.vyro.add(night())
    desk = waiting_to_post(tmp_path, monkeypatch, world)
    one.update({"locked": True} if how == "locked" else {"listed": False})
    desk.until(HOUR, every=600)
    assert not desk.campaign()["ended_at"]
    desk.until(1.5 * HOUR, every=600)
    assert desk.campaign()["ended_at"]
    desk.work()
    desk.until(HOUR, every=300)
    assert not world.woop.posts and not desk.links_in()
    assert len([p for p in world.sites.vyro.asked("public") if p == "/campaigns.md"]) <= 5


def test_a_list_that_lacks_a_campaign_for_some_minutes_does_not_end_it(tmp_path, monkeypatch, world):
    """The app's reading misses it, and so does one a person asks for three minutes later."""
    one = world.sites.vyro.add(night())
    desk = waiting_to_post(tmp_path, monkeypatch, world)
    look = desk.runner.home.look
    one["listed"] = False
    for _ in range(120):
        desk.round(60)
        if first := clipto._facts(desk.campaign()).get("over"):
            break
    desk.now += 180
    desk.run(lambda d: look.refresh(d, only=lookup.SHORT, older=120))
    assert desk.run(lambda d: d.clipto_lists())["vyro_read"] > first
    one["listed"] = True
    desk.until(2 * HOUR, every=600)
    assert not desk.campaign()["ended_at"] and "over" not in clipto._facts(desk.campaign())


@pytest.mark.parametrize("how", ["odd", "down"])
def test_a_broken_board_ends_nothing(tmp_path, monkeypatch, world, how):
    world.sites.vyro.add(night())
    desk = waiting_to_post(tmp_path, monkeypatch, world)
    if how == "odd":
        world.sites.vyro.board = "# A new page\n"
    else:
        world.sites.vyro.status = 500
    desk.until(4 * HOUR, every=600)
    assert not desk.campaign()["ended_at"]
    desk.work()
    desk.until(HOUR / 2, every=60)
    desk.once_on_vyro(clips=(0,))


def test_a_title_that_changed_after_joining(tmp_path, monkeypatch, world):
    one = world.sites.vyro.add(night())
    desk = waiting_to_post(tmp_path, monkeypatch, world)
    one.update(title="Moonpetal Winter Clips", now="Moonpetal Winter Clips")
    desk.work()
    desk.until(2 * HOUR, every=300)
    desk.once_on_vyro(clips=(0,))


def test_a_place_vyro_refuses_stays_out(tmp_path, monkeypatch, world):
    one = world.sites.vyro.add(night(icons=[], answer="platform"))
    desk = Desk(tmp_path, monkeypatch, world, max_posts=2, platforms=["tiktok"])
    desk.post()
    desk.whole()
    assert len(desk.v.pressed) == 1         # the other clip's link isn't even tried
    assert {e["detail"].split(".")[0] for e in happened(desk, "failed")} == {"Vyro refused this link: Platform not in this campaign"}
    assert json.loads(desk.campaign()["platforms"]) == ["youtube", "instagram", "x"]
    one["answer"] = ""
    desk.post("v2")
    desk.whole()
    assert desk.item("v2")["clipto_state"] == "skipped" and desk.item("v2")["clipto_note"] == "It doesn't take the places you post to."


# ---- how many links ----------------------------------------------------------------------------------------------


class VRig(Rig):
    """Links alone, in a library written straight in."""

    def __init__(self, tmp_path, server, vyro):
        super().__init__(tmp_path, server)
        self.vyro, self.v = vyro, Vyro(vyro, lambda: self.now)
        self.bridge = type("Bridge", (), {"call": staticmethod(lambda job, browser, /, **a: self.v(job, browser, **a))})()
        self.db.set_clipto_signin("vyro", "ok")

    def on_vyro(self, title="Moonpetal Night Clips", **more) -> int:
        one = self.vyro.add(night(title, **more))
        self.vyro.joined.add(one["id"])
        return self.db.keep_site_campaign("vyro", one["id"], title, method="browser", join_state="joined", checked_at=self.now,
                                          platforms=["youtube", "tiktok"], facts={"platforms": ["youtube", "tiktok"]})

    def sent(self, campaign: int, platform="youtube", status="awaiting_confirmation", ago=0.0) -> int:
        """A link that went in some time ago."""
        self.post(campaign, platform)
        self.links._attach(self.db)
        sub = self.rows()[-1]["id"]
        self.db.set_submission(sub, status=status, sending_started_at=self.now - ago, sent_by="app", next_attempt_at=self.now + 10 ** 6,
                               post_url=link(platform, 60 + sub))
        return sub

    def links_in(self, url) -> int:
        return len([s for s in self.vyro.submissions if s["url"] == url])

    def clips(self, campaign, places=("youtube", "tiktok")):
        return clipto_vyro.clips(self.db, self.db.get_campaign(campaign), self.now, list(places))[0]


@pytest.fixture
def rig(tmp_path, monkeypatch, world):
    for name, value in world.env().items():
        if name.startswith("CLIPS_KITTY_TEST"):
            monkeypatch.setenv(name, value)
    made = VRig(tmp_path, world.cr, world.sites.vyro)
    yield made
    made.db.close()


def test_three_until_one_is_approved(rig):
    one, other = rig.on_vyro(), rig.on_vyro("Moonpetal Day Clips")
    assert (rig.clips(one), rig.clips(one, ["youtube"])) == (1, 3)      # each clip goes to every place
    rig.sent(one, "youtube", "rejected")
    assert (rig.clips(one), rig.clips(one, ["youtube"])) == (1, 2)
    rig.sent(one, "tiktok")
    subs = [rig.sent(one)]
    assert rig.clips(one) == 0 and rig.clips(other, ["youtube"]) == 3
    rig.db.set_submission(subs[0], status="confirmed")
    assert rig.clips(one, ["youtube"]) == 3 and rig.clips(other, ["youtube"]) == 3      # 5 a day, 2 of them used
    for n in range(3):
        rig.sent(other)
    assert rig.clips(other) == 0
    rig.db.set_submission(rig.rows()[-1]["id"], status="confirmed")
    assert rig.clips(rig.on_vyro("Moonpetal Third Clips"), ["youtube"]) == 5     # approved in two: only the 5 is left


@pytest.mark.parametrize("others", [["tiktok"], ["tiktok", "instagram"]])
def test_a_post_to_a_place_the_campaign_doesnt_take_never_counts(rig, others):
    one, places = rig.on_vyro(), ["youtube", *others]
    rig.db.conn.execute("UPDATE campaigns SET platforms = '[\"youtube\"]'")
    rig.db.conn.commit()
    for left in (2, 1, 0):
        rig.sent(one)
        for place in others:
            rig.post(one, place)
        rig.links._attach(rig.db)
        assert [r["platform"] for r in rig.rows()] == ["youtube"] * (3 - left)
        assert rig.clips(one, places) == left


def test_nor_when_it_goes_one_at_a_time(rig):
    one, other = rig.on_vyro(), rig.on_vyro("Moonpetal Day Clips")
    rig.db.conn.execute("UPDATE campaigns SET platforms = '[\"youtube\"]'")
    rig.db.conn.commit()
    for _ in range(3):
        rig.sent(one, status="rejected", ago=3 * 86400)
    rig.post(other, "tiktok")
    assert rig.clips(other) == 1
    rig.post(other)     # one it does take counts from the start
    assert rig.clips(other) == 0


def test_three_refused_and_none_approved_is_one_at_a_time(rig):
    one, other = rig.on_vyro(), rig.on_vyro("Moonpetal Day Clips")
    for _ in range(3):
        rig.sent(one, "tiktok", "rejected", ago=3 * 86400)
    assert rig.clips(one) == 0 and rig.clips(other) == 1 and rig.clips(other, ["youtube"]) == 1
    rig.sent(other)
    assert rig.clips(other) == 0
    rig.db.set_submission(rig.rows()[-1]["id"], status="confirmed")
    assert rig.clips(other, ["youtube"]) == 4


def test_five_a_day_for_each_account(rig):
    one = rig.on_vyro()
    rig.sent(one, "tiktok", "confirmed", ago=3 * 86400)
    for n in range(5):
        rig.sent(one, "youtube", ago=3600.0 * (n + 1))
    assert rig.clips(one) == 0 and rig.clips(one, ["youtube"]) == 0 and rig.clips(one, ["tiktok"]) == 5
    rig.now += 19 * 3600 + 60       # the first one falls out of the 24 hours
    assert rig.clips(one, ["youtube"]) == 1


def test_a_link_over_the_limit_waits_and_goes_in_by_itself(rig):
    one = rig.on_vyro()
    subs = [rig.sent(one) for _ in range(3)]
    url = rig.post(one, "tiktok")
    rig.look(3)
    assert (rig.row(url)["status"], rig.row(url)["status_reason"]) == ("ready", clipto_vyro.FULL) and not rig.v.pressed
    rig.until(8 * 3600, every=600)
    assert not rig.v.pressed
    # The list says that one was approved.
    rig.vyro.show(next(iter(rig.vyro.campaigns.values())), rig.db.get_submission(subs[0])["post_url"], "Earning")
    rig.db.set_submission(subs[0], next_attempt_at=rig.now)
    rig.look(3)
    assert rig.row(url)["status"] == "awaiting_confirmation" and len(rig.v.pressed) == 1


def test_a_link_doesnt_wait_for_ever(rig):
    one = rig.on_vyro()
    for _ in range(3):
        rig.sent(one)
    url = rig.post(one, "tiktok")
    rig.until(6.9 * 86400, every=3600)
    assert rig.row(url)["status"] == "ready"
    rig.until(0.5 * 86400, every=3600)
    assert (rig.row(url)["status"], rig.row(url)["status_reason"]) == ("failed", clipto_vyro.FULL) and not rig.v.pressed


def test_with_every_switch_off_nobody_waits_for_an_approval(rig):
    one = rig.on_vyro()
    for _ in range(3):
        rig.sent(one)
    url = rig.post(one, "tiktok")
    rig.db.conn.execute("UPDATE watches SET clipto = ''")
    rig.db.conn.commit()
    rig.look()
    assert rig.row(url)["status"] == "failed"


# ---- what the form answers -------------------------------------------------------------------------------------------


@pytest.mark.parametrize("answer,status,words", [
    ("", "awaiting_confirmation", ""), ("not_allowed", "failed", "Vyro refused this link: Not allowed in this campaign"),
    ("blocker", "failed", "Vyro refused this link: Blocker"), ("locked", "failed", clipto_vyro.CLOSED),
    ("needs_file", "failed", clipto_vyro.NEEDS_FILE), ("limit", "ready", clipto_vyro.FULL_OTHER),
    ("wrong_account", "ready", "Link your YouTube account on Vyro"), ("process", "ready", clipto_vyro.CANT_READ)])
def test_each_answer_leads_where_it_should(rig, answer, status, words):
    url = rig.post(rig.on_vyro(answer=answer))
    rig.look()
    row = rig.row(url)
    assert row["status"] == status and row["status_reason"].startswith(words) and len(rig.v.pressed) == 1
    rig.look(5)
    assert len(rig.v.pressed) == 1


def test_an_account_that_is_missing_is_asked_for_two_days(rig):
    url = rig.post(rig.on_vyro(answer="wrong_account"))
    rig.until(50 * 3600 + 7 * 3600, every=600)
    assert rig.row(url)["status"] == "failed" and len(rig.v.pressed) in (18, 19, 20)


def test_the_person_who_linked_the_account_is_not_kept_waiting(rig, tmp_path):
    from server.clipto_page import Page

    one = rig.on_vyro(answer="wrong_account")
    url = rig.post(one)
    rig.look()
    page = Page(None, tmp_path, bridge=None, look=None, broadcaster=None, port=8765, clock=lambda: rig.now)
    [waits] = [e for e in page.happened(rig.db, 1) if e["what"] == "waits"]
    assert waits["again"] == rig.row(url)["next_attempt_at"] and 0 < waits["again"] - rig.now <= 1800
    # Never more than three hours, whenever it is linked.
    longest = 0.0
    for _ in range(4 * 40):
        rig.until(900, every=300)
        longest = max(longest, rig.row(url)["next_attempt_at"] - rig.now)
    assert rig.row(url)["status"] == "ready" and longest <= 3 * 3600
    next(iter(rig.vyro.campaigns.values()))["answer"] = ""
    rig.until(3 * 3600 + 1800, every=300)       # the list is asked twice before it goes in again
    assert rig.row(url)["status"] == "awaiting_confirmation" and not any(e["what"] == "waits" for e in page.happened(rig.db, 1))


def test_a_link_vyro_cannot_open_yet(rig):
    url = rig.post(rig.on_vyro(answer="process"))
    rig.until(5 * 3600, every=300)
    assert rig.row(url)["status"] == "failed" and len(rig.v.pressed) == 4


@pytest.mark.parametrize("reason", ["no_app", "busy", "signin_open", "offline", "no_browser", "blocked", "not_allowed", "changed",
                                    "robot_check", "resting"])
def test_nothing_was_pressed_so_it_is_tried_again(rig, reason):
    url = rig.post(rig.on_vyro())
    rig.v.fail = {"submit_page": [reason]}
    rig.look()
    assert rig.row(url)["status"] == "ready" and rig.row(url)["next_attempt_at"] == rig.now + 60
    rig.until(70)
    assert rig.row(url)["status"] == "awaiting_confirmation" and len(rig.v.pressed) == 1


def test_a_page_that_never_fits_ends_after_a_day(rig):
    url = rig.post(rig.on_vyro())
    rig.v.fail = {"submit_page": "changed"}
    rig.until(30 * 3600, every=300)
    assert (rig.row(url)["status"], rig.row(url)["status_reason"]) == ("failed", clipto_vyro.GAVE_UP)
    assert rig.v.asked.count("submit_page") == 1 + len(clipto_vyro.LATER)


def test_signed_out_is_said_once_and_the_link_goes_in_later(rig):
    url = rig.post(rig.on_vyro())
    rig.v.fail = {"submit_page": ["signed_out"]}
    rig.look(5)
    assert [e for e in rig.events if e.get("signed_out")] == [{"type": "clipto", "signed_out": "vyro"}]
    assert (rig.row(url)["status"], rig.row(url)["status_reason"]) == ("ready", cl.SIGN_IN)
    rig.db.set_clipto_signin("vyro", "ok")
    rig.look()
    assert rig.row(url)["status"] == "awaiting_confirmation"
    late = rig.post(1)
    rig.db.set_clipto_signin("vyro", "ended")
    rig.until(50 * 3600, every=3600)
    assert (rig.row(late)["status"], rig.row(late)["status_reason"]) == ("failed", clipto_vyro.NO_SIGN_IN)


def test_the_clips_own_file_and_only_that(rig, tmp_path):
    one = rig.on_vyro()
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"clip")

    def given(change=lambda: None):
        url = rig.post(one)
        clip = rig.db.conn.execute("SELECT MAX(id) FROM clips").fetchone()[0]
        rig.db.conn.execute("UPDATE clips SET path = ? WHERE id = ?", (str(path), clip))
        rig.db.conn.commit()
        change()
        rig.look()
        assert rig.v.pressed[-1]["url"] == url
        return rig.v.pressed[-1]["file"]

    assert given() == str(path.resolve())
    ahead = time.time() + 3600
    assert given(lambda: os.utime(path, (ahead, ahead))) == ""       # changed since it was posted
    assert given(path.unlink) == ""


def test_a_clip_on_a_network_drive_goes_in_without_its_file(rig, tmp_path, monkeypatch):
    path = tmp_path / "clip.mp4"
    path.write_bytes(b"clip")
    url = rig.post(rig.on_vyro())
    rig.db.conn.execute("UPDATE clips SET path = ?", (str(path),))
    rig.db.conn.commit()
    monkeypatch.setattr(clipto_vyro.Path, "resolve", lambda self: PureWindowsPath(r"\\server\share\clip.mp4"))
    rig.look()
    assert rig.v.pressed[0]["file"] == "" and rig.row(url)["status"] == "awaiting_confirmation"


# ---- the form's word is a hint, the list is the truth ------------------------------------------------------------------------


@pytest.mark.parametrize("state", ["limit", "again", "account"])
def test_a_link_that_is_in_all_the_same_is_never_sent_again(rig, state):
    url = rig.post(rig.on_vyro())
    rig.v.said = {"state": state, "text": "Up to 5 posts every 24 hours."}
    rig.look()
    assert rig.row(url)["status"] == "ready" and rig.links_in(url) == 1
    rig.until(2 * 86400, every=600)
    assert rig.links_in(url) == len(rig.v.pressed) == 1
    row = rig.row(url)
    assert (row["status"], row["status_reason"], bool(row["remote_id"])) == ("awaiting_confirmation", "", True)


@pytest.mark.parametrize("answer", ["limit", "process", "wrong_account"])
@pytest.mark.parametrize("how", ["offline", "not whole"])
def test_nothing_is_sent_again_while_the_list_cannot_be_read(rig, answer, how):
    url = rig.post(rig.on_vyro(answer=answer))
    if how == "offline":
        rig.v.fail = {"links": "offline"}
    else:
        rig.v.lists = [{"complete": False, "posts": []}] * 500
    rig.look()
    rig.until(3 * 86400, every=600)
    assert len(rig.v.pressed) == 1 and rig.row(url)["status"] == "ready" and rig.v.asked.count("links") > 10
    rig.v.fail, rig.v.lists = {}, []
    next(iter(rig.vyro.campaigns.values()))["answer"] = ""
    rig.until(2 * 3600, every=600)
    assert len(rig.v.pressed) == 2 and rig.row(url)["status"] == "awaiting_confirmation"


def test_a_list_nobody_can_read_for_a_week(rig):
    url = rig.post(rig.on_vyro(answer="wrong_account"))
    rig.v.fail = {"links": "offline"}
    rig.until(7.5 * 86400, every=1800)
    assert (rig.row(url)["status"], rig.row(url)["status_reason"]) == ("awaiting_confirmation", clipto_vyro.MAYBE) and len(rig.v.pressed) == 1


def test_a_limit_at_the_second_try_is_still_the_second_try(rig):
    url = rig.post(rig.on_vyro(answer="silent_out"))
    rig.look()
    next(iter(rig.vyro.campaigns.values()))["answer"] = "limit"
    rig.until(30 * 60, every=30)
    assert len(rig.v.pressed) == 2 and rig.row(url)["error"] == clipto_vyro.ASK_SECOND
    next(iter(rig.vyro.campaigns.values()))["answer"] = "silent_out"
    rig.until(3 * 86400, every=600)
    assert len(rig.v.pressed) == 3 and rig.row(url)["status_reason"] == clipto_vyro.MAYBE


def test_nothing_was_pressed_so_no_list_is_needed(rig):
    rig.post(rig.on_vyro())
    rig.v.said, rig.v.fail = {"state": "account", "text": "", "pressed": False}, {"links": "offline"}
    rig.until(3600, every=60)
    assert len(rig.v.pressed) == 2


def test_two_entries_for_one_link(rig):
    one = rig.on_vyro()
    urls = [rig.post(one) for _ in range(3)]
    rig.look(3)
    states = [("approved", "refused"), ("refused", "waiting"), ("refused", "approved")]
    rig.v.lists = [{"complete": True, "posts": [{"url": u, "state": s, "note": ""} for u, two in zip(urls, states) for s in two]}]
    rig.until(3700, every=600)
    assert [rig.row(u)["status"] for u in urls] == ["confirmed", "awaiting_confirmation", "confirmed"]


# ---- the two days count from when the trouble began ----------------------------------------------------------------------------


def waited(rig, days=3):
    one = rig.on_vyro()
    subs = [rig.sent(one) for _ in range(3)]
    url = rig.post(one, "tiktok")
    rig.until(days * 86400, every=3600)
    assert rig.row(url)["status_reason"] == clipto_vyro.FULL
    return url, subs


def test_a_sign_in_that_ends_after_a_long_wait(rig):
    url, subs = waited(rig)
    rig.db.set_clipto_signin("vyro", "ended")
    rig.until(47 * 3600, every=1800)
    assert (rig.row(url)["status"], rig.row(url)["status_reason"]) == ("ready", cl.SIGN_IN)
    rig.db.set_clipto_signin("vyro", "ok")
    rig.look()
    assert rig.row(url)["status_reason"] == clipto_vyro.FULL        # what it waited for before
    rig.db.set_clipto_signin("vyro", "ended")
    rig.until(47 * 3600, every=1800)
    assert rig.row(url)["status"] == "ready"
    rig.until(2 * 3600, every=1800)
    assert (rig.row(url)["status"], rig.row(url)["status_reason"]) == ("failed", clipto_vyro.NO_SIGN_IN) and not rig.v.pressed


def test_one_that_may_be_in_isnt_called_not_in_when_nobody_signs_in(rig):
    """The form said no although it took the link, and its list was never read."""
    url = rig.post(rig.on_vyro())
    rig.v.said, rig.v.fail = {"state": "limit", "text": "Up to 5 posts every 24 hours."}, {"links": "offline"}
    rig.look()
    rig.db.set_clipto_signin("vyro", "ended")
    rig.until(50 * 3600, every=1800)
    assert (rig.row(url)["status"], rig.row(url)["status_reason"]) == ("awaiting_confirmation", clipto_vyro.MAYBE)
    assert rig.links_in(url) == len(rig.v.pressed) == 1
    # Somebody signs in later: the list settles it, and nothing is pressed.
    rig.v.fail = {}
    rig.db.set_clipto_signin("vyro", "ok")
    rig.until(3 * 3600, every=600)
    assert (rig.row(url)["status"], rig.row(url)["status_reason"]) == ("awaiting_confirmation", "") and rig.row(url)["remote_id"]
    assert rig.links_in(url) == len(rig.v.pressed) == 1


def test_an_account_that_is_missing_after_a_long_wait(rig):
    url, subs = waited(rig)
    one = next(iter(rig.vyro.campaigns.values()))
    one["answer"] = "wrong_account"
    for sub in subs:        # a list without any of them would not be believed
        rig.vyro.show(one, rig.db.get_submission(sub)["post_url"], "Earning" if sub == subs[0] else "Pending")
    rig.db.set_submission(subs[0], status="confirmed")
    rig.until(40 * 3600, every=600)
    assert rig.row(url)["status"] == "ready" and "Link your TikTok account" in rig.row(url)["status_reason"]
    rig.until(16 * 3600, every=600)
    assert rig.row(url)["status"] == "failed"


# ---- nobody saw how it ended ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("answer", ["silent", "error"])
def test_it_went_in_without_a_word(rig, answer):
    url = rig.post(rig.on_vyro(answer=answer))
    rig.look(2)
    assert rig.row(url)["status"] == "awaiting_confirmation" and rig.row(url)["remote_id"] and len(rig.v.pressed) == 1


@pytest.mark.parametrize("how", ["silent_out", "timeout", "crashed"])
def test_not_in_the_list_twice_is_one_more_try_and_no_third(rig, how):
    url = rig.post(rig.on_vyro(answer="silent_out"))
    if how != "silent_out":
        rig.v.fail = {"submit_page": [how]}
    started = rig.now
    rig.look()
    rig.until(19 * 60, every=30)
    assert rig.row(url)["status"] == "sending" and rig.v.asked.count("submit_page") == 1
    rig.until(3 * 60, every=30)
    assert rig.v.asked.count("submit_page") == 2 and rig.now - started >= 1200
    rig.until(3 * 86400, every=600)
    assert rig.v.asked.count("submit_page") == 2
    assert (rig.row(url)["status"], rig.row(url)["status_reason"]) == ("awaiting_confirmation", clipto_vyro.MAYBE)
    # It shows up after all.
    rig.vyro.show(next(iter(rig.vyro.campaigns.values())), url)
    rig.until(7 * 3600, every=600)
    assert rig.row(url)["remote_id"] and not rig.row(url)["status_reason"]


def test_the_second_try_is_remembered_whatever_comes_after(rig):
    url = rig.post(rig.on_vyro(answer="silent_out"))
    rig.look()
    rig.until(20 * 60 + 5, every=5)
    assert rig.v.asked.count("submit_page") == 2 and rig.row(url)["error"] == clipto_vyro.SECOND
    rig.v.fail = {"submit_page": ["changed", "busy", "offline"]}
    rig.db.set_submission(rig.row(url)["id"], status="ready")       # and told to wait each time
    rig.until(3600, every=30)
    assert rig.v.asked.count("submit_page") == 6 and rig.row(url)["error"] == clipto_vyro.SECOND
    rig.until(6 * 3600, every=60)
    assert rig.v.asked.count("submit_page") == 6 and rig.row(url)["status_reason"] == clipto_vyro.MAYBE


@pytest.mark.parametrize("said", [
    {"complete": False, "posts": []}, {"complete": True, "posts": [{"url": "https://vm.tiktok.com/ZM1/", "state": "waiting", "note": ""}]}],
    ids=["not the whole list", "a link nobody can read"])
def test_a_list_that_cannot_tell_never_leads_to_a_press(rig, said):
    url = rig.post(rig.on_vyro(answer="silent_out"))
    rig.v.lists = [said] * 50
    rig.until(3600, every=60)
    assert len(rig.v.pressed) == 1 and rig.row(url)["status_reason"] == clipto_vyro.MAYBE


def test_a_list_without_one_it_showed_before_cannot_tell(rig):
    one = rig.on_vyro()
    before = rig.sent(one)
    rig.db.set_submission(before, remote_id="youtube:abcdefghijk")
    next(iter(rig.vyro.campaigns.values()))["answer"] = "silent_out"
    url = rig.post(one, "tiktok")
    rig.until(3600, every=60)
    assert len(rig.v.pressed) == 1 and rig.row(url)["status_reason"] == clipto_vyro.MAYBE


def test_a_list_that_cannot_be_read_for_a_day(rig):
    url = rig.post(rig.on_vyro(answer="silent_out"))
    rig.v.fail = {"links": "offline"}
    rig.until(23 * 3600, every=300)
    assert rig.row(url)["status"] == "sending"
    rig.until(2 * 3600, every=300)
    assert len(rig.v.pressed) == 1 and rig.row(url)["status_reason"] == clipto_vyro.MAYBE


@pytest.mark.parametrize("there", [True, False])
def test_already_submitted(rig, there):
    url = rig.post(rig.on_vyro(answer="already"))
    if there:
        rig.vyro.show(next(iter(rig.vyro.campaigns.values())), url)
    rig.until(3600, every=60)
    assert len(rig.v.pressed) == 1
    if there:
        assert rig.row(url)["status"] == "awaiting_confirmation" and rig.row(url)["remote_id"]
    else:
        assert rig.row(url)["status"] == "failed" and "Already submitted" in rig.row(url)["status_reason"]


def test_one_that_counts_as_in_but_isnt_in_the_list(rig):
    one = rig.on_vyro()
    url, other = rig.post(one), rig.post(one)
    rig.look(3)
    mine = rig.vyro.posts[next(iter(rig.vyro.campaigns))]
    mine[:] = [p for p in mine if p["url"] == other]
    rig.until(2 * 3600, every=600)
    assert not rig.row(url)["status_reason"]
    rig.until(6 * 3600, every=600)
    assert (rig.row(url)["status"], rig.row(url)["status_reason"]) == ("awaiting_confirmation", clipto_vyro.NOT_LISTED)
    assert len(rig.v.pressed) == 2


def test_the_only_one_that_counts_as_in_and_the_list_is_empty(rig):
    """Twice empty is enough to say so. It never leads to another press."""
    url = rig.post(rig.on_vyro())
    rig.look(3)
    rig.vyro.posts[next(iter(rig.vyro.campaigns))].clear()
    rig.until(2 * 3600, every=600)
    assert not rig.row(url)["status_reason"]
    rig.until(6 * 3600, every=600)
    assert (rig.row(url)["status"], rig.row(url)["status_reason"]) == ("awaiting_confirmation", clipto_vyro.NOT_LISTED)
    rig.until(3 * 86400, every=3600)
    assert len(rig.v.pressed) == 1


def test_one_reading_serves_every_link_of_a_campaign_and_how_often(rig):
    one = rig.on_vyro()
    for _ in range(3):
        rig.post(one)
    rig.look(4)
    rig.until(3 * 86400, every=600)
    assert 11 <= rig.v.asked.count("links") <= 16
    before = rig.v.asked.count("links")
    rig.until(5 * 86400, every=1800)
    assert 4 <= rig.v.asked.count("links") - before <= 7
    rig.db.conn.execute("UPDATE watches SET clipto = ''")
    rig.db.conn.commit()
    before = len(rig.v.asked)
    rig.until(2 * 86400, every=3600)
    assert len(rig.v.asked) == before


# ---- one browser for two sites --------------------------------------------------------------------------------------------------


def test_a_link_for_content_rewards_goes_first(rig):
    rig.sign_in()
    cr, vyro = rig.campaign(), rig.on_vyro()
    url = rig.post(vyro)
    _item, (clip,) = rig.video(cr)
    CampaignPublisher(rig.db).publish(clip, ["youtube"], state="processing")     # out any moment
    rig.links._ask_publisher = lambda *a: None
    rig.look(3)
    assert not rig.v.asked and rig.row(url)["status"] == "ready"
    rig.now += 29 * 60          # its half hour is over: it holds nobody up any longer
    rig.look()
    assert rig.row(url)["status"] == "awaiting_confirmation"


def test_one_browser_job_a_look(rig):
    one = rig.on_vyro()
    for _ in range(3):
        rig.post(one)
    for n in range(1, 4):
        rig.look()
        assert len(rig.v.asked) == n


def test_reading_briefs_waits_for_a_form_of_content_rewards(tmp_path, monkeypatch, world):
    world.sites.vyro.add(night())
    desk = Desk(tmp_path, monkeypatch, world, max_posts=1)
    busy = [True]
    monkeypatch.setattr(clipto_vyro, "hurry", lambda d, now, *, form=False: form and busy[0])
    desk.post()
    desk.whole()
    assert "read" not in desk.v.asked and desk.item()["clipto_note"] == clipto.LOOKING
    busy[0] = False
    desk.whole()
    desk.whole()
    desk.once_on_vyro(clips=(0,))


# ---- the page -------------------------------------------------------------------------------------------------------------------------


@pytest.fixture
def page(page_world):  # noqa: F811
    v = Vyro(page_world.sites.vyro, time.time)
    v.knows = False
    call = page_world.desktop.call

    def both(name, browser, /, **args):
        if args.get("site") == "vyro" and name != "sign_in":
            page_world.desktop.jobs.append((name, browser, {k: a for k, a in args.items() if k != "wait"}))
            return v(name, browser, **args)
        return call(name, browser, **args)

    page_world.desktop.call, page_world.v = both, v
    return page_world


def until(check, seconds=10):
    end = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < end
        time.sleep(0.02)


def rows(page) -> dict:
    return {s["id"]: (s["state"], s["note"]) for s in page.ask("GET", "/clipto/status")["sites"]}


def test_vyro_alone_is_enough_to_turn_it_on(page):
    page.woop()
    watch = page.watch()
    on = {"on": True, "agreed": True}
    assert page.ask("PUT", f"/watches/{watch}/clipto", on, 409)["detail"] == "Sign in to Content Rewards or Vyro first."
    assert rows(page) == {"content_rewards": ("", ""), "vyro": ("", "")}
    page.ask("POST", "/clipto/sign-in", {"site": "vyro"})
    assert page.desktop.done("sign_in")[-1][1] == {"site": "vyro"}       # its address is the desktop app's own
    page.v.knows = True
    page.desktop.pc["signin_open"] = False
    until(lambda: rows(page)["vyro"][0] == "ok")
    assert rows(page)["content_rewards"] == ("", "") and page.ask("GET", "/clipto/status")["signed_in"]
    assert page.ask("PUT", f"/watches/{watch}/clipto", on)["on"]
    page.ask("POST", "/clipto/sign-in", {"site": "example"}, 422)


def test_a_sign_in_that_cannot_be_told(page):
    page.v.fail = {"check_sign_in": "changed"}
    page.ask("POST", "/clipto/sign-in", {"site": "vyro"})
    page.desktop.pc["signin_open"] = False
    until(lambda: rows(page)["vyro"][1])
    assert rows(page)["vyro"][0] == "" and "can't tell whether you're signed in" in rows(page)["vyro"][1]


def test_one_of_two_signed_out(page):
    page.signed_in()
    page.db.set_clipto_signin("vyro", "ended")
    assert rows(page) == {"content_rewards": ("ok", ""), "vyro": ("ended", "Links for Vyro wait until then.")}
    assert page.ask("GET", "/clipto/status")["signed_in"]
    page.db.set_clipto_signin("vyro", "ok")
    page.db.set_clipto_signin("api", "ended")
    assert rows(page) == {"content_rewards": ("ended", "Links for Content Rewards wait until then."), "vyro": ("ok", "")}
    page.db.set_clipto_signin("vyro", "ended")
    assert not page.ask("GET", "/clipto/status")["signed_in"]


def test_another_browser_has_its_own_sign_in(page):
    page.signed_in()
    page.db.set_clipto_signin("vyro", "ok")
    page.db.set_clipto_browser("chrome")
    page.ask("PATCH", "/clipto/settings", {"browser": "msedge"})
    until(lambda: ("check_sign_in", "msedge", {"site": "vyro"}) in page.desktop.jobs)
    assert page.db.clipto_signin()["vyro"] == "ended"


def test_a_vyro_campaign_is_added_by_its_link_or_its_name(page):
    one = page.sites.vyro.add(night())
    address = page.sites.vyro.url + "/campaigns/" + one["id"]
    watch = page.watch()
    # Not signed in there: its list isn't read, and a pasted link says why.
    said = page.ask("GET", "/clipto/campaigns?q=night")
    assert said["campaigns"] == [] and said["more"] == "Vyro's show once you're signed in there."
    assert not page.sites.vyro.log
    [shown] = page.ask("GET", f"/clipto/campaigns?q={address}")["campaigns"]
    assert (shown["site"], shown["reason"]) == ("vyro", "Sign in to Vyro first, under Clipto Mining on a channel.")
    assert page.ask("POST", "/clipto/campaigns/add", {"campaign": address}, 409)["detail"] == "Sign in to Vyro first, under Clipto Mining on a channel."
    page.db.set_clipto_signin("vyro", "ok")
    # Signed in to Vyro alone, it is Content Rewards' lists that aren't read.
    for api, more in (("ok", ""), ("", "Content Rewards' show once you're signed in there.")):
        page.db.set_clipto_signin("api", api)
        assert page.ask("GET", "/clipto/campaigns?q=nobody")["more"] == more
    [shown] = page.ask("GET", "/clipto/campaigns?q=night")["campaigns"]
    assert (shown["name"], shown["site"], shown["reason"]) == ("Moonpetal Night Clips", "vyro", "")
    assert page.ask("POST", "/clipto/campaigns/add", {"campaign": shown["address"]})["watch_id"] == watch
    assert page.ask("GET", f"/watches/{watch}/clipto")["links"] == [{"uuid": one["id"], "address": address, "name": one["title"]}]
    page.ask("POST", f"/watches/{watch}/clipto/forget", {"campaign": address})
    assert page.ask("GET", f"/watches/{watch}/clipto")["links"] == []


@pytest.mark.parametrize("why,words", [("region", "It isn't open where you live."), ("changed", "The campaign's page looks different."),
                                       ("offline", "Can't reach Vyro. Try again in a moment."), ("signed_out", "Sign in to Vyro first, under Clipto Mining on a channel.")])
def test_a_vyro_campaign_that_cannot_be_added(page, why, words):
    one = page.sites.vyro.add(night())
    page.db.set_clipto_signin("vyro", "ok")
    page.v.fail = {"read": why}
    watch = page.watch()
    assert page.ask("POST", "/clipto/campaigns/add", {"campaign": one["id"], "watch_id": watch}, 409)["detail"] == words
    assert json.loads(page.db.get_watch(watch)["clipto_links"]) == []


def test_a_creator_who_isnt_watched_yet(page):
    one = page.sites.vyro.add(night())
    page.db.set_clipto_signin("vyro", "ok")
    said = page.ask("POST", "/clipto/campaigns/add", {"campaign": one["id"]})
    assert said == {"channel": {"platform": "twitch", "channel": "moonpetal"}, "name": one["title"]}


def test_a_link_that_waits_says_why_in_the_list(rig, tmp_path):
    url = rig.post(rig.on_vyro(answer="wrong_account"))
    rig.look()
    from server.clipto_page import Page

    shown = Page(None, tmp_path, bridge=None, look=None, broadcaster=None, port=8765).happened(StateDB(tmp_path / "state.db"), 1)
    assert [(e["what"], e["detail"], e["url"]) for e in shown if e["what"] == "waits"] == [("waits", "Link your YouTube account on Vyro", url)]


def test_a_link_cut_off_by_closing_is_said_to_be_checked_from_the_start_on(rig, tmp_path, monkeypatch):
    from server.clipto_page import Page

    url = rig.post(rig.on_vyro())
    rig.v.ends = "before"
    with pytest.raises(Ended):
        rig.look()
    pressed = rig.now
    assert rig.row(url)["status"] == "sending"

    def shown(started) -> list:
        page = Page(None, tmp_path, bridge=None, look=None, broadcaster=None, port=8765, clock=lambda: rig.now, started=started)
        return [(e["what"], e["at"], e["url"]) for e in page.happened(rig.db, 1) if e["what"] not in ("joined", "in")]

    assert shown(pressed - 60) == [("sends", pressed, url)]         # while it is going in, nothing is wrong
    assert shown(pressed + 60) == [("checks", pressed, url)]        # the next start
    rig.now += 400
    assert shown(pressed - 60) == [("checks", pressed, url)]        # and one whose end nobody saw
    rig.until(HOUR, every=60)
    assert rig.row(url)["status"] == "awaiting_confirmation" and shown(pressed + 60) == [] and rig.links_in(url) == 1


def test_the_list_has_words_for_a_link_that_is_checked():
    source = (Path(__file__).resolve().parent.parent / "ui/src/renderer/src/components/watch/CliptoMining.tsx").read_text(encoding="utf-8")
    assert "case 'checks':" in source and "t('Checking whether the link went in')" in source
    assert "case 'sends':" in source and "t('Putting the link in…')" in source
    # Not in the colour of one that went in, and not behind "Link in".
    assert "case 'unsure':\n      return { text: t(e.detail), tone: 'text-warn' }" in source.replace("\r\n", "\n")


# ---- closing the app in the middle --------------------------------------------------------------------------------------


def test_closing_names_a_link_on_its_way_to_vyro_and_the_look_that_settles_it(rig):
    from core.state import StateDB
    from server import unfinished

    seen, call = {"submit_page": [], "links": []}, rig.v

    def named(job, browser, /, **a):
        seen[job].append([(i["what"], i["title"], i["next"]) for i in unfinished.items(
            lambda: StateDB(rig.dir / "state.db"), data_dir=rig.dir)])
        return call(job, browser, **a)

    rig.v = named
    url = rig.post(rig.on_vyro(answer="silent"))        # it went in, and nobody saw that
    rig.look()
    assert rig.row(url)["status"] == "sending"
    rig.look()
    link_ = [("campaign_link", "A great moment", "looks_next")]
    assert seen == {"submit_page": [link_], "links": [link_]} and rig.row(url)["status"] == "awaiting_confirmation"
    rig.until(8 * 3600, every=600)
    assert len(seen["links"]) > 1 and not any(seen["links"][1:])       # how its review went is only a look
