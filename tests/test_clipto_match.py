"""Whether a campaign is about the creator of a watched channel. Everybody
here is invented."""

import json

import pytest

from campaigns import match
from campaigns.match import Who
from campaigns.sites import Campaign, ReachPage

ID = "UC" + "m" * 22


def page(name, *lines, brand="Some Agency", uuid="u1"):
    return Campaign(uuid, name=name, brand=brand, rules=list(lines))


class Ai:
    name = "test"

    def __init__(self, same="yes", line=1):
        self.said, self.asked = json.dumps({"same": same, "line": line}), []

    def generate(self, prompt, *, json_mode=False):
        self.asked.append(prompt)
        return self.said


class Broken:
    name = "test"

    def __init__(self, said):
        self.said = said

    def generate(self, prompt, *, json_mode=False):
        if isinstance(self.said, Exception):
            raise self.said
        return self.said


def sure(who, campaign, reach=None, brand="", llm=None):
    m = match.decide(who, campaign, reach, brand, llm)
    return m.sure, m.why


def test_a_link_to_the_channel():
    clips = page("Weekly $500 Pool", "Clips from https://www.twitch.tv/MoonPetal")
    assert sure(Who("twitch", "moonpetal"), clips) == ("yes", "link")
    assert sure(Who("twitch", "brindlefox"), clips) == ("no", "")
    by_id = page("Weekly Pool", f"youtube.com/channel/{ID}")
    assert sure(Who("youtube", ID, name="Whoever"), by_id) == ("yes", "link")
    by_handle = page("Weekly Pool", "https://youtube.com/@MoonPetalTV/streams")
    assert sure(Who("youtube", ID, handle="@moonpetaltv"), by_handle) == ("yes", "link")
    on_reach = ReachPage("a", links=["kick:moonpetal"])
    assert sure(Who("kick", "moonpetal"), page("Weekly Pool"), on_reach) == ("yes", "link")


@pytest.mark.parametrize("title", ["$4,000 Moonpetal Clipping Campaign", "MOONPETAL", "Moon Petal 30 Day Pool", "Moonpetal's Twitch Clips", "Móonpetal weekly"])
def test_the_name_alone_in_the_title(title):
    assert sure(Who("twitch", "moonpetal"), page(title)) == ("yes", "name")


@pytest.mark.parametrize("who", [
    Who("youtube", ID, name="Moonpetal VODs"), Who("youtube", ID, name="Moonpetal Live"), Who("twitch", "moonpetaltv"),
    Who("youtube", ID, name="The Petal Garden", aliases=("Moonpetal",)), Who("youtube", ID, name="x", handle="@moonpetal")])
def test_by_alias_handle_and_second_channel(who):
    assert sure(who, page("Moonpetal $500 Clipping")) == ("yes", "name")


def test_an_id_is_no_name():
    assert Who("youtube", ID, name=ID).names() == set()
    assert sure(Who("youtube", ID, name=ID), page("Moonpetal Clipping")) == ("no", "")


def test_the_page_names_another_channel_there():
    who = Who("twitch", "moonpetal")
    assert sure(who, page("Moonpetal Clipping", "twitch.tv/moonpetal_art")) == ("no", "channel")
    assert sure(who, page("Moonpetal Clipping", "kick.com/moonpetal_art")) == ("yes", "name")   # says nothing about Twitch
    assert sure(Who("twitch", "moonpetalvods"), page("Moonpetal Clipping", "twitch.tv/moonpetal")) == ("yes", "name")
    # YouTube didn't say which channel this is: not a no.
    assert sure(Who("youtube", ID, name="Moonpetal"), page("Moonpetal Clipping", "youtube.com/@other")) == ("unsure", "channel")


def test_an_everyday_word_or_a_short_name_needs_a_link():
    assert sure(Who("twitch", "jason"), page("Jason Pool")) == ("unsure", "common")
    assert sure(Who("twitch", "oqx"), page("OQX Clipping")) == ("unsure", "common")
    assert sure(Who("twitch", "oqx"), page("OQX Clipping", "twitch.tv/oqx")) == ("yes", "link")


def test_part_of_a_word_is_no_name():
    assert sure(Who("twitch", "clip"), page("Clipmas x Harbour Diner")) == ("no", "")
    assert sure(Who("twitch", "brindle"), page("Brindlefox Clipping")) == ("no", "")


def test_a_name_in_a_longer_title():
    who, deal = Who("twitch", "moonpetal"), page("Moonpetal x Harbour Diner", "Eat well.", "Clip Moonpetal's streams at the diner.")
    assert sure(who, deal) == ("unsure", "part")            # no AI
    ai = Ai()
    assert sure(who, deal, llm=ai) == ("yes", "words")
    assert "1. Clip Moonpetal's streams at the diner." in ai.asked[0] and "Eat well" not in ai.asked[0]
    for no in (Ai("unsure"), Ai("no"), Ai(line=0), Ai(line=2), Ai(line=None), Ai("YES!"),
               Broken("Sorry, I can't."), Broken("[1, 2]"), Broken(RuntimeError("gone"))):
        assert sure(who, deal, llm=no) == ("unsure", "part")
    song = page("Moonpetal - Night Song", "Clip Moonpetal's \"Night Song\" on TikTok.")
    assert sure(who, song, llm=Ai()) == ("unsure", "part")
    for line, asked in (("Clip Tamsin Oake, Moonpetal & friends.", True), ("Use clips of MOON PETAL's long racing videos.", True),
                        ("Clip for the official Moonpetal x Garden Toys sale.", False), ("Promote Moonpetal, an app with videos.", False),
                        ("Use Moonpetal's new song over clips of athletes.", False), ("Moonpetal video edits with a hook.", False)):
        assert (sure(who, page("Moonpetal x Garden", line), llm=Ai()) == ("yes", "words")) is asked, line
    # A yes counts only when a sentence of the page has the name and their videos.
    quiet = Ai()
    assert sure(who, page("Moonpetal x Harbour Diner", "Make posts about the diner."), llm=quiet) == ("unsure", "part")
    assert quiet.asked == []


def test_a_brand_of_the_same_name_is_not_enough():
    who = Who("youtube", ID, name="Copperline")
    assert sure(who, page("Dune Racer Wave 2", "Show the best game moments.", brand="Copperline"))[0] == "unsure"
    assert sure(who, page("Kart Clips", "Create clips from my kart gameplay.", brand="Copperline")) == ("yes", "name")
    assert sure(Who("twitch", "reach"), page("Moonpetal Clipping", "Clip my streams.", brand="Reach")) == ("no", "")
    assert sure(who, page("The Big Pool"), ReachPage("a", name="The Big Pool"), brand="Copperline") == ("yes", "name")


def test_a_picked_campaign_beats_everything():
    who = Who("twitch", "moonpetal", picked=("u1",))
    assert sure(who, page("Somebody Else", "twitch.tv/somebody")) == ("yes", "picked")


def test_two_people_of_one_name():
    who = Who("kick", "moonpetal")
    found = [(c, None, match.decide(who, c)) for c in (
        page("Moonpetal Clipping", "twitch.tv/moonpetal", uuid="a"), page("Moonpetal Pool", "twitch.tv/moonpetal_garden", uuid="b"),
        page("Moonpetal Weekly", "kick.com/moonpetal", uuid="c"))]
    assert match.disagree(found) == {"a", "b"}              # the one with the link stays
    assert match.disagree(found[:1] + found[2:]) == set()
    parts = [(page("x", uuid=u), None, match.Match("yes", "words", rest)) for u, rest in (("a", "harbour diner"), ("b", "racing team"))]
    assert match.disagree(parts) == {"a", "b"}


def test_what_is_worth_reading_from_a_list():
    who = Who("twitch", "moonpetal")
    assert match.listed(who, "The Big Pool", "", ["twitch:moonpetal"]) == "link"
    assert match.listed(who, "Moonpetal Clipping", "", None) == "name"
    assert match.listed(who, "Moonpetal x Harbour Diner", "", []) == "part"
    assert match.listed(who, "Brindle Fox", "Reach", []) == ""
