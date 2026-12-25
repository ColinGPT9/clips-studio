"""A library with Clipto Mining's videos in it, written straight in: the part
that makes them is server/clipto.py's. Names are made up.

Rig: the stand-in for Content Rewards, a clock both use, and a Links worker.
`post()` makes a watched channel's video with one clip that is live."""

import time
import urllib.parse
from datetime import datetime, timezone

from campaign_fake import FakePublisher, link

from campaigns import content_rewards as cr
from campaigns.discord_oauth import PendingSignIns
from core.state import StateDB
from server import clipto_links as cl

CREATED = "2026-12-06T02:03:30Z"


class Ended(BaseException):
    """The engine is ended right here."""


def made_for_campaign(db, clip: int) -> None:
    """Mark a clip's posts as its campaign's own, as the campaign's send does."""
    db.conn.execute("UPDATE clip_publishes SET campaign_id = (SELECT clipto_campaign_id FROM watch_items w "
                    "WHERE w.video_id = clip_publishes.video_id) WHERE clip_id = ?", (clip,))
    db.conn.commit()


class CampaignPublisher(FakePublisher):
    """The campaign's own send."""

    def publish(self, clip_id: int, platforms, **kw) -> str:
        sent = super().publish(clip_id, platforms, **kw)
        made_for_campaign(self.db, clip_id)
        return sent


class FakeBridge:
    """The background browser: what submit_page answers, in order; the last
    one stays. A callable runs, and gives the answer."""

    def __init__(self, *answers):
        self.answers = list(answers) or [{"state": "in", "text": ""}]
        self.pressed: list[dict] = []

    def call(self, name, browser, /, *, wait=0.0, **args):
        assert name == "submit_page" and set(args) == {"uuid", "name", "url"}
        self.pressed.append({"browser": browser, **args})
        said = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if callable(said):
            said = said(args["url"])
        if isinstance(said, BaseException):
            raise said
        return said


class Rig:
    def __init__(self, tmp_path, server):
        self.dir, self.server = tmp_path, server
        self.now = float(int(time.time()))
        server.clock = lambda: self.now
        self.db = StateDB(tmp_path / "state.db")
        self.events: list[dict] = []
        self.bridge = FakeBridge()
        self.videos = 0
        self.links = self.worker()

    def worker(self, **kw) -> cl.Links:
        kw = {"bridge": lambda: self.bridge, "emit": self.events.append, "clock": lambda: self.now, **kw}
        return cl.Links(self.dir, **kw)

    def sign_in(self, choose: str = "write") -> cr.SignIn:
        http, pending = cr.Http(), PendingSignIns()
        back = self.server.approve(cr.start_sign_in(self.dir, http, pending, port=8765, now=self.now), choose=choose)
        q = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(back).query))
        done = cr.finish_sign_in(self.db, self.dir, http, pending, state=q["state"], code=q["code"], iss=q["iss"],
                                 now=self.now)
        self.db.set_clipto_signin("site", "ok")
        return done

    def campaign(self, name: str = "Example Creator Clipping", *, there: bool = True, open_to_api: bool = True) -> int:
        """A campaign the app joined. `there`: the site knows it as joined."""
        if there:
            self.server.join(name, created=CREATED, open_to_api=open_to_api)
        return self.db.keep_site_campaign("content_rewards", f"uuid-{name}", name, facts={"created": CREATED},
                                          method="content_rewards", join_state="joined", checked_at=self.now)

    def video(self, campaign: int, *, clips: int = 1, state: str = "campaign", watch: int = 0) -> tuple[int, list[int]]:
        """A watched channel's video for `campaign`: its item and its clips."""
        self.videos += 1
        n = self.videos
        self.db.upsert_video(f"vid{n}", title="Example stream", channel_name="Example Creator")
        made = [self.db.add_clip(f"vid{n}", 40.0 * i, 40.0 * i + 30, 90, "hook", title="A great moment")
                for i in range(clips)]
        watch = watch or self.db.insert_watch("youtube", f"UC{n}", clipto="on")
        self.db.insert_watch_item(f"vid{n}", watch_id=watch, state="done", clipto_state=state,
                                  clipto_campaign_id=campaign)
        item = self.db.conn.execute("SELECT id FROM watch_items WHERE video_id = ?", (f"vid{n}",)).fetchone()["id"]
        return item, made

    def post(self, campaign: int, platform: str = "youtube") -> str:
        """A clip that is live, and its link."""
        _item, (clip,) = self.video(campaign)
        url = link(platform, self.videos)
        CampaignPublisher(self.db).publish(clip, [platform], state="published", url=url)
        return url

    def look(self, times: int = 1, *, apart: float = 5) -> None:
        for n in range(times):
            if n:
                self.now += apart
            self.links.look(self.db)

    def until(self, seconds: float, *, every: float = 5) -> None:
        """Look every few seconds for this long."""
        end = self.now + seconds
        while self.now < end:
            self.now += every
            self.links.look(self.db)

    def row(self, url: str = ""):
        rows = self.rows()
        return next(r for r in rows if r["post_url"] == url) if url else rows[-1]

    def rows(self) -> list:
        return self.db.conn.execute("SELECT * FROM campaign_submissions ORDER BY id").fetchall()

    def put_in_elsewhere(self, url: str) -> None:
        """Their list gets the post without the app hearing of it."""
        with self.server.lock:
            other = next((c for c in self.server.campaigns if c["name"] == "Other round"), None)
        self.server._new((other or self.server.join("Other round"))["id"], url)


def stamp(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
