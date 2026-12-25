"""Finding a creator's campaign on the stand-in sites (tests/fakes/
campaign_sites_standin.py), on this computer only. Everybody is invented."""

import json
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from fakes.campaign_sites_standin import CampaignSites, campaign

from campaigns import lookup, rules, sites
from campaigns.lookup import Lookup, Unreachable, Web
from campaigns.match import Who
from core.state import StateDB

PLACES = ["youtube", "tiktok", "instagram"]
HOUR = 3600.0
ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def world(tmp_path, monkeypatch):
    """The sites, a library, a look-up and a clock that only moves when told."""
    with CampaignSites() as there:
        for name, value in there.env().items():
            monkeypatch.setenv(name, value)
        db = StateDB(tmp_path / "state.db")
        w = SimpleNamespace(sites=there, db=db, clock=time.time(), web=Web("9.9.9", every=0))
        w.look = Lookup(w.web, now=lambda: w.clock)
        w.add = there.add
        there.add(CREW)
        w.refresh = lambda **how: w.look.refresh(db, **how)
        w.find = lambda who, llm=None, places=PLACES: w.look.find(db, who, places, llm)
        yield w
        db.close()


def reach(slug, who, *requirements, links=()):
    return {"slug": slug, "powered_by": who, "requirements": list(requirements) or ["Be kind."], "links": list(links)}


def moonpetal(**more):
    return campaign("$4,000 Moonpetal Clipping Campaign", brand="Reach", description="Clips from Moonpetal's streams.",
                    reach=reach("Moonpetal", "Moonpetal", "Your captions must use the hashtag: #moonpetal", "Logos of any kind are not allowed.",
                                links=["https://www.twitch.tv/moonpetal"]), **more)


CREW = campaign("Harbour Crew Pool", brand="Reach", kind="pool", reach=reach("Crew", "Harbour Crew"))      # Reach always has one


def names(found):
    return [one.name for one in found]


# ---- the list of names ---------------------------------------------------------------


def test_the_lists_once_an_hour_and_each_campaign_once(world):
    world.add(moonpetal(), campaign("Brindle Fox Pool", brand="Brindle Fox", kind="pool", lastmod=None))
    assert world.refresh() == "complete"
    # The short lists come first, then the sitemap, then the names.
    first = [path for _, _, path in world.sites.log]
    assert first[:4] == ["/llms.txt", "/c/discover/clipping.md", "/reach", "/sitemap-campaigns.xml"]
    assert set(first[4:6]) == {"/Moonpetal", "/Crew"}
    assert len(first) == len(set(first)) == 9 and all(p.startswith("/c/campaigns/") and p.endswith(".md") for p in first[6:])
    assert world.sites.agents == {"ClipsKitty/9.9.9"}

    world.sites.log.clear()
    world.clock += HOUR - 1
    assert world.refresh() == "complete" and world.sites.log == []
    world.clock += 1
    assert world.refresh() == "complete"
    assert sorted(path for _, _, path in world.sites.log) == ["/c/discover/clipping.md", "/llms.txt", "/reach", "/sitemap-campaigns.xml"]


def test_a_changed_one_is_read_again_and_an_undated_one_after_a_week(world):
    dated, undated = campaign("Tamsin Oake Clips", brand="Tamsin Oake"), campaign("Brindle Fox Pool", brand="Brindle Fox", lastmod=None)
    world.add(dated, undated)
    world.refresh()

    def read_since(hours):
        world.sites.log.clear()
        world.clock += hours * HOUR
        assert world.refresh() == "complete"
        return [p for p in world.sites.asked("cr") if p.endswith(".md") and "/c/campaigns/" in p]

    assert read_since(2) == []
    dated["lastmod"] = "2026-12-21T09:00:00.000Z"
    assert read_since(2) == [f"/c/campaigns/{dated['uuid']}.md"]
    assert read_since(7 * 24) == [f"/c/campaigns/{undated['uuid']}.md"]


def test_it_goes_on_after_a_stop_and_a_restart(world):
    world.add(*(campaign(f"Creator {i} Clips", brand=f"Creator {i}") for i in range(6)))
    asked = []

    def stop():
        asked.append(1)
        return len(asked) > 7       # the four lists, Reach's page and two names

    assert world.refresh(stop=stop) == "stopped"
    # Nothing found is not "there is none" yet.
    assert (world.find(Who("twitch", "moonpetal")).state, world.find(Who("twitch", "moonpetal")).reason) == ("later", "reading")
    assert sum(bool(r["read_at"]) for r in world.db.clipto_pages("content_rewards")) == 2
    world.sites.log.clear()
    again = Lookup(world.web, now=lambda: world.clock)      # a new start of the app
    assert again.refresh(world.db) == "complete"
    assert len(world.sites.log) == 5 and all(p.endswith(".md") for _, _, p in world.sites.log)
    assert world.find(Who("twitch", "moonpetal")).state == "none"


def test_a_hit_is_there_before_the_index_is_complete(world):
    world.add(moonpetal(), *(campaign(f"Creator {i} Clips", brand=f"Creator {i}") for i in range(3)))
    calls = iter([False] * 4 + [True] * 9)
    assert world.refresh(stop=lambda: next(calls)) == "stopped"
    assert names(world.find(Who("twitch", "moonpetal")).fits) == ["$4,000 Moonpetal Clipping Campaign"]


@pytest.mark.parametrize("which", ["/llms.txt", "/c/discover/clipping.md", "/reach", "/sitemap-campaigns.xml"])
def test_a_list_that_cant_be_read_is_not_an_empty_one(world, which):
    world.add(campaign("Brindle Fox Pool", brand="Brindle Fox"), moonpetal())
    who = Who("twitch", "quillfeather")
    world.sites.down[which] = 0             # no connection: tried again at once
    assert world.refresh() == "offline" and world.find(who).state == "later"
    assert world.refresh() == "offline" and [p for _, _, p in world.sites.log].count(which) >= 2
    world.sites.down[which] = 429           # it said no: not again within the hour
    assert world.refresh() == "refused"
    world.sites.log.clear()
    assert world.refresh() == "reading" and world.sites.log == []
    assert (world.find(who).state, world.find(who).reason) == ("later", "reading")
    world.sites.down[which] = 200           # answers, but it isn't the list
    world.clock += HOUR
    assert world.refresh() == "changed" and world.find(who).state == "later"
    world.sites.down.clear()
    world.clock += HOUR
    assert world.refresh() == "complete" and world.find(who).state == "none"


def test_one_bad_page_does_not_hold_up_the_rest(world):
    ones = [campaign(f"Creator {i} Clips", brand=f"Creator {i}") for i in range(5)]
    world.add(*ones)
    world.sites.down[f"/c/campaigns/{ones[2]['uuid']}.md"] = 500
    assert world.refresh() == "complete"
    assert world.find(Who("twitch", "moonpetal")).state == "none"
    assert sum(bool(r["read_at"]) for r in world.db.clipto_pages("content_rewards")) == 5


def test_a_site_in_trouble_is_left_alone(world):
    ones = [campaign(f"Creator {i} Clips", brand=f"Creator {i}") for i in range(6)]
    world.add(*ones)
    for one in [*ones, CREW]:
        world.sites.down[f"/c/campaigns/{one['uuid']}.md"] = 500
    assert world.refresh() == "broken"
    assert sum(p.endswith(".md") and "campaigns/" in p for p in world.sites.asked("cr")) == 3
    assert world.find(Who("twitch", "moonpetal")).state == "later"


def test_one_request_a_second_to_a_site(world):
    web = Web(every=0.15)
    start = time.monotonic()
    for _ in range(4):
        web.get(world.sites.cr_url + "/")
        web.get(world.sites.reach_url + "/llms.txt")        # the other site has its own second
    assert 0.45 <= time.monotonic() - start < 0.9
    assert Web().every == 1.0


@pytest.mark.parametrize("page, why", [("redirect", "changed"), ("robot", "refused"), ("gone", "gone"), ("unreachable", "offline")])
def test_a_page_that_cant_be_read(world, page, why):
    c = world.add(campaign("Moonpetal Clips", page=page))
    with pytest.raises(Unreachable) as e:
        world.web.get(sites.campaign_address(c["uuid"]))
    assert e.value.why == why and world.sites.asked("other") == []


def test_a_page_that_never_ends(world, monkeypatch):
    monkeypatch.setattr(lookup, "LARGEST", 10)
    with pytest.raises(Unreachable) as e:
        world.web.get(world.sites.cr_url + "/")
    assert e.value.why == "broken"


# ---- one creator ------------------------------------------------------------------------


def test_everything_a_campaign_needs(world):
    c = world.add(moonpetal(end_date="2099-01-10T09:00:00.000Z", guidelines="Clips must be 15-60 seconds long."))
    world.refresh()
    answer = world.find(Who("twitch", "moonpetal"))
    assert answer.state == "campaign"
    assert json.loads(json.dumps(answer.fits[0].facts())) == {
        "why": "link", "platforms": ["youtube", "tiktok", "instagram"], "pool": False, "ends_at": 4071718800.0,
        "created": "2026-12-06T02:03:30.000Z", "reach": f"{world.sites.reach_url}/Moonpetal", "hashtags": ["moonpetal"],
        "mention": ""}
    assert answer.fits[0].uuid == c["uuid"]


def test_one_read_serves_the_hour(world):
    world.add(moonpetal())
    world.refresh()
    world.sites.log.clear()
    for _ in range(3):
        world.find(Who("twitch", "moonpetal"))
    assert len(world.sites.log) == 2                        # its page, and Reach's
    world.clock += HOUR
    world.find(Who("twitch", "moonpetal"))
    assert len(world.sites.log) == 4
    one = world.find(Who("twitch", "moonpetal")).fits[0]
    world.look.read(one, fresh=True)                        # after joining
    assert len(world.sites.log) == 6


@pytest.mark.parametrize("who", [
    Who("twitch", "moonpetal"), Who("youtube", "UC" + "m" * 22, name="Moonpetal VODs"), Who("kick", "petals", aliases=("Moon Petal",)),
    Who("youtube", "UC" + "m" * 22, name="Whoever", handle="@moonpetal")])
def test_found_by_link_name_alias_and_handle(world, who):
    world.add(campaign("Moonpetal Clipping", brand="Some Agency", description="Clip the streams."), campaign("Brindle Fox Pool", brand="Brindle Fox"))
    world.refresh()
    assert names(world.find(who).fits) == ["Moonpetal Clipping"]


def test_not_found(world):
    world.add(campaign("Moonpetal Clipping", description="Clips from https://twitch.tv/moonpetal_garden"),
              campaign("Jason Weekly Pool", description="Clip his streams."))
    world.refresh()
    other = world.find(Who("twitch", "moonpetal"))
    assert (other.state, other.reason, other.skipped) == ("none", "none", [])
    common = world.find(Who("twitch", "jason"))
    assert (common.state, common.reason, names(common.skipped)) == ("none", "unsure", ["Jason Weekly Pool"])


def test_two_people_of_one_name(world):
    world.add(campaign("Moonpetal Clipping", description="twitch.tv/moonpetal"), campaign("Moonpetal Pool", description="twitch.tv/moonpetal_garden"))
    world.refresh()
    answer = world.find(Who("kick", "moonpetal"))
    assert (answer.state, answer.reason, len(answer.skipped)) == ("none", "unsure", 2)


@pytest.mark.parametrize("fields, reason", [
    ({"application": True}, "apply"), ({"draft": True}, "draft_first"), ({"platforms": ["x"]}, "places"),
    ({"status": "paused", "reason": "budget_exhausted"}, "none"), ({"end_date": "2026-01-01T00:00:00.000Z"}, "none")])
def test_one_that_cant_be_done(world, fields, reason):
    world.add(campaign("Moonpetal Clipping", **fields))
    world.refresh()
    answer = world.find(Who("twitch", "moonpetal"))
    assert (answer.state, answer.reason) == ("none", reason)
    assert answer.reason in rules.REASONS


@pytest.mark.parametrize("rule", ["The Copperline logo must be visible.", "Use only the episodes in the folder.", "Official sound only.",
                                  "Send us a draft first.", "Clips must be 300 seconds long.", "At least 50,000 followers."])
def test_no_rule_keeps_it_from_a_campaign(world, rule):
    world.add(campaign("Moonpetal Clipping", description=rule, reach=reach("Moonpetal", "Moonpetal", rule)))
    world.refresh()
    answer = world.find(Who("twitch", "moonpetal"))
    assert (answer.state, names(answer.fits), answer.skipped) == ("campaign", ["Moonpetal Clipping"], [])


@pytest.mark.parametrize("page", ["changed", "robot", "unreachable"])
def test_one_whose_page_cant_be_read_now(world, page):
    c = world.add(campaign("Moonpetal Clipping", page=page))
    world.refresh()
    assert world.find(Who("twitch", "moonpetal")).state == "later"
    c["page"] = ""
    assert world.find(Who("twitch", "moonpetal")).state == "campaign"


def test_a_private_one_is_on_no_list_but_a_link_to_it_can_be_pasted(world):
    c = world.add(campaign("Moonpetal Clipping", private=True), campaign("Brindle Fox Pool"), moonpetal())
    world.refresh()
    answer = world.find(Who("twitch", "quillfeather", picked=(c["uuid"],)))
    assert answer.state == "none"                           # 404: closed as far as anybody can see


def test_a_picked_campaign_goes_first(world):
    picked = world.add(campaign("The Big Garden Show", rate_cents=10), moonpetal(rate_cents=900))
    world.refresh()
    answer = world.find(Who("twitch", "moonpetal", picked=(picked["uuid"],)))
    assert names(answer.fits) == ["The Big Garden Show", "$4,000 Moonpetal Clipping Campaign"]
    assert answer.fits[0].match.why == "picked"


def test_the_better_paid_first_and_a_pool_last(world):
    world.add(campaign("Moonpetal Pool", kind="pool", budget_cents=9_000_000), campaign("Moonpetal Clips", rate_cents=80),
              campaign("Moonpetal Weekly", rate_cents=150), campaign("Moonpetal Pool 2", kind="pool", budget_cents=9_500_000))
    world.refresh()
    assert names(world.find(Who("twitch", "moonpetal")).fits) == ["Moonpetal Weekly", "Moonpetal Clips", "Moonpetal Pool 2", "Moonpetal Pool"]


def test_at_most_ten_pages_open_ones_first(world):
    world.add(*(campaign(f"Moonpetal Week {i}", status="paused", lastmod=f"2026-12-20T10:00:{i:02}.000Z") for i in range(14)),
              campaign("Moonpetal Clips", lastmod="2026-01-01T00:00:00.000Z"))
    world.refresh()
    world.sites.log.clear()
    assert names(world.find(Who("twitch", "moonpetal")).fits) == ["Moonpetal Clips"]
    assert len(world.sites.log) == 10


def test_reach_campaigns(world):
    """Placed by the link in the description, else by the title in any order;
    one Content Rewards doesn't have can't be joined there."""
    world.add(campaign("Garden Cup $500", description="Rules: see below", reach=reach("Cup", "Tamsin Oake", "Clips need no sound.")))
    c = moonpetal()
    c["description"] = f"Rules & Requirements: {world.sites.reach_url}/Moonpetal"
    world.add(c)
    world.refresh()
    by_title = world.find(Who("twitch", "tamsinoake")).fits[0]
    assert by_title.reach.address.endswith("/Cup") and by_title.match.why == "name"
    assert world.find(Who("twitch", "moonpetal")).fits[0].rules.hashtags == ["moonpetal"]

    world.sites.down[f"/c/campaigns/{c['uuid']}"] = 404
    world.clock += HOUR
    gone = world.find(Who("twitch", "moonpetal"))
    assert (gone.state, gone.reason) == ("none", "none")


def test_only_on_reachs_own_site(world):
    c = moonpetal()
    world.add(c, campaign("Brindle Fox Pool", brand="Reach"))
    world.sites.campaigns[c["uuid"]]["brand"] = "Reach"
    world.refresh()
    for row in world.db.clipto_pages("content_rewards"):    # as if Content Rewards didn't have it
        if c["uuid"] in row["address"]:
            world.db.save_clipto_page("content_rewards", row["address"], name="Something Else", facts="{}")
    answer = world.find(Who("twitch", "moonpetal"))
    assert (answer.state, answer.reason, names(answer.skipped)) == ("none", "not_there", ["$4,000 Moonpetal Clipping Campaign"])
    # It leaves their list of live ones: over.
    c["reach"]["slug"] = "Moonpetal2"
    c["status"] = "paused"
    world.add(campaign("Quillfeather Pool", reach=reach("Quill", "Quillfeather")))
    world.clock += HOUR
    world.refresh()
    assert world.find(Who("twitch", "moonpetal")).reason == "none"


def test_the_ai_is_asked_the_same_thing_once_and_again_after_no_answer(world):
    world.add(campaign("Moonpetal x Harbour Diner", description="Clip Moonpetal's streams at the diner.\nBe kind."))
    world.refresh()

    class Ai:
        name, asked, works = "test", 0, False

        def generate(self, prompt, *, json_mode=False):
            self.asked += 1
            if not self.works:
                raise OSError("no")
            return '{"same": "yes", "line": 1}' if '"same"' in prompt else "{}"

    ai, who = Ai(), Who("twitch", "moonpetal")
    assert world.find(who, ai).reason == "unsure" and world.find(who).reason == "unsure"
    ai.works = True
    assert world.find(who, ai).state == "campaign"
    asked = ai.asked
    assert world.find(who, ai).state == "campaign" and ai.asked == asked


def test_the_page_a_person_who_joined_sees():
    data = {"id": "u", "name": "Moonpetal", "status": "active", "description": "Use #petal."}
    assert sites.campaign_from(data, "u").rules == ["Use #petal."]
    with pytest.raises(ValueError):
        sites.campaign_from({**data, "id": "other"}, "u")


def test_the_creator_of_a_watch(world, monkeypatch):
    db = world.db
    watch = db.insert_watch("youtube", "UC" + "m" * 22, name="Moonpetal VODs")
    pytest.importorskip("fastapi")      # server.automation, which knows a watch's creator
    from creator import identity
    from sources import ytdlp_common

    asked = []
    monkeypatch.setattr(ytdlp_common, "extract_info", lambda url, opts: asked.append(url) or {"uploader_id": "@moonpetal"})
    creator = identity.resolve(db, "", "Moonpetal VODs", platform="youtube")
    db.conn.execute("UPDATE creators SET aliases = ? WHERE creator_id = ?", ('["Petal Queen"]', creator))
    uuid = "0" * 8 + "-1111-4222-8333-" + "4" * 12
    db.set_watch(watch, clipto_links=json.dumps([sites.campaign_address(uuid), "https://elsewhere.example/c/campaigns/" + uuid]))
    for _ in range(2):
        who = world.look.who(db, db.get_watch(watch))
    assert who.names() == {"moonpetalvods", "moonpetal", "petalqueen"}
    assert (who.handle, who.picked, len(asked)) == ("@moonpetal", (uuid,), 1)

    def no(url, opts):
        raise OSError("offline")

    monkeypatch.setattr(ytdlp_common, "extract_info", no)
    assert Lookup(world.web).who(db, db.get_watch(watch)).handle == ""


# ---- a person who looks for a campaign --------------------------------------------------------


def test_the_short_lists_and_a_typed_name(world):
    world.add(moonpetal(), campaign("Brindle Fox Pool", brand="Brindle Fox", kind="pool"),
              campaign("Old Harbour Clipping", brand="Reach", status="paused", reach=reach("Old", "Old Harbour")))
    assert world.refresh(only=lookup.SHORT) == "complete"
    assert sorted(p for _, _, p in world.sites.log) == ["/c/discover/clipping.md", "/llms.txt", "/reach"]
    look = world.look
    assert [r["name"] for r in look.search(world.db, "moon pet")] == ["$4,000 Moonpetal Clipping Campaign"]
    assert [r["name"] for r in look.search(world.db, "BRIND")] == ["Brindle Fox Pool"]
    assert look.search(world.db, "nobody at all") == [] and look.search(world.db, "Old Harbour") == []
    first = look.search(world.db, "", known=["Moonpetal", "Max"])
    assert first[0]["name"] == "$4,000 Moonpetal Clipping Campaign" and {r["name"] for r in first[1:]} == {"Brindle Fox Pool", "Harbour Crew Pool"}
    assert first[0]["platforms"] == ["youtube", "tiktok", "instagram"] and not first[0]["pool"]


def test_a_pasted_link(world):
    c = world.add(campaign("Brindle Fox Pool", brand="Brindle Fox"))
    address = f"{world.sites.cr_url}/c/campaigns/{c['uuid']}"
    assert world.look.search(world.db, f"  {address}?ref=me ")[0]["uuid"] == c["uuid"]
    for wrong in (f"http://other.example/c/campaigns/{c['uuid']}", world.sites.cr_url + "/c/campaigns/x", f"http://a:b@{address[7:]}"):
        assert sites.campaign_uuid(wrong) == ""


def test_nothing_is_said_about_the_channel(world):
    world.add(moonpetal())
    world.refresh()
    world.find(Who("twitch", "quillfeather"))
    assert not any("quill" in path.lower() for _, _, path in world.sites.log)


def test_the_app_starts_without_any_of_it():
    """Off means off: watching, publishing and campaigns load none of this."""
    pytest.importorskip("fastapi")
    code = ("import sys, server.automation, server.publisher, campaigns.service, campaigns.queue\n"
            "print([m for m in ('sites', 'lookup', 'match', 'rules') if 'campaigns.' + m in sys.modules])")
    run = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert run.stdout.strip().endswith("[]"), run.stderr[-500:]
