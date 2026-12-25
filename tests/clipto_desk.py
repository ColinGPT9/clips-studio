"""A watched channel with Clipto Mining on, from its new video to its posts:
the real watcher, look-up, decisions and posting, with the campaign sites and
the publisher as stand-ins and a clock that only moves when told. Everybody is
made up. The deciding thread's looks are called from here, one at a time.

`Killer` ends the engine at a chosen write to the library, before or after it."""

import sqlite3
import time
from types import SimpleNamespace

from fakes.campaign_sites_standin import campaign
from test_automation import Env
from test_woopsocial_once import FakeWoop

from campaigns.lookup import Lookup, Web
from core import queue
from core.state import StateDB
from server import clipto, woopsocial_service
from server.clipto_bridge import BrowserError
from sources.channel_feed import NewSourceVideo, Readiness

CHANNEL = "moonpetal"
RULES = ("Your captions must use the hashtag: #moonpetal", "Logos of any kind are not allowed.")


class Ended(BaseException):
    """The engine is ended right here."""


class Killer:
    """Counts the commits that change something, and ends the engine at one.
    From then on nothing reaches the library, so no clean-up on the way out
    runs either, as when a process is killed. `alive()`: the next start."""

    def __init__(self, monkeypatch):
        self.count, self.at, self.after, self.dead = 0, 0, False, False
        killer, connect = self, sqlite3.connect

        class Connection(sqlite3.Connection):
            def execute(self, *a):
                killer.check()
                return super().execute(*a)

            def commit(self):
                killer.check()
                if not self.in_transaction:
                    return super().commit()
                killer.count += 1
                here = killer.count == killer.at
                if here and not killer.after:
                    self.rollback()
                else:
                    super().commit()
                if here:
                    killer.dead = True
                    raise Ended

        monkeypatch.setattr(sqlite3, "connect", lambda *a, **kw: connect(*a, factory=Connection, **kw))

    def check(self) -> None:
        if self.dead:
            raise Ended

    def alive(self) -> None:
        self.at, self.dead = 0, False


class Browser:
    """The background browser, on the stand-in's own data."""

    def __init__(self, sites):
        self.sites, self.asked, self.fail, self.ends, self.knows = sites, [], {}, "", True

    def rest_left(self, site, uuid):
        return 0.0

    def call(self, job, browser, /, *, wait=0.0, uuid="", name=""):
        self.asked.append(job)
        if said := self.fail.get(job):
            raise BrowserError(said.pop(0) if isinstance(said, list) else said)
        if job == "check_sign_in":
            return {"signed_in": self.knows}
        one = self.sites.campaigns[uuid]
        if job == "join":
            if self.ends == "before":
                self.ends = ""
                raise Ended
            if uuid not in self.sites.joined:
                self.sites.joins.append(uuid)
                self.sites.joined.add(uuid)
            if self.ends == "after":
                self.ends = ""
                raise Ended
            return {"state": "joined"}
        joined = uuid in self.sites.joined
        data = {k: v for o in reversed(self.sites.objects(one)) for k, v in o.items()}
        lines = [one["name"], *(one["hidden_rules"] if joined else ["Join to unlock"])]
        return {"joined": joined, "campaign": data, "lines": lines}


def moonpetal(name="Moonpetal Clipping Campaign", rules=RULES, **more):
    return campaign(name, description="Clips from Moonpetal's streams.",
                    reach={"slug": "Moonpetal", "powered_by": "Moonpetal", "requirements": list(rules),
                           "links": ["https://www.twitch.tv/moonpetal"]}, **more)


class Desk:
    """`start()` again is the engine after an end: only the library is left."""

    def __init__(self, tmp_path, monkeypatch, sites, *, platforms=("youtube", "tiktok")):
        self.dir, self.sites, self.patch, self.now = tmp_path, sites, monkeypatch, time.time()
        self.feed, self.platforms = None, list(platforms)
        for name, value in sites.env().items():
            monkeypatch.setenv(name, value)
        self.woop, self.browser, self.sent = FakeWoop(), Browser(sites), []
        self.woop.install(monkeypatch)
        monkeypatch.setattr(clipto, "_keep_running", lambda watcher: None)
        monkeypatch.setattr(clipto, "ROOM", 0)
        self.start()
        self.env.enable()
        self.env.feed.listings[CHANNEL] = []
        self.watch = self.env.add(CHANNEL, "twitch")["id"]
        self.settings(mode="ask")
        self.run(lambda d: d.set_watch(self.watch, clipto="on"))
        for half in ("site", "api"):
            self.run(lambda d, half=half: d.set_clipto_signin(half, "ok"))
        self.env.watcher.tick()

    def start(self) -> None:
        with clipto._lock:
            clipto._sending.clear()
        self.env = Env(self.dir, feed=self.feed)
        self.feed, self.env.now = self.env.feed, self.now

        def publish(d, **kwargs):
            self.sent.append(kwargs)
            return woopsocial_service.publish_clips(d, self.dir, once=True, **kwargs)

        watcher = self.env.watcher
        watcher._publisher, watcher._clock = publish, lambda: self.now
        look = Lookup(Web("9.9.9", every=0), now=lambda: self.now)
        watcher.clipto = SimpleNamespace(bridge=self.browser, look=look, runner=None, stop=lambda: None)
        self.runner = clipto.Runner(watcher)
        self.run(lambda d: woopsocial_service.reconcile_sending(d, self.dir, older_than=0))

    def run(self, fn):
        return self.env.run(fn)

    def settings(self, **publish) -> None:
        said = self.env.client.patch(f"/automation/watches/{self.watch}", json={"publish": {
            "platforms": self.platforms, **publish}})
        assert said.status_code == 200, said.text

    def set(self, **fields) -> None:
        self.run(lambda d: d.set_watch(self.watch, **fields))

    def post(self, vid="v1", *, seconds=3600) -> str:
        """The channel puts a new video up."""
        url = f"https://www.twitch.tv/videos/{vid}"
        self.feed.listings.setdefault(CHANNEL, []).insert(
            0, NewSourceVideo("twitch", CHANNEL, vid, url, f"Stream {vid}", self.now))
        self.feed.ready[url] = Readiness("ready", duration=seconds)
        return vid

    def tick(self) -> None:
        self.env.now = self.now
        self.env.watcher.tick()

    def look(self) -> None:
        self.run(self.runner.look)

    def round(self, seconds=0.0) -> None:
        self.now += seconds
        self.tick()
        self.look()
        self.tick()

    def until(self, seconds: float, *, every: float) -> None:
        end = self.now + seconds
        while self.now < end:
            self.round(every)

    def item(self, vid="v1"):
        return self.run(lambda d: d.conn.execute("SELECT * FROM watch_items WHERE video_id = ?", (vid,)).fetchone())

    def jobs(self):
        return self.env.jobs()

    def work(self, vid="v1", *, clips=((0, 30, 90), (60, 95, 80)), status="done") -> None:
        """The worker makes the clips of a job that waits. Again changes nothing."""
        job = self.run(lambda d: d.job_for_video(vid, ("queued", "running")))
        if job is None:
            return
        for i, (start, end, score) in enumerate(clips if status == "done" else ()):
            path = self.dir / f"{vid}_{i}.mp4"
            path.write_bytes(b"clip")
            self.run(lambda d, s=start, e=end, n=score, p=path: (d.upsert_video(vid, title="t"), d.add_clip(
                vid, s, e, n, "hook", title=f"Moment {s}", path=str(p))))
        self.env.finish(vid, status)

    def whole(self) -> None:
        """From found to posted, or as far as it gets."""
        self.round(16 * 60)
        self.round(60)
        self.work()
        self.round(60)

    def campaign(self):
        return self.run(lambda d: d.conn.execute("SELECT * FROM campaigns WHERE site != ''").fetchone())

    def queued(self) -> bool:
        return self.item()["state"] == "queued" and not self.run(lambda d: queue.is_paused(d))

    def restart(self) -> None:
        self.start()


def db_of(desk) -> StateDB:
    return StateDB(desk.dir / "state.db")
