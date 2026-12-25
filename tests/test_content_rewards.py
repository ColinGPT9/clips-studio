"""Content Rewards' connection for apps (campaigns/content_rewards.py),
against a stand-in for their two servers built from their public docs.

Signing in without a secret, tokens that change at every use and are kept
before they are used, one refresh for two threads, and only the five tools
about the person's own posts. No token and no amount ever leaves the module.
"""

import ast
import threading
import urllib.parse
from pathlib import Path

import pytest

pytest.importorskip("requests")
from fakes.content_rewards_standin import READ, ContentRewards, Refusal

from campaigns import content_rewards as cr
from campaigns.discord_oauth import PendingSignIns
from core import secrets

ROOT = Path(__file__).resolve().parent.parent
PORT = 8765
URL = "https://www.tiktok.com/@example/video/7300000000000000001"


@pytest.fixture
def server(monkeypatch):
    with ContentRewards() as standin:
        for name, value in standin.env().items():
            monkeypatch.setenv(name, value)
        yield standin


class Asked(cr.Http):
    """The real requests, kept."""

    def __init__(self):
        self.made = []

    def request(self, method, url, **kw):
        self.made.append((method, url, kw))
        return super().request(method, url, **kw)


def sign_in(db, data_dir, server, *, choose="write", http=None, port=PORT):
    http, pending = http or cr.Http(), PendingSignIns()
    address = cr.start_sign_in(data_dir, http, pending, port=port, now=server.clock())
    back = urllib.parse.urlsplit(server.approve(address, choose=choose))
    assert back.path == cr.CALLBACK_PATH and back.port == port
    q = dict(urllib.parse.parse_qsl(back.query))
    done = cr.finish_sign_in(db, data_dir, http, pending, state=q["state"], code=q.get("code", ""),
                             error=q.get("error", ""), iss=q.get("iss", ""), now=server.clock())
    return done, q, pending


def kept(data_dir):
    return secrets.load(data_dir, cr.TOKENS_NAME)


# ---- signing in -------------------------------------------------------------------------------

def test_signing_in_without_a_secret(db, tmp_path, server):
    http = Asked()
    done, q, _ = sign_in(db, tmp_path, server, http=http)
    assert done.ok and done.next == cr.SITE_URL and db.clipto_signin()["api"] == "ok"
    assert server.called("get_me") == 1
    registered = http.made[0][2]["json"]
    assert registered["redirect_uris"] == [f"http://127.0.0.1:{PORT}/clipto/callback"]
    assert not {"client_secret", "jwks", "scope"} & set(registered)
    assert set(kept(tmp_path)) == {"access_token", "refresh_token", "expires_at", "client_id"}
    said = f"{done} {db.clipto_signin()} " + " ".join(str(tuple(r)) for r in db.conn.execute("SELECT * FROM app_state"))
    for value in (kept(tmp_path)["access_token"], kept(tmp_path)["refresh_token"], q["code"]):
        assert value not in said


def test_the_page_offers_read_and_write_because_no_scope_is_named(db, tmp_path, server):
    address = cr.start_sign_in(tmp_path, cr.Http(), PendingSignIns(), port=PORT, now=server.clock())
    q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(address).query))
    assert "scope" not in q and q["resource"] == cr.mcp_url() and q["code_challenge_method"] == "S256"


def test_this_install_registers_once_and_again_on_another_port(db, tmp_path, server):
    for port in (PORT, PORT, 9000, 9000):
        cr.start_sign_in(tmp_path, cr.Http(), PendingSignIns(), port=port, now=server.clock())
    assert server.log.count(("POST", "/oauth2/register")) == 2


def test_too_many_registrations_says_how_long_to_wait(tmp_path, server):
    server.force((429, [("Retry-After", "77")]))
    with pytest.raises(cr.ApiError) as said:
        cr.start_sign_in(tmp_path, cr.Http(), PendingSignIns(), port=PORT, now=server.clock())
    assert (said.value.code, said.value.retry_after) == ("rate_limited", 77)


@pytest.mark.parametrize("choose, words", [("read", "choose Read and write"), ("deny", "nothing changed")])
def test_read_only_and_a_no_are_not_a_connection(db, tmp_path, server, choose, words):
    done, _, _ = sign_in(db, tmp_path, server, choose=choose)
    assert not done.ok and words in done.message and not done.next
    assert kept(tmp_path) is None and db.clipto_signin()["api"] == ""


def test_a_callback_counts_once_and_only_from_their_server(db, tmp_path, server):
    _, q, pending = sign_in(db, tmp_path, server)
    again = cr.finish_sign_in(db, tmp_path, cr.Http(), pending, state=q["state"], code="x", now=server.clock())
    assert again.message == cr.EXPIRED
    state, _ = pending.start("content_rewards", "http://127.0.0.1:1/", now=server.clock(), extra={"client_id": "c"})
    asked = len(server.token_calls)
    done = cr.finish_sign_in(db, tmp_path, cr.Http(), pending, state=state, code="x", iss="https://else.example",
                             now=server.clock())
    assert not done.ok and len(server.token_calls) == asked


def test_signing_out_ends_it_there_too(db, tmp_path, server):
    sign_in(db, tmp_path, server)
    cr.sign_out(db, tmp_path, cr.Http())
    assert kept(tmp_path) is None and db.clipto_signin()["api"] == "" and server.ended


def test_a_real_address_can_only_be_replaced_by_one_on_this_pc(monkeypatch):
    for switch in (cr.ID_ENV, cr.MCP_ENV, cr.SITE_ENV):
        monkeypatch.setenv(switch, "https://else.example")
    assert (cr.id_url(), cr.mcp_url(), cr.site_url()) == (cr.ID_URL, cr.MCP_URL, cr.SITE_URL)


# ---- tokens --------------------------------------------------------------------------------------

def test_two_threads_use_one_refresh(db, tmp_path, server):
    from core.state import StateDB

    sign_in(db, tmp_path, server)
    server.expire_tokens()
    server.token_delay, later = 0.2, server.clock() + 3600
    said, failed = [], []

    def ask():
        d = StateDB(tmp_path / "state.db")
        try:
            said.append(cr.call(d, tmp_path, cr.Http(), "get_me", {}, now=later))
        except Exception as e:
            failed.append(repr(e))
        finally:
            d.close()

    threads = [threading.Thread(target=ask) for _ in range(6)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(20)
    assert not failed and len(said) == 6
    assert server.token_calls.count("refresh_token") == 1 and not server.ended


def test_the_new_refresh_token_is_kept_before_the_new_token_is_used(db, tmp_path, server):
    sign_in(db, tmp_path, server)
    before = kept(tmp_path)

    class Cut(cr.Http):
        def request(self, method, url, **kw):
            if url.endswith("/mcp"):
                raise SystemExit        # the engine is ended right here
            return super().request(method, url, **kw)

    with pytest.raises(SystemExit):
        cr.call(db, tmp_path, Cut(), "get_me", {}, now=server.clock() + 3600)
    assert kept(tmp_path)["refresh_token"] != before["refresh_token"]
    server.expire_tokens()
    assert cr.call(db, tmp_path, cr.Http(), "get_me", {})["object"] == "me" and not server.ended


def test_a_refused_token_is_refreshed_once(db, tmp_path, server):
    sign_in(db, tmp_path, server)
    server.expire_tokens()                      # ours still looks good by its time
    assert cr.call(db, tmp_path, cr.Http(), "get_me", {})["object"] == "me"
    assert server.token_calls.count("refresh_token") == 1


def test_a_sign_in_that_ended_is_wiped_and_said_once(db, tmp_path, server):
    sign_in(db, tmp_path, server)
    server.end_connections()
    seen = []
    for _ in range(3):
        with pytest.raises(cr.ApiError) as said:
            cr.call(db, tmp_path, cr.Http(), "get_me", {})
        seen.append((said.value.code, said.value.just_now))
    assert seen == [("signed_out", True), ("signed_out", False), ("signed_out", False)]
    assert kept(tmp_path) is None and db.clipto_signin()["api"] == "ended"
    assert server.token_calls.count("refresh_token") == 1


def test_no_internet_is_not_a_sign_out(db, tmp_path, server):
    sign_in(db, tmp_path, server)

    class Offline:
        def request(self, *_a, **_k):
            raise OSError(f"could not send {kept(tmp_path)['refresh_token']}")

    with pytest.raises(cr.ApiError) as said:
        cr.call(db, tmp_path, Offline(), "get_me", {}, now=server.clock() + 3600)
    assert said.value.lost and kept(tmp_path) and db.clipto_signin()["api"] == "ok"
    assert kept(tmp_path)["refresh_token"] not in f"{said.value!r} {said.value.__cause__}"


# ---- the tools --------------------------------------------------------------------------------------

def test_only_the_five_tools_about_ones_own_posts():
    assert cr.TOOLS == {"get_me", "list_my_campaigns", "create_my_submission", "get_my_submission",
                        "list_my_submissions"}
    for tool in ("review_submission", "create_campaign", "list_my_payouts", "get_my_balance", "send_feedback"):
        with pytest.raises(ValueError):
            cr.call(None, None, None, tool, {})
        with pytest.raises(ValueError):
            cr._call(None, "token", tool, {})


def test_every_call_is_in_their_form(db, tmp_path, server):
    http = Asked()
    sign_in(db, tmp_path, server, http=http)
    _, address, kw = http.made[-1]
    assert address == cr.mcp_url()
    assert kw["headers"]["Mcp-Method"] == "tools/call" and kw["headers"]["Mcp-Name"] == "get_me"
    assert "Origin" not in kw["headers"] and kw["timeout"][1] == 60
    assert kw["json"]["params"]["_meta"]["io.modelcontextprotocol/protocolVersion"] == "2026-07-28"
    assert kw["json"]["params"]["arguments"] == {"intent": cr.INTENT}


def test_putting_a_post_in_and_no_amount_anywhere(db, tmp_path, server):
    sign_in(db, tmp_path, server)
    campaign = server.join("Example Clipping")
    first = cr.submit(db, tmp_path, cr.Http(), campaign=campaign["id"], url=URL, key="k-1")
    again = cr.submit(db, tmp_path, cr.Http(), campaign=campaign["id"], url=URL, key="k-1")
    assert first == again and server.in_it(URL) == 1 and first.status == "pending"
    assert "98.76" not in repr(first) and "4321" not in repr(first)
    server.review(URL, "rejected", "Wrong\n<b>sound</b>\x07 token=abcdefghijkl")
    got = cr.get(db, tmp_path, cr.Http(), first.id)
    assert got.status == "rejected" and got.comment == "Wrong <b>sound</b> [redacted]"


@pytest.mark.parametrize("answer, code, lost", [
    ("drop", "network", True), ("drop_after", "network", True), ("garbage", "bad_answer", True),
    (Refusal("timeout", 504), "timeout", True), (Refusal("service_unavailable", 503), "service_unavailable", True),
    (Refusal("internal_error", 500), "internal_error", True), (Refusal("brand_new", 500), "internal_error", True),
    (Refusal("unsupported_api_version", 400), "bad_answer", True),
    (Refusal("internal_error", 500, http=True), "internal_error", True),
    (Refusal("conflict", 409, "This post was already submitted."), "conflict", False),
    (Refusal("invalid_request", 400), "invalid_request", False),
    (Refusal("permission_denied", 403, http=True), "permission_denied", False),
])
def test_what_an_answer_means(db, tmp_path, server, answer, code, lost):
    sign_in(db, tmp_path, server)
    server.force(answer)
    with pytest.raises(cr.ApiError) as said:
        cr.call(db, tmp_path, cr.Http(), "get_me", {})
    assert (said.value.code, said.value.lost) == (code, lost)


@pytest.mark.parametrize("answer, wait", [
    (Refusal("rate_limited", 429, "Too many submissions. Try again in 42 seconds."), 42),
    (Refusal("rate_limited", 429, "Wait 2 minutes."), 120), (Refusal("rate_limited", 429, "Slow down."), 0),
    (Refusal("rate_limited", 429, http=True, after=9), 9)])
def test_how_long_a_refusal_asks_to_wait(db, tmp_path, server, answer, wait):
    sign_in(db, tmp_path, server)
    server.force(answer)
    with pytest.raises(cr.ApiError) as said:
        cr.call(db, tmp_path, cr.Http(), "get_me", {})
    assert (said.value.code, said.value.retry_after) == ("rate_limited", wait)


def test_a_campaign_is_found_by_its_name_and_the_second_it_was_made(db, tmp_path, server):
    sign_in(db, tmp_path, server)
    server.page_limit = 2
    right = server.join("Example  Creator Clipping", created="2026-12-06T02:03:30Z")
    server.join("Example Creator Clipping", created="2026-11-06T02:03:30Z")        # last month's round
    for n in range(5):
        server.join(f"Someone {n}")

    def find(name="Example Creator Clipping", created="2026-12-06T02:03:30.250Z"):
        return cr.find_campaign(db, tmp_path, cr.Http(), name=name, created=created)

    assert find() == right["id"]
    assert find(created="2026-12-07T00:00:00Z") == "" and find(name="Else") == "" and find(created="") == ""
    server.closed.add(right["id"])
    assert find() == ""


@pytest.mark.parametrize("a, b, same", [
    ("https://www.youtube.com/shorts/abcdefghi01", "https://youtu.be/abcdefghi01?si=x", True),
    ("https://www.youtube.com/watch?v=abcdefghi01&t=3", "https://youtube.com/shorts/abcdefghi01", True),
    ("https://www.tiktok.com/@a/video/73?lang=en", "https://m.tiktok.com/@a/video/73", True),
    ("https://twitter.com/a/status/5", "https://x.com/a/status/5", True),
    ("https://www.instagram.com/reel/Ab_1/", "https://www.instagram.com/p/Ab_1", True),
    ("https://www.tiktok.com/@a/video/73", "https://www.tiktok.com/@a/video/74", False),
])
def test_one_post_written_two_ways(a, b, same):
    assert (cr.post_key(a) == cr.post_key(b)) is same and cr.post_key(a)


def test_looking_a_post_up_in_ones_own_list(db, tmp_path, server):
    sign_in(db, tmp_path, server)
    server.page_limit = 1
    campaign, now = server.join("Example Clipping")["id"], server.clock()
    for n in range(3):
        server._new(campaign, f"https://www.youtube.com/shorts/abcdefghi{n:02d}")

    def look(url, since=now):
        return cr.find_submission(db, tmp_path, cr.Http(), url, since=since)

    assert look("https://youtu.be/abcdefghi00").status == "pending"
    assert look("https://youtu.be/abcdefghi09") is None
    server._new(campaign, "https://vm.tiktok.com/ZMabc/")       # it could be any TikTok post
    with pytest.raises(cr.ApiError):
        look(URL)
    asked = server.called("list_my_submissions")
    assert look(URL, since=now + 3 * 86400) is None             # everything there is older than the post
    assert server.called("list_my_submissions") == asked + 1


def test_a_read_only_sign_in_is_told_apart(db, tmp_path, server):
    sign_in(db, tmp_path, server)
    campaign = server.join("Example Clipping")
    for a in server.access.values():
        a["scopes"] = READ
    with pytest.raises(cr.ApiError) as said:
        cr.submit(db, tmp_path, cr.Http(), campaign=campaign["id"], url=URL, key="k")
    assert said.value.code == "insufficient_scope"


def test_nothing_of_the_connection_can_reach_the_ai():
    """The two files that see a token import nothing that talks to a model,
    and nothing that does imports them."""
    def imports(path):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Import):
                yield from (a.name for a in node.names)
            elif isinstance(node, ast.ImportFrom):
                yield node.module or ""
                yield from (f"{node.module}.{a.name}" for a in node.names)

    for name in ("campaigns/content_rewards.py", "server/clipto_links.py"):
        assert not [m for m in imports(ROOT / name) if m.split(".")[0] in ("llm", "analysis", "creator")]
    for folder in ("llm", "analysis", "creator"):
        for path in (ROOT / folder).rglob("*.py"):
            assert not [m for m in imports(path) if "content_rewards" in m or "clipto" in m], path
