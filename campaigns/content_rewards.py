"""Content Rewards' connection for apps: signing in, the person's campaigns,
putting one of their own posts in, and what became of it (Clipto Mining).

Signing in is OAuth with PKCE and no secret, like campaigns/discord_oauth.py.
This install registers itself once with their sign-in server and keeps the id
it gets. The person then says "Read and write" on Content Rewards' own page.
That covers more than Clips Kitty ever uses, so the tools it may call are a
short list (TOOLS) and nothing else can be asked for here: only the person's
own account, own campaigns and own posts.

Tokens live in core/secrets. Their refresh token works once: every refresh
answers with a new one, which is kept before anything uses the new access
token, and only one thread refreshes at a time.

Nothing here puts a token, a code or an exception's text into an error, a log
line or a return value. What the site says is a stranger's text: it is cut
short, cleaned, and only ever shown. No amount is read from any answer.
"""

from __future__ import annotations

import json
import re
import secrets as random
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, quote, urlencode, urlsplit

from campaigns.discord_oauth import PendingSignIns
from campaigns.model import parse_utc
from core import secrets
from core.scrub import redact_secrets

ID_URL = "https://id.contentrewards.com"
MCP_URL = "https://mcp.contentrewards.com/mcp"
SITE_URL = "https://contentrewards.com"
#: Test switches, honoured only for an address on this computer.
ID_ENV, MCP_ENV, SITE_ENV = "CLIPS_KITTY_TEST_CR_ID_URL", "CLIPS_KITTY_TEST_CR_MCP_URL", "CLIPS_KITTY_TEST_CR_URL"

CALLBACK_PATH = "/clipto/callback"
#: Names in core/secrets, not secrets.
TOKENS_NAME = "content_rewards_oauth"
CLIENT_NAME = "content_rewards_client"
WRITE_SCOPE = "my_submissions:write"

PROTOCOL = "2026-07-28"
#: The only tools Clips Kitty calls. All of them are about the person's own
#: account; none changes a campaign, a review or anybody else's post.
TOOLS = frozenset({"get_me", "list_my_campaigns", "create_my_submission", "get_my_submission", "list_my_submissions"})
#: Every call has to say why it is made. The same words each time.
INTENT = "Clips Kitty puts the person's own published clips into a campaign they joined and shows them how the review went."

#: (connect, read) seconds.
TOKEN_TIMEOUT = (5, 15)
CALL_TIMEOUT = (5, 60)
REFRESH_WITHIN_SECONDS = 60
PAGE = 25
PAGES = 8

#: Codes of ApiError beside the site's own ones.
NO_ANSWER = ("network", "timeout", "service_unavailable", "internal_error", "bad_answer")


class ApiError(Exception):
    """A call that didn't work. `code` is the site's own (invalid_request,
    conflict, permission_denied, resource_missing, rate_limited,
    insufficient_scope, ...) or one of NO_ANSWER, `signed_out` or `refused`.
    `detail` is what the site said, cleaned; `retry_after` in seconds, 0 when
    it named none."""

    #: With signed_out: this call is the one that found out.
    just_now = False

    def __init__(self, code: str, detail: str = "", retry_after: float = 0.0):
        super().__init__(code)
        self.code, self.detail, self.retry_after = code, detail, float(retry_after)

    @property
    def lost(self) -> bool:
        """Nobody knows whether it was done: ask again, with the same key."""
        return self.code in NO_ANSWER


@dataclass(frozen=True)
class Submission:
    """One of the person's submissions, without a single number in it."""
    id: str
    url: str
    status: str         # pending | approved | rejected
    comment: str
    created: float


# ---- addresses and requests ---------------------------------------------------------------

def _address(switch: str, real: str) -> str:
    from server.woopsocial_service import loopback_override

    return loopback_override(switch) or real


def id_url() -> str:
    return _address(ID_ENV, ID_URL)


def mcp_url() -> str:
    return _address(MCP_ENV, MCP_URL)


def site_url() -> str:
    """Where our callback page sends the person next, to sign in there too."""
    return _address(SITE_ENV, SITE_URL)


class Http:
    """requests with a plain name. Never follows a redirect: every address
    here answers for itself."""

    def request(self, method: str, url: str, **kw):
        import requests

        headers = {"User-Agent": "ClipsKitty", **(kw.pop("headers", None) or {})}
        return requests.request(method, url, headers=headers, allow_redirects=False, **kw)


def plain(text, limit: int = 200) -> str:
    """A stranger's text on one line: no control characters, nothing that
    looks like a key, not too long."""
    line = " ".join("".join(c if c.isprintable() else " " for c in str(text or "")).split())
    line = redact_secrets(line)
    return line if len(line) <= limit else line[:limit - 3].rstrip() + "..."


def _json(response) -> dict:
    try:
        got = response.json()
    except Exception:
        return {}
    return got if isinstance(got, dict) else {}


def _seconds(value) -> float:
    try:
        return max(0.0, min(3600.0, float(str(value).strip())))
    except ValueError:
        return 0.0


def _retry_after(response) -> float:
    return _seconds((getattr(response, "headers", None) or {}).get("Retry-After") or "")


# ---- signing in ---------------------------------------------------------------------------

def redirect_uri(port: int) -> str:
    return f"http://127.0.0.1:{int(port)}{CALLBACK_PATH}"


def register(data_dir, http, port: int) -> str:
    """This install's id at their sign-in server, asked for once. Another
    port is another address to come back to, so it registers again."""
    redirect = redirect_uri(port)
    kept = secrets.load(Path(data_dir), CLIENT_NAME) or {}
    if kept.get("client_id") and kept.get("redirect") == redirect and kept.get("issuer") == id_url():
        return str(kept["client_id"])
    try:
        response = http.request("POST", id_url() + "/oauth2/register", timeout=TOKEN_TIMEOUT, json={
            "client_name": "Clips Kitty", "redirect_uris": [redirect], "response_types": ["code"],
            "grant_types": ["authorization_code", "refresh_token"], "token_endpoint_auth_method": "none"})
    except Exception:
        raise ApiError("network") from None
    if response.status_code == 429:
        raise ApiError("rate_limited", retry_after=_retry_after(response) or 60)
    client_id = str(_json(response).get("client_id") or "")
    if response.status_code >= 300 or not client_id:
        raise ApiError("service_unavailable" if response.status_code >= 500 else "refused",
                       retry_after=_retry_after(response))
    secrets.save(Path(data_dir), CLIENT_NAME, {"client_id": client_id, "redirect": redirect, "issuer": id_url()})
    return client_id


def start_sign_in(data_dir, http, pending: PendingSignIns, *, port: int, now: float) -> str:
    """The page to open in the browser Clipto Mining uses. No `scope` in it:
    then they offer "Read and write" as well as "Read only"."""
    client_id = register(data_dir, http, port)
    redirect = redirect_uri(port)
    state, challenge = pending.start("content_rewards", redirect, now=now, extra={"client_id": client_id})
    return id_url() + "/oauth2/authorize?" + urlencode({
        "response_type": "code", "client_id": client_id, "redirect_uri": redirect, "state": state,
        "code_challenge": challenge, "code_challenge_method": "S256", "resource": mcp_url(),
    }, quote_via=quote)


@dataclass(frozen=True)
class SignIn:
    """How a sign-in ended. `next`: where the callback page sends the same
    window, so the person sees whether the site knows them too ('' = stay)."""
    ok: bool
    message: str
    next: str = ""


EXPIRED = "This sign-in has expired or was already used. Start it again from Clips Kitty."
NOT_FINISHED = "Content Rewards didn't finish signing you in. Start it again from Clips Kitty."
READ_ONLY = "Clips Kitty can only read with this sign-in. Start it again and choose Read and write."


def finish_sign_in(db, data_dir, http, pending: PendingSignIns, *, state: str, code: str = "",
                   error: str = "", iss: str = "", now: float) -> SignIn:
    """Where the browser comes back. Each state is good once."""
    entry = pending.take(state, now=now)
    if entry is None:
        return SignIn(False, EXPIRED)
    if error == "access_denied":
        return SignIn(False, "You didn't let Clips Kitty connect, so nothing changed. It needs Read and write to put your links in.")
    if error or not code or (iss and iss.rstrip("/") != id_url()):
        return SignIn(False, NOT_FINISHED)
    try:
        tokens = _token_call(http, {"grant_type": "authorization_code", "code": code, "resource": mcp_url(),
                                    "redirect_uri": entry.redirect, "client_id": entry.extra["client_id"],
                                    "code_verifier": entry.verifier})
    except ApiError as e:
        if e.lost:
            return SignIn(False, "Couldn't reach Content Rewards. Check your internet connection and try again.")
        return SignIn(False, NOT_FINISHED)
    if tokens.get("scope") and WRITE_SCOPE not in str(tokens["scope"]).split():
        _revoke(http, entry.extra["client_id"], str(tokens.get("refresh_token") or tokens["access_token"]))
        return SignIn(False, READ_ONLY)
    with _TOKENS_LOCK:
        _save_tokens(data_dir, tokens, client_id=entry.extra["client_id"], now=now)
    try:
        _call(http, tokens["access_token"], "get_me", {})
    except ApiError as e:
        if not e.lost and e.code != "rate_limited":
            sign_out(db, data_dir, http)
            return SignIn(False, NOT_FINISHED)
    db.set_clipto_signin("api", "ok")
    return SignIn(True, "Clips Kitty is connected to Content Rewards.", next=site_url())


#: One refresh at a time. A refresh token used twice ends the connection.
_TOKENS_LOCK = threading.Lock()


def _token_call(http, form: dict) -> dict:
    """Their token endpoint. The form holds a code or a token, so nothing of
    the request or of an exception goes on."""
    try:
        response = http.request("POST", id_url() + "/oauth2/token", data=form, timeout=TOKEN_TIMEOUT,
                                headers={"Content-Type": "application/x-www-form-urlencoded",
                                         "Accept": "application/json"})
    except Exception:
        raise ApiError("network") from None
    got = _json(response)
    if response.status_code == 429:
        raise ApiError("rate_limited", retry_after=_retry_after(response) or 60)
    if response.status_code >= 500 or (response.status_code < 300 and not got.get("access_token")):
        raise ApiError("bad_answer")
    if response.status_code >= 300:
        # invalid_grant, invalid_client: this sign-in is over. Anything else
        # isn't theirs (a proxy's page, say) and proves nothing.
        raise ApiError("signed_out" if str(got.get("error") or "").startswith("invalid_") else "bad_answer")
    return got


def _save_tokens(data_dir, tokens: dict, *, client_id: str, now: float) -> dict:
    kept = {"access_token": str(tokens["access_token"]), "refresh_token": str(tokens.get("refresh_token") or ""),
            "expires_at": float(now) + float(tokens.get("expires_in") or 600), "client_id": client_id}
    secrets.save(Path(data_dir), TOKENS_NAME, kept)
    return kept


def _load_tokens(data_dir) -> dict:
    kept = secrets.load(Path(data_dir), TOKENS_NAME) or {}
    return kept if kept.get("access_token") and kept.get("client_id") else {}


def _access_token(db, data_dir, http, *, now: float, refused: str = "") -> str:
    """A token that works now. `refused` is one the server just turned down,
    so it is replaced whatever its time says. Raises signed_out when the
    connection is over; then the person has to sign in again."""
    def usable(kept: dict) -> bool:
        return bool(kept) and kept["access_token"] != refused and \
            float(kept.get("expires_at") or 0) - float(now) >= REFRESH_WITHIN_SECONDS

    kept = _load_tokens(data_dir)
    if usable(kept):
        return kept["access_token"]
    with _TOKENS_LOCK:
        kept = _load_tokens(data_dir)       # another thread may have done it while this one waited
        if usable(kept):
            return kept["access_token"]
        if not kept.get("refresh_token"):
            raise _ended(db, data_dir)
        form = {"grant_type": "refresh_token", "refresh_token": kept["refresh_token"],
                "client_id": kept["client_id"], "resource": mcp_url()}
        try:
            try:
                fresh = _token_call(http, form)
            except ApiError as e:
                if e.code != "network":
                    raise
                # They take the same one again for a few seconds, and only then.
                fresh = _token_call(http, form)
        except ApiError as e:
            if e.code == "signed_out":
                raise _ended(db, data_dir) from None
            raise
        # Kept before it is used: the old one is worth nothing any more.
        return _save_tokens(data_dir, {"refresh_token": kept["refresh_token"], **fresh},
                            client_id=kept["client_id"], now=now)["access_token"]


def _ended(db, data_dir) -> ApiError:
    secrets.wipe(Path(data_dir), TOKENS_NAME)
    error = ApiError("signed_out")
    error.just_now = db.set_clipto_signin("api", "ended")
    return error


def _revoke(http, client_id: str, token: str) -> None:
    try:
        http.request("POST", id_url() + "/oauth2/revoke", data={"token": token, "client_id": client_id},
                     timeout=TOKEN_TIMEOUT)
    except Exception:
        print("  Content Rewards couldn't be told that Clips Kitty signed out.")


def look(db, data_dir, http, *, now: float) -> None:
    """Whether the connection still holds, asked while the person is there to
    sign in again. When it is over, set_clipto_signin has it afterwards."""
    try:
        call(db, data_dir, http, "get_me", {}, now=now)
    except ApiError:
        pass        # over and written down, or it can't be told now


def sign_out(db, data_dir, http) -> None:
    """Forget the connection here, whatever their server says to it."""
    with _TOKENS_LOCK:
        kept = _load_tokens(data_dir)
        if kept:
            _revoke(http, kept["client_id"], kept.get("refresh_token") or kept["access_token"])
        secrets.wipe(Path(data_dir), TOKENS_NAME)
        db.set_clipto_signin("api", "")


# ---- calling a tool -----------------------------------------------------------------------

def _named_seconds(detail: str) -> float:
    """ "Try again in 40 seconds": how long a refusal asks to wait."""
    found = re.search(r"(\d+)\s*(seconds?|secs?|s|minutes?|mins?)\b", detail, re.IGNORECASE)
    if not found:
        return 0.0
    return _seconds(int(found.group(1)) * (60 if found.group(2).lower().startswith("m") else 1))


def _refusal(error: dict, status: int, retry_after: float = 0.0) -> ApiError:
    code = str(error.get("code") or "")
    detail = plain(error.get("detail") or error.get("title"))
    more = [plain(e.get("detail")) for e in error.get("errors") or [] if isinstance(e, dict) and e.get("detail")]
    if more:
        detail = plain(" ".join([detail, *more]))
    if code in ("unsupported_api_version", "method_not_allowed", "not_acceptable", "unsupported_media_type"):
        code = "bad_answer"     # about how Clips Kitty asks, not about the post
    elif not re.fullmatch(r"[a-z_]{3,40}", code):
        code = "internal_error" if status >= 500 or not status else "bad_answer"
    elif status >= 500 and code not in NO_ANSWER:
        code = "internal_error"
    return ApiError(code, detail, retry_after or (_named_seconds(detail) if code == "rate_limited" else 0))


def _call(http, token: str, tool: str, args: dict) -> dict:
    """One tool, one request. Raises ApiError; 401 is `invalid_token`."""
    if tool not in TOOLS:
        raise ValueError("Clips Kitty doesn't use that tool")
    body = {"jsonrpc": "2.0", "id": random.token_hex(4), "method": "tools/call", "params": {
        "name": tool, "arguments": {**args, "intent": INTENT},
        "_meta": {"io.modelcontextprotocol/protocolVersion": PROTOCOL,
                  "io.modelcontextprotocol/clientCapabilities": {}}}}
    try:
        response = http.request("POST", mcp_url(), json=body, timeout=CALL_TIMEOUT, headers={
            "Authorization": f"Bearer {token}", "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": PROTOCOL, "Mcp-Method": "tools/call", "Mcp-Name": tool})
    except Exception:
        raise ApiError("network") from None     # it may have arrived: `lost`
    status, got = int(response.status_code), _json(response)
    if status == 401:
        raise ApiError("invalid_token")
    if status == 429:
        raise ApiError("rate_limited", plain(got.get("detail")), _retry_after(response))
    if status != 200:
        raise _refusal(got, status, _retry_after(response))
    result = got.get("result")
    if not isinstance(result, dict):
        raise ApiError("bad_answer")
    if result.get("isError"):
        try:
            error = json.loads(result["content"][0]["text"])
        except (KeyError, IndexError, TypeError, ValueError):
            error = {}
        error = error if isinstance(error, dict) else {}
        raise _refusal(error, int(error.get("status") or 0))
    answer = result.get("structuredContent")
    if not isinstance(answer, dict):
        raise ApiError("bad_answer")
    return answer


def call(db, data_dir, http, tool: str, args: dict, *, now: float | None = None) -> dict:
    """A tool's answer, as the person who signed in. A token turned down is
    refreshed once; turned down again, the sign-in is over."""
    if tool not in TOOLS:
        raise ValueError("Clips Kitty doesn't use that tool")
    clock = time.time() if now is None else float(now)
    token = _access_token(db, data_dir, http, now=clock)
    try:
        return _call(http, token, tool, args)
    except ApiError as e:
        if e.code != "invalid_token":
            raise
    token = _access_token(db, data_dir, http, now=clock, refused=token)
    try:
        return _call(http, token, tool, args)
    except ApiError as e:
        if e.code != "invalid_token":
            raise
        with _TOKENS_LOCK:
            if _load_tokens(data_dir).get("access_token") not in ("", None, token):
                raise ApiError("bad_answer") from None      # the person signed in again meanwhile
            raise _ended(db, data_dir) from None


# ---- the five things Clips Kitty asks -------------------------------------------------------

def _submission(raw) -> Submission | None:
    if not isinstance(raw, dict) or not re.fullmatch(r"sub_[0-9a-z]{1,250}", str(raw.get("id") or "")):
        return None
    post = raw.get("post") if isinstance(raw.get("post"), dict) else {}
    made = parse_utc(raw.get("created_at"))
    status = str(raw.get("status") or "")
    return Submission(id=str(raw["id"]), url=str(post.get("url") or ""),
                      status=status if status in ("approved", "rejected") else "pending",
                      comment=plain(raw.get("review_comment")), created=made.timestamp() if made else 0.0)


def _pages(db, data_dir, http, tool: str, args: dict, *, now):
    """The rows of a list, newest first, and whether that was all of them."""
    cursor = ""
    for _ in range(PAGES):
        got = call(db, data_dir, http, tool, {"limit": PAGE, **args, **({"cursor": cursor} if cursor else {})}, now=now)
        yield [r for r in got.get("data") or [] if isinstance(r, dict)]
        cursor = str(got.get("next_cursor") or "")
        if not got.get("has_more") or not cursor:
            return
    raise ApiError("too_long")


def find_campaign(db, data_dir, http, *, name: str, created: str, now=None) -> str:
    """The connection's own id (cmp_...) for a campaign known from its page:
    the same name and the same second it was made, and only one such. '' when
    there is none, so its links go through the site's form."""
    made = parse_utc(created)
    if made is None:
        return ""
    wanted = " ".join(name.split()).casefold()
    found = set()
    try:
        for rows in _pages(db, data_dir, http, "list_my_campaigns", {}, now=now):
            for row in rows:
                at = parse_utc(row.get("created_at"))
                if at is not None and int(at.timestamp()) == int(made.timestamp()) \
                        and " ".join(str(row.get("name") or "").split()).casefold() == wanted \
                        and re.fullmatch(r"cmp_[0-9a-z]{1,250}", str(row.get("id") or "")):
                    found.add(str(row["id"]))
    except ApiError as e:
        if e.code != "too_long":
            raise
    return found.pop() if len(found) == 1 else ""


def submit(db, data_dir, http, *, campaign: str, url: str, key: str, now=None) -> Submission:
    """Put one of the person's own posts in. The same key never puts it in
    twice; after `lost` it is asked again with the same one."""
    got = _submission(call(db, data_dir, http, "create_my_submission",
                           {"campaign": campaign, "url": url, "idempotency_key": key}, now=now))
    if got is None:
        raise ApiError("bad_answer")
    return got


def get(db, data_dir, http, submission_id: str, *, now=None) -> Submission:
    got = _submission(call(db, data_dir, http, "get_my_submission", {"id": submission_id}, now=now))
    if got is None:
        raise ApiError("bad_answer")
    return got


def post_key(url: str) -> str:
    """What names a post in its link, whichever way the link is written:
    their list may hold another spelling of the same one."""
    try:
        parts = urlsplit(str(url or "").strip())
    except ValueError:
        return ""
    host = (parts.hostname or "").lower().removeprefix("www.").removeprefix("m.")
    path = parts.path.rstrip("/")
    if host in ("youtube.com", "youtu.be"):
        found = re.search(r"/(?:shorts/|live/)?([\w-]{11})$", path)
        video = (parse_qs(parts.query).get("v") or [""])[0] if path == "/watch" else found.group(1) if found else ""
        return f"youtube:{video}" if video else ""
    for name, hosts, pattern in (
            ("tiktok", ("tiktok.com",), r"/video/(\d+)$"), ("x", ("x.com", "twitter.com"), r"/status/(\d+)$"),
            ("instagram", ("instagram.com",), r"/(?:reel|reels|p|tv)/([\w-]+)$")):
        if host.endswith(tuple(f".{h}" for h in hosts)) or host in hosts:       # vm.tiktok.com names no post
            found = re.search(pattern, path)
            return f"{name}:{found.group(1)}" if found else ""
    return f"{host}{path}?{parts.query}" if host and path else ""


def find_submission(db, data_dir, http, url: str, *, since: float, now=None) -> Submission | None:
    """The person's submission of this post, or None when it certainly isn't
    in. `since` is when the post went out: what is older can't be it. Raises
    ApiError when it can't be told (`too_long`: their list goes on too far)."""
    wanted = post_key(url)
    if not wanted:
        raise ApiError("too_long")
    for rows in _pages(db, data_dir, http, "list_my_submissions", {}, now=now):
        listed = [s for s in map(_submission, rows) if s is not None]
        for one in listed:
            if post_key(one.url) == wanted:
                return one
        if len(listed) != len(rows) or any(not post_key(s.url) and s.created >= since - 600 for s in listed):
            raise ApiError("too_long")      # one from since then can't be read: it might be this one
        if listed and all(s.created and s.created < since - 86400 for s in listed):
            return None
    return None
