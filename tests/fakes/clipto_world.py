"""Everything Clipto Mining talks to, on 127.0.0.1: the campaign sites, the
Content Rewards connection, WoopSocial, and a channel that posts videos.

    python tests/fakes/clipto_world.py --ports 9500 --video some.mp4

starts it for the desktop rounds and prints the environment for the engine and
the desktop app. A new video is posted, and its state asked, over HTTP:

    curl -X POST 127.0.0.1:9514/post -d '{"channel": "moonpetal", "title": "Late night stream"}'
    curl 127.0.0.1:9514/state

In a test: `with World(video=path) as world: world.post("moonpetal", "...")`.
"""

from __future__ import annotations

import argparse
import json
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from fakes.campaign_sites_standin import CampaignSites, examples  # noqa: E402
from fakes.content_rewards_standin import ContentRewards  # noqa: E402
from fakes.vyro_standin import campaign as vyro_campaign  # noqa: E402
from fakes.woopsocial_standin import WoopSocialStandIn  # noqa: E402


class ChannelFeed:
    """A Twitch channel's past broadcasts, as yt-dlp lists them
    (clipto_engine/sitecustomize.py asks here instead)."""

    def __init__(self, port: int = 0, *, video: str = "", state=None):
        self.lock = threading.RLock()
        self.video = str(video)
        self.videos: list[dict] = []
        self.asked: list[str] = []
        self.state = state or (lambda: {})
        self._server = ThreadingHTTPServer(("127.0.0.1", port), self._handler())
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}"

    def post(self, channel: str, title: str, *, seconds: float = 400, file: str = "", live: bool = False,
             ago: float = 0) -> str:
        """A new video on a channel; its address."""
        with self.lock:
            number = 2_100_000_001 + len(self.videos)
            url = f"https://www.twitch.tv/videos/{number}"
            self.videos.insert(0, {"id": f"v{number}", "url": url, "title": title, "channel": channel, "uploader": channel,
                                   "duration": seconds, "timestamp": time.time() - ago, "is_live": live,
                                   "file": str(file or self.video)})
        return url

    def _handler(feed):
        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def answer(self, payload, status: int = 200) -> None:
                raw = json.dumps(payload, default=str).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def do_GET(self):
                where = urllib.parse.urlsplit(self.path)
                url = dict(urllib.parse.parse_qsl(where.query)).get("url", "")
                with feed.lock:
                    if where.path == "/state":
                        return self.answer(feed.state())
                    feed.asked.append(self.path)
                    if where.path == "/listing":
                        channel = urllib.parse.urlsplit(url).path.split("/")[1].lower()
                        return self.answer({"entries": [v for v in feed.videos if v["channel"].lower() == channel]})
                    one = next((v for v in feed.videos if v["url"] == url), None)
                    return self.answer(one or {}, 200 if one else 404)

            def do_POST(self):
                given = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                self.answer({"url": feed.post(given.pop("channel"), given.pop("title"), **given)})

        return Handler

    def start(self) -> ChannelFeed:
        threading.Thread(target=self._server.serve_forever, args=(0.05,), daemon=True).start()
        return self

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()


class World:
    """All of it together, Vyro too (`sites.vyro`). `ports`: the first of 15 for
    a desktop round, as 9500, or 0 for any free ones."""

    def __init__(self, ports: int = 0, *, video: str = "", person: bool = True, publish_after: float = 5.0):
        at = (lambda n: ports + n) if ports else (lambda n: 0)
        self.sites = CampaignSites(at(0))
        self.cr = ContentRewards(at(10), sites=self.sites)
        # A plain browser window has nobody to press its buttons.
        self.sites.person = person
        self.sites.vyro.person = person
        self.cr.person = "write" if person else ""
        self.woop = WoopSocialStandIn(at(12))
        self.woop.publish_after = publish_after
        self.feed = ChannelFeed(at(14), video=video, state=self.state)
        self.post = self.feed.post

    def __enter__(self) -> World:
        for one in (self.sites, self.cr, self.woop, self.feed):
            one.start()
        return self

    def __exit__(self, *_exc) -> None:
        for one in (self.feed, self.woop, self.cr, self.sites):
            one.stop()

    def env(self) -> dict[str, str]:
        """For the engine and the desktop app, over what they have."""
        return {**self.sites.env(), **self.cr.env(), "CLIPS_KITTY_TEST_WOOPSOCIAL_URL": self.woop.url,
                "CLIPTO_WORLD_FEED": self.feed.url, "PYTHONPATH": str(HERE / "clipto_engine")}

    def state(self) -> dict:
        """What reached the outside: joins, posts, links."""
        vyro = self.sites.vyro
        with self.sites.lock, vyro.lock, self.cr.lock, self.woop.lock:
            return {"vyro": {"joins": list(vyro.joins), "links": [s["url"] for s in vyro.submissions],
                             "presses": [p["text"] for p in vyro.presses], "asked": len(vyro.log)},
                    "joins": list(self.sites.joins), "form_links": list(self.sites.submissions),
                    "links": [{"url": s["post"]["url"], "status": s["status"]} for s in self.cr.submissions],
                    "posts": [{"id": p["id"], "schedule": p["schedule"], "text": p["content"][0].get("text", ""),
                               "sent": [{k: c.get(k) for k in ("platform", "deliveryStatus", "externalPostUrl")}
                                        for c in p["socialAccountPosts"]]} for p in self.woop.posts.values()],
                    "calls": [name for name, _args in self.cr.calls], "asked_feed": len(self.feed.asked),
                    "asked_sites": len(self.sites.log)}


def main() -> None:
    parser = argparse.ArgumentParser(description="Clipto Mining's stand-ins, on this computer only.")
    parser.add_argument("--ports", type=int, default=9500)
    parser.add_argument("--video", default="", help="the file every new video of the channel is")
    parser.add_argument("--publish-after", type=float, default=5.0)
    args = parser.parse_args()
    with World(args.ports, video=args.video, publish_after=args.publish_after) as world:
        world.sites.add(*examples())
        world.sites.vyro.add(vyro_campaign("Moonpetal Night Clips", brief=[
            ("Content to use", ["https://www.twitch.tv/moonpetal"]), ("Hashtags", ["#moonpetal #VyroPartner"])]))
        print("\n".join(f"{name}={value}" for name, value in world.env().items()), flush=True)
        threading.Event().wait()


if __name__ == "__main__":
    main()
