"""Whether a campaign can be joined, and what it wants in the caption. Its
rules are the person's: no test here may find one that stops anything. Every
page here is invented."""

import time

import pytest

from campaigns import rules, sites
from campaigns.sites import Campaign, ReachPage

NOW = 1_800_000_000.0
PLACES = ["youtube", "tiktok", "instagram"]


def page(*lines, **fields) -> Campaign:
    known = {"status": "active", "application": False, "private": False, "draft_first": False, "platforms": ["youtube", "tiktok"]}
    return Campaign("u", **{**known, "rules": list(lines), **fields})


@pytest.mark.parametrize("line", [
    "The Copperline watermark must be visible for the whole clip.",
    "Clips without the Copperline logo will be rejected.",
    "Logos of any kind are not allowed.",
    "Content must be sourced from Moonpetal's stream on Dec 9th, until she leaves.",
    "Use only the episodes in the campaign folder.",
    "Official sound only, mute all audio.",
    "Send us a draft first.",
    "Invite only.",
    "Clips must be 15-60 seconds long.",
    "Audience must be at least 50% from the US and UK.",
    "At least 5,000 followers, and your account must be 30 days old.",
    "Minimum 2,000,000 views to count.",
    "Casino and betting streams are welcome.",
])
def test_a_rule_is_the_persons_and_stops_nothing(line):
    asked = page("Clip the funniest moments.", line, budget=3, rates={"youtube": 1})
    assert rules.read(asked) == rules.Rules()
    assert rules.can_join(asked, ReachPage("a", rules=[line]), PLACES, NOW) == ("yes", "")


def test_a_text_made_to_take_long_does_not():
    began = time.perf_counter()
    for text in ("from the x " * 1800, "a." * 10_000, "a/" * 10_000, "a" * 20_000, "clip a-a " * 2200):
        rules.read(Campaign("u", rules=[text]), name="Moonpetal")
        sites.channels(text)
        sites._reach_link(text)
    assert time.perf_counter() - began < 5
    assert sites.channels("See clips.example.www.twitch.tv/moonpetal") == ["twitch:moonpetal"]


def test_what_goes_into_the_caption():
    read = rules.read(page(
        "Your captions must use the hashtags: #MoonPetal and #KartGarden, never #fyp or #sponsored.",
        "Use #moonpetal plus #ad on every post.",
        "Your caption or text overlay must mention Moonpetal's name.",
        "Logos of any kind are not allowed.",
        "Read all of it: https://example.invalid/#not-a-tag"), name="Moonpetal")
    assert read == rules.Rules(hashtags=["MoonPetal", "KartGarden"], mention="Moonpetal")


def test_several_things_in_one_sentence():
    read = rules.read(page("15-60 second clips with the Copperline logo on screen, the tag @copperline and #copperline in the caption."))
    assert read == rules.Rules(hashtags=["copperline"], mention="@copperline")


def test_no_email_address_is_a_mention_and_five_hashtags_are_enough():
    read = rules.read(page("Mention us or write to team@copperline.example in the caption.",
                           "#one1 #two2 #three3 #four4 #five5 #six6 #2026 #" + "x" * 31))
    assert read.mention == "" and read.hashtags == ["one1", "two2", "three3", "four4", "five5"]


def test_the_pages_own_field_comes_first():
    read = rules.read(page("Tag @someone in the caption.", settings={"mentions": ["@moonpetal", 5]}))
    assert read.mention == "@moonpetal"


# ---- can it be joined --------------------------------------------------------------------


@pytest.mark.parametrize("fields, answer", [
    ({}, ("yes", "")),
    ({"status": "paused"}, ("no", "none")),
    ({"ends": "2027-01-10T09:00:00.000Z"}, ("no", "none")),
    ({"ends": "2027-02-10T09:00:00.000Z"}, ("yes", "")),
    ({"application": True}, ("no", "apply")),
    ({"private": True}, ("no", "invite")),
    ({"draft_first": True}, ("no", "draft_first")),
    ({"platforms": ["x", "facebook"]}, ("no", "places")),
    ({"platforms": []}, ("later", "platforms")),
    ({"platforms": None}, ("later", "platforms")),
    ({"status": None}, ("later", "status")),
    ({"application": None, "private": None, "draft_first": None}, ("later", "requiresApplication, private, preApproval")),
])
def test_can_join(fields, answer):
    # NOW is 2027-01-15
    assert rules.can_join(page(**fields), None, PLACES, NOW) == answer


def test_a_day_on_reachs_page_counts_to_its_end():
    last_day = ReachPage("a", ends="January 15, 2027")
    assert rules.can_join(page(), last_day, PLACES, NOW) == ("yes", "")
    assert rules.can_join(page(), ReachPage("a", ends="January 14, 2027"), PLACES, NOW) == ("no", "none")
    assert rules.ends_at(page(ends="2027-02-10"), last_day) == rules.day_end("January 15, 2027")
    assert rules.ends_at(page(ends="soon"), None) == 0
