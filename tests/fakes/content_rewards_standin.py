"""A stand-in for Content Rewards' connection for apps, on 127.0.0.1.

Built from their public docs (the MCP page, the tool list, the error pages)
and what their two servers tell anybody: /.well-known/oauth-authorization-server
and /.well-known/oauth-protected-resource/mcp. One server plays both:

- signing in: register (no secret), authorize (a page with "Read and write"
  and "Read only"), token and revoke. An access token lasts `token_s`; every
  refresh gives a new refresh token, and using an old one ends the connection;
- /mcp: one JSON-RPC message per POST, protocol 2026-07-28 with its headers.
  Of their 44 tools it has the five Clips Kitty may call. Every call is kept
  in `calls`, so a test sees when another one is asked for.

Their rules, as far as the docs name them: the same key gives the same answer
and never puts a post in twice, a post is in one campaign once, a link more
than 30 minutes old is refused (`posted` says when one went up), a person has
at most `waiting_limit` clips waiting, and only accounts in `linked` count.

What is *not* known and only guessed here: the words of a refusal, what the
approval page looks like, and whether a campaign's `created_at` equals the
date on its page. Names are invented.

    python -m tests.fakes.content_rewards_standin --port 9510
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import html
import json
import re
import secrets
import socket
import threading
import time
import urllib.parse
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PROTOCOL = "2026-07-28"
READ = ["org:read", "campaigns:read", "submissions:read", "earnings:read"]
WRITE = ["campaigns:write", "submissions:review", "submissions:write", "my_submissions:write"]
_CROCKFORD = "0123456789abcdefghjkmnpqrstvwxyz"

_INTENT = {"type": "string"}
_CAMPAIGN = {"type": "string", "pattern": "^cmp_[0-7][0-9a-hjkmnp-tv-z]{25}$"}
_LIST = {"cursor": {"type": "string", "maxLength": 2048}, "limit": {"type": "integer", "minimum": 1, "maximum": 25},
         "intent": _INTENT}
#: What each tool takes, as their tool list has it (names, limits, required).
TOOLS = {
    "get_me": ({"intent": _INTENT}, ["intent"]),
    "list_my_campaigns": ({**_LIST, "status": {"type": "array"}}, ["intent"]),
    "create_my_submission": ({"campaign": _CAMPAIGN, "url": {"type": "string", "minLength": 1, "maxLength": 1024},
                              "idempotency_key": {"type": "string", "pattern": "^[A-Za-z0-9._:-]{1,255}$"},
                              "intent": _INTENT}, ["campaign", "url", "idempotency_key", "intent"]),
    "get_my_submission": ({"id": {"type": "string", "pattern": "^sub_[0-7][0-9a-hjkmnp-tv-z]{25}$"}, "intent": _INTENT},
                          ["id", "intent"]),
    "list_my_submissions": ({**_LIST, "campaign": _CAMPAIGN, "status": {"type": "array"}}, ["intent"]),
}


def object_id(kind: str, name: str) -> str:
    """An id in their form, the same for the same name."""
    digest = hashlib.sha256(name.encode()).digest()
    return f"{kind}_" + _CROCKFORD[digest[0] % 8] + "".join(_CROCKFORD[b % 32] for b in digest[1:26])


class Refusal(Exception):
    def __init__(self, code: str, status: int, detail: str = "", **more):
        super().__init__(code)
        self.code, self.status, self.detail, self.more = code, status, detail, more


class ContentRewards:
    def __init__(self, port: int = 0, *, sites=None):
        """`sites`: a CampaignSites whose campaigns, joins and links this
        shares, so a link goes in once whichever way it comes."""
        self.lock = threading.RLock()
        self.clock = time.time
        self.sites = sites
        self.person = ""                        # what a person who isn't there chooses: write, read or deny
        self.clients: dict[str, dict] = {}
        self.codes: dict[str, dict] = {}
        self.access: dict[str, dict] = {}       # token -> {connection, until, scopes}
        self.refresh: dict[str, dict] = {}      # token -> {connection, scopes, used}
        self.ended: set[str] = set()            # connections that are over
        self.token_s = 600
        self.campaigns: list[dict] = []
        self.closed: set[str] = set()           # joined, but not open to the API
        self.submissions: list[dict] = []
        self.keys: dict[str, tuple[dict, object]] = {}
        self.posted: dict[str, float] = {}      # link -> when it went up, where a test says so
        self.linked = {"tiktok", "youtube", "instagram", "x", "facebook"}
        self.waiting_limit = 100
        self.page_limit = 25
        self.calls: list[tuple[str, dict]] = []             # every tools/call that got through the door
        self.log: list[tuple[str, str]] = []                # every request
        self.forced: list = []                  # what the next calls answer, oldest first (force)
        self.token_calls: list[str] = []        # grant types asked for
        self.token_delay = 0.0
        self._server = _Server(("127.0.0.1", port), _Handler)
        self._server.cr = self
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"

    def start(self) -> ContentRewards:
        threading.Thread(target=self._server.serve_forever, args=(0.02,), daemon=True).start()
        return self

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    def __enter__(self) -> ContentRewards:
        return self.start()

    def __exit__(self, *_exc) -> None:
        self.stop()

    def env(self) -> dict[str, str]:
        return {"CLIPS_KITTY_TEST_CR_ID_URL": self.url, "CLIPS_KITTY_TEST_CR_MCP_URL": self.url + "/mcp"}

    # ---- what a test sets up ----------------------------------------------------------------------------

    def join(self, name: str, *, created: str = "2026-12-06T02:03:30Z", status: str = "active", uuid: str = "",
             open_to_api: bool = True) -> dict:
        """A campaign the person joined."""
        c = {"id": object_id("cmp", uuid or name + created), "name": name, "created_at": created, "status": status,
             "uuid": uuid}
        with self.lock:
            self.campaigns.insert(0, c)
            if not open_to_api:
                self.closed.add(c["id"])
        return c

    def force(self, *answers) -> None:
        """What the next tools/calls answer: a Refusal, "drop" (the connection
        ends before anything is done), "drop_after" (it is done, the answer is
        lost), "refuse_after" (done, then a timeout is said), "garbage", or
        None for an ordinary answer."""
        with self.lock:
            self.forced += answers

    def in_it(self, url: str) -> int:
        with self.lock:
            return sum(s["post"]["url"] == url for s in self.submissions)

    def called(self, tool: str) -> int:
        with self.lock:
            return sum(name == tool for name, _args in self.calls)

    def review(self, url: str, status: str, comment: str | None = None) -> None:
        with self.lock:
            for s in self.submissions:
                if s["post"]["url"] == url:
                    s.update(status=status, review_comment=comment)

    def expire_tokens(self) -> None:
        with self.lock:
            for a in self.access.values():
                a["until"] = 0

    def end_connections(self) -> None:
        with self.lock:
            self.ended |= {r["connection"] for r in self.refresh.values()}

    def approve(self, address: str, *, choose: str = "write") -> str:
        """What the person does on the page: the address the browser goes to
        next. `choose`: write, read or deny."""
        url = urllib.parse.urlsplit(address)
        return self._authorize(dict(urllib.parse.parse_qsl(url.query)), choose)

    # ---- signing in -------------------------------------------------------------------------------------------

    def _register(self, body: dict) -> tuple[int, dict]:
        redirects = body.get("redirect_uris")
        if not isinstance(redirects, list) or not 1 <= len(redirects) <= 5 or not all(
                re.match(r"^(https://|http://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?/)", str(r)) for r in redirects):
            return 400, {"error": "invalid_redirect_uri"}
        if {"client_secret", "jwks", "jwks_uri"} & set(body) or body.get("token_endpoint_auth_method", "none") != "none" \
                or set(body.get("grant_types", [])) - {"authorization_code", "refresh_token"} \
                or set(body.get("response_types", [])) - {"code"}:
            return 400, {"error": "invalid_client_metadata"}
        client_id = "client_" + secrets.token_hex(8)
        self.clients[client_id] = {"redirects": redirects}
        return 201, {"client_id": client_id, "redirect_uris": redirects, "token_endpoint_auth_method": "none"}

    def _check_authorize(self, q: dict) -> None:
        client = self.clients.get(q.get("client_id", ""))
        if client is None or q.get("redirect_uri") not in client["redirects"]:
            raise Refusal("invalid_client", 400)
        if q.get("response_type") != "code" or q.get("code_challenge_method") != "S256" or not q.get("code_challenge") \
                or q.get("resource") != self.url + "/mcp":
            raise Refusal("invalid_request", 400)

    def _authorize(self, q: dict, choose: str) -> str:
        with self.lock:
            self._check_authorize(q)
            back = {"state": q.get("state", ""), "iss": self.url}
            if choose == "deny":
                back["error"] = "access_denied"
            else:
                asked = q.get("scope", "").split() if "scope" in q else READ + WRITE
                partly = "scope" in q and not set(READ) <= set(asked)       # then no write is offered
                code = secrets.token_urlsafe(24)
                self.codes[code] = {**q, "until": self.clock() + 60,
                                    "scopes": READ if choose == "read" or partly else READ + WRITE}
                back["code"] = code
            return q["redirect_uri"] + "?" + urllib.parse.urlencode(back)

    def _token(self, form: dict) -> tuple[int, dict]:
        with self.lock:
            grant = form.get("grant_type", "")
            self.token_calls.append(grant)
            no = lambda why: (400, {"error": "invalid_grant", "error_description": why})    # noqa: E731
            if form.get("client_id") not in self.clients:
                return 401, {"error": "invalid_client"}
            if grant == "authorization_code":
                code = self.codes.pop(form.get("code", ""), None)
                if code is None or code["until"] < self.clock():
                    return no("The authorization code expired or is unknown.")
                digest = base64.urlsafe_b64encode(hashlib.sha256(form.get("code_verifier", "").encode()).digest())
                if digest.rstrip(b"=").decode() != code["code_challenge"]:
                    return no("The code_verifier doesn't match the code_challenge sent with the sign-in.")
                if form.get("redirect_uri") != code["redirect_uri"] or form["client_id"] != code["client_id"]:
                    return no("redirect_uri must be exactly the callback URL sent with the sign-in.")
                return 200, self._give(secrets.token_hex(6), code["scopes"])
            if grant == "refresh_token":
                kept = self.refresh.get(form.get("refresh_token", ""))
                if kept is None or kept["connection"] in self.ended:
                    return no("This sign-in ended or was revoked. Ask the person to connect again.")
                if kept["used"]:
                    self.ended.add(kept["connection"])
                    return no("This refresh token was already used, so the sign-in was revoked.")
                kept["used"] = True
                return 200, self._give(kept["connection"], kept["scopes"])
            return 400, {"error": "unsupported_grant_type"}

    def _give(self, connection: str, scopes: list[str]) -> dict:
        # The shape of theirs: three parts with dots, long.
        access = ".".join(secrets.token_urlsafe(n) for n in (30, 60, 43))
        refresh = "crr_" + secrets.token_urlsafe(40)
        self.access[access] = {"connection": connection, "until": self.clock() + self.token_s, "scopes": scopes}
        self.refresh[refresh] = {"connection": connection, "scopes": scopes, "used": False}
        return {"access_token": access, "refresh_token": refresh, "token_type": "Bearer", "expires_in": self.token_s,
                "scope": " ".join(scopes)}

    # ---- the tools --------------------------------------------------------------------------------------------

    def _joined(self) -> list[dict]:
        ours = list(self.campaigns)
        if self.sites is not None:
            for uuid in self.sites.joined:
                c = self.sites.campaigns[uuid]
                ours.append({"id": object_id("cmp", uuid), "name": c["name"], "uuid": uuid, "status": c["status"],
                             "created_at": "2026-12-06T02:03:30Z"})
        return [c for c in ours if c["id"] not in self.closed]

    def _from_the_form(self) -> None:
        """What went in on the site itself is in the person's list too."""
        for uuid, url in self.sites.submissions if self.sites is not None else ():
            if not any(s["post"]["url"] == url for s in self.submissions):
                self.submissions.append(self._made(object_id("cmp", uuid), url))

    def _tool(self, name: str, args: dict, scopes: list[str]) -> dict:
        properties, required = TOOLS[name]
        wrong = [k for k in args if k not in properties] + [k for k in required if not args.get(k)]
        wrong += [k for k, v in args.items() if k in properties and (
            (properties[k].get("pattern") and not re.search(properties[k]["pattern"], str(v)))
            or (properties[k]["type"] == "string" and not isinstance(v, str))
            or (properties[k]["type"] == "integer" and not 1 <= int(v) <= 25))]
        if wrong:
            raise Refusal("invalid_request", 400, "Invalid request",
                          errors=[{"code": "invalid", "detail": f"{k} isn't allowed.", "pointer": f"/{k}"} for k in wrong])
        if name == "get_me":
            return {"object": "me", "livemode": True, "id": object_id("cr", "me"), "organizations": [],
                    "brand_accounts": [], "truncated": False}
        if name == "list_my_campaigns":
            return self._page([self._campaign_view(c) for c in self._joined()], args)
        if name == "list_my_submissions":
            self._from_the_form()
            return self._page([s for s in reversed(self.submissions)
                               if args.get("campaign") in (None, s["campaign"])], args)
        if name == "get_my_submission":
            found = next((s for s in self.submissions if s["id"] == args["id"]), None)
            if found is None:
                raise Refusal("resource_missing", 404, "Resource missing")
            return found
        if "my_submissions:write" not in scopes:
            raise Refusal("insufficient_scope", 403, "This sign-in lacks the my_submissions:write scope.", http=True)
        return self._create(args)

    def _create(self, args: dict) -> dict:
        key = args["idempotency_key"]
        asked = {k: args[k] for k in ("campaign", "url")}
        if key in self.keys:
            before, answer = self.keys[key]
            if before != asked:
                raise Refusal("conflict", 409, "This idempotency_key was used with other arguments.")
            if isinstance(answer, Refusal):
                raise answer
            return answer
        try:
            answer = self._new(**asked)
        except Refusal as e:
            answer = e
        self.keys[key] = (asked, answer)
        if isinstance(answer, Refusal):
            raise answer
        return answer

    def _new(self, campaign: str, url: str) -> dict:
        c = next((c for c in self._joined() if c["id"] == campaign), None)
        if c is None:
            raise Refusal("resource_missing", 404, "Resource missing")
        if c["status"] != "active":
            raise Refusal("permission_denied", 403, "This campaign isn't taking submissions.")
        platform = next((p for p in ("tiktok", "youtube", "instagram", "facebook") if p in url), "x")
        if platform not in self.linked:
            raise Refusal("invalid_request", 400, f"This post is from a {platform} account you haven't linked.")
        if any(s["post"]["url"] == url for s in self.submissions):
            raise Refusal("conflict", 409, "This post was already submitted.")
        if url in self.posted and self.clock() - self.posted[url] > 30 * 60:
            raise Refusal("invalid_request", 400, "Submit a post within 30 minutes of posting it.")
        if sum(s["status"] == "pending" for s in self.submissions) >= self.waiting_limit:
            raise Refusal("conflict", 409, "Too many of your submissions aren't approved yet.")
        if self.sites is not None and c["uuid"]:
            why = self.sites.submit(c["uuid"], url)
            if why:
                raise Refusal("conflict", 409, why)
        made = self._made(campaign, url)
        self.submissions.append(made)
        return made

    def _made(self, campaign: str, url: str) -> dict:
        platform = next((p for p in ("tiktok", "youtube", "instagram", "facebook") if p in url), "x")
        stamp = _stamp(self.clock())
        return {"object": "submission", "livemode": True, "id": object_id("sub", secrets.token_hex(8)),
                "created_at": stamp, "updated_at": stamp, "campaign": campaign, "status": "pending", "flagged": False,
                "deleted": False, "review_comment": None, "reviewed_at": None,
                "post": {"url": url, "platform": platform, "status": "active", "views": 4321, "likes": 12},
                "payout": {"creator_earnings": {"paid": {"amount": "0.00"}, "pending": {"amount": "98.76"}}}}

    @staticmethod
    def _campaign_view(c: dict) -> dict:
        return {"object": "campaign", "livemode": True, "id": c["id"], "name": c["name"], "created_at": c["created_at"],
                "status": c["status"], "access": "open", "visibility": "public", "type": "cpm", "description": "",
                "brand_account": None}

    def _page(self, rows: list[dict], args: dict) -> dict:
        size = min(int(args.get("limit") or 20), self.page_limit)
        start = int(args.get("cursor") or 0)
        more = start + size < len(rows)
        return {"object": "list", "data": rows[start:start + size], "has_more": more,
                "next_cursor": str(start + size) if more else None}


def _stamp(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _error(e: Refusal) -> dict:
    return {"cause": None, "code": e.code, "detail": e.detail or e.code, "errors": e.more.get("errors", []),
            "request_id": "req_01h455vb4pex5vsknk084sn02q", "status": e.status, "title": e.code.replace("_", " "),
            "type": f"https://docs.contentrewards.com/errors/{e.code}"}


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        pass


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def _send(self, status: int, payload=None, headers=(), kind: str = "application/json") -> None:
        data = b"" if payload is None else payload.encode() if isinstance(payload, str) else json.dumps(payload).encode()
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _read(self) -> bytes:
        return self.rfile.read(int(self.headers.get("Content-Length") or 0))

    def do_GET(self) -> None:
        cr, url = self.server.cr, urllib.parse.urlsplit(self.path)
        cr.log.append(("GET", url.path))
        if url.path == "/.well-known/oauth-authorization-server":
            return self._send(200, {
                "issuer": cr.url, "authorization_endpoint": cr.url + "/oauth2/authorize",
                "token_endpoint": cr.url + "/oauth2/token", "registration_endpoint": cr.url + "/oauth2/register",
                "revocation_endpoint": cr.url + "/oauth2/revoke", "code_challenge_methods_supported": ["S256"],
                "grant_types_supported": ["authorization_code", "refresh_token"], "response_types_supported": ["code"],
                "token_endpoint_auth_methods_supported": ["none"], "scopes_supported": READ + WRITE,
                "authorization_response_iss_parameter_supported": True})
        if url.path == "/.well-known/oauth-protected-resource/mcp":
            return self._send(200, {"authorization_servers": [cr.url], "resource": cr.url + "/mcp",
                                    "bearer_methods_supported": ["header"], "scopes_supported": READ + WRITE})
        if url.path == "/oauth2/authorize":
            q = dict(urllib.parse.parse_qsl(url.query))
            choose = q.pop("choose", "")
            try:
                cr._check_authorize(q)
                if choose:
                    return self._send(302, headers=[("Location", cr._authorize(q, choose))])
            except Refusal as e:
                return self._send(e.status, {"error": e.code})
            links = "".join(f'<p><a href="?{html.escape(url.query)}&amp;choose={value}">{word}</a></p>'
                            for value, word in (("write", "Read and write"), ("read", "Read only"), ("deny", "Cancel")))
            act = (f"<script>setTimeout(() => location.search += '&choose={cr.person}', 300)</script>" if cr.person else "")
            return self._send(200, f"<!doctype html><title>Connect Clips Kitty</title><h1>Connect Clips Kitty</h1>{links}{act}",
                              kind="text/html; charset=utf-8")
        if url.path == "/mcp":
            return self._send(405, _error(Refusal("method_not_allowed", 405)))
        return self._send(404, _error(Refusal("resource_missing", 404)))

    def do_POST(self) -> None:
        cr, path, raw = self.server.cr, urllib.parse.urlsplit(self.path).path, self._read()
        cr.log.append(("POST", path))
        if path == "/oauth2/register":
            with cr.lock:
                if cr.forced and isinstance(cr.forced[0], tuple):       # (status, headers) for a registration
                    status, headers = cr.forced.pop(0)
                    return self._send(status, {"error": "temporarily_unavailable"}, headers)
                return self._send(*cr._register(json.loads(raw)))
        if path in ("/oauth2/token", "/oauth2/revoke"):
            form = dict(urllib.parse.parse_qsl(raw.decode()))
            if path == "/oauth2/token":
                time.sleep(cr.token_delay)
                return self._send(*cr._token(form))
            with cr.lock:
                for store in (cr.refresh, cr.access):
                    if form.get("token") in store:
                        cr.ended.add(store[form["token"]]["connection"])
            return self._send(200, {})
        if path == "/mcp":
            return self._mcp(raw)
        return self._send(404, _error(Refusal("resource_missing", 404)))

    def _mcp(self, raw: bytes) -> None:
        cr = self.server.cr
        if self.headers.get("Origin"):
            return self._send(403, _error(Refusal("permission_denied", 403)))
        token = (self.headers.get("Authorization") or "").removeprefix("Bearer ")
        with cr.lock:
            known = cr.access.get(token)
            if known is None or known["until"] < cr.clock() or known["connection"] in cr.ended:
                return self._send(401, _error(Refusal("invalid_token", 401)), [("WWW-Authenticate", (
                    f'Bearer resource_metadata="{cr.url}/.well-known/oauth-protected-resource/mcp", '
                    'error="invalid_token"'))])
        body = json.loads(raw)
        params, asked = body.get("params") or {}, body.get("method")
        meta = params.get("_meta") or {}
        bad = lambda number: self._send(400, {"jsonrpc": "2.0", "id": body.get("id"),      # noqa: E731
                                              "error": {"code": number, "message": "Bad request"}})
        if meta.get("io.modelcontextprotocol/protocolVersion") != PROTOCOL or \
                "io.modelcontextprotocol/clientCapabilities" not in meta:
            return bad(-32602)
        if self.headers.get("Mcp-Method") != asked or \
                (asked == "tools/call" and self.headers.get("Mcp-Name") != params.get("name")):
            return bad(-32020)
        name, args = params.get("name"), params.get("arguments") or {}
        if asked != "tools/call" or name not in TOOLS:
            cr.calls.append((str(name or asked), args))
            return self._send(200, {"jsonrpc": "2.0", "id": body.get("id"),
                                    "error": {"code": -32602, "message": "Unknown tool."}})
        with cr.lock:
            cr.calls.append((name, args))
            order = cr.forced.pop(0) if cr.forced and not isinstance(cr.forced[0], tuple) else None
            if order == "drop":
                return self._drop()
            try:
                if isinstance(order, Refusal):
                    raise order
                answer = cr._tool(name, args, known["scopes"])
                if order == "refuse_after":
                    raise Refusal("timeout", 504, "Timeout")
            except Refusal as e:
                if e.more.get("http"):
                    return self._send(e.status, _error(e), [("Retry-After", str(e.more["after"]))] if "after" in e.more else ())
                result = {"isError": True, "content": [{"type": "text", "text": json.dumps(_error(e))}]}
            else:
                result = {"structuredContent": answer, "content": [{"type": "text", "text": json.dumps(answer)}]}
        if order == "drop_after":
            return self._drop()
        if order == "garbage":
            return self._send(200, "<html>Just a moment...</html>", kind="text/html")
        self._send(200, {"jsonrpc": "2.0", "id": body.get("id"), "result": result})

    def _drop(self) -> None:
        self.close_connection = True
        self.connection.shutdown(socket.SHUT_RDWR)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=9510)
    args = parser.parse_args()
    cr = ContentRewards(args.port).start()
    cr.join("Example Creator Clipping")
    print(f"Content Rewards' connection on {cr.url}", flush=True)
    threading.Event().wait()


if __name__ == "__main__":
    main()
