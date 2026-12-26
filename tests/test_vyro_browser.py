"""Vyro in Clipto Mining's background browser (ui/src/main/vyro.ts) against
its stand-in on 127.0.0.1, in the real Chrome and Edge of this PC, without a
window. Nobody has seen Vyro's own pages behind the sign-in, so what counts
is that nothing is pressed on a page that isn't clearly the expected one.

- signed in once in a plain window and taken over; joined once, and known to
  have worked; the brief is read before and after;
- a link goes in once, in every order the form may have, with the clip's file
  only when the form asks for one, and never into another campaign;
- the person's own list says whether it is the whole one;
- signed out, changed, locked, slow, a robot check, another host: nothing (or
  nothing more) is pressed, and the reason is right;
- the two sites' jobs never open each other's pages.

The tests that need a browser are skipped where there is none (CI)."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from fakes.campaign_sites_standin import CampaignSites, make_id
from fakes.campaign_sites_standin import campaign as cr_campaign
from fakes.vyro_standin import PROBLEMS, campaign
from test_campaign_browser import (  # noqa: F401 (built and desktop are fixtures)
    ESBUILD,
    MAIN,
    Host,
    _env,
    _installed,
    _until,
    built,
    desktop,
)

BRIEF = [("Content brief", ["Clip Moonpetal's best moments."]), ("Video length", ["15 seconds"]),
         ("Hashtags", ["#VyroPartner #moonpetal"]), ("Content to use", ["https://www.youtube.com/@moonpetal"])]


@pytest.fixture(scope="module", params=["chrome", "msedge"])
def world(request, built, desktop, tmp_path_factory):  # noqa: F811
    """One browser, signed in to Vyro the way a person does it."""
    browser = request.param
    if not _installed(browser):
        pytest.skip(f"{browser} is not installed")
    with CampaignSites() as sites:
        vyro = sites.vyro
        vyro.person = True
        host = Host(built, desktop, tmp_path_factory.mktemp(browser), _env(sites))
        try:
            seen = host.signed = {"before": host.job("check_sign_in", browser, site="vyro")}
            seen["answer"] = host.job("sign_in", browser, site="vyro")
            seen["session"] = _until(lambda: vyro.sessions, 30)
            time.sleep(1)       # nobody closes a window faster than that
            seen["closed"] = _until(lambda: not desktop.windows(close=True) and not host.ask("view")["signin_open"])
            # The privacy box is answered here, once, so no test counts that press.
            seen["after"] = host.job("check_sign_in", browser, site="vyro")
            assert _until(lambda: "Reject All" in [p["text"] for p in vyro.presses]), "the privacy box wasn't answered"
            yield browser, host, vyro
            assert sites.asked("other") == [], "another site was opened"
        finally:
            host.end()
            # Edge takes its time to go when the PC is busy.
            assert _until(lambda: not host.browsers(), 45), "a browser was left running"


@pytest.fixture
def quick(world):
    """Less patience, for pages that never become what they should be."""
    _browser, host, _vyro = world
    host.ask("patience", settle_ms=2000)
    yield
    host.ask("patience")


def _job(world, name: str, c: dict | None = None, /, **args):
    browser, host, _vyro = world
    given = {"uuid": c["id"], "name": c["now"]} if c else {}
    return host.job(name, browser, site="vyro", **{**given, **args})


def _count(vyro) -> tuple:
    return len(vyro.presses), len(vyro.typed), len(vyro.joins), len(vyro.submissions)


_made = iter(range(10_000))


def _joined(vyro, **more) -> dict:
    c = vyro.add(campaign(f"Moonpetal round {next(_made)}", **{"brief": BRIEF, **more}))
    vyro.joined.add(c["id"])
    return c


def _link() -> str:
    return f"https://www.youtube.com/shorts/vyro{next(_made):05d}"


def _pressed(vyro, before: int) -> list[str]:
    return [p["text"] for p in vyro.presses[before:]]


# ---- signing in ------------------------------------------------------------------------------


def test_signed_in_once_and_taken_over(world):
    _browser, host, vyro = world
    seen = host.signed
    assert seen["before"] == {"ok": True, "result": {"signed_in": False}}
    assert seen["answer"] == {"ok": True, "result": {"started": True}} and seen["session"] and seen["closed"]
    assert seen["after"] == {"ok": True, "result": {"signed_in": True}}
    host.ask("close")
    assert _job(world, "check_sign_in") == {"ok": True, "result": {"signed_in": True}}
    assert not [t for t in vyro.typed if t["box"] == "password"]


def test_a_sign_in_that_cant_be_told_is_not_a_no(world, quick):
    _browser, host, vyro = world
    vyro.half = True
    before = _count(vyro)
    try:
        assert _job(world, "check_sign_in") == {"ok": False, "error": "changed"}
    finally:
        vyro.half = False
    assert _count(vyro) == before
    assert any("Where do you live?" in p.read_text(encoding="utf-8") for p in (host.folder / "unclear").glob("*-check_sign_in.txt"))


@pytest.mark.parametrize("out", ["login", "public"])
def test_signed_out_is_said_and_nothing_is_touched(world, quick, out):
    _browser, host, vyro = world
    c = _joined(vyro)
    kept, vyro.sessions, vyro.out = vyro.sessions, set(), out
    before, words = _count(vyro), len(list((host.folder / "unclear").glob("*")))
    try:
        assert _job(world, "check_sign_in")["result"] == {"signed_in": False}
        for name in ("read", "join", "submit_page", "links"):
            assert _job(world, name, c, url=_link()) == {"ok": False, "error": "signed_out"}, name
    finally:
        vyro.sessions, vyro.out = kept, "login"
    assert _count(vyro) == before and len(list((host.folder / "unclear").glob("*"))) == words


def test_a_sign_in_on_another_host_is_not_opened(world, quick):
    _browser, host, vyro = world
    kept, vyro.sessions, vyro.elsewhere = vyro.sessions, set(), True
    try:
        assert _job(world, "check_sign_in") == {"ok": False, "error": "changed"}
    finally:
        vyro.sessions, vyro.elsewhere = kept, False
    # Its host is the first thing to know about the real one; nothing else of the address is kept.
    words = max((host.folder / "unclear").glob("*-check_sign_in.txt")).read_text(encoding="utf-8")
    assert vyro.other_url.removeprefix("http://") in words and "authorize" not in words


# ---- the brief and joining -------------------------------------------------------------------------


@pytest.mark.parametrize("page", ["", "apart", "modal"])
def test_the_brief_is_read_and_it_joins_once(world, page):
    _browser, _host, vyro = world
    c = vyro.add(campaign(f"Join me ({page})", brief=BRIEF, page=page))
    vyro.add(campaign("Beside it", brief=[("Hashtags", ["#notthisone"])]))
    read = _job(world, "read", c)["result"]
    assert read["joined"] is False and "Clip Moonpetal's best moments." in read["lines"]
    assert not any("notthisone" in line or "Beside it" in line for line in read["lines"])
    assert {"url": "https://www.youtube.com/@moonpetal", "text": "https://www.youtube.com/@moonpetal", "under": "content to use"} in read["links"]
    assert read["icons"] == ["YouTube", "TikTok"]
    before = len(vyro.presses)
    assert _job(world, "join", c)["result"] == {"joined": True, "already": False}
    assert _pressed(vyro, before) == ["Join campaign"]
    assert _job(world, "join", c)["result"] == {"joined": True, "already": True}
    assert vyro.joins.count(c["id"]) == 1 and len(vyro.presses) == before + 1
    assert _job(world, "read", c)["result"]["joined"] is True


def test_icons_without_a_name_are_left_out(world):
    _browser, _host, vyro = world
    c = vyro.add(campaign("Icons only", brief=BRIEF, named=False))
    assert _job(world, "read", c)["result"]["icons"] == []


@pytest.mark.parametrize("more,reason", [
    ({"page": "changed"}, "changed"), ({"page": "twice"}, "changed"), ({"page": "card"}, "changed"), ({"page": "covered"}, "changed"),
    ({"page": "robot"}, "robot_check"), ({"locked": True}, "ended"), ({"region": True}, "region")],
    ids=["changed", "two titles", "a card's button", "covered", "robot check", "locked", "region"])
def test_a_page_that_is_not_right_is_left_alone(world, quick, more, reason):
    _browser, host, vyro = world
    c = vyro.add(campaign(f"Not right {json.dumps(more)}", brief=BRIEF, **more))
    before = _count(vyro)
    for name in ("read", "join", "submit_page"):
        assert _job(world, name, c, url=_link()) == {"ok": False, "error": reason}, name
    assert _count(vyro) == before
    if reason == "changed":
        assert c["id"] in max((host.folder / "unclear").glob("*-submit_page.txt")).read_text(encoding="utf-8")


def test_another_title_or_id_is_left_alone(world, quick):
    browser, host, vyro = world
    c = vyro.add(campaign("The right title", brief=BRIEF))
    # The title of this hour counts: Vyro's change, a campaign's id doesn't.
    renamed = vyro.add({**campaign("The old title", brief=BRIEF), "now": "A new title"})
    assert _job(world, "read", renamed)["result"]["joined"] is False
    before = _count(vyro)
    assert _job(world, "read", renamed, name="The old title")["error"] == "changed"
    assert _job(world, "join", c, name="Another title")["error"] == "changed"
    assert _job(world, "join", c, uuid="gone-abcdefgh")["error"] == "changed"
    for bad in ({"name": ""}, {"uuid": "../login"}, {"uuid": ""}, {"uuid": make_id("a")}, {"uuid": c["id"] + "&x=1"}):
        assert _job(world, "join", c, **bad)["error"] == "not_allowed", bad
    assert _job(world, "pay", c)["error"] == "not_allowed"
    # Neither site's jobs take the other's campaigns, and a third site has none.
    for site, id in (("content_rewards", c["id"]), ("elsewhere", c["id"]), ("__proto__", c["id"])):
        assert host.job("read", browser, site=site, uuid=id, name="x")["error"] == "not_allowed", site
    assert _count(vyro) == before


def test_a_join_that_asks_more_is_not_answered(world, quick):
    _browser, host, vyro = world
    for page, reason in (("dialog_on_join", "changed"), ("robot_on_join", "robot_check")):
        c = vyro.add(campaign(f"Asks {page}", brief=BRIEF, page=page))
        before = len(vyro.presses)
        assert _job(world, "join", c) == {"ok": False, "error": reason}
        assert _pressed(vyro, before) == ["Join campaign"] and c["id"] not in vyro.joins
    kept = [p.read_text(encoding="utf-8") for p in (host.folder / "unclear").glob("*-join.txt")]
    assert any("Which language do you post in?" in words for words in kept)


def test_a_page_that_draws_late_is_waited_for(world):
    _browser, _host, vyro = world
    c = _joined(vyro)
    vyro.wakes_after = 6000
    try:
        assert _job(world, "check_sign_in")["result"] == {"signed_in": True}
        assert _job(world, "read", c)["result"]["joined"] is True
    finally:
        vyro.wakes_after = 300


def test_a_job_that_takes_too_long_presses_nothing_after_it(world):
    browser, host, vyro = world
    c = vyro.add(campaign("Too slow", brief=BRIEF))
    before = _count(vyro)
    vyro.wakes_after = 4000
    try:
        assert host.job("join", browser, limit_s=2, site="vyro", uuid=c["id"], name=c["now"]) == {"ok": False, "error": "timeout"}
        time.sleep(4)
    finally:
        vyro.wakes_after = 300
    assert _count(vyro) == before


# ---- a link into the form --------------------------------------------------------------------------------

TICK = ["checkbox"]
NOTHING = {"pressed": False}        # so the same link may be tried again without asking the list


@pytest.mark.parametrize("form,presses", [
    ((), ["Submit post", *TICK, "Submit"]),
    (("link_later",), ["Submit post", "Use a link instead", *TICK, "Submit"]),
    (("continue",), ["Submit post", "Continue", *TICK, "Submit"]),
    (("page",), ["Submit post", *TICK, "Submit"]),
    (("slow",), ["Submit post", *TICK, "Submit"]),
    (("spare_account",), ["Submit post", *TICK, "Submit"]),
    (("accounts_radio",), ["Submit post", "radio", *TICK, "Submit"]),
    (("accounts_list",), ["Submit post", "Choose an account", "@moonpetal.more", *TICK, "Submit"]),
    (("link_later", "accounts", "pick", "continue"), None),
], ids=lambda v: "+".join(v) if isinstance(v, tuple) else "")
def test_a_link_goes_in_once(world, form, presses):
    _browser, _host, vyro = world
    c, link = _joined(vyro, form=form), _link()
    before, typed = len(vyro.presses), len(vyro.typed)
    answer = _job(world, "submit_page", c, url=link, platform="youtube", account="Moonpetal.More")
    assert answer == {"ok": True, "result": {"state": "in", "text": ""}}
    [sent] = [s for s in vyro.submissions if s["url"] == link]
    assert sent["id"] == c["id"] and sent["file"] is None
    assert sent["account"] == ("@moonpetal.more" if any(f.startswith("accounts") for f in form) else "")
    if presses:
        assert _pressed(vyro, before) == presses
    assert [t["value"] for t in vyro.typed[typed:] if t["box"] == "text"] == [link]


def test_a_join_that_takes_a_moment(world):
    """Its button is grey until the site has it: the page isn't loaded again before that."""
    _browser, _host, vyro = world
    c = vyro.add(campaign("Joins slowly"))
    vyro.join_takes = 3
    try:
        assert _job(world, "join", c) == {"ok": True, "result": {"joined": True, "already": False}} and vyro.joins.count(c["id"]) == 1
    finally:
        vyro.join_takes = 0


def test_a_site_that_loads_whole_pages(world):
    """Nobody has seen how Vyro changes its pages: each move may load a new one, which has nothing in it at first."""
    _browser, _host, vyro = world
    c = vyro.add(campaign("Loads whole pages", form=["page"], posts=["elsewhere"]))
    vyro.whole = True
    try:
        assert _job(world, "join", c) == {"ok": True, "result": {"joined": True, "already": False}} and vyro.joins.count(c["id"]) == 1
        # A toast goes with its page: then nobody saw it, and the list tells.
        for answer, states in (("", ["in"]), ("toast", ["unknown", "in"])):
            c["answer"] = answer
            link, before = _link(), len(vyro.presses)
            said = _job(world, "submit_page", c, url=link)
            assert said["ok"] and said["result"]["state"] in states, said
            assert _pressed(vyro, before).count("Submit") == 1 and len([s for s in vyro.submissions if s["url"] == link]) == 1
            seen = _job(world, "links", c)
            assert seen["ok"] and seen["result"]["complete"] and link in [p["url"] for p in seen["result"]["posts"]], seen
    finally:
        vyro.whole = False


@pytest.mark.parametrize("form", ["file", "continue_file"])
def test_the_clips_file_goes_in_only_when_it_is_asked_for(world, tmp_path, form):
    _browser, _host, vyro = world
    clip = tmp_path / "clip one.mp4"
    clip.write_bytes(b"a clip" * 5000)
    c, link = _joined(vyro, form=[form]), _link()
    # None to give: said, and nothing went in.
    before = len(vyro.files)
    assert _job(world, "submit_page", c, url=link)["result"] == {"state": "needs_file", "text": "", **({} if form == "continue_file" else NOTHING)}
    assert not [s for s in vyro.submissions if s["url"] == link] and len(vyro.files) == before
    assert _job(world, "submit_page", c, url=link, file=str(clip))["result"]["state"] == "in"
    [sent] = [s for s in vyro.submissions if s["url"] == link]
    assert sent["file"] == {"size": 30_000, "sha256": hashlib.sha256(clip.read_bytes()).hexdigest()}
    # A form that doesn't ask gets none.
    plain, link, before = _joined(vyro), _link(), len(vyro.files)
    assert _job(world, "submit_page", plain, url=link, file=str(clip))["result"]["state"] == "in"
    assert len(vyro.files) == before


def test_only_a_posts_link_and_a_clip_are_ever_given(world, tmp_path):
    _browser, _host, vyro = world
    c = _joined(vyro, form=["file"])
    (tmp_path / "notes.txt").write_text("x")
    (tmp_path / "folder.mp4").mkdir()
    before = _count(vyro)
    for bad in ("", "hello", "https://example.com/video", "http://www.youtube.com/shorts/a"):
        assert _job(world, "submit_page", c, url=bad)["error"] == "not_allowed"
    for bad in ("clip.mp4", str(tmp_path / "notes.txt"), str(tmp_path / "missing.mp4"), str(tmp_path / "folder.mp4"), r"\\server\share\a.mp4"):
        assert _job(world, "submit_page", c, url=_link(), file=bad)["error"] == "not_allowed", bad
    assert _count(vyro) == before


@pytest.mark.parametrize("form,reason", [
    (["other"], "changed"), (["pick_twins"], "changed"), (["more_boxes"], "changed"), (["two_ticks"], "changed"), (["other_tick"], "changed"),
    (["picture_file"], "changed"), (["two_files"], "changed"), (["accounts"], "changed"), (["covered"], "changed"),
    (["password"], "signed_out"), (["robot"], "robot_check")], ids=lambda v: v[0] if isinstance(v, list) else v)
def test_a_form_nobody_knows_is_not_sent(world, quick, tmp_path, form, reason):
    """Another campaign's form gets not even the link."""
    _browser, _host, vyro = world
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"a clip")
    c = _joined(vyro, form=form)
    before, typed = len(vyro.presses), len(vyro.typed)
    # Two accounts and no name to go by: not guessed.
    assert _job(world, "submit_page", c, url=_link(), platform="youtube", file=str(clip)) == {"ok": False, "error": reason}
    assert not [s for s in vyro.submissions if s["id"] == c["id"]]
    assert "Submit" not in _pressed(vyro, before) and "Continue" not in _pressed(vyro, before)
    if form[0] in ("other", "pick_twins", "password"):
        assert not [t for t in vyro.typed[typed:] if t["box"] in ("text", "password")]


@pytest.mark.parametrize("answer,state", [
    ("already", "already"), ("platform", "refused"), ("not_allowed", "refused"), ("profile", "refused"), ("blocker", "refused"),
    ("wrong_account", "account"), ("limit", "limit"), ("limit_new", "limit"), ("process", "again"), ("locked", "closed")])
def test_a_no_is_said_in_vyros_words(world, answer, state):
    _browser, _host, vyro = world
    c, before = _joined(vyro, answer=answer), len(vyro.presses)
    assert _job(world, "submit_page", c, url=_link())["result"] == {"state": state, "text": PROBLEMS[answer]}
    assert _pressed(vyro, before).count("Submit") == 1


YESES = ["Your post was submitted. We review it within 24 hours.", "Post submitted! You can submit 2 more until one of your clips is approved.",
         "Thanks! Your clip has been submitted. If it is rejected, we tell you why.", "Submission received", "You successfully submitted this post."]
UNSURE = ["Your post was submitted. Wait until one of your clips is approved.", "Your post was submitted, but the clip was rejected: it is too short.",
          "Thank you. Blocker: the disclosure hashtag is missing.", "We look at it now."]


def test_what_the_form_says_is_only_taken_when_it_is_plain(tmp_path):
    """A yes, a no, and everything between them, which the person's own list decides."""
    if shutil.which("node") is None or not ESBUILD.exists():
        pytest.skip("needs Node and ui/node_modules")
    out = tmp_path / "vyro.cjs"
    subprocess.run(["node", str(ESBUILD), str(MAIN / "vyro.ts"), "--bundle", "--platform=node", "--format=cjs", f"--outfile={out}",
                    "--log-level=error"], check=True)

    def ask(calls: list) -> list:
        script = f"const x = require({json.dumps(str(out))}); console.log(JSON.stringify({json.dumps(calls)}.map(([f, ...a]) => x[f](...a))))"
        return json.loads(subprocess.run(["node", "-e", script], check=True, capture_output=True, text=True, encoding="utf-8").stdout)

    said = {**dict.fromkeys([*YESES, "Your post was submitted.", "Your link was added.", "Submitted"], "in"),
            **dict.fromkeys(("Post submitted to review queue", "Post submitted and is now under review.", "Clip submitted successfully!",
                             "Your submission has been received by our team."), "in"),
            **dict.fromkeys([*UNSURE[:3], "Your post was added to drafts.", "Your link is added below. Press Submit to finish."], "unknown"),
            # Not about this link: somebody else's, an older one, a hint.
            **dict.fromkeys(("New clip submitted by @starling", "Clip submitted 2 hours ago", "Video accepted formats: mp4.",
                             "Your clip received 1,000 views!", "Your post was submitted 2 hours ago.", "This post was submitted by @starling.",
                             "This clip was submitted by another creator.", "Your post was submitted to another campaign."), ""),
            **{PROBLEMS[k]: v for k, v in (("already", "already"), ("platform", "refused"), ("not_allowed", "refused"), ("profile", "refused"),
               ("blocker", "refused"), ("wrong_account", "account"), ("limit", "limit"), ("limit_new", "limit"), ("process", "again"),
               ("locked", "closed"))},
            "This post was rejected: it is too short.": "refused", "You have reached today's limit.": "limit",
            **dict.fromkeys(("Up to 24 hours", "Approved clips earn.", "Rejected posts can't be submitted again.", UNSURE[3], "If your post was rejected, publish a new one.", "Paste the link of the post, not a profile link.", "Your post was not submitted.", "Post link added. One more step.", "Something went wrong."), "")}
    assert dict(zip(said, ask([["verdict", [line], True] for line in said]))) == said
    # Said by a form that is gone, a no isn't one.
    assert ask([["verdict", [PROBLEMS[k]], False] for k in ("platform", "limit", "wrong_account")]) == ["unknown"] * 3
    assert ask([["verdict", [YESES[0]], False], ["verdict", [YESES[3], PROBLEMS["limit"]], True]]) == ["in", "unknown"]

    both, other = ["@moonpetal (YouTube)", "@moonpetal (TikTok)"], ["@moonpetalclips (YouTube)", "@moonpetal (TikTok)"]
    accounts = [(both, "moonpetal", "youtube", 0), (both, "moonpetal", "tiktok", 1), (other, "moonpetal", "youtube", 0),
                (both[1:], "moonpetal", "youtube", -1), (["YouTube - @one", "YouTube - @two"], "two", "youtube", 1),
                (["YouTube - @one", "YouTube - @two"], "three", "youtube", -1), (["@one", "@two"], "", "youtube", -1),
                (["@tiktok.fan (YouTube)", "@one (X)"], "", "youtube", 0), (["@one (X)", "@one (Instagram)"], "one", "x", 0), (["@one"], "two", "x", 0)]
    assert ask([["account", *a[:3]] for a in accounts]) == [a[3] for a in accounts]


@pytest.mark.parametrize("says", [YESES[0], YESES[2], *UNSURE])
def test_a_yes_with_something_beside_it_is_never_a_no(world, quick, says):
    _browser, _host, vyro = world
    c, link, before = _joined(vyro, says={"answer": says}), _link(), len(vyro.presses)
    state = "unknown" if says in UNSURE else "in"
    assert _job(world, "submit_page", c, url=link)["result"] == {"state": state, "text": ""}
    assert _pressed(vyro, before).count("Submit") == 1
    assert [p["url"] for p in _job(world, "links", c)["result"]["posts"]] == [link]


def test_news_about_an_older_clip_is_not_the_answer(world):
    """It comes up beside the form while Vyro still looks at the link."""
    _browser, _host, vyro = world
    c = _joined(vyro, answer="late", says={"news": "Your clip was rejected: low views."})
    assert _job(world, "submit_page", c, url=_link())["result"] == {"state": "in", "text": ""}


def test_a_no_from_a_form_that_closed_is_not_sure(world, quick):
    _browser, _host, vyro = world
    c = _joined(vyro, says={"no": PROBLEMS["profile"], "where": "toast"})
    assert _job(world, "submit_page", c, url=_link())["result"] == {"state": "unknown", "text": ""}


@pytest.mark.parametrize("form,says", [
    (["link_later"], {"hint": "Paste the link of the post, not a profile link."}), (["link_later"], {"hint": PROBLEMS["limit"]}),
    (["link_later"], {"hint": PROBLEMS["profile"]}), (["continue"], {"step": PROBLEMS["limit"]}), (["continue"], {"step": PROBLEMS["blocker"]}),
    (["continue"], {"step": "Post link added. One more step."}), (["continue"], {"step": "Your post was added."})],
    ids=lambda v: "" if isinstance(v, list) else next(iter(v.values()))[:25])
def test_words_that_come_with_a_step_are_part_of_the_form(world, form, says):
    _browser, _host, vyro = world
    c, link, before = _joined(vyro, form=form, says=says), _link(), len(vyro.presses)
    assert _job(world, "submit_page", c, url=link)["result"] == {"state": "in", "text": ""}
    assert _pressed(vyro, before)[-1] == "Submit" and [s for s in vyro.submissions if s["url"] == link]


@pytest.mark.parametrize("hint,result", [(PROBLEMS["profile"], None), (PROBLEMS["limit"], "limit")])
def test_a_form_that_cannot_be_sent_never_says_the_last_word(world, quick, hint, result):
    _browser, _host, vyro = world
    c, before = _joined(vyro, form=["link_later", "slow"], says={"hint": hint, "slow": 60}), len(vyro.presses)
    said = _job(world, "submit_page", c, url=_link())
    assert said == ({"ok": True, "result": {"state": result, "text": said["result"]["text"], **NOTHING}} if result else {"ok": False, "error": "changed"})
    assert "Submit" not in _pressed(vyro, before)


@pytest.mark.parametrize("form", ["accounts", "accounts_list", "accounts_radio"])
@pytest.mark.parametrize("names,platform,taken", [
    (["@moonpetal (YouTube)", "@moonpetal (TikTok)"], "youtube", "@moonpetal (YouTube)"), (["@moonpetal (YouTube)", "@moonpetal (TikTok)"], "tiktok", "@moonpetal (TikTok)"),
    (["@moonpetalclips (YouTube)", "@moonpetal (TikTok)"], "youtube", "@moonpetalclips (YouTube)"), (["@moonpetal (TikTok)", "@moonpetal (X)"], "youtube", "")],
    ids=["same name", "same name, the other", "another name", "none there"])
def test_the_account_is_one_of_this_platform(world, quick, form, names, platform, taken):
    _browser, _host, vyro = world
    c, link = _joined(vyro, form=[form], says={"names": names}), _link()
    said = _job(world, "submit_page", c, url=link, platform=platform, account="moonpetal")
    assert said == ({"ok": True, "result": {"state": "in", "text": ""}} if taken else {"ok": False, "error": "changed"})
    assert [s["account"] for s in vyro.submissions if s["url"] == link] == ([taken] if taken else [])


def test_an_offer_to_connect_is_no_missing_account_yet(world):
    """Vyro is still looking at the link: Submit comes on a few seconds later."""
    _browser, _host, vyro = world
    for button in ("Connect TikTok account", "Connect YouTube account"):
        c = _joined(vyro, form=["spare_account", "slow"], says={"connect": button})
        assert _job(world, "submit_page", c, url=_link(), platform="youtube")["result"] == {"state": "in", "text": ""}


def test_no_account_of_this_platform_and_an_offer_to_connect_one(world, quick):
    _browser, _host, vyro = world
    c = _joined(vyro, form=["accounts"], says={"names": ["@moonpetal (TikTok)"], "connect": "Connect YouTube account"})
    assert _job(world, "submit_page", c, url=_link(), platform="youtube")["result"] == {"state": "account", "text": "", **NOTHING}


def test_no_account_there_is_said_before_anything_is_sent(world, quick):
    _browser, _host, vyro = world
    c, before = _joined(vyro, form=["no_account"]), len(vyro.presses)
    assert _job(world, "submit_page", c, url=_link(), platform="youtube")["result"] == {"state": "account", "text": "", **NOTHING}
    assert not {"Submit", "Connect YouTube account"} & set(_pressed(vyro, before))


@pytest.mark.parametrize("answer,state,taken", [
    ("toast", "in", True), ("late", "in", True), ("silent", "unknown", True), ("silent_out", "unknown", False),
    ("error", "unknown", True), ("error_out", "unknown", False)])
def test_an_unclear_answer_is_never_a_no(world, quick, answer, state, taken):
    _browser, host, vyro = world
    c, link, before = _joined(vyro, answer=answer), _link(), len(vyro.presses)
    assert _job(world, "submit_page", c, url=link)["result"] == {"state": state, "text": ""}
    assert _pressed(vyro, before).count("Submit") == 1 and bool([s for s in vyro.submissions if s["url"] == link]) is taken
    if state == "unknown":
        assert c["id"] in max((host.folder / "unclear").glob("*-submit_page.txt")).read_text(encoding="utf-8")
        # The person's own list is what decides.
        seen = _job(world, "links", c)["result"]
        assert seen["complete"] is True and [p["url"] for p in seen["posts"]] == ([link] if taken else [])


def test_the_browser_dies_right_after_the_press(world):
    _browser, host, vyro = world
    c, link = _joined(vyro, answer="hang"), _link()
    assert _job(world, "check_sign_in")["ok"]
    [main] = host.browsers(main_only=True)
    vyro.answer_delay = 6
    got = {}
    thread = threading.Thread(target=lambda: got.update(_job(world, "submit_page", c, url=link)))
    try:
        thread.start()
        assert _until(lambda: [s for s in vyro.submissions if s["url"] == link], 60)
        host.psutil.Process(main).kill()
        thread.join(60)
    finally:
        vyro.answer_delay = 0
    assert got == {"ok": True, "result": {"state": "unknown", "text": ""}}
    seen = _job(world, "links", c)["result"]
    assert seen["complete"] and [p["url"] for p in seen["posts"]] == [link]
    assert len([s for s in vyro.submissions if s["url"] == link]) == 1


# ---- the person's own list ----------------------------------------------------------------------------------


@pytest.mark.parametrize("how", [(), ("plain",), ("elsewhere",)], ids=["list", "plain", "my campaigns"])
def test_the_own_list_is_read(world, how):
    _browser, _host, vyro = world
    c = _joined(vyro, posts=how)
    links = [_link() for _ in range(4)]
    vyro.show(c, links[0], "Earning")
    vyro.show(c, links[1], "In review")
    vyro.show(c, links[2], "Pending")
    vyro.show(c, links[3], "Not approved", note="The clip is blurry.")
    before = len(vyro.presses)
    seen = _job(world, "links", c)["result"]
    assert seen["complete"] is True, seen
    assert {p["url"]: (p["state"], p["note"]) for p in seen["posts"]} == {
        links[0]: ("approved", ""), links[1]: ("waiting", ""), links[2]: ("waiting", ""), links[3]: ("refused", "The clip is blurry.")}
    assert _pressed(vyro, before)[-1] == "My submissions"
    assert len(_pressed(vyro, before)) == (3 if how == ("elsewhere",) else 1)


def test_a_video_in_the_brief_is_not_taken_for_a_post(world):
    """The brief stands on the same page as the list."""
    _browser, _host, vyro = world
    c = _joined(vyro, brief=[("Content to use", ["https://www.youtube.com/watch?v=abcdefghijk"])])
    vyro.show(c, link := _link())
    seen = _job(world, "links", c)["result"]
    assert seen["complete"] is True and [p["url"] for p in seen["posts"]] == [link]


@pytest.mark.parametrize("states", [("Earning", "Not approved"), ("Pending", "Earning")])
def test_one_link_twice_in_the_list_comes_back_with_both_answers(world, states):
    _browser, _host, vyro = world
    c, link = _joined(vyro), _link()
    for state in states:
        vyro.show(c, link, state)
    seen = _job(world, "links", c)["result"]
    words = {"Earning": "approved", "Pending": "waiting", "Not approved": "refused"}
    assert seen["complete"] is True and {(p["url"], p["state"]) for p in seen["posts"]} == {(link, words[s]) for s in states}


def test_an_empty_list_says_so_itself(world):
    _browser, _host, vyro = world
    assert _job(world, "links", _joined(vyro))["result"] == {"complete": True, "posts": [], "why": ""}


def test_a_list_that_says_it_is_empty_until_it_has_loaded(world):
    """"Not there" may lead to a second press."""
    _browser, _host, vyro = world
    c, link = _joined(vyro, posts=["loading"]), _link()
    vyro.show(c, link, "Pending")
    assert _job(world, "links", c)["result"] == {"complete": True, "posts": [{"url": link, "state": "waiting", "note": ""}], "why": ""}


@pytest.mark.parametrize("how", ["more", "show_all", "pages", "filter", "counts", "no_links", "leaderboard"])
def test_a_list_that_may_not_be_whole_is_not_called_complete(world, quick, how):
    _browser, host, vyro = world
    c = _joined(vyro, posts=[how])
    links = [_link(), _link()]
    for link in links:
        vyro.show(c, link)
    seen = _job(world, "links", c)["result"]
    assert seen["complete"] is False and seen["why" if how != "no_links" else "posts"] != ""
    assert {p["url"] for p in seen["posts"]} == set({"filter": links, "counts": links, "no_links": [], "leaderboard": []}.get(how, links[:1]))
    assert c["id"] in max((host.folder / "unclear").glob("*-links.txt")).read_text(encoding="utf-8")


# ---- beside Content Rewards, and what is kept -------------------------------------------------------------------


def test_the_two_sites_take_turns_and_stay_apart(built, desktop, tmp_path):  # noqa: F811
    """Each job opens its own site only, in the one browser."""
    if not _installed("chrome"):
        pytest.skip("chrome is not installed")
    with CampaignSites() as sites:
        one, two = sites.add(cr_campaign("First site")), sites.vyro.add(campaign("Second site", brief=BRIEF))
        sites.wakes_after = 0
        host = Host(built, desktop, tmp_path, _env(sites))
        try:
            host.ask("again", settle_ms=1500)
            assert host.job("read", "chrome", uuid=one["uuid"])["error"] == "signed_out"
            assert sites.asked("cr") and sites.vyro.log == []
            asked = len(sites.log)
            assert host.job("read", "chrome", site="vyro", uuid=two["id"], name=two["now"])["error"] == "signed_out"
            assert len(sites.log) == asked and sites.vyro.asked("app")
            assert sites.vyro.asked("public") == []         # the browser never opens the public site
            assert host.job("sign_in", "chrome", address=f"{sites.vyro.app_url}/login")["error"] == "not_allowed"
        finally:
            host.end()


def test_only_the_newest_pages_are_kept_with_their_words(world, quick):
    _browser, host, vyro = world
    unclear = host.folder / "unclear"
    c = vyro.add(campaign("Kept page", brief=BRIEF, page="changed"))
    for n in range(12):
        (unclear / f"2026-01-01T00-00-{n:02d}-000Z-read.png").write_bytes(b"x")
        (unclear / f"2026-01-01T00-00-{n:02d}-000Z-read.txt").write_text("x")
    assert _job(world, "read", c)["error"] == "changed"
    stems = {p.stem for p in unclear.iterdir()}
    newest = max(stems)
    assert len(stems) == 10 and {p.suffix for p in unclear.glob(f"{newest}*")} == {".png", ".txt"}
    words = (unclear / f"{newest}.txt").read_text(encoding="utf-8")
    assert words.startswith(f"{vyro.app_url.removeprefix('http://')}/campaigns {c['id']}\n") and "Enter now" in words


# ---- what the source says (these run everywhere) ----------------------------------------------------------------------


def test_the_real_addresses_unless_a_stand_in_is_on_this_computer(tmp_path):
    if shutil.which("node") is None or not ESBUILD.exists():
        pytest.skip("needs Node and ui/node_modules")
    out = tmp_path / "vyro.cjs"
    subprocess.run(["node", str(ESBUILD), str(MAIN / "vyro.ts"), "--bundle", "--platform=node", "--format=cjs", f"--outfile={out}",
                    "--log-level=error"], check=True)

    def said(env: dict, *asked: str) -> list:
        script = (f"const x = require({json.dumps(str(out))}).vyro({json.dumps(env)}); const at = 'a-round-Ab_-1234';"
                  f"console.log(JSON.stringify([x.origins, x.home, x.login, x.campaign(at), {json.dumps(asked)}.map(a => [x.isCampaign(a, at), x.isSignIn(a)])]))")
        return json.loads(subprocess.run(["node", "-e", script], check=True, capture_output=True, text=True).stdout)

    app = "https://app.vyro.com"
    real = [[app], f"{app}/campaigns", f"{app}/login", f"{app}/campaigns?c=a-round-Ab_-1234"]
    asked = {f"{app}/campaigns?c=a-round-Ab_-1234": [True, False], f"{app}/campaigns/?x=1&c=a-round-Ab_-1234": [True, False],
             f"{app}/campaigns?c=a-round-ab_-1234": [False, False], f"{app}/other?c=a-round-Ab_-1234": [False, False],
             f"{app}/login?redirectTo=x": [False, True], f"{app}/sign-up": [False, True], "": [False, False]}
    assert said({}, *asked) == [*real, list(asked.values())]
    for bad in ("https://example.com", "http://192.168.1.5:9530", "//127.0.0.1", "http://127.0.0.1.example.com"):
        assert said({"CLIPS_KITTY_TEST_VYRO_APP_URL": bad})[:4] == real
    assert said({"CLIPS_KITTY_TEST_VYRO_APP_URL": "http://127.0.0.1:9530"})[0] == ["http://127.0.0.1:9530"]


def test_everything_it_does_to_a_page_is_in_one_place():
    source = (MAIN / "vyro.ts").read_text(encoding="utf-8")
    for one in (".click(", ".fill(", ".setInputFiles(", ".selectOption("):
        assert source.count(one) == 1, one
    assert ".fill(job.url" in source and ".setInputFiles(job.file" in source
    eye = source[source.index("function eye("):source.index("// ---- the jobs")]
    for never in (".click(", ".submit(", ".focus(", "dispatchEvent", "fetch(", "setAttribute", "input.value =", "innerHTML"):
        assert never not in eye, never
    for never in (".type(", ".keyboard", ".mouse", "force: true", "dispatchEvent", "addInitScript", "cookies(", "storageState", "console."):
        assert never not in source, never
    # Words and addresses of Vyro's pages live here only.
    others = "".join((MAIN / name).read_text(encoding="utf-8") for name in ("campaignBrowser.ts", "sites.ts"))
    assert "vyro.com" not in others and not re.search(r"submit post|my submissions|log in first", others, re.I)
