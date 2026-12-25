"""Clipto Mining puts a post's link into its campaign (server/clipto_links.py).

Once, also when the answer is lost, the engine is ended between any two steps
or two workers try; through the connection or through the site's form, never
both; and each answer of the site leads where it should. The site is a
stand-in on this PC, and every name is made up.
"""

import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

pytest.importorskip("requests")
from campaign_fake import FakePublisher, clip, link
from clipto_rig import CampaignPublisher, Ended, FakeBridge, Rig
from fakes.content_rewards_standin import READ, ContentRewards, Refusal

from campaigns import content_rewards as cr
from campaigns import queue, statemachine
from core.state import StateDB
from server import clipto_links as cl
from server.clipto_bridge import BrowserError

ROOT = Path(__file__).resolve().parent.parent


@pytest.fixture
def rig(tmp_path, monkeypatch):
    with ContentRewards() as server:
        for name, value in server.env().items():
            monkeypatch.setenv(name, value)
        made = Rig(tmp_path, server)
        made.sign_in()
        yield made
        made.db.close()


def went_in(rig, url, *, method="content_rewards"):
    row = rig.row(url)
    assert rig.server.in_it(url) == 1
    assert (row["status"], row["method"], row["sent_by"], bool(row["remote_id"])) \
        == ("awaiting_confirmation", method, "app", True)
    return row


# ---- the plain way ----------------------------------------------------------------------------------

def test_a_live_post_goes_in_at_the_first_look(rig):
    url = rig.post(rig.campaign())
    rig.look()
    row = went_in(rig, url)
    assert row["submit_key"] and row["origin"] == "watch" and not rig.bridge.pressed
    rig.until(3 * 3600, every=600)
    assert rig.server.called("create_my_submission") == 1


def test_every_post_of_a_video_gets_its_own_link_in(rig):
    _item, clips = rig.video(rig.campaign(), clips=2)
    urls = []
    for n, one in enumerate(clips):
        for platform in ("youtube", "tiktok"):
            urls.append(link(platform, n + 1))
            CampaignPublisher(rig.db).publish(one, [platform], state="published", url=urls[-1])
    rig.look()
    for url in urls:
        went_in(rig, url)


def test_one_post_goes_to_one_campaign(rig):
    first, second = rig.campaign("Example One"), rig.campaign("Example Two")
    url = rig.post(first)
    rig.look()
    rig.db.set_watch_item(1, clipto_campaign_id=second)
    rig.look(3)
    went_in(rig, url)
    assert len(rig.rows()) == 1


def test_the_same_link_in_another_row_is_not_sent_again(rig):
    campaign = rig.campaign()
    url = rig.post(campaign)
    rig.look()
    _item, (again,) = rig.video(rig.campaign("Example Two"))
    CampaignPublisher(rig.db).publish(again, ["youtube"], state="published", url=url)
    rig.look(3)
    assert rig.server.in_it(url) == 1 and rig.server.called("create_my_submission") == 1
    assert rig.rows()[-1]["status"] == "cancelled"


# ---- once: a lost answer, a cut anywhere, two workers ----------------------------------------------------

@pytest.mark.parametrize("answer", [
    "drop", "drop_after", "refuse_after", "garbage", Refusal("timeout", 504), Refusal("service_unavailable", 503),
    Refusal("internal_error", 500), Refusal("internal_error", 500, http=True)])
def test_a_lost_answer_is_asked_again_with_the_same_key(rig, answer):
    url = rig.post(rig.campaign())
    rig.look(0)
    rig.links._attach(rig.db)
    rig.links._ref(rig.db, rig.db.get_campaign(1))
    rig.server.force(answer)
    rig.look()
    row = rig.row()
    assert (row["status"], row["status_reason"], row["attempts"]) == ("ready", cl.NO_ANSWER, 1)
    assert row["next_attempt_at"] == rig.now + 15
    rig.until(20)
    went_in(rig, url)
    keys = {args["idempotency_key"] for name, args in rig.server.calls if name == "create_my_submission"}
    assert keys == {row["submit_key"]}


def test_how_often_a_lost_answer_is_asked_again(rig):
    url = rig.post(rig.campaign())
    rig.links._attach(rig.db)
    rig.links._ref(rig.db, rig.db.get_campaign(1))
    rig.server.force(*["drop_after"] * 200)
    tried, started = [], rig.now
    rig.look()
    while rig.row()["status"] == "ready" and rig.now < started + 40 * 3600:
        rig.now = max(rig.now, rig.row()["next_attempt_at"])
        rig.look()
        tried.append(rig.now - started)
    assert tried[:5] == [15, 45, 105, 225, 345] and tried[16] == 1785 and tried[17] - tried[16] == 3600
    assert 24 * 3600 < tried[-1] < 26 * 3600
    assert rig.server.in_it(url) == 1 and rig.server.called("create_my_submission") == 1 + len(cl.AGAIN)
    # Not even their list answered. It is asked again, and nothing is sent.
    assert (rig.row()["status"], rig.row()["status_reason"]) == ("awaiting_confirmation", cl.MAYBE)
    rig.server.forced.clear()
    rig.until(3700, every=600)
    went_in(rig, url)
    assert rig.server.called("create_my_submission") == 1 + len(cl.AGAIN)


def test_a_day_without_an_answer_and_their_list_says_no(rig):
    url = rig.post(rig.campaign())
    rig.links._attach(rig.db)
    rig.links._ref(rig.db, rig.db.get_campaign(1))
    rig.db.set_submission(1, attempts=len(cl.AGAIN))
    rig.server.force("drop")
    rig.look()
    assert (rig.row()["status"], rig.row()["status_reason"]) == ("failed", cl.GAVE_UP)
    assert rig.server.in_it(url) == 0


class Counting(cr.Http):
    """Requests that end the engine before the n-th one or after it, and the
    library's writes in the same count."""

    def __init__(self, at):
        self.at, self.steps = at, 0

    def step(self):
        self.steps += 1
        if self.steps == self.at:
            raise Ended

    def request(self, method, url, **kw):
        self.step()
        answer = super().request(method, url, **kw)
        self.step()
        return answer


def cut_everywhere(rig, monkeypatch, make, check):
    """End the engine before and after every write and every request, one
    after the other, start it again each time and see what came of it."""
    real, http, n = StateDB._write, None, 0

    def write(self, sql, args):
        if http is not None:
            http.step()
        done = real(self, sql, args)
        if http is not None and not getattr(self, "_in_transaction", False):
            http.step()
        return done

    monkeypatch.setattr(StateDB, "_write", write)
    while True:
        n += 1
        url = make()
        http = Counting(n)
        rig.links = rig.worker(http=http)
        finished = True
        try:
            rig.look()
            rig.now += 30
            rig.look()
        except Ended:
            finished = False
        http = None
        rig.db.conn.rollback()
        rig.now += 1
        rig.links = rig.worker()            # the engine starts again
        rig.until(400, every=60)
        check(url)
        if finished:
            return n - 1


def test_the_connection_puts_it_in_once_wherever_the_engine_ends(rig, monkeypatch):
    campaign = rig.campaign()
    before = [0]

    def make():
        rig.server.expire_tokens()          # so a refresh is one of the steps
        before[0] = len(rig.rows())
        return rig.post(campaign)

    def check(url):
        # A refresh whose answer was lost with the engine is over: used once.
        if rig.db.clipto_signin()["api"] != "ok":
            assert rig.row()["status_reason"] == cl.SIGN_IN
            rig.sign_in()
            rig.until(120, every=60)
        went_in(rig, url)
        assert len(rig.rows()) == before[0] + 1

    assert cut_everywhere(rig, monkeypatch, make, check) >= 13


def test_the_form_is_pressed_once_wherever_the_engine_ends(rig, monkeypatch):
    campaign = rig.campaign(open_to_api=False)
    cuts = []

    def press(url):
        links_http = rig.links.http
        links_http.step() if isinstance(links_http, Counting) else None
        rig.put_in_elsewhere(url)
        links_http.step() if isinstance(links_http, Counting) else None
        return {"state": "in", "text": ""}

    def make():
        rig.bridge = FakeBridge(press)
        return rig.post(campaign)

    def check(url):
        rig.until(2 * 3600, every=1200)
        row = rig.row(url)
        assert len(rig.bridge.pressed) <= 1 and rig.server.in_it(url) <= 1
        assert row["method"] == "browser" and row["status"] == "awaiting_confirmation"
        if rig.server.in_it(url):
            went_in(rig, url, method="browser")
        else:       # ended after `sending` was written and before the press: nobody can know
            cuts.append(url)
            assert row["status_reason"] == cl.MAYBE and not row["remote_id"]

    assert cut_everywhere(rig, monkeypatch, make, check) >= 12
    assert 1 <= len(cuts) <= 3
    assert rig.server.called("create_my_submission") == 0


def test_an_engine_that_is_killed_while_it_sends(rig):
    """A real process, ended without a word once their server has the link."""
    url = rig.post(rig.campaign())
    script = """
import os, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from campaigns import content_rewards as cr
from core.state import StateDB
from server import clipto_links as cl
class Http(cr.Http):
    def request(self, method, url, **kw):
        got = super().request(method, url, **kw)
        if (kw.get("json") or {}).get("params", {}).get("name") == "create_my_submission":
            os._exit(9)
        return got
d = StateDB(Path(sys.argv[2]) / "state.db")
cl.Links(sys.argv[2], http=Http()).look(d)
"""
    done = subprocess.run([sys.executable, "-c", script, str(ROOT), str(rig.dir)], capture_output=True, timeout=60)
    assert done.returncode == 9, done.stderr
    assert rig.row()["status"] == "sending" and rig.server.in_it(url) == 1
    rig.now = float(int(time.time()) + 2)       # the other process had the real clock
    # What every start does with cut-off sends leaves this one to its own worker.
    assert rig.db.recover_sending_submissions("cut off") == 0
    rig.links = rig.worker()
    rig.look()
    went_in(rig, url)


def test_a_clock_that_was_set_back_leaves_nothing_on_its_way(rig):
    url = rig.post(rig.campaign())
    rig.links._attach(rig.db)
    rig.db.set_submission(1, status="sending", submit_key="k", post_url=url, posted_at="2026-12-22T10:00:00Z",
                          sending_started_at=rig.now + 6 * 3600)
    rig.look()
    went_in(rig, url)


@pytest.mark.parametrize("by_form", [False, True])
def test_two_workers_at_the_same_moment(rig, by_form):
    campaign = rig.campaign(open_to_api=not by_form)

    def press(url):
        rig.put_in_elsewhere(url)
        return {"state": "in", "text": ""}

    rig.bridge = FakeBridge(press)
    failed = []
    for _ in range(6):
        url = rig.post(campaign)
        gate = threading.Barrier(3)

        def work(worker, gate=gate):
            d = StateDB(rig.dir / "state.db")
            try:
                gate.wait(10)
                worker.look(d)
            except Exception as e:
                failed.append(repr(e))
            finally:
                d.close()

        threads = [threading.Thread(target=work, args=(rig.worker(),)) for _ in range(3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        rig.until(400, every=60)
        went_in(rig, url, method="browser" if by_form else "content_rewards")
    assert not failed and len(rig.rows()) == 6
    assert len(rig.bridge.pressed) == (6 if by_form else 0)


@pytest.mark.parametrize("by_form", [False, True])
def test_a_second_engine_that_starts_while_the_first_one_sends(rig, by_form):
    url = rig.post(rig.campaign(open_to_api=not by_form))
    other = StateDB(rig.dir / "state.db")

    def meanwhile():
        rig.now += 1
        rig.worker().look(other)

    def press(u):
        meanwhile()
        rig.put_in_elsewhere(u)
        return {"state": "in", "text": ""}

    class Http(cr.Http):
        done = False

        def request(self, method, address, **kw):
            if not self.done and (kw.get("json") or {}).get("params", {}).get("name") == "create_my_submission":
                self.done = True
                meanwhile()
            return super().request(method, address, **kw)

    rig.bridge = FakeBridge(press)
    rig.links = rig.worker(http=Http())
    rig.look()
    rig.until(2 * 3600, every=600)
    other.close()
    went_in(rig, url, method="browser" if by_form else "content_rewards")
    assert len(rig.bridge.pressed) == by_form


# ---- what the site answers ------------------------------------------------------------------------------------

def answered(rig, *answers, in_list=False, platform="youtube"):
    """One link, and the site's answer to it."""
    campaign = rig.campaign()
    url = rig.post(campaign, platform)
    rig.links._attach(rig.db)
    rig.links._ref(rig.db, rig.db.get_campaign(campaign))
    if in_list:
        rig.put_in_elsewhere(url)
    rig.server.force(*answers)
    rig.look()
    return url, rig.row()


def test_too_fast_waits_as_long_as_they_say(rig):
    url, row = answered(rig, Refusal("rate_limited", 429, "Too many submissions. Try again in 42 seconds."))
    assert (row["status"], row["next_attempt_at"], row["attempts"]) == ("ready", rig.now + 42, 0)
    rig.until(45)
    assert went_in(rig, url)["submit_key"] == row["submit_key"]


def test_too_fast_without_a_time_waits_a_minute(rig):
    _url, row = answered(rig, Refusal("rate_limited", 429))
    assert row["next_attempt_at"] == rig.now + 60


def test_a_sign_in_that_ran_out_is_said_once_and_the_link_goes_in_later(rig):
    url = rig.post(rig.campaign())
    rig.links._attach(rig.db)
    rig.links._ref(rig.db, rig.db.get_campaign(1))
    rig.server.end_connections()
    other = rig.post(1)
    rig.look()
    rig.until(3600, every=60)
    assert [r["status_reason"] for r in rig.rows()] == [cl.SIGN_IN] * 2
    assert [e for e in rig.events if e.get("signed_out")] == [{"type": "clipto", "signed_out": "api"}]
    asked = len(rig.server.log)
    rig.until(600)
    assert len(rig.server.log) == asked         # nothing is asked while nobody is signed in
    # Posting goes on meanwhile, and its links wait too.
    third = rig.post(1)
    rig.look()
    assert rig.row(third)["status"] == "ready"
    rig.sign_in()
    rig.look(2)
    for u in (url, other, third):
        went_in(rig, u)
    assert rig.server.called("create_my_submission") == 3


def test_a_link_waits_two_days_for_a_new_sign_in(rig):
    rig.post(rig.campaign())
    rig.server.end_connections()
    rig.until(47 * 3600, every=3600)
    assert rig.row()["status"] == "ready"
    rig.until(3 * 3600, every=3600)
    assert (rig.row()["status"], rig.row()["status_reason"]) == ("failed", cl.NO_SIGN_IN)


def test_an_access_token_that_ran_out_is_refreshed_and_nobody_is_asked(rig):
    url = rig.post(rig.campaign())
    rig.server.expire_tokens()
    rig.look()
    went_in(rig, url)
    assert rig.server.token_calls.count("refresh_token") == 1


def test_a_sign_in_that_may_only_read(rig):
    url = rig.post(rig.campaign())
    for a in rig.server.access.values():
        a["scopes"] = READ
    rig.look(3)
    assert (rig.row()["status"], rig.row()["status_reason"]) == ("ready", cl.SIGN_IN_WRITE)
    assert sum(1 for e in rig.events if e.get("signed_out")) == 1
    rig.sign_in()
    rig.look()
    went_in(rig, url)


@pytest.mark.parametrize("refusal, reason", [
    (Refusal("invalid_request", 400, "This post is from an account you haven't linked."),
     "Link your YouTube account on Content Rewards"),
    (Refusal("conflict", 409, "Too many of your submissions aren't approved yet."), cl.TOO_MANY),
])
def test_a_refusal_that_can_pass_gets_a_new_key_every_five_minutes(rig, refusal, reason):
    url, row = answered(rig, refusal)
    assert (row["status"], row["status_reason"], row["submit_key"]) == ("ready", reason, "")
    rig.until(295)
    assert rig.server.called("create_my_submission") == 1
    rig.until(10)
    went_in(rig, url)
    keys = [args["idempotency_key"] for name, args in rig.server.calls if name == "create_my_submission"]
    assert len(set(keys)) == 2


def test_and_it_ends_half_an_hour_after_the_post(rig):
    rig.server.linked = set()
    url = rig.post(rig.campaign())
    rig.until(3 * 3600, every=30)
    row = rig.row()
    assert (row["status"], row["status_reason"]) == ("failed", "Link your YouTube account on Content Rewards")
    assert 5 <= rig.server.called("create_my_submission") <= 7 and rig.server.in_it(url) == 0


@pytest.mark.parametrize("refusal", [
    Refusal("invalid_request", 400, "Use a public <b>post</b>."), Refusal("conflict", 409, "Not this one."),
    Refusal("brand_new_code", 422, "Something else.")])
def test_any_other_refusal_is_final_in_their_words(rig, refusal):
    _url, row = answered(rig, refusal)
    words = "Use a public <b>post</b>." if "public" in refusal.detail else refusal.detail
    assert (row["status"], row["status_reason"]) == ("failed", f"{cl.REFUSED}: {words}")
    rig.until(3600, every=60)
    assert rig.server.called("create_my_submission") == 1


def test_a_known_link_that_is_in_their_list_is_taken_as_ours(rig):
    url, row = answered(rig, in_list=True)
    went_in(rig, url)
    assert row["remote_id"] == rig.server.submissions[0]["id"]


def test_not_allowed_waits_for_the_page_to_be_read(rig):
    _url, row = answered(rig, Refusal("permission_denied", 403, "Not taking submissions."))
    assert (row["status"], row["error"]) == ("ready", cl.PARKED)
    assert rig.db.get_campaign(1)["checked_at"] == 0
    rig.until(600, every=60)
    assert rig.server.called("create_my_submission") == 1
    # The page says the campaign goes on: they don't take this person's links.
    rig.db.set_campaign(1, checked_at=rig.now, join_state="")
    rig.look()
    assert (rig.row()["status"], rig.row()["status_reason"]) == ("failed", f"{cl.CANT_JOIN}: Not taking submissions.")


def test_not_allowed_because_it_is_over(rig):
    answered(rig, Refusal("permission_denied", 403))
    rig.db.set_campaign(1, checked_at=rig.now, ended_at="2026-12-22T10:00:00Z")
    rig.look()
    assert (rig.row()["status"], rig.row()["status_reason"]) == ("cancelled", cl.ENDED)


def test_a_campaign_nobody_reads_does_not_hold_a_link_for_ever(rig):
    answered(rig, Refusal("permission_denied", 403))
    rig.until(25 * 3600, every=3600)
    assert rig.row()["status"] == "failed"


def test_missing_but_in_their_list_is_ours(rig):
    url, _row = answered(rig, Refusal("resource_missing", 404), in_list=True)
    went_in(rig, url)


def test_missing_under_a_new_id_goes_to_the_new_one(rig):
    campaign = rig.campaign()
    url = rig.post(campaign)
    rig.links._attach(rig.db)
    rig.db.set_campaign(campaign, site_ref="cmp_0" + "0" * 25)      # what they knew it as before
    rig.look(2)
    went_in(rig, url)
    assert rig.db.get_campaign(campaign)["site_ref"] == rig.server.campaigns[0]["id"]


def test_missing_and_no_id_any_more_goes_through_the_form(rig):
    campaign = rig.campaign(open_to_api=False)
    url = rig.post(campaign)
    rig.links._attach(rig.db)
    rig.db.set_campaign(campaign, site_ref="cmp_0" + "0" * 25)
    rig.bridge = FakeBridge(lambda u: rig.put_in_elsewhere(u) or {"state": "in", "text": ""})
    rig.look(2)
    rig.until(120)
    went_in(rig, url, method="browser")
    assert len(rig.bridge.pressed) == 1


def test_a_post_they_cannot_find_yet(rig):
    url, row = answered(rig, Refusal("resource_missing", 404))
    assert (row["status"], row["status_reason"], row["submit_key"]) == ("ready", cl.NOT_FOUND, "")
    rig.until(305)
    went_in(rig, url)


# ---- the site's own form -------------------------------------------------------------------------------------------

@pytest.fixture
def form(rig):
    rig.closed = rig.campaign(open_to_api=False)
    return rig


def test_a_campaign_closed_to_the_connection_goes_through_the_form(form):
    form.db.set_clipto_browser("msedge")
    form.bridge = FakeBridge(lambda u: form.put_in_elsewhere(u) or {"state": "in", "text": ""})
    url = form.post(form.closed)
    form.look()
    row = form.row(url)
    assert (row["status"], row["method"], row["remote_id"]) == ("awaiting_confirmation", "browser", "")
    assert form.bridge.pressed[0] == {
        "browser": "msedge", "uuid": "uuid-Example Creator Clipping", "name": "Example Creator Clipping", "url": url}
    form.until(120)
    went_in(form, url, method="browser")
    assert form.server.called("create_my_submission") == 0


def test_their_list_is_asked_before_the_form(form):
    url = form.post(form.closed)
    form.put_in_elsewhere(url)
    form.look()
    went_in(form, url, method="browser")
    assert not form.bridge.pressed


@pytest.mark.parametrize("lost", [{"state": "unknown", "text": ""}, BrowserError("timeout"), BrowserError("crashed")])
@pytest.mark.parametrize("really", ["now", "later", "never"])
def test_a_press_nobody_saw_the_end_of(form, lost, really):
    url = form.post(form.closed)
    form.bridge = FakeBridge(lambda u: (form.put_in_elsewhere(u) if really == "now" else None) or lost)
    form.look()
    if really != "now":
        assert (form.row()["status"], form.row()["status_reason"]) == ("awaiting_confirmation", cl.MAYBE)
        assert form.row()["sent_by"] == ""
    if really == "later":
        form.put_in_elsewhere(url)
    form.until(3 * 3600, every=600)
    assert len(form.bridge.pressed) == 1
    if really == "never":
        assert form.row()["status_reason"] == cl.MAYBE and form.server.in_it(url) == 0
    else:
        went_in(form, url, method="browser")
        assert form.row()["status_reason"] == ""


@pytest.mark.parametrize("reason", sorted(cl._FORM_LATER))
def test_a_browser_that_did_not_press_is_asked_again(form, reason):
    form.post(form.closed)
    form.bridge = FakeBridge(BrowserError(reason), {"state": "in", "text": ""})
    form.look()
    assert (form.row()["status"], form.row()["next_attempt_at"]) == ("ready", form.now + 60)
    form.until(65)
    assert form.row()["status"] == "awaiting_confirmation" and len(form.bridge.pressed) == 2


def test_every_reason_the_browser_gives_leads_somewhere():
    """The reasons themselves are listed in server/clipto_bridge.py."""
    import re

    words = (ROOT / "server" / "clipto_bridge.py").read_text(encoding="utf-8")
    known = cl._FORM_LATER | {"gone", "ended", "apply", "invite", "signed_out", "timeout", "crashed"}
    assert not set(re.findall(r'BrowserError\("(\w+)"\)', words)) - known


def test_the_browser_signed_out(form):
    url = form.post(form.closed)
    form.bridge = FakeBridge(BrowserError("signed_out"),
                             lambda u: form.put_in_elsewhere(u) or {"state": "in", "text": ""})
    form.until(600)
    assert form.row()["status_reason"] == cl.SIGN_IN and len(form.bridge.pressed) == 1
    assert [e for e in form.events if e.get("signed_out")] == [{"type": "clipto", "signed_out": "site"}]
    form.db.set_clipto_signin("site", "ok")
    form.until(120)
    went_in(form, url, method="browser")


def test_the_form_says_no(form):
    form.post(form.closed)
    form.bridge = FakeBridge({"state": "refused", "text": "Use a post of today."})
    form.until(3600, every=60)
    assert (form.row()["status"], form.row()["status_reason"]) == ("failed", f"{cl.REFUSED}: Use a post of today.")
    assert len(form.bridge.pressed) == 1


@pytest.mark.parametrize("reason, status", [("apply", "failed"), ("invite", "failed"), ("ended", "ready"), ("gone", "ready")])
def test_the_form_of_a_campaign_that_changed(form, reason, status):
    form.post(form.closed)
    form.bridge = FakeBridge(BrowserError(reason))
    form.until(600, every=60)
    assert form.row()["status"] == status and len(form.bridge.pressed) == 1
    if status == "ready":
        assert form.row()["error"] == cl.PARKED and form.db.get_campaign(form.closed)["checked_at"] == 0


def test_a_row_that_took_the_form_never_goes_to_the_connection(form):
    url = form.post(form.closed)
    form.bridge = FakeBridge(BrowserError("busy"), lambda u: form.put_in_elsewhere(u) or {"state": "in", "text": ""})
    form.look()
    form.server.closed.clear()              # now it is open to the connection too
    form.until(1200, every=30)
    went_in(form, url, method="browser")
    assert form.server.called("create_my_submission") == 0 and len(form.bridge.pressed) == 2


# ---- how the review went --------------------------------------------------------------------------------------------------

def test_a_decision_is_followed_there_and_back(rig):
    url = rig.post(rig.campaign())
    rig.look()

    def after(status, comment=None):
        rig.server.review(url, status, comment)
        rig.until(3700, every=60)
        row = rig.row(url)
        return row["status"], row["confirmation_note"]

    assert after("pending") == ("awaiting_confirmation", "")
    assert after("approved") == ("confirmed", "") and rig.row(url)["confirmed_at"]
    assert after("rejected", "The sound is off.\n") == ("rejected", "The sound is off.")
    assert after("pending") == ("awaiting_confirmation", "") and not rig.row(url)["confirmed_at"]
    assert after("rejected", "Too short") == ("rejected", "Too short")
    assert after("approved") == ("confirmed", "")
    kept = " ".join(str(tuple(r)) for r in rig.rows())
    assert "98.76" not in kept and "4321" not in kept          # no amount, no numbers of theirs


def test_how_often_a_decision_is_asked_for(rig):
    url = rig.post(rig.campaign())
    rig.look()
    counts, ask = [], lambda: rig.server.called("get_my_submission")
    for days in (1, 1, 29, 10):
        before = ask()
        rig.until(days * 86400, every=1800)
        counts.append(ask() - before)
    assert 22 <= counts[0] <= 24 and counts[1] == 4 and counts[2] <= 4 * 29 and counts[3] == 0
    assert rig.server.in_it(url) == 1


# ---- off means off -----------------------------------------------------------------------------------------------------------

def test_with_the_switch_off_what_is_left_goes_in_and_then_nothing_is_asked(rig):
    url = rig.post(rig.campaign())
    _item, (waiting,) = rig.video(1)
    later = CampaignPublisher(rig.db)
    later.publish(waiting, ["youtube"])
    rig.links._attach(rig.db)
    rig.db.conn.execute("UPDATE watches SET clipto = '', clipto_stopping = 1")
    rig.db.conn.commit()
    assert cl.left(rig.db, 1) == {"posts": 0, "links": 1} and cl.left(rig.db, 2) == {"posts": 1, "links": 1}
    rig.look()
    went_in(rig, url)
    second = link("youtube", 77)
    later.refresh(waiting, "youtube", "published", url=second)
    rig.until(120)
    went_in(rig, second)
    assert cl.left(rig.db, 1) == cl.left(rig.db, 2) == {"posts": 0, "links": 0}
    asked = len(rig.server.log)
    rig.until(2 * 86400, every=1800)
    assert len(rig.server.log) == asked


def test_a_library_without_it_asks_for_nothing(rig):
    clip_id = clip(rig.db)
    FakePublisher(rig.db).publish(clip_id, ["youtube"], state="published", url=link("youtube"))
    asked = len(rig.server.log)
    rig.until(3600, every=60)
    assert len(rig.server.log) == asked and not rig.rows() and not rig.events


def test_nothing_is_loaded_before_it_is_started():
    script = ("import sys; sys.path.insert(0, sys.argv[1]); import core.state, campaigns.queue, campaigns.service, "
              "publish.woopsocial, server.woopsocial_service, server.automation; "
              "sys.exit(any('clipto_links' in m or 'content_rewards' in m for m in sys.modules))")
    pytest.importorskip("fastapi")
    done = subprocess.run([sys.executable, "-c", script, str(ROOT)], capture_output=True, timeout=120)
    assert done.returncode == 0, done.stderr


# ---- the other ways stay as they are ---------------------------------------------------------------------------------------------

def test_the_campaign_worker_leaves_these_rows_alone(rig):
    rig.post(rig.campaign())
    rig.links._attach(rig.db)
    before = [tuple(r) for r in rig.rows()]
    queue.advance(rig.db, rig.dir, now=rig.now + 5, http=None)
    assert [tuple(r) for r in rig.rows()] == before
    rig.db.set_submission(1, status="sending", sending_started_at=rig.now - 9999, method="browser")
    queue.advance(rig.db, rig.dir, now=rig.now + 5, http=None)
    assert rig.db.recover_sending_submissions("cut off") == 0
    assert rig.row()["status"] == "sending"


def test_a_discord_campaign_of_the_same_post_is_its_own(rig):
    url = rig.post(rig.campaign())
    mine = rig.db.insert_campaign("Mine", method="website")
    sub = rig.db.insert_submission(mine, "vid1", 0, 30, "youtube", method="website")
    rig.look()
    went_in(rig, url)
    assert sub and rig.db.get_submission(sub)["status"] == "waiting_publication"
    queue.follow(rig.db, rig.db.get_submission(sub), now=rig.now)
    assert (rig.db.get_submission(sub)["post_url"], rig.db.get_submission(sub)["status"] != "failed") == (url, True)


def test_a_person_cannot_send_one_twice(rig):
    rig.post(rig.campaign())
    rig.look()
    with pytest.raises(statemachine.NotAllowed):
        statemachine.apply(rig.db, 1, "send_again", now=rig.now)


# ---- nothing secret is said ----------------------------------------------------------------------------------------------------------

def test_no_token_in_a_log_the_library_or_an_event(rig, capsys):
    seen = set()

    class Http(cr.Http):
        def request(self, method, address, **kw):
            seen.update(rig.server.access, rig.server.refresh)
            if len(seen) > 6:
                raise ValueError(f"{kw}")         # a library's error that quotes the request
            return super().request(method, address, **kw)

    rig.links = rig.worker(http=Http())
    rig.campaign()
    for _ in range(4):
        rig.post(1)
        rig.server.expire_tokens()
        rig.until(130, every=30)
    out = capsys.readouterr()
    dump = "\n".join(rig.db.conn.iterdump()) + out.out + out.err + str(rig.events)
    assert len(seen) > 6 and rig.server.called("create_my_submission")
    assert not [t for t in seen | set(rig.server.access) | set(rig.server.refresh) if t in dump]


def test_only_the_five_tools_were_ever_called(rig):
    test_a_decision_is_followed_there_and_back(rig)
    assert {name for name, _args in rig.server.calls} <= cr.TOOLS


# ---- the thread ------------------------------------------------------------------------------------------------------------------------

def test_the_thread_starts_once_works_and_ends(rig):
    url = rig.post(rig.campaign())
    done = threading.Event()
    before = threading.active_count()
    try:
        for _ in range(2):
            cl.start(rig.dir / "state.db", rig.dir, every=0.05, emit=lambda _e: rig.server.in_it(url) and done.set())
        assert sum(t.name == "clipto-links" for t in threading.enumerate()) == 1
        assert done.wait(15)
    finally:
        cl.stop()
    assert threading.active_count() <= before + 1
    went_in(rig, url)
    cl.stop()


# ---- closing the app, or moving the library, in the middle -------------------------------------------------------------------------

def _named(rig) -> list:
    """What closing would name now, by kind and by what then happens."""
    from server import unfinished

    return [(i["what"], i["title"], i["next"]) for i in unfinished.items(lambda: StateDB(rig.dir / "state.db"), data_dir=rig.dir)]


def _while(rig, monkeypatch, name) -> list:
    """What closing would name at each call of the connection's `name`."""
    seen, real = [], getattr(cr, name)
    monkeypatch.setattr(cr, name, lambda *a, **k: seen.append(_named(rig)) or real(*a, **k))
    return seen


def test_closing_names_a_link_the_connection_puts_in_and_it_carries_on(rig, monkeypatch):
    sent, read = _while(rig, monkeypatch, "submit"), _while(rig, monkeypatch, "get")
    url = rig.post(rig.campaign())
    rig.look()
    assert sent == [[("campaign_link", "A great moment", "carries_on")]] and _named(rig) == []
    rig.until(2 * 3600, every=600)
    assert read and not any(read)       # asking how its review went is only a look
    # Ended there, the next start puts it in with the same key: "carries on".
    rig.db.set_submission(rig.row(url)["id"], status="sending", sending_started_at=rig.now)
    rig.now += 5
    rig.links = rig.worker()
    rig.look(2)
    assert went_in(rig, url) and rig.server.in_it(url) == 1


def test_closing_names_a_link_in_the_sites_form_and_the_next_start_looks(form, monkeypatch):
    seen = []
    form.bridge = FakeBridge(lambda u: seen.append(_named(form)) or form.put_in_elsewhere(u) or BrowserError("crashed"))
    url = form.post(form.closed)
    form.look()
    named = [("campaign_link", "A great moment", "looks_next")]
    assert seen == [named] and _named(form) == []
    form.db.set_submission(form.row(url)["id"], status="sending", sending_started_at=form.now)
    form.now += 5
    form.links, looked = form.worker(), _while(form, monkeypatch, "find_submission")
    form.look()
    went_in(form, url, method="browser")
    assert looked == [named] and len(form.bridge.pressed) == 1


@pytest.mark.parametrize("by_form", [False, True])
def test_no_link_goes_in_while_the_library_is_about_to_move(rig, by_form):
    from core import storage_hold

    url = rig.post(rig.campaign(open_to_api=not by_form))
    storage_hold.hold()
    try:
        rig.look(2)
        assert rig.server.in_it(url) == 0 and not rig.bridge.pressed
    finally:
        storage_hold.release()
    rig.look()
    assert rig.server.in_it(url) == 1 or rig.bridge.pressed
