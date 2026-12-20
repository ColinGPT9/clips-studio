"""The forms a channel choice may be written in, by an AI model or an app
(publish/targets.py). Understood or refused, never left out."""

import pytest

from publish import targets
from publish.errors import NotConnected

ROWS = [
    {"id": "acct1", "platform": "youtube", "username": "channel1"},
    {"id": "acct2", "platform": "youtube", "username": "channel2"},
    {"id": "acct3", "platform": "tiktok", "username": "tiktoker"},
]


def _ids(value, platforms=("youtube",), rows=ROWS):
    picked = targets.match_accounts(targets.read_accounts(value), rows, list(platforms))
    return {p: [a["id"] for a in group] for p, group in picked.items()}


@pytest.mark.parametrize("value", [
    {"youtube": "channel2"},
    {"youtube": "@channel2"},
    {"youtube": "acct2"},
    {"YouTube": "Channel2"},
    {"YOUTUBE": " @CHANNEL2 "},
    {"youtube": ["channel2"]},
    {"youtube": {"username": "channel2"}},
    {"youtube": {"id": "acct2", "username": "whatever"}},
    {"platform": "YouTube", "username": "channel2"},
    {"id": "acct2", "platform": "youtube", "username": "channel2"},
    {"username": "channel2"},
    {"channel2": "youtube"},
    "channel2",
    "@channel2",
    "CHANNEL2",
    "acct2",
    "youtube: channel2",
    "YouTube (@channel2)",
    "channel2 (YouTube)",
    '{"youtube": "channel2"}',
    '["channel2"]',
    ["channel2"],
    ["@channel2"],
    ["youtube: channel2"],
    [{"platform": "youtube", "account": "channel2"}],
    [{"youtube": "channel2"}],
])
def test_every_sensible_form_means_that_one_channel(value):
    assert _ids(value) == {"youtube": ["acct2"]}


@pytest.mark.parametrize("value", [None, "", {}, [], "all", "ALL", {"youtube": "all"}, {"youtube": ""}, ["all"]])
def test_no_choice_is_no_choice(value):
    assert targets.read_accounts(value) == {}


@pytest.mark.parametrize("value", [
    True, 2.5, {"youtube": True}, {"youtube": {"tiktok": "channel2"}}, {"somewhere": "channel2"},
    {"platform": "youtube"}, {"platform": "somewhere", "username": "channel2"}, "{broken",
    {"youtube": ["all", "channel2"]}, {"youtube": {"picture": "x"}},
])
def test_what_cannot_be_read_is_refused_with_the_right_form(value):
    with pytest.raises(NotConnected) as e:
        targets.read_accounts(value)
    assert "nothing was posted" in e.value.message and '{"youtube": "channel name"}' in e.value.message


@pytest.mark.parametrize("value", ["nobody", ["nobody"], {"youtube": "nobody"}, "youtube", {"youtube": "tiktoker"},
                                   "channel1, nobody", {"youtube": ["channel2", "nobody"]}, 7])
def test_an_unknown_channel_is_refused_and_the_connected_ones_named(value):
    with pytest.raises(NotConnected) as e:
        _ids(value)
    assert "nothing was posted" in e.value.message and "@channel1, @channel2" in e.value.message


def test_several_channels_and_platforms():
    both = {"youtube": ["acct1", "acct2"]}
    for value in ("channel1, channel2", "channel1 and channel2", ["channel1", "channel2"],
                  {"youtube": "channel1, channel2"}, {"youtube": ["@channel1", "channel2"]}):
        assert _ids(value) == both, value
    one_each = {"youtube": ["acct2"], "tiktok": ["acct3"]}
    for value in ("youtube: channel2, tiktok: tiktoker", ["channel2", "tiktoker"], "channel2, tiktoker",
                  {"YouTube": "channel2", "TikTok": "tiktoker"}):
        assert _ids(value, ("youtube", "tiktok")) == one_each, value
    # One name, and the other platform has nothing to choose.
    assert _ids("channel2", ("youtube", "tiktok")) == {"youtube": ["acct2"]}


def test_a_name_that_leaves_another_platform_open_is_refused():
    more = [*ROWS, {"id": "acct4", "platform": "tiktok", "username": "tiktoker2"}]
    with pytest.raises(NotConnected, match="More than one TikTok account"):
        _ids("channel2", ("youtube", "tiktok"), more)


def test_a_name_two_accounts_share_is_refused_and_the_id_still_works():
    twins = [*ROWS, {"id": "acct5", "platform": "youtube", "username": "channel2"}]
    with pytest.raises(NotConnected, match="Two connected accounts"):
        _ids({"youtube": "channel2"}, rows=twins)
    assert _ids({"youtube": "acct5"}, rows=twins) == {"youtube": ["acct5"]}


@pytest.mark.parametrize(("value", "wanted"), [
    (["YouTube", "TIKTOK"], ["youtube", "tiktok"]), ("YouTube", ["youtube"]), ("youtube, TikTok", ["youtube", "tiktok"]),
    ('["YouTube"]', ["youtube"]), (["Twitter", "x"], ["x"]), (None, []), ([], []),
])
def test_platform_names_in_any_case(value, wanted):
    assert targets.read_platforms(value) == wanted


@pytest.mark.parametrize("value", [["channel2"], ["youtube:channel2"], {"youtube": "channel2"}, [{"platform": "youtube"}]])
def test_platforms_that_are_not_platforms_are_refused(value):
    with pytest.raises(NotConnected, match="accounts"):
        targets.read_platforms(value)


def test_the_argument_is_found_under_any_name():
    for key in ("accounts", "account", "channel", "youtube_channel", "post_to", "profile"):
        assert targets.choice_from_args({key: "channel2", "clip_ids": [1]}) == "channel2"
    assert targets.choice_from_args({"clip_ids": [1], "watermark_profile_id": 3, "accounts": {}}) is None
    with pytest.raises(NotConnected):
        targets.choice_from_args({"account": "channel1", "channel": "channel2"})


def test_platforms_follow_the_choice_or_must_agree_with_it():
    assert targets.settle_platforms([], {"tiktok": ["me"]}) == ["tiktok"]
    assert targets.settle_platforms([], {}) == ["youtube"]
    with pytest.raises(NotConnected, match="TikTok"):
        targets.settle_platforms(["youtube"], {"tiktok": ["me"]})


def test_one_upload_post_profile():
    for value in ("second", "@second", ["second"], {"profile": "second"}, {"username": "second"}):
        assert targets.read_profile(value).lstrip("@") == "second"
    assert targets.read_profile(None) == ""
    for value in (["one", "two"], True, "all"):
        with pytest.raises(NotConnected, match="nothing was posted"):
            targets.read_profile(value)
