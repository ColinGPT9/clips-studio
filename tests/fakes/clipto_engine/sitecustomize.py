"""Points a real engine at the stand-in channel of clipto_world.py.

Python loads this file by itself when its folder is on PYTHONPATH
(World.env does that). It gives one watched platform, Twitch, a channel list,
a video's facts and its file from the stand-in, and changes nothing else: the
app has no switch for it. Without CLIPTO_WORLD_FEED it does nothing.
"""

import importlib.util
import json
import os
import shutil
import sys
import urllib.parse
import urllib.request

FEED = os.environ.get("CLIPTO_WORLD_FEED", "")


def _ask(what: str, url: str) -> dict:
    query = urllib.parse.urlencode({"url": url})
    with urllib.request.urlopen(f"{FEED}/{what}?{query}", timeout=10) as answer:
        return json.load(answer)


def _channel_feed(module) -> None:
    def extract(url, *, flat, size=15):
        return _ask("listing" if flat else "info", url)

    module._extract = extract


def _twitch(module) -> None:
    def download(url, output_dir, vertical=False):
        from core.models import DownloadedVideo

        info = _ask("info", url)
        video_id = module.extract_vod_id(url)
        output_dir.mkdir(parents=True, exist_ok=True)
        to = output_dir / f"{video_id}.mp4"
        shutil.copyfile(info["file"], to)
        return DownloadedVideo(video_id, info["title"], to, info["duration"], info["channel"])

    module.download = download


def _ytdlp(module) -> None:
    module.extract_info = lambda url, *_args, **_kw: _ask("info", url)


PATCHES = {"sources.channel_feed": _channel_feed, "sources.twitch": _twitch, "sources.ytdlp_common": _ytdlp}


class _Finder:
    busy = False

    def find_spec(self, name, path=None, target=None):
        if name not in PATCHES or self.busy:
            return None
        self.busy = True
        try:
            spec = importlib.util.find_spec(name)
        finally:
            self.busy = False
        run = spec.loader.exec_module

        def exec_module(module):
            run(module)
            PATCHES[name](module)

        spec.loader.exec_module = exec_module
        return spec


if FEED.startswith("http://127.0.0.1:"):
    sys.meta_path.insert(0, _Finder())
