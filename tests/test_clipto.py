"""Clipto Mining from a new video to its posts (server/clipto.py), with
stand-ins on this computer only. Everybody is invented.

Promised here: while it is off nothing of it runs or is even loaded, one video
is joined, queued and posted once wherever the engine ends, nobody is ever
asked, and what a person decides wins."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from clipto_desk import Desk, Ended, Killer, moonpetal
from fakes.campaign_sites_standin import CampaignSites, campaign

from campaigns import lookup
from core import queue
from server import automation, clipto, woopsocial_service
from server.clipto_bridge import Bridge, BrowserError
from server.clipto_page import Page
from sources.channel_feed import NewSourceVideo, Readiness

ROOT = Path(__file__).resolve().parent.parent
HOUR = 3600.0
CREW = campaign("Harbour Crew Pool", kind="pool", reach={"slug": "Crew", "powered_by": "Harbour Crew", "requirements": ["Be kind."], "links": []})


@pytest.fixture
def desk(tmp_path, monkeypatch):
    with CampaignSites() as sites:
        sites.add(CREW)
        yield Desk(tmp_path, monkeypatch, sites)


# ---- hands-free ------------------------------------------------------------------------


def test_a_new_video_goes_all_the_way_by_itself(desk):
    desk.sites.add(moonpetal(hidden_rules=["Clips must be 15-60 seconds long.", "Tag @moonpetalclips in the caption."]))
    desk.post()
    desk.whole()
    item, row = desk.item(), desk.campaign()
    assert (item["clipto_state"], item["publish_state"]) == ("campaign", "done")
    assert row["join_state"] == "joined" and len(desk.sites.joins) == 1
    (job,) = desk.jobs()
    asked = json.loads(job["payload"])["clipto"]
    assert asked == {"campaign_id": row["id"]}
    assert len(desk.woop.posts) == 2        # two clips, although this channel asks first
    for post in desk.woop.posts:
        first = post["text"].split()
        assert "#ad" in first and "#moonpetal" in first and "@moonpetalclips" in post["text"]
    (sent,) = desk.sent
    assert sent["overrides"]["youtube"]["privacy"] == "public"
    assert sent["overrides"]["tiktok"]["privacyLevel"] == "PUBLIC_TO_EVERYONE"
    # Nothing of it was saved to the channel.
    assert "ad" not in json.dumps(desk.run(lambda d: automation.publish_settings(d.get_watch(desk.watch))).hashtags)
    desk.until(6 * HOUR, every=HOUR / 2)
    assert len(desk.woop.posts) == 2 and len(desk.jobs()) == 1 and len(desk.sites.joins) == 1


def test_a_second_video_joins_nothing_again(desk):
    desk.sites.add(moonpetal(hidden_rules=["Tag @moonpetalclips in the caption."]))
    desk.post()
    desk.whole()
    desk.post("v2")
    desk.round(HOUR)
    desk.round(60)
    desk.work("v2")
    desk.round(60)
    assert len(desk.sites.joins) == 1 and len(desk.woop.posts) == 4
    assert "@moonpetalclips" in desk.woop.posts[-1]["text"]     # shown only after joining, and kept


# ---- off is off ------------------------------------------------------------------------------


OFF = '''
import sys
class Never:
    def find_spec(self, name, path=None, target=None):
        if name in {"server.clipto", "server.clipto_links", "server.clipto_page", "server.clipto_bridge", "campaigns.lookup",
                    "campaigns.match", "campaigns.rules", "campaigns.sites", "campaigns.content_rewards", "video_editor.ad_label"}:
            raise AssertionError("loaded while off: " + name)
sys.meta_path.insert(0, Never())
sys.path[:0] = [%r, %r]
import json, tempfile
from pathlib import Path
from test_automation import Env, UC, yt
import server.jobs, server.publisher, core.pipeline
with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
    env = Env(Path(folder)); env.enable()
    env.feed.listings[UC] = []
    watch = env.add(); env.watcher.tick()
    env.client.patch(f"/automation/watches/{watch['id']}", json={"publish": {"mode": "auto", "platforms": ["youtube"]}})
    env.feed.listings[UC] = [yt("new1", published_at=env.now)]
    env.later()
    payload = json.loads(env.jobs()[0]["payload"])
    env.finish("new1")
    env.run(lambda d: d.add_clip("new1", 0, 30, 90, "hook"))
    env.later(60)
    status = env.client.get("/automation").json()
    item = env.run(lambda d: dict(d.watch_items()[0]))
    print(json.dumps({"payload": payload, "sent": env.published, "clipto": status["clipto"], "item": item}))
'''


def test_off_nothing_of_it_is_loaded():
    done = subprocess.run([sys.executable, "-c", OFF % (str(ROOT), str(ROOT / "tests"))], capture_output=True, text=True,
                          encoding="utf-8", timeout=120)
    assert done.returncode == 0, done.stderr[-3000:]
    said = json.loads(done.stdout.strip().splitlines()[-1])
    assert "clipto" not in said["payload"] and said["clipto"] is False
    (sent,) = said["sent"]
    assert "caption_lead" not in sent and sent["overrides"] == {}
    assert said["item"]["clipto_state"] == "" and said["item"]["source_duration"] in (0, None)


def test_a_channel_without_it_beside_one_that_has_it(desk):
    desk.sites.add(moonpetal())
    desk.env.feed.listings["plain"] = []
    desk.env.add("plain", "twitch")
    desk.tick()
    asked = len(desk.sites.log)
    url = "https://www.twitch.tv/videos/p1"
    desk.env.feed.listings["plain"] = [NewSourceVideo("twitch", "plain", "p1", url, "Plain", desk.now)]
    desk.round(16 * 60)
    assert desk.item("p1")["clipto_state"] == "" and desk.item("p1")["state"] == "queued"
    assert "clipto" not in json.loads(desk.jobs()[0]["payload"]) and len(desk.sites.log) == asked


# ---- a campaign that opened just now ----------------------------------------------------------------


def _just_missed(desk, one=None) -> float:
    """The lists are read, a campaign opens, and then a video comes out and is
    decided on those lists. When they were read."""
    desk.post("v0")
    desk.round(16 * 60)
    read = desk.now
    desk.sites.add(one or moonpetal())
    desk.now += 10 * 60
    desk.post()
    desk.round(16 * 60)
    item = desk.item()
    assert (item["state"], item["clipto_state"], item["reason"]) == ("skipped", "skipped", "No open campaign for this creator.")
    return read


@pytest.mark.parametrize("where", ["reach", "content_rewards"])
def test_a_video_that_came_out_after_the_list_was_read_is_decided_once_more(desk, where):
    one = moonpetal() if where == "reach" else campaign("Moonpetal Clips", description="Clips from https://www.twitch.tv/moonpetal")
    read = _just_missed(desk, one)
    while desk.now < read + HOUR - 60:
        desk.round(60)
        assert desk.item()["state"] == "skipped" and desk.sites.joins == []
    desk.until(180, every=60)
    assert desk.item()["clipto_state"] == "campaign" and desk.sites.joins == [one["uuid"]]
    assert desk.item("v0")["state"] == "skipped"        # that one was decided on a list from after it
    desk.work()
    desk.until(HOUR, every=600)
    assert desk.item()["publish_state"] == "done"


def test_it_is_decided_once_more_and_not_again(desk):
    _just_missed(desk, campaign("Brindle Fox Pool", brand="Brindle Fox", kind="pool"))
    said, tell = [], desk.env.watcher._say
    desk.env.watcher._say = lambda text, *a: (said.append(text), tell(text, *a))
    desk.until(3 * HOUR, every=300)
    assert desk.item()["state"] == "skipped" and desk.item()["clipto_next_at"] == 0
    assert sum("No open campaign" in s for s in said) == 1
    desk.sites.add(moonpetal())
    desk.until(3 * HOUR, every=300)
    assert desk.item()["state"] == "skipped" and desk.sites.joins == []


@pytest.mark.parametrize("what", ["skip", "clip it", "added by hand", "normally", "off", "off and on", "a day later"])
def test_what_the_person_decided_stays(desk, what):
    if what == "normally":
        desk.set(clipto_without="normal")
        desk.post("v0")
        desk.round(16 * 60)
        desk.sites.add(moonpetal())
        desk.now += 10 * 60
        desk.post()
        desk.round(16 * 60)
        assert desk.item()["clipto_state"] == "normal"
    elif what == "skip":
        desk.post("v0")
        desk.round(16 * 60)
        desk.sites.add(moonpetal())
        desk.now += 10 * 60
        desk.post()
        desk.now += 16 * 60
        desk.tick()
        item = desk.item()
        assert desk.env.client.post(f"/automation/items/{item['id']}/skip").status_code == 200
    else:
        _just_missed(desk)
    if what == "clip it":
        assert desk.env.client.post(f"/automation/items/{desk.item()['id']}/queue").status_code == 200
    elif what == "added by hand":
        desk.run(lambda d: queue.enqueue_once(d, "v1", {"source": desk.item()["url"]}, title="Stream v1"))
    elif what.startswith("off"):
        desk.run(lambda d: clipto.switch_off(d, d.get_watch(desk.watch)))
        if what == "off and on":
            desk.round(60)
            desk.set(clipto="on", clipto_stopping=0)
    elif what == "a day later":         # the PC was off
        desk.now += 25 * HOUR
    desk.until(2 * HOUR, every=300)
    assert desk.item()["clipto_state"] != "campaign" and desk.sites.joins == []
    if what != "normally" and what != "clip it":
        assert desk.item()["state"] == "skipped"


def test_a_list_that_cant_be_read_then_is_waited_for(desk):
    read = _just_missed(desk)
    paths = ("/llms.txt", "/c/discover/clipping.md", "/reach", "/sitemap-campaigns.xml")
    desk.sites.down.update(dict.fromkeys(paths, 0))
    desk.until(read + 90 * 60 - desk.now, every=300)
    assert desk.item()["state"] == "skipped" and desk.item()["reason"] == "No open campaign for this creator."
    desk.sites.down.clear()
    desk.until(75 * 60, every=300)
    assert desk.item()["clipto_state"] == "campaign" and len(desk.sites.joins) == 1


# ---- the engine ends anywhere --------------------------------------------------------------------


def _killed(tmp_path, monkeypatch, sites, at, after):
    killer = Killer(monkeypatch)
    desk = Desk(tmp_path, monkeypatch, sites)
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
        for _ in range(3):
            desk.whole()
    return desk, killer.count, ended


def _once(desk):
    jobs = [j for j in desk.jobs() if "clipto" in json.loads(j["payload"])]
    assert (len(desk.sites.joins), len(desk.jobs()), len(jobs)) == (1, 1, 1)
    # Every clip on every platform once. An end between the two rows of one
    # send may make it two posts of one platform each.
    out = [(p["text"].split("\n")[0], place) for p in desk.woop.posts for place in p["platforms"]]
    assert sorted(out) == [(f"#ad Moment {n}", place) for n in (0, 60) for place in ("tiktok", "youtube")]
    assert desk.item()["clipto_state"] == "campaign" and desk.item()["publish_state"] == "done"


@pytest.mark.parametrize("after", [False, True], ids=["before", "after"])
@pytest.mark.parametrize("part", range(12))
def test_ended_at_any_write(tmp_path, monkeypatch, part, after):
    """Every write of the whole way, a twelfth of them in each run."""
    at, ran = part + 1, 0
    while True:
        folder = tmp_path / str(at)
        folder.mkdir()
        with CampaignSites() as sites:
            sites.add(CREW, moonpetal())
            desk, _count, ended = _killed(folder, monkeypatch, sites, at, after)
            _once(desk)
        monkeypatch.undo()
        if not ended:
            break
        ran, at = ran + 1, at + 12
    assert ran >= 1


@pytest.mark.parametrize("when", ["before", "after"])
def test_ended_while_joining(desk, when):
    desk.sites.add(moonpetal(hidden_rules=["Tag @moonpetalclips in the caption."]))
    desk.post()
    desk.browser.ends = when
    with pytest.raises(Ended):
        desk.whole()
    assert desk.campaign()["join_state"] == "joining"
    desk.restart()
    desk.whole()
    _once(desk)
    assert "@moonpetalclips" in desk.woop.posts[0]["text"]      # new since the join, told apart after the end too


def test_ended_after_the_post_was_made(desk):
    real = desk.woop.result

    def ends(post):
        raise Ended

    desk.woop.result = ends
    desk.sites.add(moonpetal())
    desk.post()
    with pytest.raises(Ended):
        desk.whole()
    desk.woop.result = real
    desk.restart()
    desk.whole()
    _once(desk)


# ---- no campaign ---------------------------------------------------------------------------------------


def test_nothing_without_a_campaign(desk):
    desk.post()
    desk.whole()
    item = desk.item()
    assert (item["state"], item["clipto_state"]) == ("skipped", "skipped") and item["reason"]
    assert desk.jobs() == [] and desk.woop.posts == []


def test_normal_without_a_campaign(desk):
    desk.set(clipto_without="normal")
    desk.settings(mode="auto")
    desk.post()
    desk.whole()
    assert desk.item()["clipto_state"] == "normal"
    assert "clipto" not in json.loads(desk.jobs()[0]["payload"])
    assert len(desk.woop.posts) == 2 and not any("#ad" in p["text"].split() for p in desk.woop.posts)
    assert "caption_lead" not in desk.sent[0] and "youtube" not in desk.sent[0]["overrides"]


@pytest.mark.parametrize(("without", "hours", "state"), [("normal", 2, "normal"), ("nothing", 48, "skipped")])
def test_how_long_it_tries_counts_from_the_first_try_after_a_start(desk, without, hours, state):
    for page in ("/sitemap-campaigns.xml", "/c/discover/clipping.md", "/reach"):
        desk.sites.down[page] = 503
    desk.sites.campaigns.clear()
    desk.set(clipto_without=without)
    desk.post()
    desk.round(16 * 60)
    assert desk.item()["clipto_state"] == "looking" and desk.item()["clipto_note"] == clipto.UNREACHABLE
    desk.until((hours - 0.9) * HOUR, every=HOUR / 6)
    assert desk.item()["clipto_state"] == "looking"
    desk.restart()          # it counts from here again
    desk.until((hours - 0.9) * HOUR, every=HOUR / 6)
    assert desk.item()["clipto_state"] == "looking" and desk.jobs() == []
    desk.until(3 * HOUR, every=HOUR / 6)
    assert desk.item()["clipto_state"] == state and desk.item()["clipto_note"] == clipto.TOO_LONG


@pytest.mark.parametrize(("reason", "note"), [
    ("robot_check", clipto.ROBOT), ("changed", clipto.CHANGED), ("offline", clipto.UNREACHABLE), ("signed_out", clipto.SIGNED_OUT),
    ("no_app", clipto.NO_BROWSER), ("signin_open", clipto.WINDOW_OPEN), ("busy", clipto.LOOKING), ("resting", clipto.ROBOT)])
def test_a_browser_that_cant_now_is_asked_again(desk, reason, note):
    desk.sites.add(moonpetal())
    desk.post()
    desk.browser.fail = {"read": reason}
    desk.round(16 * 60)
    assert desk.item()["clipto_state"] == "looking" and desk.item()["clipto_note"] == note
    assert desk.sites.joins == [] and desk.jobs() == []
    # The line names the campaign and has its page when the person could look at it there.
    line = desk.run(lambda d: clipto.doing(d, d.get_watch(desk.watch), desk.now))
    assert line["text"] == note and ("campaign" in line) == (note in (clipto.ROBOT, clipto.CHANGED))
    if "campaign" in line:
        assert line["campaign"] == "Moonpetal Clipping Campaign" and "/campaigns/" in line["address"]
    row = desk.run(lambda d: automation.view_item(d, d.watch_items(watch_id=desk.watch)[0], None))
    assert (row["status"], row["clipto"]) == ("waiting_for_queue", "looking")       # not "the queue is full"
    desk.browser.fail = {}
    desk.run(lambda d: d.set_clipto_signin("site", "ok"))
    desk.round(HOUR)
    assert desk.item()["clipto_state"] == "campaign" and len(desk.sites.joins) == 1


def test_one_the_person_joined_themselves_goes_on(desk):
    """What the line says about a robot check: join it yourself."""
    one = desk.sites.add(moonpetal())
    desk.browser.fail = {"join": "robot_check"}
    desk.post()
    desk.round(16 * 60)
    assert desk.item()["clipto_note"] == clipto.ROBOT and desk.sites.joins == []
    desk.sites.joined.add(one["uuid"])
    desk.round(HOUR)
    assert desk.item()["clipto_state"] == "campaign" and desk.sites.joins == []


def test_a_robot_check_before_the_page_is_named(desk):
    """The site shows a robot check instead of the campaign's own page."""
    one = desk.sites.add(moonpetal(page="robot"))
    desk.post()
    desk.round(16 * 60)
    line = desk.run(lambda d: clipto.doing(d, d.get_watch(desk.watch), desk.now))
    assert line["text"] == clipto.ROBOT_PAGE and line["at"] > desk.now
    assert line["campaign"] == "Moonpetal Clipping Campaign" and line["address"].endswith(one["uuid"])
    one["page"] = ""
    desk.round(HOUR)
    assert desk.item()["clipto_state"] == "campaign" and desk.sites.joins == [one["uuid"]]


def test_joining_that_asks_for_more_says_that_the_person_can(desk):
    one = desk.sites.add(moonpetal())
    desk.browser.fail = {"join": "changed"}
    desk.post()
    desk.until(5 * HOUR, every=600)
    line = desk.run(lambda d: clipto.doing(d, d.get_watch(desk.watch), desk.now))
    assert line["text"] == clipto.NOT_JOINED and line["campaign"] == "Moonpetal Clipping Campaign"
    assert desk.browser.asked.count("join") == clipto.JOINS_A_DAY       # and the line stays when no more tries are left
    desk.sites.joined.add(one["uuid"])
    desk.round(HOUR)
    assert desk.item()["clipto_state"] == "campaign" and desk.sites.joins == []


def _line(desk) -> dict:
    return desk.run(lambda d: clipto.doing(d, d.get_watch(desk.watch), desk.now, desk.browser))


def _rests(desk):
    """After a robot check the browser rests, by the real rule and the test's clock."""
    rests, call = Bridge(clock=lambda: desk.now), desk.browser.call

    def asked(job, browser, /, *, wait=0.0, uuid="", **more):
        if rests._rests("content_rewards", uuid):
            raise BrowserError("resting")
        try:
            return call(job, browser, wait=wait, uuid=uuid, **more)
        except BrowserError as e:
            if e.reason == "robot_check":
                rests._checked("content_rewards", uuid)
            raise

    desk.browser.call, desk.browser.rest_left = asked, rests.rest_left


@pytest.mark.parametrize("job", ["read", "join"])
def test_the_time_shown_after_a_robot_check_is_when_it_is_really_tried(desk, job):
    desk.sites.add(moonpetal())
    _rests(desk)
    desk.browser.fail = {job: "robot_check"}
    desk.post()
    desk.round(16 * 60)
    checked, asked = desk.now, len(desk.browser.asked)
    assert _line(desk)["text"] == clipto.ROBOT and abs(_line(desk)["at"] - (checked + HOUR)) < 5
    desk.browser.fail = {}
    while desk.now < checked + HOUR - 60:
        desk.round(60)
        assert len(desk.browser.asked) == asked and abs(_line(desk)["at"] - (checked + HOUR)) < 5      # not before, and it says so
    desk.round(65)      # and not up to an hour after it
    assert desk.item()["clipto_state"] == "campaign" and len(desk.sites.joins) == 1


def test_a_whole_site_that_rests_says_its_own_time(desk):
    """Two campaigns with a robot check within the hour: six hours."""
    one = desk.sites.add(moonpetal())
    desk.browser.rest_left = lambda site, uuid: until - desk.now if uuid == one["uuid"] else 0.0
    desk.browser.fail = {"read": "resting"}
    desk.post()
    desk.now += 16 * 60
    until = desk.now + 6 * HOUR
    desk.round()
    assert abs(_line(desk)["at"] - until) < 5
    # The video doesn't wait that long on a channel that posts normally: no time is better than a wrong one.
    desk.set(clipto_without="normal")
    assert (_line(desk)["text"], _line(desk)["at"]) == (clipto.ROBOT, 0)
    desk.set(clipto_without="nothing")
    desk.until(4 * HOUR, every=600)
    assert abs(_line(desk)["at"] - until) < 5


def test_after_three_tries_the_time_is_when_join_is_pressed_again(desk):
    desk.sites.add(moonpetal())
    desk.browser.fail = {"join": "changed"}
    desk.post()
    desk.round(16 * 60)
    first = desk.now
    desk.until(5 * HOUR, every=60)
    assert desk.browser.asked.count("join") == clipto.JOINS_A_DAY
    assert _line(desk)["text"] == clipto.NOT_JOINED and abs(_line(desk)["at"] - (first + 24 * HOUR)) < 5
    desk.browser.fail = {}
    desk.until(first + 24 * HOUR - 60 - desk.now, every=300)
    assert desk.sites.joins == []
    desk.round(65)
    assert len(desk.sites.joins) == 1


def test_the_list_says_when_the_join_really_happened(desk):
    """The campaign is kept at the first try, and joined an hour later."""
    desk.sites.add(moonpetal())
    desk.browser.fail = {"join": "robot_check"}
    desk.post()
    desk.round(16 * 60)
    desk.browser.fail = {}
    desk.round(HOUR)
    joined = desk.now
    page = Page(None, desk.dir, bridge=desk.browser, look=None, broadcaster=None, port=8765, clock=lambda: desk.now)

    def said() -> list:
        return [e["at"] for e in desk.run(lambda d: page.happened(d, desk.watch)) if e["what"] == "joined"]

    assert desk.sites.joins and said() == [joined]
    desk.work()
    desk.post("v2")
    desk.until(3 * HOUR, every=600)
    assert desk.item("v2")["clipto_state"] == "campaign" and said() == [joined]       # the next video changes nothing


@pytest.mark.parametrize("how", ["cut off", "by hand"])
def test_a_join_nobody_saw_the_end_of_has_its_own_time(desk, how):
    one = desk.sites.add(moonpetal())
    desk.post()
    if how == "cut off":
        desk.browser.ends = "after"
        with pytest.raises(Ended):
            desk.round(16 * 60)
        pressed = desk.now
        desk.restart()
    else:
        desk.browser.fail = {"join": "robot_check"}
        desk.round(16 * 60)
        desk.browser.fail = {}
        desk.sites.joined.add(one["uuid"])
    desk.round(HOUR)
    assert desk.item()["clipto_state"] == "campaign"
    assert clipto._facts(desk.campaign())["joined_at"] == (pressed if how == "cut off" else desk.now)


@pytest.mark.parametrize("said", ["apply", "region", "ended"])
def test_a_join_the_site_said_no_to_is_not_when_it_was_joined(desk, said):
    one = desk.sites.add(moonpetal())
    desk.browser.fail = {"join": said}
    desk.post()
    desk.round(16 * 60)
    assert "pressed" not in clipto._facts(desk.campaign())
    desk.browser.fail = {}
    desk.now += 25 * HOUR
    desk.sites.joined.add(one["uuid"])      # the person got in by hand
    desk.post("v2")
    desk.round(16 * 60)
    desk.round(60)
    assert desk.campaign()["join_state"] == "joined" and clipto._facts(desk.campaign())["joined_at"] >= desk.now - 20 * 60


def test_a_video_with_a_time_still_to_come_holds_up_no_other(desk):
    """Its site gave a wrong time, or the clock was set back."""
    desk.post("odd")
    desk.round(16 * 60)
    _just_missed(desk)
    desk.run(lambda d: d._write("UPDATE watch_items SET published_at = ?, clipto_next_at = 1 WHERE video_id = 'odd'", (desk.now + 5 * HOUR,)))
    desk.until(1.5 * HOUR, every=600)
    assert desk.item("odd")["clipto_state"] == "skipped" and desk.item()["clipto_state"] == "campaign"


def test_lists_out_of_reach_are_asked_for_once_for_all_videos(desk, monkeypatch):
    read, asked = _just_missed(desk), []
    desk.post("v2")
    desk.round(16 * 60)
    assert [desk.item(v)["clipto_next_at"] > 0 for v in ("v1", "v2")] == [True, True]

    def get(address, **_kw):
        asked.append(address)
        raise lookup.Unreachable("offline", address)

    monkeypatch.setattr(desk.runner.home.look.web, "get", get)
    desk.until(read + HOUR + 300 - desk.now, every=60)
    assert asked and len(asked) == len(set(asked)), asked


def test_a_page_read_wrong_once_does_not_end_it(desk):
    """One "signed out" that wasn't true: found out without a person."""
    desk.sites.add(moonpetal())
    desk.browser.fail = {"read": ["signed_out"]}
    real = desk.browser.call

    def call(job, *a, **kw):
        try:
            return real(job, *a, **kw)
        finally:
            if not desk.browser.fail.get(job):
                desk.browser.fail.pop(job, None)

    desk.browser.call = call
    desk.post()
    desk.round(16 * 60)
    assert desk.item()["clipto_note"] == clipto.SIGNED_OUT and desk.run(lambda d: d.clipto_signin())["site"] == "ended"
    desk.until(300, every=60)
    assert desk.run(lambda d: d.clipto_signin()) == {"site": "ok", "api": "ok"}
    assert desk.item()["clipto_state"] == "campaign" and len(desk.sites.joins) == 1


def test_a_sign_in_that_is_really_gone_is_looked_at_once_an_hour(desk):
    desk.run(lambda d: d.set_clipto_signin("site", "ended"))
    desk.browser.knows = False
    desk.until(3 * HOUR - 60, every=60)
    assert desk.browser.asked == ["check_sign_in"] * 3
    assert desk.run(lambda d: d.clipto_signin())["site"] == "ended"
    desk.browser.knows = True
    desk.round(HOUR)
    assert desk.run(lambda d: d.clipto_signin())["site"] == "ok"
    desk.until(3 * HOUR, every=HOUR)
    assert len(desk.browser.asked) == 4         # signed in: not asked


def test_another_browser_picked_meanwhile_keeps_its_own_answer(desk):
    desk.run(lambda d: (d.set_clipto_browser("chrome"), d.set_clipto_signin("site", "ended")))
    real = desk.browser.call

    def call(job, browser, /, **kw):
        desk.run(lambda d: (d.set_clipto_browser("msedge"), d.set_clipto_signin("site", "")))
        return real(job, browser, **kw)

    desk.browser.call = call
    desk.look()
    assert desk.run(lambda d: d.clipto_signin())["site"] == ""


def test_a_clock_that_was_ahead_holds_nothing_up(desk):
    desk.sites.add(moonpetal())
    desk.now += 30 * 24 * HOUR
    desk.browser.fail = {"read": "offline"}
    desk.post()
    desk.round(16 * 60)
    assert desk.item()["clipto_next_at"] > desk.now
    desk.browser.fail = {}
    desk.now -= 30 * 24 * HOUR
    desk.round(60)
    assert desk.item()["clipto_state"] == "campaign"
    desk.now += 30 * 24 * HOUR
    desk.until(2 * HOUR, every=600)
    desk.now -= 30 * 24 * HOUR
    desk.work()
    desk.until(HOUR, every=600)
    assert desk.item()["publish_state"] == "done" and desk.sent


def test_a_join_that_never_takes_is_pressed_three_times_a_day(desk):
    desk.sites.add(moonpetal())
    desk.post()
    desk.browser.fail = {"join": "timeout"}
    desk.round(16 * 60)
    desk.until(12 * HOUR, every=HOUR / 2)
    assert desk.browser.asked.count("join") == clipto.JOINS_A_DAY and desk.jobs() == []


def test_a_campaign_that_wants_an_application_is_not_asked_twice(desk):
    desk.sites.add(moonpetal())
    desk.post()
    desk.browser.fail = {"join": "apply"}
    desk.round(16 * 60)
    assert desk.item()["clipto_state"] == "skipped" and desk.campaign()["join_state"] == "refused"
    desk.post("v2")
    desk.round(HOUR)
    assert desk.item("v2")["clipto_state"] == "skipped" and desk.browser.asked.count("join") == 1


@pytest.mark.parametrize("how", ["a day later", "picked by hand"])
def test_a_refused_campaign_is_looked_at_again(desk, how):
    desk.sites.add(moonpetal())
    desk.browser.fail = {"join": "apply"}
    desk.post()
    desk.round(16 * 60)
    assert desk.item()["clipto_state"] == "skipped" and desk.campaign()["join_state"] == "refused"
    desk.now += HOUR if how == "picked by hand" else 25 * HOUR
    if how == "picked by hand":
        desk.run(lambda d: clipto.look_again(d, desk.campaign()))
    desk.post("v2")
    desk.round(16 * 60)
    assert desk.item("v2")["clipto_state"] == "skipped"         # it still wants an application
    desk.browser.fail = {}                                      # now it doesn't
    desk.now += HOUR if how == "picked by hand" else 25 * HOUR
    if how == "picked by hand":
        desk.run(lambda d: clipto.look_again(d, desk.campaign()))
    desk.post("v3")
    desk.round(16 * 60)
    assert desk.item("v3")["clipto_state"] == "campaign" and desk.campaign()["join_state"] == "joined"
    assert len(desk.sites.joins) == 1


# ---- a person decides -----------------------------------------------------------------------------------------


def test_a_skip_while_it_looks_holds(desk):
    desk.sites.add(moonpetal())
    desk.post()
    desk.tick()
    desk.now += 16 * 60
    desk.tick()
    real = desk.browser.call

    def skipped_meanwhile(job, *a, **kw):
        assert desk.env.client.post(f"/automation/items/{desk.item()['id']}/skip").status_code == 200
        desk.browser.call = real
        return real(job, *a, **kw)

    desk.browser.call = skipped_meanwhile
    desk.look()
    desk.round(HOUR)
    assert desk.item()["state"] == "skipped" and desk.jobs() == [] and desk.woop.posts == []


def test_clip_this_goes_the_channels_own_way(desk):
    desk.post()
    desk.whole()
    assert desk.item()["clipto_state"] == "skipped"
    assert desk.env.client.post(f"/automation/items/{desk.item()['id']}/queue").status_code == 200
    desk.whole()
    assert desk.item()["clipto_state"] == "normal" and desk.item()["publish_state"] == "ask"
    assert "clipto" not in json.loads(desk.jobs()[0]["payload"]) and desk.woop.posts == []


def _by_hand(desk, status):
    def go(d):
        _said, job = queue.enqueue_once(d, "v1", {"url": "https://www.twitch.tv/videos/v1", "min_score": 40})
        if status == "running":
            d.conn.execute("UPDATE jobs SET status = 'running' WHERE id = ?", (job,))
            d.conn.commit()
        return job
    return desk.run(go)


def test_queued_by_hand_and_waiting_becomes_the_campaigns(desk):
    desk.sites.add(moonpetal())
    job = _by_hand(desk, "queued")
    desk.post()
    desk.round(16 * 60)
    (row,) = desk.jobs()
    payload = json.loads(row["payload"])
    assert row["id"] == job and payload["clipto"] == {"campaign_id": desk.campaign()["id"]} and payload["min_score"] == 40


@pytest.mark.parametrize("without", ["nothing", "normal"])
def test_queued_by_hand_and_running_is_the_persons_own(desk, without):
    desk.sites.add(moonpetal())
    desk.set(clipto_without=without)
    _by_hand(desk, "running")
    desk.post()
    desk.round(16 * 60)
    assert desk.item()["clipto_note"] == clipto.STARTED and desk.sites.joins == []
    assert desk.item()["clipto_state"] == {"nothing": "skipped", "normal": "normal"}[without]
    assert "clipto" not in json.loads(desk.jobs()[0]["payload"])


def test_the_same_stream_on_two_sites_goes_in_once(desk):
    desk.sites.add(moonpetal())
    desk.env.feed.listings["moonpetal-yt"] = []
    other = desk.env.add("moonpetal-yt", "youtube")["id"]
    for watch in (desk.watch, other):
        desk.run(lambda d, w=watch: d.set_watch(w, clipto="on", name="Moonpetal"))
    desk.tick()
    desk.post(seconds=3600)
    url = "https://www.youtube.com/watch?v=y1"
    desk.env.feed.listings["moonpetal-yt"] = [NewSourceVideo("youtube", "moonpetal-yt", "y1", url, "Stream", desk.now + HOUR)]
    desk.env.feed.ready[url] = Readiness("ready", duration=3630)
    desk.whole()
    desk.round(HOUR)
    states = sorted(desk.item(v)["clipto_state"] for v in ("v1", "y1"))
    assert states == ["campaign", "skipped"], [tuple(desk.item(v)) for v in ("v1", "y1")]
    assert clipto.TWIN in {desk.item(v)["clipto_note"] for v in ("v1", "y1")} and len(desk.jobs()) == 1


# ---- its clips made a second time --------------------------------------------------------------------------------


def test_clips_made_again_are_the_campaigns_for_as_long_as_they_go_to_it(desk):
    """The new clips are posted for the campaign, so their job says it too, as the first one did."""
    def again():
        return desk.run(lambda d: automation.made_again(d, "v1"))

    desk.sites.add(moonpetal())
    desk.post()
    assert again() == {}
    desk.round(16 * 60)
    desk.run(lambda d: d.set_campaign(desk.campaign()["id"], checked_at=1))     # its page can't be read yet
    desk.work()
    first = json.loads(desk.jobs()[0]["payload"])["clipto"]
    assert desk.item()["publish_state"] == "" and again() == {"clipto": first}
    assert desk.run(lambda d: automation.made_again(d, "another")) == {}
    desk.round(60)
    desk.round(60)
    assert desk.item()["publish_state"] == "done" and len(desk.woop.posts) == 2 and again() == {}


@pytest.mark.parametrize("why", ["ended", "off", "removed", "normal", "chosen"])
def test_clips_made_again_that_do_not_go_to_a_campaign(desk, why):
    desk.sites.add(moonpetal())
    desk.post()
    desk.round(16 * 60)
    desk.run(lambda d: d.set_campaign(desk.campaign()["id"], checked_at=1))
    desk.work()
    item, campaign = desk.item(), desk.campaign()["id"]
    if why == "ended":
        desk.run(lambda d: d.set_campaign(campaign, ended_at="2026-12-24T00:00:00+00:00"))
    elif why == "off":
        desk.run(lambda d: clipto.switch_off(d, d.get_watch(desk.watch)))
    elif why == "removed":
        desk.run(lambda d: d.set_campaign(campaign, archived=1))
    elif why == "normal":
        desk.run(lambda d: d.set_watch_item(item["id"], clipto_state="normal"))
    else:       # some are out already: what is left to send was chosen then, and stays that
        desk.round(60)
        desk.round(60)
        desk.run(lambda d: d.set_watch_item(item["id"], publish_state="publishing"))
        assert desk.item()["chosen_clips"]
    assert desk.run(lambda d: automation.made_again(d, "v1")) == {}


# ---- closing the app, or moving the library, in the middle of a join ----------------------------------------------


def _seen(desk, monkeypatch) -> dict:
    """What closing would name at each of the browser's jobs."""
    from server import unfinished

    seen, call = {}, desk.browser.call

    def look(job, *a, **k):
        seen.setdefault(job + str(sum(j == job for j in desk.browser.asked)),
                        unfinished.items(desk.env.db, data_dir=desk.dir))
        return call(job, *a, **k)

    monkeypatch.setattr(desk.browser, "call", look)
    return seen


def test_closing_names_a_join_and_not_a_look(desk, monkeypatch):
    seen = _seen(desk, monkeypatch)
    desk.sites.add(moonpetal())
    desk.post()
    desk.round(16 * 60)
    named = [{"what": "campaign_join", "title": "Moonpetal Clipping Campaign", "next": "joins_next"}]
    assert seen["read0"] == [] and seen["join0"] == named and seen["read1"] == named      # the last one says if it went through


@pytest.mark.parametrize("when", ["before", "after"])
def test_what_closing_says_of_a_join_is_what_the_next_start_does(desk, monkeypatch, when):
    """It looks at the campaign, and joins if that didn't go through."""
    desk.sites.add(moonpetal())
    desk.post()
    desk.browser.ends = when
    with pytest.raises(Ended):
        desk.whole()
    desk.restart()
    desk.browser.asked.clear()
    seen = _seen(desk, monkeypatch)
    desk.whole()
    assert seen["read0"][0]["what"] == "campaign_join"      # the look that settles it
    assert desk.browser.asked[0] == "read" and desk.browser.asked.count("join") == (when == "before")
    assert len(desk.sites.joins) == 1 and desk.campaign()["join_state"] == "joined"


def test_nothing_is_joined_while_the_library_is_about_to_move(desk, monkeypatch):
    from core import storage_hold

    call = desk.browser.call

    def read(job, *a, **k):
        storage_hold.hold()         # pressed while the campaign's page is read
        return call(job, *a, **k)

    monkeypatch.setattr(desk.browser, "call", read)
    desk.sites.add(moonpetal())
    desk.post()
    try:
        desk.round(16 * 60)
        assert desk.browser.asked == ["read"] and not desk.sites.joins
    finally:
        storage_hold.release()
    monkeypatch.setattr(desk.browser, "call", call)
    desk.round(60)
    assert len(desk.sites.joins) == 1


# ---- it ends early ------------------------------------------------------------------------------------------------


def _clipping(desk, **more):
    one = desk.sites.add(moonpetal(**more))
    desk.post()
    desk.round(16 * 60)
    assert desk.queued()
    desk.run(lambda d: (d.conn.execute("UPDATE jobs SET status = 'running'"), d.conn.commit()))
    return one


def _over(desk, one):
    one["status"] = "completed"
    desk.until(2 * HOUR, every=HOUR / 4)


def _normal_posts(desk, mode: str) -> None:
    """The clips went the channel's own way: by its own setting, nothing of the campaign in them."""
    item = desk.item()
    rows = desk.run(lambda d: [dict(r) for r in d.conn.execute("SELECT * FROM clip_publishes")])
    assert item["clipto_state"] == "normal"
    if mode == "auto":
        assert item["publish_state"] == "done" and len(desk.woop.posts) == 2
        assert all("#ad" not in p["text"].split() and "#moonpetal" not in p["text"].split() for p in desk.woop.posts)
        assert rows and {r["campaign_id"] for r in rows} == {0}
        [sent] = desk.sent
        assert not sent.get("caption_lead") and "isBrandedContent" not in ((sent.get("overrides") or {}).get("tiktok") or {})
    else:
        assert item["publish_state"] == mode and desk.woop.posts == [] and rows == []
    assert desk.run(lambda d: d.conn.execute("SELECT COUNT(*) FROM campaign_submissions").fetchone()[0]) == 0


@pytest.mark.parametrize("mode", ["auto", "ask", "off"])
@pytest.mark.parametrize("made", [False, True])
def test_over_late_with_post_normally(desk, mode, made):
    """With "Post normally" they go out as normal clips, also when the campaign ended after they were made."""
    desk.set(clipto_without="normal")
    desk.settings(mode=mode)
    one = _clipping(desk)
    if made:        # the clips are there, and the campaign's page can't be read, so nothing was sent yet
        desk.run(lambda d: d.set_campaign(desk.campaign()["id"], checked_at=1))
        desk.work()
    _over(desk, one)
    if not made:
        desk.work()
    desk.until(30 * HOUR, every=HOUR)
    assert desk.item()["clipto_note"] == clipto.ENDED
    _normal_posts(desk, mode)


@pytest.mark.parametrize("stop", [False, True])
def test_turned_off_in_the_look_in_which_it_ends(desk, stop):
    """"Post normally" is for as long as the switch is on."""
    desk.set(clipto_without="normal")
    desk.settings(mode="auto")
    _clipping(desk)
    desk.run(lambda d: d.set_campaign(desk.campaign()["id"], checked_at=1))
    desk.work()
    desk.run(lambda d: d.set_campaign(desk.campaign()["id"], ended_at="2026-12-24T00:00:00+00:00"))
    desk.run(lambda d: clipto.switch_off(d, d.get_watch(desk.watch)))
    if stop:
        desk.run(lambda d: clipto.stop_these(d, d.get_watch(desk.watch)))
    desk.until(30 * HOUR, every=HOUR)
    assert desk.woop.posts == [] and desk.item()["clipto_state"] == "ended"
    assert desk.run(lambda d: d.get_watch(desk.watch))["clipto_stopping"] == 0


@pytest.mark.parametrize(("why", "without"), [("ended", "nothing"), ("off", "nothing"), ("off", "normal")])
def test_over_while_clipping_is_never_posted(desk, why, without):
    desk.set(clipto_without=without)
    one = _clipping(desk)
    if why == "ended":
        _over(desk, one)
    else:
        desk.run(lambda d: clipto.switch_off(d, d.get_watch(desk.watch)))
        desk.round(60)
    item = desk.item()
    assert item["clipto_state"] == "ended" and item["clipto_note"] == (clipto.ENDED if why == "ended" else clipto.TURNED_OFF)
    desk.settings(mode="auto")      # not even for a channel that posts by itself
    desk.work()
    desk.until(30 * HOUR, every=HOUR)
    assert desk.woop.posts == [] and desk.item()["publish_state"] == "off"
    if why == "off":
        assert desk.run(lambda d: d.get_watch(desk.watch))["clipto_stopping"] == 0
        assert not desk.run(automation.clipto_active)


@pytest.mark.parametrize("without", ["nothing", "normal"])
def test_over_before_the_job_starts(desk, without):
    desk.set(clipto_without=without)
    one = desk.sites.add(moonpetal())
    desk.post()
    desk.round(16 * 60)
    _over(desk, one)
    if without == "nothing":
        assert desk.jobs() == [] and desk.item()["state"] == "skipped"
    else:
        assert "clipto" not in json.loads(desk.jobs()[0]["payload"]) and desk.item()["clipto_state"] == "normal"


def test_a_rejected_post_is_not_sent_again_once_it_is_over(desk):
    one = desk.sites.add(moonpetal())
    desk.woop.outcome = {"tiktok": "failed", "youtube": "published"}
    desk.post()
    desk.whole()
    sent = len(desk.woop.posts)
    assert sent == 2
    _over(desk, one)
    desk.until(30 * HOUR, every=HOUR)
    assert len(desk.woop.posts) == sent


def test_a_rejected_post_is_sent_again_while_it_runs(desk):
    desk.sites.add(moonpetal())
    desk.woop.outcome = {"tiktok": "failed", "youtube": "published"}
    desk.post()
    desk.whole()
    desk.woop.outcome = {}
    desk.until(30 * HOUR, every=HOUR)
    assert [p["platforms"] for p in desk.woop.posts[2:]] == [["tiktok"], ["tiktok"]]
    assert all("#ad" in p["text"].split() for p in desk.woop.posts)


@pytest.mark.parametrize("how", ["cancelled", "cleared", "failed"])
def test_a_job_that_makes_no_clips(desk, how):
    _clipping(desk)
    if how == "cleared":
        desk.run(lambda d: (d.conn.execute("DELETE FROM jobs"), d.conn.commit()))
    else:
        desk.work(status=how)
        if how == "failed":
            desk.run(lambda d: d.set_watch_item(desk.item()["id"], retries=9))
    desk.round(60)
    item = desk.item()
    assert (item["clipto_state"], item["publish_state"]) == ("ended", "off") and item["clipto_note"]


def test_one_look_that_says_over_is_not_enough(desk):
    one = _clipping(desk)
    one["status"] = "completed"
    desk.round(HOUR + 60)
    assert desk.item()["clipto_state"] == "campaign"
    one["status"] = "active"
    desk.until(HOUR, every=HOUR / 4)
    desk.work()
    desk.round(60)
    assert desk.item()["publish_state"] == "done" and len(desk.woop.posts) == 2


def test_after_a_night_off_it_looks_before_it_posts(desk):
    one = _clipping(desk)
    desk.work()
    one["status"] = "completed"
    desk.now += 9 * HOUR
    desk.restart()
    desk.tick()
    assert desk.woop.posts == []
    desk.until(HOUR, every=HOUR / 4)
    assert desk.woop.posts == [] and desk.item()["clipto_state"] == "ended"


def _off(desk):
    desk.run(lambda d: clipto.switch_off(d, d.get_watch(desk.watch)))
    desk.round(60)


def _watch(desk):
    return desk.run(lambda d: d.get_watch(desk.watch))


def test_switched_off_the_posts_and_links_that_are_left_still_go(desk):
    desk.sites.add(moonpetal())
    desk.post()
    desk.whole()
    _off(desk)
    assert desk.item()["clipto_state"] == "campaign" and _watch(desk)["clipto_stopping"] == 1
    assert desk.env.client.get("/automation").json()["clipto"] is True
    desk.post("v2")
    desk.round(HOUR)
    assert desk.item("v2")["clipto_state"] == "" and len(desk.woop.posts) == 2      # nothing new is looked up


@pytest.mark.parametrize("when", ["lists", "page"])
@pytest.mark.parametrize("what", ["off", "paused", "skipped"])
def test_nothing_is_joined_once_it_was_stopped_meanwhile(desk, when, what):
    """Stopped after the lists were read, or while the campaign's page was."""
    desk.sites.add(moonpetal())

    def stop():
        if what == "off":
            desk.run(lambda d: clipto.switch_off(d, d.get_watch(desk.watch)))
        elif what == "paused":
            desk.set(enabled=0)
        else:
            desk.run(lambda d: d.set_watch_item(desk.item()["id"], state="skipped"))

    find, call = desk.runner._find, desk.browser.call

    def found(*a):
        got = find(*a)
        if when == "lists":
            stop()
        return got

    def read(job, *a, **k):
        got = call(job, *a, **k)
        if job == "read" and when == "page":
            stop()
        return got

    desk.runner._find, desk.browser.call = found, read
    desk.post()
    desk.round(16 * 60)
    desk.round(60)
    assert not desk.sites.joins and "join" not in desk.browser.asked
    assert desk.browser.asked.count("read") == (when == "page")
    assert desk.item()["clipto_state"] == ("skipped" if what == "off" else "looking")
    if what == "paused":        # resumed: it goes on as if nothing had been
        desk.runner._find, desk.browser.call = find, call
        desk.set(enabled=1)
        desk.round(60)
        assert len(desk.sites.joins) == 1 and desk.item()["clipto_state"] == "campaign"


@pytest.mark.parametrize("stuck", [0, 1])
def test_stop_these_too(desk, monkeypatch, stuck):
    desk.sites.add(moonpetal())
    desk.post()
    desk.whole()
    _off(desk)
    asked, left = [], [stuck, 0]

    def take_off(d, item_id, why):
        asked.append(why)
        if left[0] == 0:
            d.conn.execute("UPDATE clip_publishes SET state = 'removed'")
            d.conn.commit()
        return left.pop(0)

    monkeypatch.setattr(clipto.clipto_links, "take_off", take_off)
    desk.run(lambda d: clipto.stop_these(d, d.get_watch(desk.watch)))
    desk.round(60)
    if stuck:
        assert desk.item()["clipto_state"] == "campaign" and _watch(desk)["clipto_stopping"] == 2
        desk.round(60)
    assert set(asked) == {clipto.STOPPED} and len(asked) == 1 + stuck
    assert desk.item()["clipto_state"] == "ended" and _watch(desk)["clipto_stopping"] == 0


@pytest.mark.parametrize(("without", "called"), [("nothing", "take_off"), ("normal", "cancel_links")])
def test_over_with_posts_still_waiting(desk, monkeypatch, without, called):
    desk.set(clipto_without=without)
    one = desk.sites.add(moonpetal())
    desk.post()
    desk.whole()
    asked = []
    for name in ("take_off", "cancel_links"):
        monkeypatch.setattr(clipto.clipto_links, name, lambda d, item, why, name=name: asked.append((name, why)) or 0)
    _over(desk, one)
    assert asked == [(called, clipto.ENDED)] and desk.item()["clipto_state"] == "ended"


def test_turned_on_again_while_it_was_stopping(desk):
    desk.sites.add(moonpetal())
    desk.post()
    desk.whole()
    _off(desk)
    desk.set(clipto="on")
    desk.round(60)
    assert _watch(desk)["clipto_stopping"] == 0
    desk.post("v2")
    desk.round(HOUR)
    assert desk.item("v2")["clipto_state"] == "campaign"


@pytest.mark.parametrize("still", [True, False])
def test_a_refused_link_makes_it_look_at_the_campaign(desk, monkeypatch, still):
    """The link thread leaves the campaign's look at 0 after a refusal."""
    monkeypatch.setattr(clipto.clipto_links, "take_off", lambda d, item, why: 0)
    one = desk.sites.add(moonpetal())
    desk.post()
    desk.whole()
    row = desk.campaign()
    desk.run(lambda d: d.set_campaign(row["id"], checked_at=0))
    if not still:
        one["status"] = "completed"
    desk.look()
    assert bool(desk.campaign()["checked_at"]) is still and not desk.campaign()["ended_at"]
    assert desk.campaign()["join_state"] == ("" if still else "joined")
    desk.until(HOUR / 2, every=HOUR / 6)
    assert bool(desk.campaign()["ended_at"]) is not still


def test_no_clip_goes_out_after_a_known_end(desk):
    from datetime import datetime, timedelta, timezone

    end = datetime.fromtimestamp(desk.now, timezone.utc) + timedelta(hours=30)
    desk.settings(mode="ask", spread=True, per_day=1, day_start="00:00")
    desk.sites.add(moonpetal(end_date=end.isoformat(timespec="milliseconds").replace("+00:00", "Z")))
    desk.post()
    desk.round(16 * 60)
    desk.work(clips=tuple((100 * n, 100 * n + 30, 90 - n) for n in range(6)))
    desk.round(60)
    times = desk.run(lambda d: [r[0] for r in d.conn.execute("SELECT DISTINCT scheduled_for FROM clip_publishes")])
    assert 1 <= len(times) < 6
    assert all(datetime.fromisoformat(t.replace("Z", "+00:00")) < end for t in times)


# ---- the posts ------------------------------------------------------------------------------------------------------------


def test_the_best_clips_go_out_whatever_its_rules_say(desk):
    desk.settings(mode="ask", max_posts=1)
    desk.sites.add(moonpetal(rules=("The Copperline logo must be visible.", "Only the March 4 stream counts."),
                             hidden_rules=["Clips must be 15-60 seconds long.", "Send us a draft first."]))
    desk.post()
    desk.round(16 * 60)
    desk.work(clips=((0, 90, 99), (100, 130, 80), (200, 230, 70)))
    desk.round(60)
    (post,) = desk.woop.posts
    assert "Moment 0" in post["text"] and desk.item()["clipto_state"] == "campaign"


def test_a_clip_posted_by_hand_first_changes_no_choice(desk):
    desk.settings(mode="ask", max_posts=1)
    desk.sites.add(moonpetal())
    desk.post()
    desk.round(16 * 60)
    desk.round(60)
    desk.work(clips=((0, 12, 80), (60, 95, 95)))
    first = desk.run(lambda d: next(c["id"] for c in d.clips_for_video("v1") if c["end_s"] == 12))
    desk.run(lambda d: woopsocial_service.publish_clips(d, desk.dir, once=True, clip_ids=[first], platforms=["youtube"]))
    desk.round(60)
    desk.round(60)
    [sent] = desk.sent
    assert first not in sent["clip_ids"] and len(sent["clip_ids"]) == 1
    assert json.loads(desk.item()["chosen_clips"]) == [[60.0, 95.0]]


def test_a_refused_key_never_asks(desk):
    from publish.errors import PublishError

    desk.sites.add(moonpetal())
    desk.post()
    desk.whole()

    def refuse(d, **kwargs):
        raise PublishError("The key was refused.")

    real, desk.env.watcher._publisher = desk.env.watcher._publisher, refuse
    desk.run(lambda d: d.set_watch_item(desk.item()["id"], publish_state="publishing", publish_retry_at=0))
    desk.round(60)
    item = desk.item()
    assert item["publish_state"] == "publishing" and "refused" in item["publish_error"]
    desk.env.watcher._publisher = real
    desk.until(2 * HOUR, every=HOUR / 2)
    assert desk.item()["publish_state"] == "done" and len(desk.woop.posts) == 2


def test_no_places_never_asks(desk):
    desk.sites.add(moonpetal())
    desk.platforms = []
    desk.settings(mode="ask")
    desk.post()
    desk.round(16 * 60)
    assert desk.item()["clipto_note"] == clipto.NO_PLACES and desk.jobs() == []


# ---- all day --------------------------------------------------------------------------------------------------------------------


def test_it_runs_beside_a_stopped_queue_of_the_persons_own(desk):
    desk.sites.add(moonpetal())
    own = desk.run(lambda d: queue.enqueue_once(d, "own", {"url": "u"})[1])
    desk.run(lambda d: queue.set_paused(d, True))
    desk.post()
    desk.round(16 * 60)
    ours = desk.item()["job_id"]
    assert ours and ours != own
    assert desk.run(queue.is_paused) and list(desk.run(queue.solo)) == [ours]


def test_a_full_disk_waits_and_goes_on(desk, monkeypatch):
    desk.sites.add(moonpetal())
    desk.env.watcher._downloads = desk.dir
    monkeypatch.setattr(clipto, "_free", lambda folder: 5)
    monkeypatch.setattr(clipto, "ROOM", 10)
    desk.post()
    desk.round(16 * 60)
    assert desk.jobs() == [] and desk.item()["reason"] == clipto.NO_ROOM
    assert desk.run(lambda d: clipto.doing(d, d.get_watch(desk.watch), desk.now))["text"] == clipto.NO_ROOM
    monkeypatch.setattr(clipto, "_free", lambda folder: 50)
    desk.round(60)
    assert desk.queued()


def test_the_download_goes_when_every_post_is_out(desk):
    desk.sites.add(moonpetal())
    downloads = desk.dir / "downloads"
    downloads.mkdir()
    desk.env.watcher._downloads = downloads
    source = downloads / "v1.mp4"
    desk.post()
    desk.round(16 * 60)
    source.write_bytes(b"x")
    desk.work()
    desk.round(60)
    assert desk.item()["publish_state"] == "done" and source.exists()      # its posts are only planned
    desk.run(lambda d: (d.conn.execute("UPDATE clip_publishes SET state = 'published'"), d.conn.commit()))
    desk.round(60)
    assert not source.exists()


def test_the_download_stays_while_an_editor_project_plays_it(desk):
    from kitty_editor import registry

    desk.sites.add(moonpetal())
    downloads = desk.dir / "downloads"
    downloads.mkdir()
    desk.env.watcher._downloads = downloads
    source = downloads / "v1.mp4"
    source.write_bytes(b"x")
    desk.post()
    desk.whole()
    project = registry.save(desk.dir, {"id": registry.new_id(), "kind": "clip", "state": "ready", "media": [],
                                       "clock": "source", "video_file": str(source)})
    desk.run(lambda d: (d.conn.execute("UPDATE clip_publishes SET state = 'published'"), d.conn.commit()))
    desk.round(60)
    assert source.exists() and not desk.item()["source_freed"]
    registry.delete(desk.dir, project["id"])
    desk.round(60)
    assert not source.exists() and desk.item()["source_freed"] == 1


def test_another_channels_download_stays(desk):
    desk.set(clipto_without="normal")
    downloads = desk.dir / "downloads"
    downloads.mkdir()
    desk.env.watcher._downloads = downloads
    desk.settings(mode="auto")
    desk.post()
    desk.round(16 * 60)
    (downloads / "v1.mp4").write_bytes(b"x")
    desk.work()
    desk.round(60)
    desk.run(lambda d: (d.conn.execute("UPDATE clip_publishes SET state = 'published'"), d.conn.commit()))
    desk.round(60)
    assert (downloads / "v1.mp4").exists()


def test_the_threads_start_and_end_by_themselves(desk, monkeypatch):
    import time

    monkeypatch.undo()          # the real _keep_running
    for name, value in desk.sites.env().items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(clipto, "EVERY_S", 0.05)
    watcher = desk.env.watcher
    watcher.tick()
    runner = watcher.clipto.runner
    assert runner.alive()
    watcher.tick()
    assert watcher.clipto.runner is runner
    desk.run(lambda d: clipto.switch_off(d, d.get_watch(desk.watch)))
    end = time.time() + 10
    while runner.alive() and time.time() < end:
        time.sleep(0.05)
    assert not runner.alive() and not desk.run(automation.clipto_active)
    watcher.tick()
    assert watcher.clipto.runner is runner      # nothing starts while it is off


def test_the_ai_is_optional(desk):
    desk.env.watcher._worker.config = {"llm": {"backend": "nobody-knows-this"}}
    desk.sites.add(moonpetal())
    desk.post()
    desk.whole()
    assert len(desk.woop.posts) == 2


