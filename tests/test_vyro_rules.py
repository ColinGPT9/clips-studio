"""Vyro's public list and what a brief says, on the engine's side
(campaigns/vyro.py, campaigns/lookup.py), against its stand-in: which
campaigns are open and whose they are, what goes into the caption, that the
campaign's rules change nothing else, and that somebody who uses one site never asks the other.
Creators, brands and pages are invented."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from fakes.campaign_sites_standin import CampaignSites
from fakes.campaign_sites_standin import campaign as cr_campaign
from fakes.vyro_standin import campaign

from campaigns import lookup, rules, sites, vyro
from campaigns.lookup import Lookup, Unreachable, Web
from campaigns.match import Who
from core.state import StateDB

MOON = Who("youtube", "UC" + "m" * 22, name="Moonpetal", handle="@moonpetal", video="youtube:abcdefghijk")
CHANNEL = "https://www.youtube.com/@moonpetal"
PLACES = ["youtube", "tiktok", "instagram"]


class World:
    def __init__(self, sites_, db, monkeypatch):
        self.sites, self.vyro, self.db, self.now = sites_, sites_.vyro, db, 1_800_000_000.0
        for name, value in sites_.env().items():
            monkeypatch.setenv(name, value)
        self.look = Lookup(Web(every=0), now=lambda: self.now)
        self.read: list[str] = []

    def sign_in(self, **halves):
        for half, value in halves.items():
            self.db.set_clipto_signin(half, value)

    def inside(self, id: str, name: str) -> dict:
        """The browser's `read`, from the same campaigns as the stand-in's."""
        self.read.append(id)
        c = self.vyro.campaigns[id]
        assert name == c["title"]
        lines, links = [name, c["brand"]], []
        for label, said in c["brief"]:
            lines += [label, *said]
            links += [{"url": s, "text": s, "under": label.lower()} for s in said if s.startswith("https://")]
        return {"joined": False, "lines": lines, "links": links, "icons": c["icons"] if c["named"] else []}

    def find(self, who=MOON, places=PLACES, **more):
        return self.look.find(self.db, who, places, inside=self.inside, **more)

    def one(self, *brief, places=PLACES, who=MOON, title: str = "Moonpetal Clips", **more):
        """The answer for one campaign with this brief."""
        self.vyro.campaigns.clear()
        self.db.conn.execute("DELETE FROM clipto_pages")
        self.look._pages.clear()
        self.db.set_clipto_list("vyro", 0)
        self.vyro.add(campaign(title, brief=brief, **more))
        assert self.look.refresh(self.db) == "complete"
        return self.find(who, places)


@pytest.fixture
def world(tmp_path, monkeypatch):
    with CampaignSites() as stand_in:
        w = World(stand_in, StateDB(tmp_path / "state.db"), monkeypatch)
        w.sign_in(vyro="ok")
        # The other site always has one of Reach's.
        w.sites.add(cr_campaign("Harbour Crew Pool", kind="pool", reach={"slug": "Crew", "powered_by": "Harbour Crew", "requirements": ["Be kind."]}))
        yield w
        w.db.close()


# ---- ids and addresses ----------------------------------------------------------------------


def test_the_two_kinds_of_id_are_never_mistaken(monkeypatch):
    for name in ("CLIPS_KITTY_TEST_CR_URL", "CLIPS_KITTY_TEST_VYRO_URL"):
        monkeypatch.delenv(name, raising=False)
    theirs, ours = "moon-round-Ab_-1234", "11111111-2222-4333-8444-555555555555"
    assert sites.site_of(theirs) == "vyro" and sites.site_of(ours) == "content_rewards"
    assert sites.campaign_address(theirs) == f"https://vyro.com/campaigns/{theirs}"
    for pasted in (f"https://vyro.com/campaigns/{theirs}", f"www.vyro.com/campaigns/{theirs}/", f"https://vyro.com/campaigns/{theirs}.md",
                   f"https://app.vyro.com/campaigns?c={theirs}", f"https://app.vyro.com/campaigns?x=1&c={theirs}"):
        assert sites.campaign_uuid(pasted) == theirs, pasted
    for other in (f"https://vyro.com.example.com/campaigns/{theirs}", f"https://app.vyro.com/other?c={theirs}", "https://vyro.com/campaigns",
                  "https://app.vyro.com/campaigns?c=../login", f"https://contentrewards.com/c/campaigns/{theirs}", f"https://vyro.com/campaigns/{ours}/x"):
        assert sites.campaign_uuid(other) == "", other
    assert sites.campaign_uuid(sites.campaign_address(ours)) == ours


def test_one_video_is_known_by_every_address_of_it():
    for address in ("https://www.youtube.com/watch?v=abcdefghijk&t=3", "https://youtu.be/abcdefghijk?si=x", "youtube.com/live/abcdefghijk",
                    "https://m.youtube.com/watch?app=x&v=abcdefghijk", "https://www.youtube.com/shorts/abcdefghijk"):
        assert MOON.is_video(address), address
    for address in ("https://www.youtube.com/watch?v=ABCDEFGHIJK", CHANNEL, "", "https://example.com/watch?v=abcdefghijk"):
        assert not MOON.is_video(address), address
    assert sites.video("https://www.twitch.tv/videos/123") == "twitch:123" and sites.video("https://kick.com/moon/videos/a-1") == "kick:a-1"
    assert not Who("youtube", "UC1").is_video("")


# ---- the board ------------------------------------------------------------------------------------


def test_the_board_with_what_is_run_together_in_it(world):
    world.vyro.add(campaign("Night One (IG & TT)", brand="Season 3", age="6h", pay="$1,050"),
                   campaign("Night Two (YT only)", brand="Season 3", pay="$2,000"),
                   campaign("Costs $5 | Clips", brand="Oak [Co]", locked=True, pay="$750"))
    rows = vyro.board(world.vyro.board_text())
    assert [(r.name, r.facts["open"], r.facts["platforms"], r.facts["rate"]) for r in rows] == [
        ("Night One (IG & TT)", True, ["instagram", "tiktok"], 105), ("Night Two (YT only)", True, ["youtube"], 200), ("Costs $5 | Clips", False, [], 75)]
    assert [sites.campaign_uuid(r.address) for r in rows] == list(world.vyro.campaigns)
    # The brand comes from the campaign's own small page, read once.
    assert world.look.refresh(world.db) == "complete"
    assert {r["name"]: r["brand"] for r in world.db.clipto_pages()}["Night One (IG & TT)"] == "Season 3"
    world.vyro.log.clear()
    world.now += 8 * 86400
    assert world.look.refresh(world.db) == "complete" and world.vyro.asked("public") == ["/campaigns.md"]


def test_an_empty_board_is_not_a_changed_one():
    assert vyro.board("# Discover campaigns\n\n## Available campaigns\n\nNewest\n") == []
    for changed in ("", "# Vyro\n\nSomething new", "## Available campaigns\n\n[A new shape](https://vyro.com/campaigns/moon-round-Ab_-1234)"):
        with pytest.raises(ValueError):
            vyro.board(changed)


def test_a_title_says_where_it_may_be_posted():
    assert [vyro.in_title(t) for t in ("A (YT only)", "A (IG & TT)", "A (TikTok, Reels and X)", "A (US audience)", "A", "A (Part 2)")] == \
        [["youtube"], ["instagram", "tiktok"], ["tiktok", "instagram", "x"], [], [], []]


def test_locked_or_gone_is_not_open_and_can_come_back(world):
    c = world.vyro.add(campaign("Moonpetal Clips", brief=[("Content to use", [CHANNEL])]))
    for change, open_ in (({}, True), ({"locked": True}, False), ({"locked": False}, True), ({"listed": False}, False), ({"listed": True}, True)):
        c.update(change)
        world.read.clear()
        world.now += lookup.LIST_EVERY + 1
        assert world.look.refresh(world.db) == "complete"
        assert world.find().state == ("campaign" if open_ else "none"), change
        assert bool(world.read) is open_        # one that is over isn't even opened


def test_only_the_sites_a_person_uses_are_asked(world):
    world.sites.add(cr_campaign("Moonpetal Clipping", brand="Moonpetal"))
    world.vyro.add(campaign("Moonpetal Clips", brief=[("Content to use", [CHANNEL])]))
    assert world.look.refresh(world.db) == "complete"
    assert world.sites.log == [] and world.find().state == "campaign"       # Vyro alone: no wait for the other's names
    # Content Rewards alone, as before Vyro was there.
    world.sign_in(vyro="", site="ok", api="ok")
    world.vyro.log.clear()
    world.read.clear()
    assert world.look.refresh(world.db) == "complete" and world.sites.asked("cr")
    [fit] = world.find().fits
    assert sites.site_of(fit.uuid) == "content_rewards" and world.vyro.log == [] and world.read == []
    # Both, also while one sign-in has ended.
    world.sign_in(vyro="ended")
    assert {sites.site_of(f.uuid) for f in world.find().fits} == {"content_rewards", "vyro"}
    assert sites.signed_in(world.db.clipto_signin()) == {"content_rewards"}


@pytest.mark.parametrize("fault,said", [({"board": "# All new"}, "complete"), ({"status": 503}, "broken")])
def test_a_board_that_isnt_one_any_more(world, fault, said):
    """It holds nobody up; one that can't be read now is no answer yet."""
    for name, value in fault.items():
        setattr(world.vyro, name, value)
    assert world.look.refresh(world.db) == said
    assert world.find().state == ("none" if said == "complete" else "later")
    asked = len(world.vyro.log)
    world.look.refresh(world.db)
    assert len(world.vyro.log) == asked         # once an hour all the same


# ---- whose it is ----------------------------------------------------------------------------------------


def test_whose_campaign_it_is(world):
    theirs = ("Content to use", [CHANNEL])
    assert world.one(theirs).fits[0].match.why == "link"
    assert world.one(("Content brief", ["Clip Moonpetal's streams."])).fits[0].match.why == "name"
    assert world.one(theirs, title="Brindle Fox Clips", brand="Brindle Fox").state == "none"
    # Another channel where this one is: somebody else of that name.
    assert world.one(("Content to use", ["https://www.youtube.com/@moonpetalcooking"])).state == "none"


def test_this_very_video_counts_only_as_what_to_use(world):
    link, title = "https://youtu.be/abcdefghijk", "Moonpetal x Brindle Fox"
    [fit] = world.one(("Content to use", [link]), title=title).fits
    assert fit.match.why == "video"
    assert world.one(("Content brief", ["An example of a good clip", link]), title=title).fits == []


# ---- what a brief changes, and what it doesn't -------------------------------------------------------------------


def test_the_words_for_the_caption(world):
    [fit] = world.one(("Platforms", []), ("Hashtags", ["#moonpetal", "#nightclips", "#ad"]), ("Disclosure", ["Hashtag #VyroPartner"]),
                      ("Caption", ["@moonpetal in every one"]), ("Content to use", [CHANNEL])).fits
    # Vyro takes no post without its own hashtag, so that is the first.
    assert fit.rules == rules.Rules(["VyroPartner", "moonpetal", "nightclips"], "@moonpetal")
    facts = json.loads(json.dumps(fit.facts()))
    assert facts["platforms"] == ["youtube", "tiktok"] and facts["pool"] is False and fit.campaign.rates == {"youtube": 100, "tiktok": 100}
    # Also when the brief never says it, and on top of five of the campaign's.
    assert world.one(("Content to use", [CHANNEL])).fits[0].rules.hashtags == ["VyroPartner"]
    eight = [f"#tag{n}" for n in range(8)]
    assert len(world.one(("Hashtags", eight), ("Content to use", [CHANNEL])).fits[0].rules.hashtags) == 6
    # The other site's campaigns never get it.
    assert rules.read(sites.Campaign("11111111-2222-4333-8444-555555555555", rules=["Use #moon"])).hashtags == ["moon"]


@pytest.mark.parametrize("brief", [
    ("Video length", ["45 seconds"]), ("Audio", ["Use the official sound", "https://www.tiktok.com/music/night-1"]),
    ("Disclosure", ["Native platform label"]), ("Content to use", ["https://drive.google.com/drive/folders/x"]),
    ("Content to use", ["https://www.youtube.com/watch?v=otherothers"]), ("Rules", ["Put our logo on every clip.", "US viewers only."])])
def test_a_campaigns_rules_are_the_persons_own(world, brief):
    """None of them passes a campaign over or changes a thing."""
    ask = ("Content brief", ["Clip Moonpetal's best moments."])
    [plain], [fit] = world.one(ask).fits, world.one(ask, brief).fits
    assert fit.rules == plain.rules and fit.campaign.platforms == plain.campaign.platforms and fit.campaign.settings == {}
    assert {**fit.facts(), "created": 0} == {**plain.facts(), "created": 0}


def test_where_it_can_be_posted(world):
    theirs = ("Content to use", [CHANNEL])
    assert world.one(theirs, icons=()).fits[0].campaign.platforms == list(vyro.PLACES)     # none named: any of them
    assert world.one(theirs, icons=("X", "YouTube"), places=["x"]).fits[0].campaign.platforms == ["x", "youtube"]
    assert world.one(theirs, title="Moonpetal Clips (YT only)").fits[0].campaign.platforms == ["youtube"]
    assert world.one(theirs, places=["facebook"]).reason == "places"


def test_a_brief_that_isnt_there():
    with pytest.raises(ValueError):
        vyro.campaign("moon-clips-Ab_-1234", "Moonpetal Clips", {}, {"lines": ["Moonpetal Clips"]})


# ---- reading a brief ------------------------------------------------------------------------------------------------


def test_a_brief_is_read_once_an_hour_and_only_for_a_hit(world):
    world.vyro.add(campaign("Moonpetal Clips", brief=[("Content to use", [CHANNEL])]), campaign("Brindle Fox Clips", brand="Brindle Fox"))
    world.look.refresh(world.db)
    world.find()
    world.find()
    assert len(world.read) == 1
    world.now += lookup.PAGE_KEPT + 1
    world.find()
    assert len(world.read) == 2
    # Nobody there to read it, or the site in trouble: not now, and said why.
    world.now += lookup.PAGE_KEPT + 1
    answer = world.look.find(world.db, MOON, PLACES)
    assert (answer.state, answer.reason) == ("later", "signed_out")

    world.look.refresh(world.db)
    for why, state in (("offline", "later"), ("region", "none")):
        def fails(_id, _name, why=why):
            raise Unreachable(why)

        answer = world.look.find(world.db, MOON, PLACES, inside=fails)
        assert (answer.state, answer.reason) == (state, why)
    assert rules.REASONS["region"]


def test_vyros_campaigns_never_push_out_or_doubt_the_other_sites(world):
    world.sign_in(site="ok", api="ok")
    ours = world.sites.add(cr_campaign("Moonpetal Clipping", brand="Moonpetal", description="Clips of https://www.youtube.com/@moonpetal"))
    world.vyro.add(*(campaign(f"Moonpetal Clips {n}", brief=[("Content brief", ["Clip Moonpetal."]), ("Content to use", ["https://www.twitch.tv/moonpetal"])])
                     for n in range(12)))
    assert world.look.refresh(world.db) == "complete"
    found = world.find()
    assert ours["uuid"] in [f.uuid for f in found.fits] and len(world.read) == lookup.HITS


def test_a_picked_one_is_read_whatever_its_title_says(world):
    c = world.vyro.add(campaign("A Winter Special", brand="Brindle Fox", brief=[("Content brief", ["Clip anything."])]))
    world.look.refresh(world.db)
    who = Who("youtube", MOON.channel, name="Moonpetal", picked=(c["id"],))
    assert world.find().state == "none" and [f.match.why for f in world.find(who).fits] == ["picked"]
    shown = world.look.search(world.db, f"https://app.vyro.com/campaigns?c={c['id']}")
    assert [(s["uuid"], s["name"]) for s in shown] == [(c["id"], "A Winter Special")]
    assert [s["uuid"] for s in world.look.search(world.db, "winter")] == [c["id"]]
    world.sign_in(vyro="", api="ok", site="ok")
    assert world.look.search(world.db, "winter") == [] and world.find(who).fits == []


def test_the_third_sign_in_is_only_there_when_it_was_used(tmp_path):
    db = StateDB(tmp_path / "state.db")
    assert db.clipto_signin() == {"site": "", "api": ""} and sites.used(db.clipto_signin()) == {"content_rewards", "reach"}
    assert db.set_clipto_signin("vyro", "ok") and db.clipto_signin() == {"site": "", "api": "", "vyro": "ok"}
    assert sites.signed_in(db.clipto_signin()) == {"vyro"} == sites.used(db.clipto_signin())
    db.set_clipto_signin("vyro", "")
    assert db.clipto_signin() == {"site": "", "api": ""}
    db.close()
