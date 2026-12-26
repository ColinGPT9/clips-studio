"""Stand-ins for the campaign sites on 127.0.0.1, for Clipto Mining.

Two sites and a stranger, each on its own port:

- `cr`: contentrewards.com as far as Clips Kitty uses it. The public lists
  (/sitemap-campaigns.xml, /c/discover/clipping.md, /reach), a campaign's
  small text page (/c/campaigns/<uuid>.md), its full page with the data in
  its scripts, signing in with a cookie, "Join Campaign" and "Submit clip";
- `reach`: reachclipping.com. /llms.txt and each campaign's page of rules;
- `other`: a site nobody may ever be sent to. Everything it is asked is kept.

Beside them stands `vyro` (vyro_standin.py), so no test can reach the real one.

A campaign is a dict from `campaign()`. Its `page` says how its page behaves:

    ""             an ordinary page
    changed        the button says something else and the data is gone
    dialog         Join opens a question instead of joining
    form_changed   Submit clip opens a form with a box nobody knows
    robot          a robot check instead of the page
    robot_on_join  a robot check comes up when Join is pressed
    gone           404
    unreachable    the connection drops
    slow           answers after `delay` seconds
    redirect       the site's own server sends the visitor to `other`
    wander         the page's script goes to `other` by itself
    popup          Join also opens `other` beside the page
    joining        the button says something else until the join counts, 3 seconds later
    reloads        the page loads itself again after a join

What the visitor did is counted on the server: `joins`, `submissions`,
`presses` (every click on any page), `typed` (every box typed into) and
`log` (every request). Creators, brands and pages are invented.

    python -m tests.fakes.campaign_sites_standin --port 9500
"""

from __future__ import annotations

import argparse
import html
import json
import sys
import threading
import time
import urllib.parse
import uuid as uuids
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from fakes.vyro_standin import VyroStandIn

ORGANIZATION = "11111111-2222-4333-8444-555555555555"
NAMES = {"tiktok": "TikTok", "instagram": "Instagram", "youtube": "YouTube", "x": "X"}


def make_id(name: str) -> str:
    """The same id for the same name in every run."""
    return str(uuids.uuid5(uuids.NAMESPACE_URL, f"clips-kitty-test/{name}")).replace("-5", "-4", 1)


def campaign(name: str, *, brand: str = "Reach", description: str = "", platforms=("youtube", "tiktok", "instagram"),
             rate_cents: int = 100, budget_cents: int = 500_000, kind: str = "cpm", status: str = "active",
             reason: str = "funded", application: bool = False, private: bool = False, draft: bool = False,
             end_date: str | None = None, hidden_rules=(), configuration: dict | None = None, lastmod: str | None = "",
             reach: dict | None = None, guidelines: str = "", page: str = "", delay: float = 5.0, uuid: str = "") -> dict:
    """One campaign. `lastmod` None leaves it out of the sitemap's dates;
    `hidden_rules` show only to people who joined; `reach` is its page on the
    Reach stand-in: {slug, powered_by, requirements: [...], links: [...]};
    `guidelines` is a long text that only the page's data has."""
    return {"uuid": uuid or make_id(name), "name": name, "brand": brand, "description": description,
            "platforms": list(platforms), "rate_cents": rate_cents, "budget_cents": budget_cents, "kind": kind,
            "status": status, "reason": reason, "application": application, "private": private, "draft": draft,
            "end_date": end_date, "hidden_rules": list(hidden_rules), "guidelines": guidelines, "configuration": configuration or {},
            "lastmod": "2026-12-20T10:00:00.000Z" if lastmod == "" else lastmod, "reach": reach, "page": page,
            "delay": delay}


def data_name(name: str) -> str:
    """In their data a text that starts with a dollar sign has it twice."""
    return "$" + name if name.startswith("$") else name


def in_script(text: str) -> str:
    """A text as a JSON string that can't end the script it stands in."""
    return json.dumps(text).replace("<", "\\u003c")


# Counts what a visitor does, for the tests: a click anywhere, typing anywhere.
WATCH = """<script>
const tell = (what, body) => navigator.sendBeacon('/_seen/' + what, JSON.stringify(body));
addEventListener('click', e => { const b = e.target.closest('button,a,input'); if (b) tell('press', {text: (b.innerText || b.type || '').trim(), page: location.pathname}) }, true);
addEventListener('input', e => tell('type', {box: e.target.type, value: e.target.value, page: location.pathname}), true);
</script>"""
ROBOT = ("<iframe src='/robot-check/frame' width=300 height=65></iframe>")


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        pass        # a visitor that left in the middle


class CampaignSites:
    def __init__(self, port: int = 0):
        """`port` 0 takes any free ports; else `port` and the four after it."""
        self.lock = threading.RLock()
        self.campaigns: dict[str, dict] = {}
        self.sessions: set[str] = set()
        self.joined: set[str] = set()
        self.joins: list[str] = []                 # every join that reached the server
        self.submissions: list[tuple[str, str]] = []
        self.refuse: str = ""                      # the reason every link gets, when set
        self.presses: list[dict] = []
        self.typed: list[dict] = []
        self.log: list[tuple[str, str, str]] = []  # (site, method, path)
        self.join_delay = 0.0
        self.agents: set[str] = set()              # the client names it was visited with
        self.down: dict[str, int] = {}             # a path and the status it answers with; 0 drops the connection
        # Their page shows "Sign in" and "Join Campaign" to everybody until its
        # scripts have run: how long that takes here, in ms.
        self.wakes_after = 400
        # A plain browser window has nobody in it: with this the start page goes
        # on to the sign-in, which fills itself in.
        self.person = False
        self._servers = {}
        for i, (name, handler) in enumerate((("cr", _Cr), ("reach", _Reach), ("other", _Other))):
            server = _Server(("127.0.0.1", port + i if port else 0), handler)
            server.sites, server.name = self, name
            self._servers[name] = server
        self.cr_url, self.reach_url, self.other_url = (
            f"http://127.0.0.1:{s.server_address[1]}" for s in self._servers.values())
        self.vyro = VyroStandIn(port + 3 if port else 0, self.other_url)

    def start(self) -> CampaignSites:
        for server in self._servers.values():
            threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        self.vyro.start()
        return self

    def stop(self) -> None:
        self.vyro.stop()
        for server in self._servers.values():
            server.shutdown()
            server.server_close()

    def __enter__(self) -> CampaignSites:
        return self.start()

    def __exit__(self, *_exc) -> None:
        self.stop()

    def env(self) -> dict[str, str]:
        """The test switches that point Clips Kitty at these sites."""
        return {"CLIPS_KITTY_TEST_CR_URL": self.cr_url, "CLIPS_KITTY_TEST_CR_ID_URL": self.cr_url,
                "CLIPS_KITTY_TEST_REACH_URL": self.reach_url, **self.vyro.env()}

    def add(self, *campaigns: dict) -> dict:
        with self.lock:
            for one in campaigns:
                self.campaigns[one["uuid"]] = one
        return campaigns[0]

    def asked(self, site: str) -> list[str]:
        with self.lock:
            return [path for name, _method, path in self.log if name == site]

    def submit(self, uuid: str, link: str) -> str:
        """A link put into a campaign: '' when it was taken, else why not. The
        Content Rewards connection's stand-in uses it too."""
        with self.lock:
            if self.refuse:
                return self.refuse
            if uuid not in self.joined:
                return "Join this campaign first."
            if any(link == other for _uuid, other in self.submissions):
                return "This post was already submitted."
            self.submissions.append((uuid, link))
            return ""

    # ---- what the pages are made of -------------------------------------------------------------

    def objects(self, c: dict) -> list[dict]:
        """The three objects a campaign's page carries about it."""
        pool = c["kind"] == "pool"
        base = {"banner": "https://example.invalid/banner.webp", "id": c["uuid"], "name": data_name(c["name"]),
                "description": c["description"], "organizationId": ORGANIZATION, "private": c["private"],
                "requiresApplication": c["application"], "status": c["status"],
                "launchDate": "2026-12-12T14:17:16.000Z", "updatedAt": "2026-12-20T10:00:00.000Z",
                "createdAt": "2026-12-06T02:03:30.000Z",
                "briefCounts": {"contentRules": len(c["hidden_rules"]), "creatorRequirements": 0, "references": 0},
                "metrics": {"budgetSpentCents": 0, "chartPoints": [{"bucket": "2026-12-20", "totalViews": 0}]}}
        card = {**base, "organizationName": c["brand"], "organizationProfileHandle": "reach",
                "organizationVerified": True, "platforms": c["platforms"], "payoutType": c["kind"],
                "budgetCents": c["budget_cents"],
                "payouts": [] if pool else [{"platform": p, "payoutType": "cpm", "rateCents": c["rate_cents"],
                                             "minPayoutCents": 1000, "maxPayoutCents": 50000} for p in c["platforms"]]}
        if c["end_date"]:
            card["endDate"] = c["end_date"]
        # The configuration as sent (its own requirement wins over `draft`).
        config = {**c["configuration"]}
        config["requirement"] = {"preApproval": c["draft"], **config.get("requirement", {})}
        if c["guidelines"]:
            config["content"] = {**config.get("content", {}), "guidelines": "$ad"}
        full = {**base, "configuration": config, "organization": {"name": c["brand"], "profileHandle": "reach"},
                "organizationPrivate": False, "showOnDiscover": True, "statusReason": c["reason"], "type": c["kind"]}
        # The third only points at what the first one has.
        points = {k: f"$55:props:state:queries:2:state:data:{k}" for k in ("platforms", "payouts", "metrics")}
        return [card, full, {**card, **points, "listedAt": "2026-12-12T14:17:16.000Z"}]

    def flight(self, c: dict) -> str:
        """The objects as their pages carry them: text in script pieces, cut
        in the middle, with another campaign's card beside them."""
        other = {"banner": "x", "id": make_id("somebody else"), "name": "Somebody else", "status": "active"}
        # A long text stands by itself, its size in bytes, and is pointed at.
        rules = c["guidelines"]
        text = '7:["$","div",null,{}]\n' + (f"ad:T{len(rules.encode()):x},{rules}" if rules else "") + "".join(f'a{i}:["$","$L1",null,{{"data":{json.dumps(o)}}}]\n'
                                                   for i, o in enumerate([*self.objects(c), other]))
        cut = len(text) // 3
        pieces = [text[:cut], text[cut:2 * cut], text[2 * cut:]]
        return "<script>(self.__next_f=self.__next_f||[]).push([0])</script>" + "".join(
            f"<script>self.__next_f.push([1,{in_script(p)}])</script>" for p in pieces)

    def page(self, c: dict, signed_in: bool) -> str:
        joined = signed_in and c["uuid"] in self.joined
        quote = html.escape
        rules = "".join(f"<li>{quote(r)}</li>" for r in c["hidden_rules"])
        word = "Enter now" if c["page"] == "changed" else "Join Campaign"
        about = "".join(f"<p>{quote(line)}</p>" for line in c["description"].split("\n") if line)
        # As sent, the page is the one every visitor gets; its script then
        # turns it into the signed-in one.
        return f"""{header(c)}<main id="main-content">
<p><button type="button" class="join" onclick="join()">{word}</button>
<button type="button" class="submit" hidden onclick="document.getElementById('form').hidden=false">Submit clip</button></p>
<h1>{quote(c["name"])}</h1><h2>{quote(c["brand"])}</h2>{about}
<p>{"Accepting clips" if c["status"] == "active" else "Paused"}</p>
<section id="brief" hidden><h2>Rules</h2><ul>{rules}</ul></section>
<section><h2>Join to unlock</h2><button type="button" class="join" onclick="join()">{word}</button></section>
<div id="extra"></div>
<div id="ask" role="dialog" hidden><h2>One more question</h2><button type="button" onclick="post('/api/join')">Agree and join</button></div>
<div id="form" role="dialog" hidden><h2>Submit clip</h2>
<label>{"Upload code" if c["page"] == "form_changed" else "Submit video link"} <input id="link" type="text"></label>
<label><input id="tick" type="checkbox"> I've read the requirements and accept that non-compliant submissions may be auto-rejected</label>
<p id="why" role="alert"></p><button type="button" onclick="submitClip()">Submit clip</button></div>
</main>{"" if c["page"] == "changed" else self.flight(c)}<script>
const $ = q => [...document.querySelectorAll(q)], kind = {json.dumps(c["page"])}, other = {json.dumps(self.other_url)};
const post = (to, body) => fetch(to, {{method: 'POST', body: JSON.stringify({{id: {json.dumps(c["uuid"])}, ...body}})}}).then(r => r.json());
function wake(joined) {{
  if ({json.dumps(signed_in)}) $('header .out').forEach(a => a.remove());
  if (joined) {{ $('.join').forEach(b => b.remove()); $('.submit').forEach(b => b.hidden = false); document.getElementById('brief').hidden = false }}
}}
function join() {{
  if (kind === 'dialog') return document.getElementById('ask').hidden = false;
  if (kind === 'robot_on_join') return document.getElementById('extra').innerHTML = {json.dumps(ROBOT)};
  if (kind === 'popup') window.open(other + '/popup');
  $('.join').forEach(b => {{ b.disabled = true; if (kind === 'joining') b.textContent = 'Joining…' }});
  post('/api/join').then(a => kind === 'reloads' ? location.reload() : wake(a.ok));
}}
function submitClip() {{
  if (!document.getElementById('tick').checked) return document.getElementById('why').textContent = 'Read the requirements first.';
  post('/api/submit', {{url: document.getElementById('link').value}}).then(a => {{
    document.getElementById('why').textContent = a.why;
    if (!a.why) document.getElementById('form').hidden = true;
  }});
}}
setTimeout(() => {{ wake({json.dumps(joined)}); if (kind === 'wander') location = other + '/wander' }}, {self.wakes_after});
</script>"""


def header(c: dict | None) -> str:
    where = f"/c/campaigns/{c['uuid']}" if c else "/c/discover"
    to = "/login?role=creator&amp;next=" + urllib.parse.quote(where, safe="")
    return (f'<!doctype html><meta charset="utf-8"><title>{html.escape(c["name"] if c else "Discover campaigns")}</title>'
            f'<style>[hidden]{{display:none}}</style>{WATCH}<header data-vital="navigation"><a href="/">Home</a> '
            f'<a class="out" href="{to}">Sign in</a> <a class="out" href="{to}&amp;intent=signup">Create Account</a></header>')


class _Site(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        pass

    @property
    def sites(self) -> CampaignSites:
        return self.server.sites

    def answer(self, body: str | bytes, kind: str = "text/html; charset=utf-8", status: int = 200, **headers) -> None:
        raw = body.encode("utf-8") if isinstance(body, str) else body
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(raw)))
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        self.handle_one("GET", None)

    def do_POST(self):
        self.handle_one("POST", self.rfile.read(int(self.headers.get("Content-Length") or 0)))

    def handle_one(self, method: str, body: bytes | None) -> None:
        if not self.path.startswith("/_seen/") and self.path != "/favicon.ico":
            with self.sites.lock:
                self.sites.log.append((self.server.name, method, self.path))
                self.sites.agents.add(self.headers.get("User-Agent") or "")
        if self.path in self.sites.down:
            status = self.sites.down[self.path]
            if not status:
                self.close_connection = True
                return self.connection.close()
            return self.answer("Not now.", status=status)
        try:
            self.serve(method, urllib.parse.urlsplit(self.path), body)
        except (ConnectionError, TimeoutError):
            self.close_connection = True        # the visitor left in the middle


class _Other(_Site):
    def serve(self, method, url, body):
        self.answer("<title>Another site</title><p>This is not the campaign site at all.</p>")


class _Cr(_Site):
    def signed_in(self) -> bool:
        cookies = dict(p.split("=", 1) for p in (self.headers.get("Cookie") or "").split("; ") if "=" in p)
        with self.sites.lock:
            return cookies.get("cr_session") in self.sites.sessions

    def serve(self, method, url, body):
        sites, path = self.sites, url.path
        if path.startswith("/_seen/"):
            with sites.lock:
                (sites.presses if path.endswith("press") else sites.typed).append(json.loads(body or b"{}"))
            return self.answer("")
        if path == "/login":
            return self.login(method, url, body)
        if path in ("/api/join", "/api/submit") and method == "POST":
            return self.act(path, json.loads(body or b"{}"))
        with sites.lock:
            campaigns = list(sites.campaigns.values())
        public = [c for c in campaigns if not c["private"]]
        if path == "/sitemap-campaigns.xml":
            rows = "".join(f"<url><loc>{sites.cr_url}/c/campaigns/{c['uuid']}</loc>"
                           + (f"<lastmod>{c['lastmod']}</lastmod>" if c["lastmod"] else "") + "</url>" for c in public)
            return self.answer('<?xml version="1.0" encoding="UTF-8"?><urlset '
                               f'xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{rows}</urlset>', "application/xml")
        if path == "/c/discover/clipping.md":
            rows = "\n".join(f"- [{markdown(c['name'])}](<{sites.cr_url}/c/campaigns/{c['uuid']}>)" for c in public if c["status"] == "active")
            return self.answer(f"# Clipping Campaigns\nURL: {sites.cr_url}/c/discover/clipping\n\n{rows}\n",
                               "text/markdown; charset=utf-8")
        if path == "/reach":
            return self.answer(self.organization([c for c in public if c["reach"] or c["brand"] == "Reach"]))
        if path in ("/", "/c/discover"):
            out = "" if self.signed_in() else "1"
            if out and sites.person and "headless" not in (self.headers.get("User-Agent") or "").lower():
                return self.answer("", status=302, Location="/login?person=1&next=/")
            return self.answer(header(None) + "<h1>Discover campaigns</h1><p>Find a campaign and start clipping.</p>"
                               f"<script>setTimeout(() => {{ if (!'{out}') document.querySelectorAll('.out')"
                               f".forEach(a => a.remove()) }}, {sites.wakes_after})</script>")
        if path.startswith("/robot-check"):
            return self.answer("<p>Confirm you are human <input type=checkbox></p>")
        if path.startswith("/c/campaigns/"):
            wanted = path.rsplit("/", 1)[1]
            c = sites.campaigns.get(wanted.removesuffix(".md"))
            if c is None or c["private"] or c["page"] == "gone":
                return self.answer("<title>404</title><h1>404</h1><p>We couldn't find that page.</p>", status=404)
            if wanted.endswith(".md"):
                return self.answer(self.text_page(c), "text/markdown; charset=utf-8")
            return self.campaign_page(c)
        return self.answer("<h1>404</h1><p>We couldn't find that page.</p>", status=404)

    def campaign_page(self, c: dict) -> None:
        kind = c["page"]
        if kind == "unreachable":
            self.close_connection = True
            return self.connection.close()
        if kind == "slow":
            time.sleep(c["delay"])
        if kind == "redirect":
            return self.answer("", status=302, Location=f"{self.sites.other_url}/redirected")
        if kind == "robot":
            return self.answer(f"<title>Just a moment...</title><h1>One more step</h1>{WATCH}{ROBOT}"
                               '<button type="button">Join Campaign</button>', status=403)
        return self.answer(self.sites.page(c, self.signed_in()))

    def login(self, method, url, body) -> None:
        """A person's sign-in. `?person=1` plays the person: the page fills
        itself in, since a plain browser window has nobody to do it."""
        query = dict(urllib.parse.parse_qsl(url.query))
        after = query.get("next") or "/c/discover"
        if method == "POST":
            session = uuids.uuid4().hex
            with self.sites.lock:
                self.sites.sessions.add(session)
            return self.answer("", status=303, Location=after if after.startswith("/") else "/c/discover",
                               Set_Cookie=f"cr_session={session}; Max-Age=7776000; Path=/; HttpOnly; SameSite=Lax")
        person = "<script>setTimeout(() => document.forms[0].submit(), 300)</script>" if query.get("person") else ""
        return self.answer(f"<title>Sign in</title>{WATCH}<h1>Sign in to go on with this site</h1><form method=post action="
                           f"'/login?next={urllib.parse.quote(after, safe='')}'><input name=email type=email> "
                           f"<input name=password type=password> <button>Sign in</button></form>{person}")

    def act(self, path: str, given: dict) -> None:
        sites, uuid = self.sites, given.get("id")
        if not self.signed_in() or uuid not in sites.campaigns:
            return self.answer('{"ok": false, "why": "Sign in first."}', "application/json", 401)
        if path == "/api/submit":
            why = sites.submit(uuid, str(given.get("url") or ""))
            return self.answer(json.dumps({"ok": not why, "why": why}), "application/json")
        if sites.campaigns[uuid]["page"] == "joining":
            time.sleep(3)
        with sites.lock:
            sites.joins.append(uuid)
            sites.joined.add(uuid)
        time.sleep(sites.join_delay)
        return self.answer('{"ok": true}', "application/json")

    def organization(self, campaigns: list[dict]) -> str:
        """/reach: a card for each campaign, which holds its description."""
        cards = [{"availableBudgetRaw": c["budget_cents"] / 100, "brand": c["brand"], "description": c["description"],
                  "id": c["uuid"], "organizationProfileHandle": "reach", "platforms": c["platforms"],
                  "requiresApplication": c["application"], "title": data_name(c["name"]), "type": c["kind"]}
                 for c in campaigns]
        rows = [{"id": c["uuid"], "name": data_name(c["name"]), "status": "Live" if c["status"] == "active" else "Paused"}
                for c in campaigns]
        text = f'5:["$","$L9",null,{{"campaigns":{json.dumps(cards)}}}]\n6:["$","$La",null,{{"rows":{json.dumps(rows)}}}]\n'
        return (header(None) + "<h1>Reach</h1><script>(self.__next_f=self.__next_f||[]).push([0])</script>"
                f"<script>self.__next_f.push([1,{in_script(text)}])</script>")

    def text_page(self, c: dict) -> str:
        platforms = ", ".join(NAMES.get(p, p) for p in c["platforms"])
        pay = ("Payout model: Prize pool" if c["kind"] == "pool" else
               f"Payout model: Pay per 1,000 views\n- Rate: ${c['rate_cents'] / 100:.2f} per 1,000 views")
        status = "Accepting clips" if c["status"] == "active" else "Paused"
        return (f"# {markdown(c['name'])} \\| {c['brand']}\nURL: {self.sites.cr_url}/c/campaigns/{c['uuid']}\n"
                f"Updated: 2026-12-22\n\n## Campaign terms\n\n- Campaign: {markdown(c['name'])}\n"
                f"- Brand: [{markdown(c['brand'])}](<{self.sites.cr_url}/reach>)\n- Status: {status}\n- {pay}\n"
                f"- Platforms: {platforms}\n- Budget: ${c['budget_cents'] / 100:,.2f}\n- Launched: Dec 12, 2026\n")


def markdown(text: str) -> str:
    for mark in "\\|[]&":
        text = text.replace(mark, "\\" + mark)
    return text


class _Reach(_Site):
    def serve(self, method, url, body):
        with self.sites.lock:
            live = [c for c in self.sites.campaigns.values() if c["reach"]]
        if url.path == "/llms.txt":
            rows = "\n".join(
                f"- [{c['name']}]({self.sites.reach_url}/{c['reach']['slug']}): powered by {c['reach']['powered_by']}; "
                + (f"a ${c['budget_cents'] // 100:,} pool split by approved views" if c["kind"] == "pool"
                   else f"${c['rate_cents'] / 100:g} per 1K views")
                + f"; {', '.join(NAMES.get(p, p) for p in c['platforms'])}; minimum 10,000 views"
                for c in live if c["status"] == "active")
            return self.answer("# Reach Clipping\n\n> Clipping campaigns.\n\n## Official profiles\n\n"
                               "- X: https://x.com/ReachClipping\n- YouTube: https://youtube.com/@reachclipping\n\n"
                               f"## Live campaigns\n\n{rows}\n", "text/plain; charset=utf-8")
        for c in live:
            if url.path == f"/{c['reach']['slug']}":
                return self.answer(self.rules_page(c))
        return self.answer("<h1>404</h1>", status=404)

    def rules_page(self, c: dict) -> str:
        quote, reach = html.escape, c["reach"]
        rules = "".join(f"<li>{quote(r)}</li>" for r in reach.get("requirements", ()))
        links = "".join(f'<a href="{quote(a)}" target="_blank"><div>Streams</div></a>' for a in reach.get("links", ()))
        ends = f"<li><div><div>Ends</div><div>{quote(c['end_date'])}</div></div></li>" if c["end_date"] else ""
        return f"""<!doctype html><meta charset="utf-8"><title>{quote(c["name"])}</title><h1>{quote(c["name"])}</h1>
<a href="{self.sites.cr_url}/c/campaigns/{c["uuid"]}">Join Campaign</a>
<section id="campaign-summary" data-slug="campaign-summary"><h2>Summary</h2><ul>
<li><div><div>Status</div><div>{"Live" if c["status"] == "active" else "Ended"}</div></div></li>{ends}
<li><div><div>Platforms</div><div>{", ".join(NAMES.get(p, p) for p in c["platforms"])}</div></div></li></ul></section>
<section id="requirements" data-slug="requirements"><h2>Requirements</h2><p>Before you post your first clip, review these requirements.</p>
<ul>{rules}</ul><p><strong>What to look for:</strong></p><ul><li>Funny moments and reactions.</li></ul></section>
<section id="resources" data-slug="resources"><h2>Resources</h2>{links}</section>
<section id="get-paid" data-slug="get-paid"><h2>Get paid</h2><p>Submit within <strong>30 minutes</strong> of posting.</p></section>
<footer><a href="https://x.com/ReachClipping">X</a> <a href="https://youtube.com/@reachclipping">YouTube</a></footer>"""


def examples() -> list[dict]:
    """One of each, for the desktop rounds."""
    rules = ["Your captions must use the hashtag: #moonpetal", "Logos of any kind are not allowed."]
    return [
        campaign("$4,000 Moonpetal Clipping Campaign", description="Clips from Moonpetal's streams.",
                 hidden_rules=["Clips must be 15-60 seconds long."],
                 reach={"slug": "Moonpetal", "powered_by": "Moonpetal", "requirements": rules,
                        "links": ["https://www.twitch.tv/moonpetal"]}),
        campaign("Brindle Fox Pool", brand="Brindle Fox", kind="pool", lastmod=None),
        campaign("Quillfeather Clips", brand="Quillfeather", application=True),
        campaign("Tamsin Oake Drafts", brand="Tamsin Oake", draft=True),
        campaign("Old Harbour Clipping", brand="Old Harbour", status="paused", reason="budget_exhausted"),
        campaign("Copperline Clips", brand="Copperline",
                 description="The Copperline watermark must be visible for the whole clip."),
        *(campaign(f"Page {kind}", brand=f"Page {kind}", page=kind) for kind in
          ("changed", "dialog", "form_changed", "robot", "robot_on_join", "gone", "unreachable", "slow", "redirect",
           "wander", "popup")),
    ]


def main() -> None:
    parser = argparse.ArgumentParser(description="The campaign sites' stand-ins, on this computer only.")
    parser.add_argument("--port", type=int, default=9500)
    sites = CampaignSites(parser.parse_args().port)
    sites.add(*examples())
    with sites:
        print("\n".join(f"{name}={value}" for name, value in sites.env().items()), flush=True)
        threading.Event().wait()


if __name__ == "__main__":
    main()
