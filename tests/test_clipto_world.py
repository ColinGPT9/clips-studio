"""The stand-ins for a whole run of Clipto Mining (tests/fakes/clipto_world.py)
play their part: an engine started with their environment sees the channel's
new video, gets its file, and reaches nothing but this computer."""

import json
import os
import subprocess
import sys
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

pytest.importorskip("yt_dlp")
from fakes.clipto_world import World

ROOT = Path(__file__).resolve().parent.parent
LOOK = """
import json, sys
from pathlib import Path
from sources import channel_feed, dispatch
[one] = channel_feed.latest("twitch", "moonpetal")
got = dispatch.download(one.url, Path(sys.argv[1]))
print(json.dumps([one.title, one.video_id, channel_feed.readiness(one.url, 180).state, got.path.name, got.path.read_bytes().decode(), got.channel]))
"""


def _python(env: dict, *args: str) -> list:
    done = subprocess.run([sys.executable, "-c", LOOK, *args], cwd=ROOT, env={**os.environ, **env}, capture_output=True,
                          text=True, encoding="utf-8", timeout=120)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.splitlines()[-1])


def test_a_new_video_is_seen_and_downloaded(tmp_path):
    video = tmp_path / "stream.mp4"
    video.write_bytes(b"a stream")
    with World(video=str(video)) as world:
        world.post("moonpetal", "Late night stream")
        world.post("somebody_else", "Not this one")
        env = world.env()
        assert all(urllib.parse.urlsplit(v).hostname == "127.0.0.1" for k, v in env.items() if k != "PYTHONPATH")
        assert _python(env, str(tmp_path / "out")) == ["Late night stream", "tw_2100000001", "ready", "tw_2100000001.mp4",
                                                       "a stream", "moonpetal"]
        with urllib.request.urlopen(world.feed.url + "/state") as answer:
            state = json.load(answer)
        assert state["joins"] == state["posts"] == state["links"] == [] and state["asked_sites"] == 0
