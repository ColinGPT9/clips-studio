"""Clipto Mining's background browser (ui/src/main/campaignBrowser.ts and
sites.ts) against stand-in sites on 127.0.0.1, in the real Chrome and Edge of
this PC, without a window. The plain sign-in window opens on an unseen
desktop, so nothing reaches the screen or the keyboard.

- it signs in in a plain window and is taken over; one join, known to have
  worked; nothing is pressed on a page that is not what it should be, and the
  reason is right; another address is never asked for anything; a password
  box is never touched; nothing is left running;
- a browser that is missing or not allowed is said before the switch goes on;
- off: only /automation is asked and Playwright is not loaded.

The tests that need a browser are skipped where there is none (CI)."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from fakes.campaign_sites_standin import CampaignSites, campaign, examples, make_id

ROOT = Path(__file__).resolve().parent.parent
UI = ROOT / "ui"
MAIN = UI / "src" / "main"
ESBUILD = UI / "node_modules" / "esbuild" / "bin" / "esbuild"
PLACES = {"chrome": r"Google\Chrome\Application\chrome.exe", "msedge": r"Microsoft\Edge\Application\msedge.exe"}
# Every address but this computer is unknown to the test browsers, so they
# never talk to anybody, Edge's own sign-in included.
ALONE = "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE 127.0.0.1"


def _installed(browser: str) -> bool:
    return any(os.path.exists(os.path.join(os.environ.get(base) or "?", PLACES[browser]))
               for base in ("LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)"))


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Path:
    if sys.platform != "win32":
        pytest.skip("Windows only")
    if shutil.which("node") is None or not ESBUILD.exists() or not (UI / "node_modules" / "playwright-core").exists():
        pytest.skip("needs Node and ui/node_modules")
    tmp = tmp_path_factory.mktemp("host")
    (tmp / "electron.js").write_text("module.exports = {}", encoding="utf-8")
    out = tmp / "host.cjs"
    done = subprocess.run(
        ["node", str(ESBUILD), str(ROOT / "tests" / "fakes" / "campaign_browser_host.ts"), "--bundle",
         "--platform=node", "--format=cjs", f"--alias:electron={(tmp / 'electron.js').as_posix()}",
         "--external:playwright-core", "--supported:dynamic-import=false", f"--outfile={out}", "--log-level=error"],
        capture_output=True, text=True, encoding="utf-8")
    assert done.returncode == 0, done.stderr
    return out


@pytest.fixture(scope="module")
def desktop(built):
    from fakes.unseen_desktop import UnseenDesktop
    return UnseenDesktop()


class Host:
    """campaignBrowser.ts in a Node process of its own."""

    def __init__(self, built: Path, desktop, folder: Path, env: dict[str, str]):
        self.psutil = pytest.importorskip("psutil")
        self.folder = folder / "campaign-browser"
        self.born = time.time() - 1
        port_file = folder / "port"
        self.pid = desktop.start(
            [shutil.which("node"), str(built), str(self.folder), str(port_file)],
            {**{k: v for k, v in os.environ.items() if not k.startswith("CLIPS")}, **env,
             "NODE_PATH": str(UI / "node_modules")})
        assert _until(port_file.exists)
        self.port = int(port_file.read_text())

    def ask(self, do: str, **more):
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}", json.dumps({"do": do, **more}).encode())
        with urllib.request.urlopen(request, timeout=130) as answer:
            return json.loads(answer.read())

    def job(self, name: str, browser: str, /, limit_s: float | None = None, **args):
        return self.ask("run", job={"job": "j", "name": name, "browser": browser, "args": args, "limit_s": limit_s})

    def browsers(self, main_only: bool = False) -> dict[int, str]:
        """The browser processes that use this host's own folder: {pid: command}."""
        mine, found = str(self.folder).lower(), {}
        for process in self.psutil.process_iter(["name", "create_time"]):
            # Older ones are the person's own: not looked into.
            if process.info["name"] in ("chrome.exe", "msedge.exe") and (process.info["create_time"] or 0) > self.born:
                try:
                    command = " ".join(process.cmdline())
                except self.psutil.Error:
                    continue
                if mine in command.lower() and not (main_only and "--type=" in command):
                    found[process.pid] = command
        return found

    def kill(self) -> None:
        try:
            self.psutil.Process(self.pid).kill()
        except self.psutil.Error:
            pass

    def end(self) -> None:
        try:
            self.ask("quit")
        except OSError:
            pass
        self.kill()


def _until(check, seconds: float = 15.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if check():
            return True
        time.sleep(0.1)
    return False


def _env(sites) -> dict[str, str]:
    return {**sites.env(), "CLIPS_KITTY_TEST_BROWSER_ARGS": json.dumps([ALONE])}


@pytest.fixture(scope="module", params=["chrome", "msedge"])
def world(request, built, desktop, tmp_path_factory):
    """One browser, signed in the way a person does it: in a plain window that
    is then closed. The tests of a browser share it, as the app does."""
    browser = request.param
    if not _installed(browser):
        pytest.skip(f"{browser} is not installed")
    with CampaignSites() as sites:
        sites.add(*examples())
        host = Host(built, desktop, tmp_path_factory.mktemp(browser), _env(sites))
        try:
            host.before = host.job("check_sign_in", browser)
            host.signed = _sign_in(host, sites, desktop, browser)
            yield browser, host, sites
        finally:
            host.end()
            assert _until(lambda: not host.browsers()), "a browser was left running"


def _sign_in(host, sites, desktop, browser) -> dict:
    seen = {"running": len(host.browsers())}
    seen["answer"] = host.job("sign_in", browser, address=f"{sites.cr_url}/login?person=1")
    seen["session"] = _until(lambda: sites.sessions)
    seen["open"] = host.ask("view")["signin_open"]
    seen["while_open"] = host.job("read", browser, uuid=make_id("$4,000 Moonpetal Clipping Campaign"))
    seen["window"] = _until(desktop.windows)
    seen["plain"] = list(host.browsers(main_only=True).values())
    time.sleep(1)       # nobody closes a window faster than that
    seen["closed"] = _until(lambda: not desktop.windows(close=True) and not host.ask("view")["signin_open"])
    return seen


def _count(sites) -> tuple:
    return len(sites.presses), len(sites.typed), len(sites.joins), len(sites.submissions)


def _nothing_done(sites, before) -> None:
    assert _count(sites) == before
    assert sites.asked("other") == []


# ---- signing in -----------------------------------------------------------------------------------


def test_a_plain_window_signs_in_and_the_app_takes_over(world):
    browser, host, sites = world
    seen = host.signed
    assert host.before == {"ok": True, "result": {"signed_in": False}}
    assert seen["running"] > 0                      # ours was running, and was closed for the window
    assert seen["answer"] == {"ok": True, "result": {"started": True}}
    assert seen["session"] and seen["open"] and seen["window"]
    assert seen["while_open"] == {"ok": False, "error": "signin_open"}
    assert seen["closed"]
    # Nothing automated about the window a person signs in with.
    [plain] = seen["plain"]
    assert not re.search("remote-debugging|enable-automation|headless", plain)
    assert host.job("check_sign_in", browser) == {"ok": True, "result": {"signed_in": True}}
    # Closed and started again, it is still signed in.
    host.ask("close")
    assert _until(lambda: not host.browsers())
    # Edge did not put the PC's own account into the profile (counted only).
    preferences = json.loads((host.folder / browser / "Default" / "Preferences").read_text(encoding="utf-8"))
    assert len(preferences.get("account_info", [])) == 0
    assert host.job("check_sign_in", browser)["result"] == {"signed_in": True}


def test_it_runs_unseen_with_no_open_port_and_its_sandbox_on(world):
    browser, host, _sites = world
    assert host.job("check_sign_in", browser)["ok"]
    [ours] = host.browsers(main_only=True).values()
    assert "--headless" in ours and "--remote-debugging-pipe" in ours
    assert "--remote-debugging-port" not in ours and "--no-sandbox" not in ours


# ---- reading and joining ----------------------------------------------------------------------------


def test_it_reads_a_page_and_joins_once(world):
    browser, host, sites = world
    c = sites.add(campaign(f"$1,000 Join {browser}", description="First line.\nSecond line.",
                           hidden_rules=["Clips must be 15-60 seconds long."]))
    read = host.job("read", browser, uuid=c["uuid"])["result"]
    assert read["joined"] is False and "First line." in read["lines"]
    assert not any("15-60" in line for line in read["lines"])
    assert read["campaign"]["status"] == "active" and read["campaign"]["organizationPrivate"] is False
    assert read["campaign"]["platforms"] == c["platforms"] and "configuration" in read["campaign"]
    assert "chartPoints" not in read["campaign"]["metrics"]
    before = len(sites.presses)
    # The name as the lists have it, not as the page's data writes it.
    assert host.job("join", browser, uuid=c["uuid"], name=c["name"])["result"] == {"joined": True, "already": False}
    assert [p["text"] for p in sites.presses[before:]] == ["Join Campaign"]
    assert host.job("join", browser, uuid=c["uuid"], name=c["name"])["result"] == {"joined": True, "already": True}
    assert sites.joins.count(c["uuid"]) == 1 and len(sites.presses) == before + 1
    read = host.job("read", browser, uuid=c["uuid"])["result"]
    assert read["joined"] is True and "Clips must be 15-60 seconds long." in read["lines"]


@pytest.mark.parametrize("make,reason", [
    (lambda: campaign("Paused one", status="paused", reason="budget_exhausted"), "ended"),
    (lambda: campaign("Asks for an application", application=True), "apply"),
    (lambda: campaign("Page changed", page="changed"), "changed"),
    (lambda: campaign("Page gone", page="gone"), "gone"),
    (lambda: campaign("Page unreachable", page="unreachable"), "offline"),
    (lambda: campaign("Page robot", page="robot"), "robot_check"),
    (lambda: campaign("Page redirect", page="redirect"), "changed"),
    (lambda: campaign("Page wander", page="wander"), "changed"),
], ids=["ended", "application", "changed", "gone", "unreachable", "robot check", "sent elsewhere", "goes elsewhere"])
def test_a_page_that_is_not_right_is_left_alone(world, make, reason):
    browser, host, sites = world
    c = sites.add(make())
    before = _count(sites)
    assert host.job("join", browser, uuid=c["uuid"], name=c["name"]) == {"ok": False, "error": reason}
    _nothing_done(sites, before)


def test_a_slow_page_ends_at_the_limit_and_nothing_comes_after(world):
    browser, host, sites = world
    c = sites.add(campaign("Slow one", page="slow", delay=4))
    before = _count(sites)
    started = time.monotonic()
    assert host.job("join", browser, limit_s=2, uuid=c["uuid"], name=c["name"]) == {"ok": False, "error": "timeout"}
    assert time.monotonic() - started < 6
    time.sleep(3)
    _nothing_done(sites, before)


def test_a_different_name_or_id_is_not_joined(world):
    browser, host, sites = world
    c = sites.add(campaign("The right name"))
    before = _count(sites)
    for name in ("Another name", ""):
        assert host.job("join", browser, uuid=c["uuid"], name=name)["error"] == "changed"
    for bad in ("../../login", "", c["uuid"] + "?x=1", sites.other_url):
        assert host.job("join", browser, uuid=bad, name=c["name"])["error"] == "not_allowed"
    assert host.job("open", browser, uuid=c["uuid"])["error"] == "not_allowed"
    assert host.job("sign_in", browser, address=f"{sites.other_url}/login")["error"] == "not_allowed"
    _nothing_done(sites, before)


def test_a_join_that_asks_more_is_not_answered(world):
    browser, host, sites = world
    for page, reason in (("dialog", "changed"), ("robot_on_join", "robot_check")):
        c = sites.add(campaign(f"Join with {page}", page=page))
        before = len(sites.presses)
        assert host.job("join", browser, uuid=c["uuid"], name=c["name"])["error"] == reason
        assert [p["text"] for p in sites.presses[before:]] == ["Join Campaign"] and c["uuid"] not in sites.joins
    assert list((host.folder / "unclear").glob("*-join.png"))


@pytest.mark.parametrize("page", ["joining", "reloads"])
def test_a_join_that_takes_a_moment_is_not_cut_off(world, page):
    browser, host, sites = world
    c = sites.add(campaign(f"Join with {page}", page=page))
    assert host.job("join", browser, uuid=c["uuid"], name=c["name"]) == {"ok": True, "result": {"joined": True, "already": False}}
    assert sites.joins.count(c["uuid"]) == 1


def test_a_page_that_opens_another_is_kept_from_it(world):
    browser, host, sites = world
    c = sites.add(campaign("Opens another", page="popup"))
    assert host.job("join", browser, uuid=c["uuid"], name=c["name"])["result"] == {"joined": True, "already": False}
    assert sites.asked("other") == []


def test_the_browser_dies_after_the_press(world):
    """The join is in, the answer is lost: the next look at the page says so,
    and nothing is pressed again."""
    browser, host, sites = world
    c = sites.add(campaign("Dies after the press"))
    assert host.job("check_sign_in", browser)["ok"]
    [main] = host.browsers(main_only=True)
    sites.join_delay = 5
    answer = {}
    thread = threading.Thread(target=lambda: answer.update(host.job("join", browser, uuid=c["uuid"], name=c["name"])))
    try:
        thread.start()
        assert _until(lambda: c["uuid"] in sites.joins, 40)
        host.psutil.Process(main).kill()
        thread.join(40)
    finally:
        sites.join_delay = 0
    assert answer == {"ok": False, "error": "crashed"}
    assert host.job("read", browser, uuid=c["uuid"])["result"]["joined"] is True
    assert host.job("join", browser, uuid=c["uuid"], name=c["name"])["result"] == {"joined": True, "already": True}
    assert sites.joins.count(c["uuid"]) == 1


# ---- putting a link in ---------------------------------------------------------------------------------

LINK = "https://www.youtube.com/shorts/{}"


def _joined(sites, browser, **more) -> dict:
    c = sites.add(campaign(f"Submit {browser} {len(sites.campaigns)}", **more))
    sites.joined.add(c["uuid"])
    return c


def test_a_link_goes_into_the_form_once(world):
    browser, host, sites = world
    c = _joined(sites, browser)
    link = LINK.format(f"{browser}one")
    before = len(sites.presses)
    answer = host.job("submit_page", browser, uuid=c["uuid"], name=c["name"], url=link)
    assert answer["result"] == {"state": "in", "text": ""}
    assert sites.submissions.count((c["uuid"], link)) == 1
    assert [p["text"] for p in sites.presses[before:]] == ["Submit clip", "checkbox", "Submit clip"]
    answer = host.job("submit_page", browser, uuid=c["uuid"], name=c["name"], url=link)
    assert answer["result"] == {"state": "refused", "text": "This post was already submitted."}


def test_the_link_thread_and_the_browser_together(world, tmp_path, monkeypatch):
    """server/clipto_links.py with the real browser and both stand-ins, which
    share what went in: once by the form, once by the connection."""
    pytest.importorskip("requests")
    from clipto_rig import CampaignPublisher, Rig
    from fakes.content_rewards_standin import ContentRewards, object_id

    from server.clipto_bridge import BrowserError

    browser, host, sites = world
    host.job("read", browser, uuid=_joined(sites, browser)["uuid"])      # awake

    class Bridge:
        def call(self, name, which, /, *, wait=0.0, **args):
            got = host.job(name, which, **args)
            if got.get("error"):
                raise BrowserError(got["error"])
            return got["result"]

    with ContentRewards(sites=sites) as server:
        for name, value in server.env().items():
            monkeypatch.setenv(name, value)
        rig = Rig(tmp_path, server)
        rig.bridge = Bridge()
        rig.sign_in()
        rig.db.set_clipto_browser(browser)
        for n, way in enumerate(("browser", "content_rewards")):
            c = _joined(sites, browser)
            if way == "browser":
                server.closed.add(object_id("cmp", c["uuid"]))
            campaign_id = rig.db.keep_site_campaign("content_rewards", c["uuid"], c["name"], method="content_rewards",
                                                    join_state="joined", facts={"created": "2026-12-06T02:03:30Z"})
            _item, (clip_id,) = rig.video(campaign_id)
            link = LINK.format(f"{browser[:6]}link{n}")
            CampaignPublisher(rig.db).publish(clip_id, ["youtube"], state="published", url=link)
            pressed = len(sites.presses)
            rig.look()
            rig.until(180, every=60)
            row = rig.row(link)
            assert (row["status"], row["method"], bool(row["remote_id"])) == ("awaiting_confirmation", way, True)
            assert sites.submissions.count((c["uuid"], link)) == 1
            assert len(sites.presses) - pressed == (3 if way == "browser" else 0)
        rig.db.close()


def test_nothing_but_a_posts_link_goes_into_a_form_it_knows(world):
    browser, host, sites = world
    c, odd = _joined(sites, browser), _joined(sites, browser, page="form_changed")
    not_joined = sites.add(campaign(f"Not joined {browser}"))
    before = _count(sites)
    for bad in ("", "hello", "http://www.youtube.com/shorts/a", "https://example.com/video",
                "https://youtube.com.example.com/a", "https://a:b@youtube.com/shorts/a", LINK.format("a b")):
        assert host.job("submit_page", browser, uuid=c["uuid"], name=c["name"], url=bad)["error"] == "not_allowed"
    assert host.job("submit_page", browser, uuid=not_joined["uuid"], name=not_joined["name"],
                    url=LINK.format("x"))["error"] == "changed"
    _nothing_done(sites, before)
    assert host.job("submit_page", browser, uuid=odd["uuid"], name=odd["name"], url=LINK.format("x"))["error"] == "changed"
    assert (len(sites.typed), len(sites.submissions)) == (before[1], before[3])


# ---- signed out, and the end ---------------------------------------------------------------------------


def test_signed_out_is_said_and_no_password_box_is_touched(world):
    browser, host, sites = world
    c = sites.add(campaign("After the sign-in ended"))
    kept = set(sites.sessions)
    sites.sessions.clear()
    before = _count(sites)
    host.ask("again", settle_ms=2500)       # the fixture's first look has the whole time
    try:
        assert host.job("check_sign_in", browser)["result"] == {"signed_in": False}
        for name in ("read", "join", "submit_page"):
            assert host.job(name, browser, uuid=c["uuid"], name=c["name"], url=LINK.format("z"))["error"] == "signed_out"
    finally:
        sites.sessions.update(kept)
        host.ask("again")
    _nothing_done(sites, before)
    assert not [t for t in sites.typed if t["box"] == "password"]
    assert host.job("check_sign_in", browser)["result"] == {"signed_in": True}


def test_a_page_that_wakes_late_is_not_signed_out(world):
    """The page as sent says "Sign in" to everybody. On a busy PC that can
    stand there for a while."""
    browser, host, sites = world
    c = sites.add(campaign("Wakes late"))
    sites.wakes_after = 7000
    try:
        assert host.job("check_sign_in", browser)["result"] == {"signed_in": True}
        assert host.job("read", browser, uuid=c["uuid"])["result"]["joined"] is False
    finally:
        sites.wakes_after = 400


def test_a_page_that_wakes_too_late_is_loaded_once_more(world):
    browser, host, sites = world
    c = sites.add(campaign("Wakes at the second load"))
    host.ask("again", settle_ms=2500)
    sites.wakes_after = 60_000
    got = {}
    thread = threading.Thread(target=lambda: got.update(host.job("read", browser, uuid=c["uuid"])))
    try:
        thread.start()
        address = f"/c/campaigns/{c['uuid']}"
        assert _until(lambda: address in sites.asked("cr"), 40)
        sites.wakes_after = 400             # the PC has time again
        thread.join(60)
        assert got["ok"] and sites.asked("cr").count(address) == 2
    finally:
        sites.wakes_after = 400
        thread.join(60)
        host.ask("again")


def test_it_closes_by_itself_and_the_app_can_end_in_the_middle(world, built, desktop, tmp_path):
    browser, host, sites = world
    host.ask("again", idle_ms=5000)
    assert host.job("check_sign_in", browser)["ok"] and host.browsers()
    assert _until(lambda: not host.browsers(), 45), "still running after its idle time"
    # The app is ended while a page is on its way: no browser stays behind.
    other = Host(built, desktop, tmp_path, _env(sites))
    slow = sites.add(campaign("Ended in the middle", page="slow", delay=6))

    def ask() -> None:
        try:
            other.job("read", browser, uuid=slow["uuid"])
        except (OSError, ValueError):
            pass        # the host went away

    thread = threading.Thread(target=ask)
    thread.start()
    assert _until(lambda: f"/c/campaigns/{slow['uuid']}" in sites.asked("cr"))
    assert other.browsers()
    other.kill()
    assert _until(lambda: not other.browsers(), 45), "a browser outlived the app"
    thread.join(10)


# ---- before the switch goes on -----------------------------------------------------------------------------


@pytest.mark.parametrize("browser", ["chrome", "msedge"])
def test_a_try_starts_it_once_and_leaves_nothing(browser, built, desktop, tmp_path):
    if not _installed(browser):
        pytest.skip(f"{browser} is not installed")
    with CampaignSites() as sites:
        host = Host(built, desktop, tmp_path, _env(sites))
        try:
            assert host.ask("loaded") is False
            assert host.job("try", browser) == {"ok": True, "result": {"works": True}}
            assert not list(host.folder.iterdir()) and not host.browsers() and sites.log == []
            assert host.ask("view")["installed"][browser] is True
            # A rule of this PC's owner: said, and nothing is started.
            path = {"chrome": r"Google\Chrome", "msedge": r"Microsoft\Edge"}[browser]
            for rule in ({"RemoteDebuggingAllowed": "0x0"}, {"UserDataDir": "D:\\shared"}):
                host.ask("again", rules={rf"HKCU\SOFTWARE\Policies\{path}": rule})
                assert host.ask("view")["blocked"][browser] is True
                for name in ("try", "check_sign_in"):
                    assert host.job(name, browser)["error"] == "blocked"
            assert host.job("sign_in", browser, address=f"{sites.cr_url}/login")["error"] == "blocked"
            assert not host.browsers()
        finally:
            host.end()


def test_no_browser_at_all_is_said(built, desktop, tmp_path):
    empty = {name: str(tmp_path) for name in ("LOCALAPPDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432")}
    with CampaignSites() as sites:
        host = Host(built, desktop, tmp_path, {**sites.env(), **empty})
        try:
            host.ask("again", rules={})
            assert host.ask("view") == {"installed": {"chrome": False, "msedge": False}, "normal": "",
                                        "blocked": {"chrome": False, "msedge": False}, "signin_open": False}
            for name in ("try", "check_sign_in"):
                assert host.job(name, "chrome")["error"] == "no_browser"
        finally:
            host.end()


def test_a_slow_registry_is_read_all_at_once(built, desktop, tmp_path):
    """The engine hears of the desktop app only after it; ten reads in a row
    took 10 to 40 s on a busy PC."""
    host = Host(built, desktop, tmp_path, {})
    try:
        choice = r"HKCU\Software\Microsoft\Windows\Shell\Associations\UrlAssociations\https\UserChoice"
        host.ask("again", registry_ms=1000, rules={choice: {"ProgId": "MSEdgeHTM"},
                                                   r"HKCU\SOFTWARE\Policies\Google\Chrome": {"UserDataDir": "D:\\shared"}})
        started = time.monotonic()
        seen = host.ask("view")
        assert time.monotonic() - started < 2.5
        assert seen["normal"] == "msedge" and seen["blocked"] == {"chrome": True, "msedge": False}
    finally:
        host.end()


# ---- off, and the way to the engine --------------------------------------------------------------------------


class Engine:
    """The engine's side as the desktop app sees it, with every request kept."""

    def __init__(self):
        self.clipto, self.seen, self.done, self.jobs = False, [], [], []
        engine = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def answer(self, body):
                raw = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                engine.seen.append((self.path, None, None))
                self.answer({"enabled": True, "watching": 1, **({"clipto": True} if engine.clipto else {})})

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                engine.seen.append((self.path, self.headers.get("X-Clips-Kitty-Bridge"), body))
                if self.path.endswith("/done"):
                    engine.done.append(body)
                    return self.answer({"taken": True})
                if not engine.jobs:
                    time.sleep(0.2)
                self.answer({"job": engine.jobs.pop(0) if engine.jobs else None})

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, args=(0.05,), daemon=True).start()

    def paths(self) -> set[str]:
        return {path for path, _secret, _body in self.seen}

    def only_asks_automation(self) -> bool:
        time.sleep(1)
        self.seen.clear()
        time.sleep(1)
        return self.paths() == {"/automation"}


def test_off_only_the_engine_is_asked_and_nothing_is_loaded(built, desktop, tmp_path):
    engine = Engine()
    host = Host(built, desktop, tmp_path, {})
    try:
        host.ask("bridge", port=engine.port, secret="s" * 64, ask_ms=300)
        time.sleep(2)
        assert engine.paths() == {"/automation"} and 3 <= len(engine.seen) <= 9
        assert host.ask("made") == 0 and host.ask("loaded") is False and not host.folder.exists()
        # The switch-on box is open: it answers at once, and stops with it.
        host.ask("box", open=True)
        assert _until(lambda: "/clipto/bridge/poll" in engine.paths(), 5)
        _path, secret, body = next(row for row in engine.seen if row[0].endswith("poll"))
        assert secret == "s" * 64 and set(body) == {"installed", "normal", "blocked", "signin_open", "hold"}
        engine.jobs.append({"job": "a1", "name": "join", "browser": "netscape", "args": {}, "limit_s": 5})
        assert _until(lambda: engine.done) and engine.done == [{"job": "a1", "ok": False, "error": "not_allowed"}]
        host.ask("box", open=False)
        assert engine.only_asks_automation()
        engine.clipto = True                       # a channel's switch goes on
        assert _until(lambda: "/clipto/bridge/poll" in engine.paths(), 5)
        engine.clipto = False
        assert engine.only_asks_automation() and host.ask("loaded") is False
    finally:
        host.ask("stop")
        host.end()
        engine.server.shutdown()


# ---- what the source says (these run everywhere) ------------------------------------------------------------------


def _read(name: str) -> str:
    return (MAIN / name).read_text(encoding="utf-8")


def _node(script: str):
    node = shutil.which("node")
    if node is None:
        pytest.skip("needs Node")
    done = subprocess.run([node, "--experimental-strip-types", "--no-warnings", "--input-type=module", "-e",
                           f"import * as s from {json.dumps((MAIN / 'sites.ts').as_uri())}\n"
                           f"console.log(JSON.stringify(await (async () => {{ {script} }})()))"],
                          capture_output=True, text=True, encoding="utf-8")
    if done.returncode and ("strip-types" in done.stderr or "ERR_UNKNOWN_FILE_EXTENSION" in done.stderr):
        pytest.skip("this Node can't run TypeScript")
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_the_real_addresses_unless_a_stand_in_is_on_this_computer():
    script = "const at = e => { const x = s.contentRewards(e); return [...x.origins, x.home, s.usingStandIn(x)] }; "
    real = ["https://contentrewards.com", "https://id.contentrewards.com", "https://contentrewards.com/c/discover", False]
    bad = ["https://example.com", "http://192.168.1.5:9500", "https://127.0.0.1.example.com", "//127.0.0.1",
           "file:///c:/x", "http://example.com/127.0.0.1", "http://127.0.0.1@example.com"]
    envs = [{}, *({"CLIPS_KITTY_TEST_CR_URL": b, "CLIPS_KITTY_TEST_CR_ID_URL": b} for b in bad)]
    assert _node(script + f"return {json.dumps(envs)}.map(at)") == [real] * len(envs)
    # Half a stand-in takes no test arguments.
    assert _node(script + "return at({CLIPS_KITTY_TEST_CR_URL: 'http://127.0.0.1:9500'})")[-1] is False


def test_the_browser_only_stays_on_the_sites_own_addresses():
    inside = ["https://contentrewards.com/c/discover", "https://id.contentrewards.com/oauth2/authorize?x=1"]
    outside = ["http://contentrewards.com/", "https://contentrewards.com.example.com/", "https://contentrewards.com:444/",
               "https://a:b@contentrewards.com/", "https://www.whop.com/", "about:blank", "javascript:1", ""]
    assert _node(f"const x = s.contentRewards({{}}); return {json.dumps(inside + outside)}.map(a => s.onSite(x, a))") == \
        [True] * len(inside) + [False] * len(outside)


def test_a_missing_field_is_a_changed_page_and_the_data_decides():
    ok = {"status": "active", "requiresApplication": False, "private": False, "organizationPrivate": False}
    pages = [ok, {**ok, "status": "paused"}, {**ok, "requiresApplication": True}, {**ok, "private": True},
             {**ok, "organizationPrivate": True}, {**ok, "status": None}, {k: ok[k] for k in list(ok)[:3]}]
    assert _node(f"return {json.dumps(pages)}.map(s.notOpen)") == \
        ["", "ended", "apply", "invite", "invite", "changed", "changed"]


def test_the_data_is_put_together_from_the_pages_scripts():
    with CampaignSites() as sites:
        c = sites.add(campaign('$2,000 "Odd" {name} </script> [x]', description='A \\ and a "quote" }',
                               configuration={"requirement": {"brandLogo": True}},
                               guidelines="Clips zeigen das Café.\nUse #oddclips, 15 to 60 seconds.\n€ £ end"))
        with urllib.request.urlopen(f"{sites.cr_url}/c/campaigns/{c['uuid']}") as answer:
            page = answer.read().decode()
    scripts = re.findall(r"<script>(.*?)</script>", page, re.S)
    data = _node(f"const x = s.contentRewards({{}}); return [x.data({json.dumps(scripts)}, {json.dumps(c['uuid'])}), "
                 f"x.data({json.dumps(scripts)}, 'other'), x.data([], {json.dumps(c['uuid'])})]")
    assert data[1:] == [None, None]
    assert data[0]["name"] == c["name"] and data[0]["description"] == c["description"]
    assert data[0]["configuration"]["requirement"] == {"preApproval": False, "brandLogo": True}
    assert data[0]["configuration"]["content"]["guidelines"] == c["guidelines"]
    assert data[0]["organizationPrivate"] is False and data[0]["payouts"][0]["rateCents"] == 100
    assert data[0]["platforms"] == c["platforms"] and "bucket" not in str(data[0]["metrics"])
    # The long text is not on the page: not a campaign to go by.
    cut = [s.replace("ad:T", "ae:T") for s in scripts]
    assert _node(f"return s.contentRewards({{}}).data({json.dumps(cut)}, {json.dumps(c['uuid'])})") is None
    # Nor is the text of a longer id that ends like it.
    longer = [s.replace("ad:T", "1ad:T") for s in scripts]
    assert _node(f"return s.contentRewards({{}}).data({json.dumps(longer)}, {json.dumps(c['uuid'])})") is None
    names = [["$5 A", "$5  A "], ["A", "B"], ["", ""], [None, ""]]
    assert _node(f"return {json.dumps(names)}.map(([a, b]) => s.sameName(a, b))") == [True, False, False, False]


def test_robot_checks_are_known_and_a_silent_badge_is_not_one():
    frames = {"https://challenges.cloudflare.com/cdn-cgi/challenge-platform/x": True,
              "https://newassets.hcaptcha.com/captcha/v1/x": True,
              "https://www.google.com/recaptcha/api2/anchor?ar=1&size=normal": True,
              "https://www.google.com/recaptcha/api2/anchor?ar=1&size=invisible&cb=1": False,
              "https://www.youtube.com/embed/x": False, "about:blank": False}
    assert _node(f"return {json.dumps(list(frames))}.map(s.isCheckFrame)") == list(frames.values())
    titles = {"Just a moment...": True, "Attention Required! | Cloudflare": True, "Verify you are human": True,
              "Just a momentous campaign": False, "$5,000 Human Verify Campaign": False}
    assert _node(f"return {json.dumps(list(titles))}.map(s.isCheckTitle)") == list(titles.values())


def test_it_presses_two_buttons_and_types_one_thing():
    source = _read("campaignBrowser.ts")
    assert re.findall(r"this\.press\(this\.site\.words\.(\w+)", source) == ["join", "submit", "submit"]
    assert source.count(".click(") == 1 and source.count(".fill(") == 1 and ".fill(url)" in source
    for never in (".type(", ".keyboard", ".mouse", "dispatchEvent", "addInitScript", "setExtraHTTPHeaders", "userAgent",
                  "ignoreDefaultArgs", "AutomationControlled", "stealth", "cookies(", "storageState", "connectOverCDP"):
        assert never not in source, never
    assert "chromiumSandbox: true" in source and "headless: !minimised" in source
    # Loaded at the first job, never at the app's start, and nothing is logged.
    assert re.search(r"^import type .* from 'playwright-core'$", source, re.M)
    assert not re.search(r"^import (?!type).*playwright-core", source, re.M)
    assert "console." not in source


def test_the_app_starts_it_and_closes_it_on_every_way_out():
    index = _read("index.ts")
    assert "setupCampaignBrowser({ apiPort: API_PORT, bridgeSecret: BRIDGE_SECRET, heard: allDay.heard })" in index
    assert index[index.index("app.on('window-all-closed'"):].count("closeCampaignBrowser()") == 2
    assert "ipcRenderer.invoke('campaign-browser:box', open)" in \
        (UI / "src" / "preload" / "index.ts").read_text(encoding="utf-8")
    package = json.loads((UI / "package.json").read_text(encoding="utf-8"))
    assert package["dependencies"]["playwright-core"] == "1.66.1"
    # Its own windows stay out of the installer: never used, and full of others' work.
    assert '"!node_modules/playwright-core/lib/vite/**"' in (UI / "electron-builder.yml").read_text(encoding="utf-8")
    assert "external: ['playwright-core']" in (UI / "electron.vite.config.ts").read_text(encoding="utf-8")
