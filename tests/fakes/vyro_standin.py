"""A stand-in for Vyro on 127.0.0.1, for Clipto Mining. Two ports:

- `public` (vyro.com): the board (/campaigns.md) with brand and age run
  together as the real one has them, and each campaign's small text page;
- `app` (app.vyro.com): a one-page app. Every address answers 200, the page
  draws itself a moment later, and the campaigns stand in a list beside the
  open one. Signing in with a cookie, the brief, Join, "Submit post", "My
  campaigns" and "My submissions".

Nobody has seen the real app's pages behind the sign-in: these are made from
its help pages, in every order those allow. How a campaign behaves is in four
fields of `campaign()`:

    page    "" | changed | robot | robot_on_join | dialog_on_join | twice (its
            title stands there twice) | modal (it opens as a dialog) | covered
            (a second dialog on top) | card (its own part has no button, a
            card beside it does) | apart (the brief stands beside the title)
    form    a set of: link_later, continue, continue_file, file, picture_file,
            two_files, page, pick, pick_twins, accounts, accounts_list,
            accounts_radio, no_account, more_boxes, other_tick, two_ticks,
            password, robot, slow, other, covered, spare_account
    answer  "" (taken, and it says so) | toast | silent | silent_out | error |
            error_out | late | hang | one of PROBLEMS
    posts   a set of: no_links, more, show_all, pages, filter, counts, late,
            plain, elsewhere (the tab is only under "My campaigns"), loading
            (it says that it is empty until they are there), leaderboard
            (another part opens, and that one is empty)
    says    other words: answer (what it says to a link it took), no (to one it
            didn't take), where (form, toast), hint (beside the link's box,
            when that comes later), step (after "Continue"), names (the
            accounts), connect (a button beside them), slow (seconds),
            news (a message right after "Submit" that isn't about the link)

What a visitor did is counted on the server: `joins`, `submissions` (id, link,
account, the file's size and hash), `presses`, `typed` and `log`. Creators,
brands and pages are invented.
"""

from __future__ import annotations

import hashlib
import json
import threading
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

PROBLEMS = {
    "already": "Already submitted. You submitted this post on December 20.",
    "platform": "Platform not in this campaign",
    "not_allowed": "Not allowed in this campaign: this post tags other accounts.",
    "profile": "Profile link: paste the link of a post, not of a profile.",
    "blocker": "Blocker: the disclosure hashtag is missing.",
    "wrong_account": "Wrong account: a different account posted it.",
    "limit": "You can submit up to 5 posts every 24 hours in this campaign.",
    "limit_new": "You have 3 clips in review. Wait until one of them is approved.",
    "process": "This link can't be processed. Try a different format.",
    "locked": "Locked for new posts",
}


def campaign_id(title: str) -> str:
    """The same id for the same title in every run."""
    name = "-".join("".join(c if c.isalnum() and c.isascii() else " " for c in title.lower()).split()) or "campaign"
    return f"{name}-{hashlib.sha256(title.encode()).hexdigest()[:7]}_"


def campaign(title: str, *, brand: str = "Moonpetal", age: str = "6h", pay: str = "$1,000", locked: bool = False, region: bool = False,
             brief=(), icons=("YouTube", "TikTok"), named: bool = True, page: str = "", form=(), answer: str = "", posts=(),
             says=None, id: str = "") -> dict:
    """One campaign. `brief` is a list of (label, lines): a line that is an
    address becomes a link. `named` False leaves the platforms' icons without
    a name. `now` is its title in the app, when that changed since."""
    return {"id": id or campaign_id(title), "title": title, "brand": brand, "age": age, "pay": pay, "locked": locked, "region": region,
            "brief": [[label, list(lines)] for label, lines in brief], "icons": list(icons), "named": named, "page": page,
            "form": sorted(form), "answer": answer, "list": sorted(posts), "now": title, "listed": True, "says": dict(says or {})}


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        pass        # a visitor that left in the middle


class VyroStandIn:
    def __init__(self, port: int = 0, other_url: str = "http://127.0.0.1:9"):
        """`port` 0 takes any free ports, else port and port + 1. `other_url`
        is a site nobody may ever be sent to."""
        self.lock = threading.RLock()
        self.other_url = other_url
        self.campaigns: dict[str, dict] = {}
        self.sessions: set[str] = set()
        self.joined: set[str] = set()
        self.joins: list[str] = []
        self.submissions: list[dict] = []
        self.posts: dict[str, list[dict]] = {}      # a campaign's list: {url, state, note, at}
        self.files: dict[str, dict] = {}
        self.presses: list[dict] = []
        self.typed: list[dict] = []
        self.log: list[tuple[str, str, str]] = []   # (public or app, method, path)
        self.wakes_after = 300                      # ms until the app draws itself
        self.out = "login"                          # signed out: its sign-in page, or "public"
        self.half = False                           # signed in, but it still asks the person something
        self.elsewhere = False                      # its sign-in is on another host
        self.privacy = True                         # the privacy box, until it is answered
        self.person = False                         # a plain window fills the sign-in in by itself
        self.join_takes = self.answer_delay = 0.0  # seconds until a join counts, and until a post's answer
        self.status = 200
        self.whole = False                          # every move loads a whole new page, empty at first
        self.board = ""                             # another text than the board
        self._servers = []
        for i, name in enumerate(("public", "app")):
            server = _Server(("127.0.0.1", port + i if port else 0), _Handler)
            server.vyro, server.name = self, name
            self._servers.append(server)
        self.url, self.app_url = (f"http://127.0.0.1:{s.server_address[1]}" for s in self._servers)

    def start(self) -> VyroStandIn:
        for server in self._servers:
            threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
        return self

    def stop(self) -> None:
        for server in self._servers:
            server.shutdown()
            server.server_close()

    def __enter__(self) -> VyroStandIn:
        return self.start()

    def __exit__(self, *_exc) -> None:
        self.stop()

    def env(self) -> dict[str, str]:
        return {"CLIPS_KITTY_TEST_VYRO_URL": self.url, "CLIPS_KITTY_TEST_VYRO_APP_URL": self.app_url}

    def add(self, *campaigns: dict) -> dict:
        with self.lock:
            for one in campaigns:
                self.campaigns[one["id"]] = one
        return campaigns[0]

    def show(self, campaign: dict, url: str, state: str = "In review", note: str = "", after: float = 0) -> None:
        """Put a post into the person's own list."""
        with self.lock:
            self.posts.setdefault(campaign["id"], []).append({"url": url, "state": state, "note": note, "at": time.time() + after})

    def asked(self, site: str) -> list[str]:
        with self.lock:
            return [path for name, _method, path in self.log if name == site]

    # ---- the public site ---------------------------------------------------------------------

    def board_text(self) -> str:
        rows = "\n\n".join(
            f"[{c['brand']}{c['age']} agoPer View{'Locked for new posts' if c['locked'] else ''}\n\n{c['title']}\n\n{c['title']}\n\n"
            f"{c['pay']}\n\nPer 1M Views](https://vyro.com/campaigns/{c['id']})".replace("https://vyro.com", self.url)
            for c in self.campaigns.values() if c["listed"])
        return ("# Discover campaigns\n\nJoin campaigns to start earning\n\n## Available campaigns\n\nNewest\n\n"
                f"NewestBudget availablePay rate\n\n{rows}\n")

    def text_page(self, c: dict) -> str:
        to = urllib.parse.quote(f"/campaigns?c={c['id']}", safe="")
        return (f"[Back to campaigns]({self.url}/campaigns)\n\n{c['brand']}\n\n{c['age']} agoPer View\n\n# {c['title']}\n\nPlatforms\n\n"
                f"Payout\n\n{c['pay']}\n\nper 1M views\n\nRates may change during a campaign.\n\n"
                f"[Sign up & join]({self.app_url}/sign-up?redirectTo={to})\n")

    # ---- the app ---------------------------------------------------------------------------------

    def data(self, signed_in: bool) -> dict:
        with self.lock:
            return {"signedIn": signed_in, "out": self.out, "half": self.half, "elsewhere": self.elsewhere, "privacy": self.privacy,
                    "other": self.other_url, "wake": self.wakes_after, "problems": PROBLEMS, "campaigns": list(self.campaigns.values()),
                    "whole": self.whole,
                    "joined": sorted(self.joined), "posts": {k: [p for p in v if p["at"] <= time.time()] for k, v in self.posts.items()}}

    def submit(self, given: dict) -> dict:
        """What the app hears back: {say, where, form}."""
        c = self.campaigns.get(given.get("id"))
        if c is None or c["id"] not in self.joined:
            return {"say": "Join this campaign first.", "where": "form"}
        kind = c["answer"]
        if kind in PROBLEMS:
            return {"say": PROBLEMS[kind], "where": "form"}
        if "no" in c["says"]:
            return {"say": c["says"]["no"], "where": c["says"].get("where", "form")}
        if kind not in ("silent_out", "error_out"):
            with self.lock:
                self.submissions.append({"id": c["id"], "url": given.get("url"), "account": given.get("account"),
                                         "file": self.files.get(given.get("file"))})
            self.show(c, given.get("url"), "Pending", after=60 if "late" in c["list"] else 0)
        if kind == "hang":
            time.sleep(self.answer_delay)
        if kind in ("error", "error_out"):
            return {"say": "Something went wrong. Please try again.", "where": "form"}
        if kind in ("silent", "silent_out"):
            return {"say": "", "where": "close"}
        if kind == "late":
            time.sleep(4)
        return {"say": c["says"].get("answer", "Your post was submitted."), "where": "toast" if kind == "toast" else "form", "taken": True}


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        pass

    def answer(self, body, kind: str = "text/html; charset=utf-8", status: int = 200, slow: bool = False, **headers) -> None:
        raw = (json.dumps(body) if isinstance(body, dict) else body).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json" if isinstance(body, dict) else kind)
        self.send_header("Content-Length", str(len(raw)))
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        if slow:        # the head first, so for a moment there is a page without a body
            head, body_at, rest = raw.partition(b'<div id="root">')
            self.wfile.write(head)
            time.sleep(0.4)
            raw = body_at + rest
        self.wfile.write(raw)

    def do_GET(self):
        self.handle_one("GET", b"")

    def do_POST(self):
        self.handle_one("POST", self.rfile.read(int(self.headers.get("Content-Length") or 0)))

    def handle_one(self, method: str, body: bytes) -> None:
        vyro, url = self.server.vyro, urllib.parse.urlsplit(self.path)
        if url.path == "/favicon.ico":
            return self.answer("", status=404)
        if not url.path.startswith("/_seen/"):
            with vyro.lock:
                vyro.log.append((self.server.name, method, self.path))
        try:
            (self.public if self.server.name == "public" else self.app)(vyro, method, url, body)
        except (ConnectionError, TimeoutError):
            self.close_connection = True

    def public(self, vyro, method, url, body):
        if url.path == "/campaigns.md":
            return self.answer(vyro.board or vyro.board_text(), "text/markdown; charset=utf-8", vyro.status)
        c = vyro.campaigns.get(url.path.removeprefix("/campaigns/").removesuffix(".md"))
        if c is None or not url.path.endswith(".md"):
            return self.answer("# Not found\n", "text/markdown; charset=utf-8", 404)
        return self.answer(vyro.text_page(c), "text/markdown; charset=utf-8")

    def signed_in(self) -> bool:
        cookies = dict(p.split("=", 1) for p in (self.headers.get("Cookie") or "").split("; ") if "=" in p)
        with self.server.vyro.lock:
            return cookies.get("vyro_session") in self.server.vyro.sessions

    def app(self, vyro, method, url, body):
        path = url.path
        if path.startswith("/_seen/"):
            with vyro.lock:
                (vyro.presses if path.endswith("press") else vyro.typed).append(json.loads(body or b"{}"))
            return self.answer("")
        if path == "/api/login":
            session = uuid.uuid4().hex
            with vyro.lock:
                vyro.sessions.add(session)
            return self.answer({"ok": True}, Set_Cookie=f"vyro_session={session}; Max-Age=7776000; Path=/; HttpOnly; SameSite=Lax")
        if path == "/api/me":
            return self.answer(vyro.data(self.signed_in()))
        if path.startswith("/api/") and not self.signed_in():
            return self.answer({"say": "Log in first."}, status=401)
        if path == "/api/join":
            given = json.loads(body)
            time.sleep(vyro.join_takes)
            with vyro.lock:
                vyro.joins.append(given["id"])
                vyro.joined.add(given["id"])
            return self.answer({"ok": True})
        if path == "/api/file":
            key = uuid.uuid4().hex
            with vyro.lock:
                vyro.files[key] = {"size": len(body), "sha256": hashlib.sha256(body).hexdigest()}
            return self.answer({"file": key})
        if path == "/api/submit":
            return self.answer(vyro.submit(json.loads(body)))
        if path.startswith("/robot-check"):
            return self.answer("<p>Confirm you are human <input type=checkbox></p>")
        plays = "true" if vyro.person and "headless" not in (self.headers.get("User-Agent") or "").lower() else "false"
        return self.answer(APP.replace("PERSON", plays), status=vyro.status, slow=vyro.whole)


APP = """<!doctype html><meta charset="utf-8"><title>Vyro</title>
<style>[hidden]{display:none} #toast{position:fixed;right:9px;top:9px} .cols{display:flex;gap:40px}
[role=dialog]{position:fixed;left:300px;top:60px;background:#fff;border:1px solid;padding:12px;max-height:800px;overflow:auto}
.over{left:420px;top:120px;background:#eee} input[type=file]{position:absolute;opacity:0;width:1px;height:1px}</style>
<div id="root"></div><div id="toast" role="status"></div>
<script>
const tell = (what, body) => navigator.sendBeacon('/_seen/' + what, JSON.stringify(body));
addEventListener('click', e => { const b = e.target.closest('button,a,input,select,[role=option]'); if (b) tell('press', {text: (b.innerText || b.type || '').trim(), page: location.pathname}) }, true);
addEventListener('input', e => tell('type', {box: e.target.type, value: e.target.value, page: location.pathname}), true);
const el = (tag, set = {}, ...inside) => {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(set)) k.startsWith('on') ? e[k] = v : v === true ? e.setAttribute(k, '') : v !== false && e.setAttribute(k, v);
  e.append(...inside.flat().filter(x => x !== null && x !== undefined && x !== false));
  return e;
};
const root = document.getElementById('root'), toast = document.getElementById('toast');
const button = (text, onclick, more = {}) => el('button', {type: 'button', onclick, ...more}, text);
const post = (to, body) => fetch(to, {method: 'POST', body: body instanceof Blob ? body : JSON.stringify(body)}).then(r => r.json());
const robot = () => el('iframe', {src: '/robot-check/frame', width: 300, height: 65});
const go = to => { if (me.whole) { location = to; return } history.pushState(null, '', to); draw() };
let me, view = new URL(location).searchParams.get('view') ?? '';

function login() {
  const fill = PERSON;
  root.replaceChildren(el('h1', {}, 'Welcome back to the stand-in'), el('form', {onsubmit: e => { e.preventDefault(); post('/api/login').then(() => { location = '/campaigns' }) }},
    el('input', {name: 'email', type: 'email'}), el('input', {name: 'password', type: 'password'}), el('button', {}, 'Log in')));
  if (fill) setTimeout(() => document.forms[0].requestSubmit(), 300);
}

function draw() {
  const c = me.campaigns.find(x => x.id === new URL(location).searchParams.get('c'));
  if (/^\\/(login|sign-up)/.test(location.pathname)) return login();
  if (!me.signedIn && me.elsewhere) { location = me.other + '/authorize?client=stand-in'; return }
  if (!me.signedIn && me.out === 'login') { location.replace('/login?redirectTo=' + encodeURIComponent(location.pathname + location.search)); return }
  if (me.half) return root.replaceChildren(el('main', {}, el('h1', {}, 'Where do you live?'), el('p', {}, 'Tell us your country to finish.'), button('Save', () => 0)));
  const link = (text, to) => el('a', {href: to, onclick: e => { e.preventDefault(); go(to) }}, text);
  const nav = el('header', {}, el('nav', {}, link('Campaigns', '/campaigns'), ' ',
    ...(me.signedIn ? [link('My campaigns', '/my-campaigns'), ' ', link('Settings', '/settings')] : [link('Log in', '/login'), ' ', link('Sign up', '/sign-up')])));
  const mine = location.pathname === '/my-campaigns';
  const main = el('main', {});
  root.replaceChildren(nav, main);
  if (me.privacy && !localStorage.privacy) {
    const box = el('div', {role: 'dialog', 'aria-modal': 'false', style: 'left:auto;top:auto;right:0;bottom:0;width:100%;height:120px'}, el('h3', {}, 'Your Privacy Choices'), el('p', {}, 'We use cookies.'),
      button('Accept All', () => 0), button('Reject All', () => { localStorage.privacy = 'no'; box.remove() }), button('Privacy Preferences', () => 0));
    root.append(box);
  }
  if (location.pathname === '/add-clips') { if (me.whole && c) openForm(c); return }
  const cards = me.campaigns.filter(x => !mine || me.joined.includes(x.id)).map(x => el('li', {}, el('a', {href: '/campaigns?c=' + x.id,
    onclick: e => { e.preventDefault(); view = mine ? 'page' : ''; go('/campaigns?c=' + x.id + (me.whole && view ? '&view=' + view : '')) }}, el('span', {}, x.brand), el('h3', {}, x.now), el('p', {}, x.pay + ' per 1M views'),
    x.locked ? el('p', {}, 'Locked for new posts') : null)));
  const list = el('section', {}, el('h2', {}, mine ? 'Your campaigns' : 'Discover campaigns'), el('ul', {}, cards));
  main.append(el('div', {class: 'cols'}, list, c && !mine ? detail(c) : null));
}

function detail(c) {
  const joined = me.joined.includes(c.id), part = el('section', {});
  const labels = c.brief.map(([label, lines]) => el('div', {}, el('h2', {}, label), lines.map(l => /^https?:/.test(l) ? el('p', {}, el('a', {href: l, target: '_blank'}, l)) : el('p', {}, l))));
  const icons = el('div', {}, el('span', {}, 'Platforms'), c.icons.map(i => el('img', {alt: c.named ? i : '', width: 16, height: 16, src: 'data:,'})));
  const press = c.region ? el('p', {}, 'Not available in your region') : c.locked ? el('p', {}, 'Locked for new posts')
    : joined ? button('Submit post', () => me.whole && c.form.includes('page') ? go('/add-clips?c=' + c.id) : openForm(c, part)) : button(c.page === 'changed' ? 'Enter now' : 'Join campaign', e => join(c, e.target, part));
  if (c.page === 'robot') return el('section', {}, el('h1', {}, c.now), robot(), press);
  const about = [el('p', {}, c.brand + ' · ' + c.age + ' ago'), icons, el('p', {}, c.pay + ' per 1M views')];
  if (c.page === 'card') return el('section', {}, el('section', {}, el('h1', {}, c.now), about), el('div', {}, el('h3', {}, 'Another round'), button('Join campaign', () => join({id: 'another'}, null, part))));
  const elsewhere = c.list.includes('elsewhere') && view !== 'page';
  const tabs = joined && !elsewhere ? tabsOf(c) : null;
  if (c.page === 'apart') part.append(el('div', {}, el('h1', {}, c.now), press), el('div', {}, about, labels));
  else part.append(el('h1', {}, c.now), ...(c.page === 'twice' ? [el('h2', {}, c.now)] : []), ...about, tabs ?? '', ...labels, view === 'page' && c.list.includes('elsewhere') ? '' : press);
  if (c.page === 'modal' || c.page === 'covered') {
    part.setAttribute('role', 'dialog');
    if (c.page === 'covered') setTimeout(() => root.append(el('div', {role: 'dialog', class: 'over'}, el('h2', {}, 'What is new'), button('Close', () => 0))));
  }
  return part;
}

function join(c, b, part) {
  if (c.page === 'robot_on_join') return part.append(robot());
  if (c.page === 'dialog_on_join') return root.append(el('div', {role: 'dialog', class: 'over'}, el('h2', {}, 'One more question'), el('p', {}, 'Which language do you post in?'), button('Agree and join', () => post('/api/join', {id: c.id}))));
  if (b) b.disabled = true;
  post('/api/join', {id: c.id}).then(() => fetch('/api/me')).then(r => r.json()).then(m => { if (m.whole) { location.reload(); return } me = m; draw() });
}

// ---- the person's own list
function tabsOf(c) {
  const has = x => c.list.includes(x), out = el('div', {});
  const names = ["What's happening", 'My submissions', 'Leaderboard', 'Chat'];
  const panel = el('div', {role: 'tabpanel', hidden: true});
  // "loading": it says that it is empty at first. "leaderboard": another part opens than the one that was pressed.
  const tabs = names.map(n => button(n, () => {
    tabs.forEach(t => t.setAttribute('aria-selected', String(t.textContent === (has('leaderboard') ? 'Leaderboard' : n))));
    panel.hidden = n !== 'My submissions';
    if (n !== 'My submissions') return;
    if (has('loading') || has('leaderboard')) panel.replaceChildren(el('p', {}, 'No posts yet'));
    if (!has('leaderboard')) setTimeout(() => panel.replaceChildren(...posts(c)), has('loading') ? 2500 : 300);
  }, {role: 'tab', 'aria-selected': 'false'}));
  out.append(el('div', {role: 'tablist'}, tabs), panel);
  return out;
}
function posts(c) {
  const has = x => c.list.includes(x), mine = me.posts[c.id] ?? [];
  if (!mine.length) return [el('p', {}, 'No posts yet')];
  const cut = has('more') || has('show_all') || has('pages') ? mine.slice(0, 1) : mine;
  const groups = ['Earning', 'In review', 'Pending', 'Not approved'].map(g => [g, cut.filter(p => p.state === g)]).filter(([, p]) => p.length);
  return [el('div', {}, ['All', 'YouTube', 'TikTok'].map(p => button(p, () => 0, {'aria-pressed': String(p === (has('filter') ? 'YouTube' : 'All'))}))),
    ...groups.map(([g, ps]) => el('div', {}, el('h3', {}, g + ' (' + (ps.length + (has('counts') ? 1 : 0)) + ')'), el(has('plain') ? 'div' : 'ul', {}, ps.map(p => el(has('plain') ? 'div' : 'li', {},
      has('no_links') ? el('p', {}, 'A post') : el('a', {href: p.url}, 'Open post'), el('p', {}, '3,200 views'), p.note ? el('p', {}, p.note) : null))))),
    has('more') ? button('Load more', () => 0) : '', has('show_all') ? button('Show all posts', () => 0) : '', has('pages') ? el('div', {}, button('1', () => 0), button('2', () => 0)) : ''];
}

// ---- the form
function openForm(c, part) {
  const has = x => c.form.includes(x), page = has('page') || has('other');
  const form = el('div', page ? {} : {role: 'dialog', class: 'over'}), why = el('p', {role: 'alert'});
  const state = {file: ''};
  const box = el('input', {type: 'text'}), tick = el('input', {type: 'checkbox'}), file = el('input', {type: 'file', accept: has('picture_file') ? 'image/*' : 'video/*'});
  const linkRow = el('label', {hidden: has('link_later')}, 'Post link ', box);
  const zone = el('div', {hidden: !(has('file') || has('picture_file') || has('two_files')) }, el('p', {}, 'Drop the video of this post here'), file);
  file.onchange = () => file.files[0].arrayBuffer().then(b => post('/api/file', new Blob([b]))).then(r => { state.file = r.file; ready() });
  const tickRow = el('label', {}, tick, has('other_tick') ? ' Send me news by email' : ' This post follows the campaign rules');
  const wantsFile = () => !zone.hidden;
  const names = has('no_account') ? [] : has('accounts') || has('accounts_list') || has('accounts_radio') ? c.says.names ?? ['@moonpetal.clips', '@moonpetal.more'] : [];
  let account = '', chosen = c.id;
  const pickAccount = has('accounts') ? el('label', {}, 'Account ', el('select', {onchange: e => { account = e.target.value; ready() }}, el('option', {value: ''}, 'Select an account'), names.map(n => el('option', {}, n))))
    : has('accounts_radio') ? el('fieldset', {}, el('legend', {}, 'Account'), names.map(n => el('label', {}, el('input', {type: 'radio', name: 'account', onchange: () => { account = n; ready() }}), n)))
    : has('accounts_list') ? (() => {
        const b = button('Choose an account', () => {
          const box = el('ul', {role: 'listbox', style: 'position:fixed;left:20px;top:20px;background:#fff;z-index:9'}, names.map(n => el('li', {role: 'option', onclick: () => { account = n; b.textContent = n; box.remove(); ready() }}, n)));
          document.body.append(box);
        }, {role: 'combobox', 'aria-label': 'Account', 'aria-haspopup': 'listbox'});
        return b;
      })()
    : has('no_account') ? el('div', {}, el('p', {}, 'You have no YouTube account here.'), button(c.says.connect ?? 'Connect YouTube account', () => 0))
    : has('spare_account') ? el('div', {}, el('p', {}, 'Posting as @moonpetal.clips'), button(c.says.connect ?? 'Connect another account', () => 0)) : null;
  const options = has('pick_twins') ? [...me.campaigns, c] : me.campaigns;
  const pick = has('pick') || has('pick_twins') ? el('label', {}, 'Campaign ', el('select', {onchange: e => { chosen = e.target.value }}, options.map(x => el('option', {value: x.id}, x.now)))) : null;
  if (pick) { pick.querySelector('select').selectedIndex = Math.max(0, options.findIndex(x => x.id !== c.id)); chosen = options[pick.querySelector('select').selectedIndex].id }
  const steps = has('continue') || has('continue_file');
  let second = !steps, checked = !has('slow');
  const send = button('Submit', () => press(true)), next = button('Continue', () => press(false));
  const ready = () => {
    const ok = !!box.value && checked && (second && !tickRow.hidden ? tick.checked : true) && !has('no_account') && (!names.length || !!account) && (!wantsFile() || !!state.file);
    send.disabled = next.disabled = !ok;
  };
  const show = () => { send.hidden = !second; next.hidden = second; tickRow.hidden = !second; if (steps) linkRow.hidden = second; ready() };
  box.oninput = () => {
    if (has('robot')) return form.append(robot());
    if (has('covered')) root.append(el('div', {role: 'dialog', class: 'over', style: 'top:300px'}, el('h2', {}, 'Rate Vyro'), button('Later', () => 0)));
    if (has('slow')) setTimeout(() => { checked = true; ready() }, 1000 * (c.says.slow ?? 4));
    ready();
  };
  tick.onchange = ready;
  const press = last => {
    if (!last) { second = true; if (has('continue_file')) zone.hidden = false; form.append(el('p', {}, c.says.step ?? 'Warning: hashtags are missing. Posts are reviewed after they are submitted.')); return show() }
    if (c.answer !== 'hang') send.disabled = true;
    if (c.says.news) setTimeout(() => { toast.textContent = c.says.news }, 300);
    post('/api/submit', {id: chosen, url: box.value, account, file: state.file}).then(a => {
      if (a.where === 'toast') toast.textContent = a.say;
      if (a.where !== 'form') { form.remove(); if (page) go('/campaigns?c=' + c.id); return }
      why.textContent = a.say;
      if (a.taken) form.replaceChildren(el('h2', {}, 'Done'), why); else send.disabled = false;
    });
  };
  form.append(...[el('h2', {}, 'Submit post'), page ? el('p', {}, has('other') ? 'Another round' : c.now) : null, pick,
    has('link_later') ? button('Use a link instead', e => { e.target.remove(); linkRow.hidden = false; if (c.says.hint) linkRow.after(el('p', {}, c.says.hint)) }) : null, linkRow, pickAccount, has('accounts') && c.says.connect ? button(c.says.connect, () => 0) : null, zone,
    has('two_files') ? el('div', {}, el('p', {}, 'A picture for it'), el('input', {type: 'file'})) : null,
    has('more_boxes') ? el('label', {}, 'Bank account ', el('input', {type: 'text'})) : null, has('password') ? el('label', {}, 'Password ', el('input', {type: 'password'})) : null,
    tickRow, has('two_ticks') ? el('label', {}, el('input', {type: 'checkbox'}), ' I agree to the new terms') : null, why, next, send].filter(Boolean));
  show();
  if (page && me.whole) document.querySelector('main').replaceChildren(form);
  else if (page) { history.pushState(null, '', '/add-clips'); draw(); document.querySelector('main').replaceChildren(form) } else root.append(form);
}

root.textContent = 'Loading';
fetch('/api/me').then(r => r.json()).then(m => { me = m; setTimeout(draw, m.wake) });
addEventListener('popstate', () => draw());
</script>"""
