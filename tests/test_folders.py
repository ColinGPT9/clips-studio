"""Watched folders (server/folders.py): a finished recording is clipped once.

The promises pinned here: what was already in the folder is listed and never
clipped by itself, a recording still being written is left alone, one saved as
MKV and MP4 is clipped once, a restart at any point carries on, the files in
the folder are never touched, and no campaign is ever reached from a folder.
"""

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import own_files, queue
from core.paths import local_video_id, picked_file
from core.state import StateDB
from server import automation, folders
from sources.channel_feed import Channel, Readiness

OLD = time.time() - 30 * 24 * 3600
SECRET = "the-secret-of-the-apps-window"


class Feed:
    """No recording may ever reach the channel feed."""

    def resolve(self, platform, text):
        return Channel(platform, text, f"Channel {text}")

    def latest(self, platform, key):
        assert platform != folders.PLATFORM
        return []

    def readiness(self, url, min_seconds=0):
        assert not url.startswith("local:") and url
        return Readiness("ready", duration=3600)


class Worker:
    def notify(self):
        pass

    def progress_snapshot(self, job_id):
        return {"percent": 50}


class Broadcaster:
    def publish(self, event):
        pass


def fake_probe(path):
    """The test files say what they are: "60 h264 1920x1080"."""
    try:
        seconds, codec, size = Path(path).read_text(encoding="utf-8").split("\n")[0].split()
        width, height = size.split("x")
        return {"codec": "" if codec == "none" else codec, "width": int(width), "height": int(height),
                "seconds": float(seconds)}
    except ValueError:
        return {}


class Env:
    def __init__(self, tmp_path):
        self.dir = tmp_path / "Recordings"
        self.dir.mkdir(exist_ok=True)
        self.data = tmp_path / "data"
        self.data.mkdir(exist_ok=True)
        self.now = time.time()
        self.open: set[str] = set()
        self.published: list[dict] = []
        self.start()

    def start(self):
        """The app, started: also what a restart is, on the same database."""
        app = FastAPI()
        self.watcher = automation.install(
            app, db=self.db, worker=Worker(), broadcaster=Broadcaster(), options_from=dict, feed=Feed(),
            clock=lambda: self.now, publisher=self.publisher, data_dir=self.data, session_secret=SECRET)
        self.folders = self.watcher.folders
        self.folders._probe = fake_probe
        self.folders._is_open = lambda path: os.path.basename(path) in self.open
        self.folders._in_background = False
        self.client = TestClient(app, base_url="http://127.0.0.1")

    def publisher(self, d, **kwargs):
        self.published.append(kwargs)
        return {"started": [{"clip_id": c} for c in kwargs["clip_ids"]], "skipped": []}

    def db(self):
        return StateDB(self.data / "state.db")

    def run(self, fn):
        d = self.db()
        try:
            return fn(d)
        finally:
            d.close()

    def put(self, name, seconds=600, more="", codec="h264", size="1920x1080", at=None):
        """A file as a recorder leaves it. Its time is long ago, so nothing
        here depends on how fast the test runs."""
        path = self.dir / name
        path.write_text(f"{seconds} {codec} {size}\n{name}{more}", encoding="utf-8")
        self.stamp = getattr(self, "stamp", OLD) + 60
        os.utime(path, (at or self.stamp, at or self.stamp))
        return path

    def add(self, **body):
        got = self.client.post("/automation/folders", json={"path": str(self.dir), **body})
        assert got.status_code == 200, got.text
        return got.json()

    def look(self, times=1):
        for _ in range(times):
            self.now += folders.LOOK_SECONDS
            self.folders.tick()
            self.watcher.tick()

    def settle(self):
        self.look(6)

    def items(self, watch_id=1, already_there=False):
        got = self.client.get(f"/automation/folders/{watch_id}/recordings",
                              params={"already_there": already_there, "limit": 200}).json()["items"]
        return {i["file"]: i for i in got}

    def status(self, name):
        item = {**self.items(already_there=True), **self.items()}[name]
        return item["status"], item["reason"]

    def jobs(self):
        return self.run(lambda d: [dict(r) for r in d.list_jobs(limit=1000)])

    def finish_job(self):
        """The worker made the clips of the job that is queued."""
        def done(d):
            job = d.list_jobs(statuses=("queued",))[0]
            d.set_job(job["id"], status="done")
            d.set_video_status(job["video_id"], "done")
        self.run(done)

    def clipped(self):
        return [j["title"] for j in reversed(self.jobs())]


@pytest.fixture
def env(tmp_path, monkeypatch):
    from video import encoding

    def bring_in(src, dest, codec):
        shutil.copyfile(src, dest)
        return True

    monkeypatch.setattr(encoding, "import_local_source", bring_in)
    monkeypatch.setattr(folders, "SPARE_BYTES", 0)
    return Env(tmp_path)


# ---- what was already there ----------------------------------------------------


def test_a_new_recording_is_clipped_and_what_was_there_is_only_listed(env):
    env.put("old one.mp4")
    env.put("old two.mkv")
    added = env.add()
    assert added["enabled"] and added["path"] == str(env.dir) and added["counts"] == {"baseline": 2}
    assert list(env.items(already_there=True)) == ["old two.mkv", "old one.mp4"]  # newest first
    env.put("today.mp4")
    env.put("notes.txt")
    env.settle()
    assert env.clipped() == ["today"]
    job = env.jobs()[0]
    path = picked_file(str(env.dir / "today.mp4"), folders.SUFFIXES)
    assert job["video_id"] == local_video_id(path[0], path[2])  # as POST /videos/local names it
    payload = json.loads(job["payload"])
    assert payload["url"] == f"local:{job['video_id']}" and payload["origin"] == "watch"
    assert (env.data / "downloads" / f"{job['video_id']}.mp4").read_text() == (env.dir / "today.mp4").read_text()


def test_one_click_clips_a_recording_that_was_already_there(env):
    env.put("old.mkv")
    env.add()
    item = env.items(already_there=True)["old.mkv"]
    assert item["status"] == "earlier" and item["url"] == ""
    assert env.client.post(f"/automation/items/{item['id']}/queue").status_code == 200
    env.look(2)
    assert env.clipped() == ["old"]
    assert json.loads(env.jobs()[0]["payload"])["origin"] == "manual"


def test_a_click_works_while_the_folder_is_off(env):
    env.put("old.mkv")
    env.add()
    env.client.patch("/automation/watches/1", json={"enabled": False})
    env.put("while off.mkv")
    item = env.items(already_there=True)["old.mkv"]
    env.client.post(f"/automation/items/{item['id']}/queue")
    env.settle()
    assert env.clipped() == ["old"]


def test_switched_on_again_everything_there_was_already_there(env):
    env.add()
    env.put("waiting.mkv")
    env.look()
    env.client.patch("/automation/watches/1", json={"enabled": False})
    env.put("while off.mkv")
    env.settle()
    env.client.patch("/automation/watches/1", json={"enabled": True})
    env.put("after.mkv")
    env.settle()
    assert env.clipped() == ["after"]
    assert set(env.items(already_there=True)) == {"waiting.mkv", "while off.mkv"}


def test_the_activity_list_claims_nothing_about_what_was_clipped(env):
    env.add()
    env.put("one.mkv")
    env.settle()
    env.finish_job()
    env.look()
    env.client.patch("/automation/watches/1", json={"enabled": False})
    env.client.patch("/automation/watches/1", json={"enabled": True})
    env.look()
    said = [e["text"] for e in env.watcher.activity()["events"]]
    assert "Now watching the folder Recordings. What is in it already is only listed." in said
    assert "Now watching the folder Recordings." in said  # empty when it was added
    assert "\u201cone\u201d gave no clips." in said and not any("are ready" in s for s in said)


def test_a_click_on_a_file_that_is_gone_says_so(env):
    env.put("old.mkv").with_name("old.mkv")
    env.add()
    item = env.items(already_there=True)["old.mkv"]
    (env.dir / "old.mkv").unlink()
    got = env.client.post(f"/automation/items/{item['id']}/queue")
    assert got.status_code == 409 and "isn't in the folder" in got.json()["detail"]


# ---- finished or not -------------------------------------------------------------


def test_a_growing_recording_waits_until_it_stops(env):
    env.add()
    for n in range(20):
        env.put("live.mkv", more="x" * n)
        env.look()
        assert env.status("live.mkv") == ("waiting_for_video", "")
    assert env.clipped() == []
    env.settle()
    assert env.clipped() == ["live"]


def test_a_paused_recording_waits_however_long_the_pause_is(env):
    """It grew, stands still, and OBS still has it: after a restart too."""
    env.add()
    env.put("game.mkv")
    env.open.add("game.mkv")
    env.look(2)
    env.put("game.mkv", more="and on")
    env.look(2)
    env.put("short.mp4", seconds=30)
    for _ in range(3):
        env.look(60)  # a quarter of an hour each
        assert env.status("game.mkv") == ("waiting_for_video", "")
        assert env.status("short.mp4") == ("waiting_for_queue", folders.HOLD)
        env.start()
    env.open.clear()
    env.settle()
    assert env.clipped() == ["game"]


def test_a_file_a_program_has_open_waits_and_after_ten_minutes_says_so(env):
    """Nothing was added to it since it was first seen: no recording."""
    env.add()
    env.put("paused.mkv")
    env.open.add("paused.mkv")
    env.look(30)
    assert env.status("paused.mkv")[0] == "waiting_for_video"
    env.look(20)
    assert env.status("paused.mkv") == ("error", folders.STILL_OPEN)
    env.put("paused.mkv", more="and on")  # recording again
    env.look()
    assert env.status("paused.mkv")[0] == "waiting_for_video"
    env.open.clear()
    env.settle()
    assert env.clipped() == ["paused"]


def test_a_program_that_lets_go_after_ten_minutes_is_noticed(env):
    env.add()
    env.put("a.mkv")
    env.open.add("a.mkv")
    env.look(50)
    env.open.clear()
    env.settle()
    assert env.clipped() == ["a"]


@pytest.mark.parametrize("text, reason", [
    ("garbage", folders.BROKEN), ("60 none 0x0", folders.NO_PICTURE), ("0 h264 1920x1080", folders.NO_LENGTH)])
def test_an_unreadable_file_is_left_alone_until_it_changes(env, text, reason):
    env.add()
    bad = env.put("bad.mp4")
    bad.write_text(text)
    os.utime(bad, (OLD, OLD))
    env.look(30)
    assert env.status("bad.mp4")[0] == "waiting_for_video"
    env.look(20)
    assert env.status("bad.mp4") == ("error", reason)
    calls = []
    env.folders._probe = lambda p: calls.append(p) or fake_probe(p)
    env.look(10)
    assert calls == []
    env.put("bad.mp4")
    env.settle()
    assert env.clipped() == ["bad"]


def test_a_person_can_try_a_recording_without_a_length(env):
    """What a crash leaves in an MKV: it plays, but says no length."""
    env.put("crash.mkv", seconds=0)
    env.add()
    env.client.post(f"/automation/items/{env.items(already_there=True)['crash.mkv']['id']}/queue")
    env.look(2)
    assert env.clipped() == ["crash"]


def test_a_file_that_changes_while_it_is_read_is_not_used(env, monkeypatch):
    from video import encoding

    env.add()
    env.put("hybrid.mp4")
    once = []

    def bring_in(src, dest, codec):
        shutil.copyfile(src, dest)
        if not once:
            once.append(env.put("hybrid.mp4", more="the index"))
        return True

    monkeypatch.setattr(encoding, "import_local_source", bring_in)
    while not once:
        env.look()
    assert env.status("hybrid.mp4")[0] == "waiting_for_video"
    assert list((env.data / "downloads").iterdir()) == [] and env.jobs() == []
    env.settle()
    assert env.clipped() == ["hybrid"]


# ---- pairs -------------------------------------------------------------------------


@pytest.mark.parametrize("first, second", [("a.mkv", "a.mp4"), ("a.mp4", "a.mkv"), ("a.mkv", "a.mov")])
def test_the_same_recording_as_mkv_and_mp4_is_clipped_once(env, first, second):
    env.add()
    env.put(first, seconds=600)
    env.put(second, seconds=601.5)
    env.settle()
    done = next(n for n in (first, second) if not n.endswith(".mkv"))
    other = first if done == second else second
    assert len(env.jobs()) == 1
    assert env.status(done)[0] == "queued"
    assert env.status(other) == ("skipped", f"The same recording as {done}.")


def test_the_mkv_waits_for_an_mp4_that_is_still_made(env):
    env.add()
    env.put("a.mkv")
    for n in range(8):
        env.put("a.mp4", more="x" * n)
        env.look()
    assert env.jobs() == []
    env.settle()
    assert env.status("a.mp4")[0] == "queued" and env.status("a.mkv")[0] == "skipped"


def test_an_mp4_that_never_becomes_readable_leaves_the_mkv(env):
    env.add()
    env.put("a.mkv")
    env.put("a.mp4").write_text("broken")
    os.utime(env.dir / "a.mp4", (OLD, OLD))
    env.look(60)
    assert env.status("a.mp4")[0] == "error" and env.status("a.mkv")[0] == "queued"


@pytest.mark.parametrize("mkv_gone", [False, True])
def test_an_mp4_made_later_from_a_recording_already_known_is_not_new(env, mkv_gone):
    env.put("before.mkv")
    env.add()
    env.put("clipped.mkv")
    env.settle()
    env.finish_job()
    if mkv_gone:
        (env.dir / "before.mkv").unlink()
        (env.dir / "clipped.mkv").unlink()
        env.look()
    env.put("before.mp4")
    env.put("clipped.mp4")
    env.settle()
    assert env.clipped() == ["clipped"]
    assert env.status("before.mp4")[1] == "The same recording as before.mkv."


def test_the_same_name_with_another_length_is_another_recording(env):
    env.add()
    env.put("a.mkv", seconds=600)
    env.put("a.mp4", seconds=30)
    env.settle()
    env.finish_job()
    env.settle()
    assert len(env.jobs()) == 2


def test_a_vertical_copy_is_listed_and_not_clipped(env):
    env.add()
    env.put("stream.mp4")
    env.put("stream-vert.mp4", size="1080x1920")
    env.settle()
    assert env.clipped() == ["stream"]
    assert env.status("stream-vert.mp4") == ("skipped", folders.VERTICAL_COPY)
    env.client.post(f"/automation/items/{env.items()['stream-vert.mp4']['id']}/queue")
    env.finish_job()
    env.settle()
    assert env.clipped() == ["stream", "stream-vert"]


# ---- never old as new ------------------------------------------------------------


def test_a_restart_a_lost_drive_and_new_names_never_make_old_files_new(env):
    for n in range(5):
        env.put(f"old {n}.mp4")
    env.add()
    env.put("done.mp4")
    env.settle()
    env.finish_job()
    env.start()
    env.settle()
    away = env.dir.with_name("away")
    env.dir.rename(away)
    env.look(240)  # an hour
    assert env.client.get("/automation/folders").json()[0]["last_error"] == folders.FOLDER_GONE
    env.start()
    env.look(2)
    away.rename(env.dir)
    env.look(2)
    assert env.client.get("/automation/folders").json()[0]["last_error"] == ""
    (env.dir / "old 1.mp4").rename(env.dir / "best game.mp4")
    (env.dir / "done.mp4").rename(env.dir / "done, renamed.mp4")
    shutil.copy2(env.dir / "old 2.mp4", env.dir / "old 2 - Copy.mp4")
    env.settle()
    assert env.clipped() == ["done"]
    assert "best game.mp4" in env.items(already_there=True)
    assert env.status("old 2 - Copy.mp4") == ("skipped", "A copy of old 2.mp4.")


def test_another_disk_under_the_same_letter_is_looked_at_as_new(env, monkeypatch):
    monkeypatch.setattr(folders, "_volume", lambda path: "one")
    env.add()
    env.look()
    for n in range(3):
        env.put(f"somebody else's {n}.mp4")
    monkeypatch.setattr(folders, "_volume", lambda path: "two")
    env.settle()
    assert env.jobs() == [] and len(env.items(already_there=True)) == 3


def test_recordings_made_while_the_app_was_closed_are_clipped(env):
    env.add()
    env.look()
    env.put("night.mkv")
    env.start()
    env.settle()
    assert env.clipped() == ["night"]


def test_a_new_recording_under_a_name_that_was_free_again(env):
    env.add()
    env.put("rec.mkv", seconds=100)
    env.settle()
    env.finish_job()
    (env.dir / "rec.mkv").unlink()
    env.look()
    env.put("rec.mkv", seconds=200)
    env.settle()
    assert env.clipped() == ["rec", "rec"]


def test_a_restart_at_every_step_carries_on(env):
    """The app is closed after every single look, and between the two threads."""
    env.add()
    env.put("a.mkv")
    env.put("a.mp4")
    for _ in range(4 * 8):
        env.now += folders.LOOK_SECONDS
        env.folders.tick()
        if _ % 8 == 7:
            env.start()
        env.watcher.tick()
        env.start() if _ % 8 == 3 else None
    assert len(env.jobs()) == 1 and env.status("a.mp4")[0] == "queued"


def test_a_stop_while_the_copy_is_made_makes_it_again(env, monkeypatch):
    from video import encoding

    env.add()
    env.put("a.mkv")
    env.put("b.mkv")
    real = encoding.import_local_source

    def killed(src, dest, codec):
        raise SystemExit  # nothing after this line of the app runs

    monkeypatch.setattr(encoding, "import_local_source", killed)
    with pytest.raises(SystemExit):
        env.settle()
    folders.copying.clear()
    monkeypatch.setattr(encoding, "import_local_source", real)
    env.start()
    env.settle()
    assert env.clipped() == ["a"]
    env.finish_job()
    env.settle()
    assert env.clipped() == ["a", "b"]


# ---- while a game is recorded -------------------------------------------------------


def test_a_finished_recording_waits_while_another_is_written(env):
    env.add()
    env.put("first.mkv")
    for n in range(12):
        env.put("second.mkv", more="x" * n)
        env.look()
    assert env.jobs() == []
    assert env.status("first.mkv") == ("waiting_for_queue", folders.HOLD)
    env.settle()
    assert env.clipped() == ["first"]


def test_a_recording_that_ran_when_the_folder_was_added_holds_the_rest(env, monkeypatch):
    monkeypatch.setattr(folders, "WINDOWS", True)
    monkeypatch.setattr(folders, "_volume", lambda path: "")
    env.put("running.mkv")
    env.open.add("running.mkv")
    env.add()
    env.put("replay.mp4", seconds=30)
    env.settle()
    assert env.jobs() == [] and env.status("replay.mp4")[1] == folders.HOLD
    env.start()
    env.settle()
    assert env.jobs() == []
    env.open.clear()
    env.settle()
    assert env.clipped() == ["replay"] and "running.mkv" in env.items(already_there=True)


def test_a_file_another_program_keeps_open_holds_the_rest_for_ten_minutes(env, monkeypatch):
    """An editor or a player has a video open that was already there."""
    monkeypatch.setattr(folders, "WINDOWS", True)
    monkeypatch.setattr(folders, "_volume", lambda path: "")
    env.put("old.mkv")
    env.open.add("old.mkv")
    env.add()
    env.put("one.mp4")
    env.look(30)
    assert env.jobs() == [] and env.status("one.mp4")[1] == folders.HOLD
    env.look(20)
    assert env.clipped() == ["one"]
    env.finish_job()
    env.put("old.mkv", more="and on")  # a paused recording after all
    env.put("two.mp4")
    env.look(60)
    assert env.clipped() == ["one"] and env.status("two.mp4")[1] == folders.HOLD
    env.open.clear()
    env.settle()
    assert env.clipped() == ["one", "two"]


def test_a_folder_that_is_gone_holds_no_other_folder_back(env):
    """Switched off and on again while its drive is away, with a copy that
    was waiting for its turn."""
    env.add()
    second = env.dir.parent / "Second"
    second.mkdir()
    env.client.post("/automation/folders", json={"path": str(second)})
    env.put("one.mkv")
    for _ in range(6):
        env.now += folders.LOOK_SECONDS
        env.folders.tick()
    assert env.run(lambda d: [r["state"] for r in d.watch_items()]) == ["waiting"]
    env.dir.rename(env.dir.parent / "unplugged")
    env.client.patch("/automation/watches/1", json={"enabled": False})
    env.client.patch("/automation/watches/1", json={"enabled": True})
    (second / "two.mkv").write_text("60 h264 1920x1080\ntwo", encoding="utf-8")
    os.utime(second / "two.mkv", (OLD, OLD))
    env.settle()
    assert env.clipped() == ["two"]


def test_one_recording_at_a_time(env):
    env.add()
    for n in range(3):
        env.put(f"{n}.mkv")
    env.settle()
    assert env.clipped() == ["0"]
    assert env.status("1.mkv") == ("waiting_for_queue", folders.AFTER)
    assert len(list((env.data / "downloads").iterdir())) == 1  # nor copied in before its turn
    env.put("live.mkv")
    env.finish_job()
    env.look()
    assert env.status("1.mkv")[1] == folders.HOLD


def test_no_room_on_the_drive_waits_and_says_so(env, monkeypatch):
    env.add()
    env.put("big.mkv")
    monkeypatch.setattr(folders, "SPARE_BYTES", 1 << 62)
    env.settle()
    status, reason = env.status("big.mkv")
    assert status == "waiting_for_queue" and reason.startswith("Waiting for room on the drive")
    monkeypatch.setattr(folders, "SPARE_BYTES", 0)
    env.look(2)
    assert env.clipped() == ["big"]


def test_a_full_queue_waits(env):
    def fill(d):
        for n in range(queue.MAX_ACTIVE):
            d.add_job("process", "{}", video_id=f"v{n}")
    env.run(fill)
    env.add()
    env.put("a.mkv")
    env.settle()
    assert env.status("a.mkv") == ("waiting_for_queue", folders.FULL)


def _recording_next(env, name="next.mkv", looks=1):
    """Another recording goes on: it grows at each look."""
    for _ in range(looks):
        env.grown = getattr(env, "grown", 0) + 1
        env.put(name, more="x" * env.grown)
        env.look()


def test_a_recording_that_starts_during_the_copy_holds_it_back(env, monkeypatch):
    """Copying a big one takes minutes: enough to start the next game."""
    from video import encoding

    def slow(src, dest, codec):
        shutil.copyfile(src, dest)
        env.put("next.mkv")
        env.now += folders.LOOK_SECONDS
        env.folders._bringing_in, busy = 0, env.folders._bringing_in
        env.folders._look(env.watching, env.watching.get_watch(1))
        env.folders._bringing_in = busy
        return True

    monkeypatch.setattr(encoding, "import_local_source", slow)
    env.watching = env.db()
    env.add()
    env.put("long.mkv")
    env.look(2)
    _recording_next(env, looks=6)
    assert env.jobs() == [] and env.status("long.mkv") == ("waiting_for_queue", folders.HOLD)
    env.start()  # closed and opened again meanwhile: looked at first
    env.watcher.tick()
    assert env.jobs() == []
    _recording_next(env, looks=6)
    assert env.jobs() == []
    env.settle()
    assert env.clipped() == ["long"]
    env.watching.close()


def test_a_job_in_the_queue_does_not_start_while_something_is_recorded(env):
    """It keeps its place, says why, and lets other videos past."""
    env.add()
    env.put("a.mkv")
    env.settle()
    other = env.run(lambda d: d.add_job("process", "{}", video_id="pasted"))
    _recording_next(env, looks=2)

    def claim(d):
        job = d.claim_next_job(held=env.folders.held_jobs(d))
        return job and job["id"]

    assert env.status("a.mkv") == ("queued", folders.HOLD)
    assert env.run(claim) == other and env.run(claim) is None
    env.start()
    assert env.run(claim) is None  # nobody has looked yet
    env.settle()
    assert env.status("a.mkv") == ("queued", "") and env.run(claim) == env.run(lambda d: d.watch_items())[-1]["job_id"]


def test_a_failed_run_is_not_queued_again_while_something_is_recorded(env):
    env.add(publish={"mode": "auto", "platforms": ["youtube"]})
    env.put("a.mkv")
    env.settle()
    job = env.jobs()[0]
    env.run(lambda d: d.set_job(job["id"], status="failed"))
    env.look()
    env.now += automation.PROCESS_RETRY_DELAYS[0]
    _recording_next(env, looks=3)
    assert env.jobs()[0]["status"] == "failed"
    env.settle()
    assert "queued" in [j["status"] for j in env.jobs() if j["id"] == job["id"]]


def test_a_folder_removed_during_a_recording_holds_nothing_back(env):
    env.add()
    second = env.dir.parent / "Second"
    second.mkdir()
    env.client.post("/automation/folders", json={"path": str(second)})
    _recording_next(env, looks=2)
    env.client.delete("/automation/watches/1")
    env.look()
    assert env.folders.hold() == ""


def test_a_recorder_saving_over_a_known_name_holds_the_rest(env, monkeypatch):
    monkeypatch.setattr(folders, "WINDOWS", True)
    monkeypatch.setattr(folders, "_volume", lambda path: "")
    env.add()
    env.put("rec.mkv")
    env.settle()
    env.finish_job()
    env.put("rec.mkv", more="again")
    env.open.add("rec.mkv")
    env.put("other.mp4")
    env.settle()
    assert env.status("other.mp4")[1] == folders.HOLD
    env.open.clear()
    env.settle()
    assert env.clipped() == ["rec", "other"]


@pytest.mark.parametrize("deleted", [False, True])
def test_switched_off_during_the_copy_and_on_again_it_was_already_there(env, monkeypatch, deleted):
    from video import encoding

    def off_meanwhile(src, dest, codec):
        shutil.copyfile(src, dest)
        env.client.patch("/automation/watches/1", json={"enabled": False})
        return True

    monkeypatch.setattr(encoding, "import_local_source", off_meanwhile)
    env.add(publish={"mode": "auto", "platforms": ["youtube"]})
    path = env.put("private.mp4")
    env.settle()
    if deleted:
        path.unlink()
    env.client.patch("/automation/watches/1", json={"enabled": True})
    env.settle()
    assert env.jobs() == [] and list((env.data / "downloads").iterdir()) == []
    assert env.run(lambda d: d.conn.execute("SELECT COUNT(*) FROM videos").fetchone()[0]) == 0
    if not deleted:
        item = env.items(already_there=True)["private.mp4"]  # and one click still clips it
        assert env.client.post(f"/automation/items/{item['id']}/queue").status_code == 200
        env.settle()
        assert env.clipped() == ["private"]


# ---- one bad file or folder ------------------------------------------------------------


def test_a_name_that_is_no_text_stops_nothing(env):
    try:
        (env.dir / "cut \ud83d.mp4").write_text("60 h264 1920x1080")
    except (OSError, UnicodeEncodeError):
        pytest.skip("this disk takes no such name")
    assert env.add()["counts"] == {}
    env.put("good.mp4")
    env.settle()
    assert env.clipped() == ["good"]


def test_a_time_far_in_the_future_is_taken(env):
    assert folders._like(os.stat_result((0,) * 10, {"st_mtime_ns": 10**19})) == (0, 2**63 - 1)


def test_one_folder_in_trouble_does_not_stop_the_others(env, monkeypatch):
    second = env.dir.parent / "Second"
    second.mkdir()
    env.add()
    env.client.post("/automation/folders", json={"path": str(second)})
    real = folders.listing

    def bad(path):
        if path == str(env.dir):
            raise ValueError("odd")
        return real(path)

    monkeypatch.setattr(folders, "listing", bad)
    (second / "good.mp4").write_text("60 h264 1920x1080")
    env.settle()
    assert env.clipped() == ["good"]
    assert env.client.get("/automation/folders").json()[0]["last_error"] == folders.FOLDER_TROUBLE
    assert sum(folders.FOLDER_TROUBLE in e["text"] for e in env.watcher.activity()["events"]) == 1
    monkeypatch.undo()
    env.folders.tick()
    assert env.client.get("/automation/folders").json()[0]["last_error"] == ""


def test_the_clock_set_back_does_not_hold_a_recording(env):
    env.add()
    env.put("a.mkv")
    env.look()
    env.now -= 3600
    env.settle()
    assert env.clipped() == ["a"]


@pytest.mark.skipif(os.name != "nt", reason="only Windows has the limit")
def test_a_path_too_long_for_windows_says_so(env):
    deep = env.dir / ("d" * 100)
    deep.mkdir()
    full = str(deep / ("n" * (270 - len(str(deep))) + ".mp4"))
    try:
        os.stat("\\\\?\\" + str(deep))
        with open("\\\\?\\" + full, "w") as f:
            f.write("60 h264 1920x1080")
        if os.path.exists(full):
            pytest.skip("long paths are switched on here")
        env.client.post("/automation/folders", json={"path": str(deep)})
        item = next(iter(env.items(already_there=True).values()))
        got = env.client.post(f"/automation/items/{item['id']}/queue")
        assert got.status_code == 409 and got.json()["detail"] == folders.TOO_LONG
        with open("\\\\?\\" + full[:-5] + "m.mp4", "w") as f:
            f.write("61 h264 1920x1080 new")
        env.look(2)
        assert [i["reason"] for i in env.items().values()] == [folders.TOO_LONG]
    finally:
        shutil.rmtree("\\\\?\\" + str(deep), ignore_errors=True)


# ---- the files are the person's -------------------------------------------------------


def test_nothing_in_the_folder_changes_even_when_downloads_are_deleted(env):
    names = ["Größe, naïve.mp4", "it's “fine”.mkv", "🎮 win.mp4", "a.mkv", "a.mp4", "a-vert.mp4", "bad.mov"]
    for name in names:
        env.put(name)
    (env.dir / "bad.mov").write_text("no")
    os.utime(env.dir / "bad.mov", (OLD, OLD))  # not one that is being written now
    env.add(publish={"mode": "off"})
    env.client.patch("/automation", json={"delete_sources": True})
    for name in names:
        if name != "bad.mov":
            env.put("new " + name)

    def state():
        return {e.name: (e.read_bytes(), e.stat().st_mtime_ns) for e in env.dir.iterdir()}

    before = state()
    for _ in range(4):
        env.settle()
        env.finish_job()
    env.settle()
    assert len(env.jobs()) == 4
    assert state() == before
    assert list((env.data / "downloads").iterdir()) == []  # only the app's own copies


def test_our_copy_goes_when_there_is_no_clip_to_ask_about(env):
    """On "ask first" with no clips the page has no button to answer with."""
    env.client.patch("/automation", json={"delete_sources": True})
    env.add()
    env.put("dull.mkv")
    env.put("good.mkv")
    env.settle()
    env.finish_job()
    env.settle()
    good = env.jobs()[0]["video_id"]
    env.finish_job()
    env.run(lambda d: d.add_clip(good, 0, 30, 90, "hook"))
    env.settle()
    assert [i["publish_state"] for i in env.items().values()] == ["ask", "ask"]
    assert [p.stem for p in (env.data / "downloads").iterdir()] == [good]  # this one still asks
    env.run(lambda d: [d.delete_clip(c["id"]) for c in d.clips_for_video(good)])
    again = env.run(lambda d: d.add_job("process", "{}", video_id=good))
    env.settle()
    assert (env.data / "downloads" / f"{good}.mp4").exists()  # being clipped again
    env.run(lambda d: d.set_job(again, status="done"))
    env.settle()
    assert list((env.data / "downloads").iterdir()) == []
    assert sorted(p.name for p in env.dir.iterdir()) == ["dull.mkv", "good.mkv"]


def test_a_clip_exported_into_the_folder_is_not_clipped_again(env):
    env.add()
    own_files.note(env.put("My best clip.mp4"))
    env.settle()
    assert env.jobs() == [] and env.status("My best clip.mp4") == ("skipped", folders.OURS)


def test_a_clip_exported_just_before_the_app_closed_is_not_clipped_either(env):
    env.add()
    own_files.note(env.put("My best clip.mp4"))
    env.look()
    own_files._made.clear()
    env.start()
    env.settle()
    assert env.jobs() == []


def test_a_web_page_can_not_clip_or_publish_a_recording(env):
    """Nor one in a sandbox, which calls itself "null" as the app's window does."""
    env.put("private.mkv")
    env.add()
    item = env.items(already_there=True)["private.mkv"]["id"]
    for origin in ("https://some-page.example", "null", "file://"):
        for what in ("queue", "publish"):
            got = env.client.post(f"/automation/items/{item}/{what}", headers={"Origin": origin})
            assert got.status_code == 403, origin
    window = {"Origin": "null", "X-Clips-Kitty-Session": SECRET}
    assert env.client.post(f"/automation/items/{item}/queue", headers=window).status_code == 200


def test_the_apps_window_shows_its_secret_for_a_recording():
    api = (Path(folders.__file__).parents[1] / "ui/src/renderer/src/lib/api.ts").read_text(encoding="utf-8")
    for what in ("queue", "publish"):
        assert f"/automation/items/${{id}}/{what}`, {{ method: 'POST', headers: await sessionHeaders() }}" in api


def test_an_old_recording_is_published_however_many_came_after_it(env):
    env.put("old.mp4")
    env.add(publish={"mode": "auto", "platforms": ["youtube"]})

    def newer(d):
        d.conn.executemany(
            "INSERT INTO watch_items (watch_id, platform, video_id, state, publish_state, created_at, updated_at) "
            "VALUES (1, 'folder', ?, 'queued', 'done', '2026', '2026')", [(f"v{n}",) for n in range(201)])
        d.conn.commit()

    env.run(newer)
    item = env.items(already_there=True)["old.mp4"]
    env.client.post(f"/automation/items/{item['id']}/queue")
    env.settle()
    video = env.jobs()[0]["video_id"]
    env.run(lambda d: (d.conn.execute(
        "INSERT INTO clips (video_id, start_s, end_s, title, score, status, created_at, path) "
        "VALUES (?, 0, 30, 't', 90, 'done', '2026', 'x')", (video,)), d.conn.commit()))
    env.finish_job()
    env.look()
    assert len(env.published) == 1


# ---- what a folder never reaches ------------------------------------------------------


def test_no_campaign_is_reached_from_a_folder(env, monkeypatch):
    from campaigns import post_links
    from campaigns import queue as campaign_queue

    def never(*args, **kwargs):
        raise AssertionError("a watched folder reached a campaign")

    for module in (campaign_queue, post_links):
        for name, value in vars(module).items():
            if callable(value) and getattr(value, "__module__", "") == module.__name__:
                monkeypatch.setattr(module, name, never)
    refused = env.client.post("/automation/folders", json={
        "path": str(env.dir), "publish": {"discord_destination_id": 1}})
    assert refused.status_code == 400 and "campaigns" in refused.json()["detail"]
    env.add(publish={"mode": "auto", "platforms": ["youtube"]})
    refused = env.client.patch("/automation/watches/1", json={"publish": {"discord_destination_id": 1}})
    assert refused.status_code == 400
    # Even one saved some other way does nothing.
    env.run(lambda d: d.set_watch(1, publish=json.dumps(
        {"mode": "auto", "platforms": ["youtube"], "discord_destination_id": 1})))
    env.run(lambda d: d.conn.execute(
        "CREATE TRIGGER no_campaigns BEFORE INSERT ON campaign_submissions "
        "BEGIN SELECT RAISE(ABORT, 'a campaign was reached'); END") and d.conn.commit())
    env.client.patch("/automation", json={"enabled": True})
    env.put("a.mkv")
    env.settle()
    env.finish_job()

    def clip(d):
        d.conn.execute("INSERT INTO clips (video_id, start_s, end_s, score, path, created_at) "
                       "VALUES (?, 1, 20, 90, '', '')", (env.jobs()[0]["video_id"],))
        d.conn.commit()
    env.run(clip)
    env.settle()
    assert len(env.published) == 1
    assert env.client.get("/automation/folders").json()[0]["publish"]["discord_destination_id"] is None


def test_the_path_never_goes_in_a_caption(env):
    env.add(creator="Night Owl", publish={
        "mode": "auto", "platforms": ["youtube"], "footer": "{source_url}|{source_channel}|{source_platform}|{source_title}"})
    env.put("game.mkv")
    env.settle()
    env.finish_job()
    env.run(lambda d: d.conn.execute(
        "INSERT INTO clips (video_id, start_s, end_s, score, path, created_at) VALUES (?, 1, 20, 90, '', '')",
        (env.jobs()[0]["video_id"],)) and d.conn.commit())
    env.settle()
    assert env.published[0]["footer"] == "|Night Owl||game"
    env.client.patch("/automation/watches/1", json={"name": ""})
    watch = env.run(lambda d: d.get_watch(1))
    assert automation.render_footer("{source_channel}", {"url": "", "title": ""}, watch) == ""


# ---- the page and the numbers ------------------------------------------------------------


def test_folders_have_their_own_switch_and_their_own_number(env):
    env.add()
    env.client.post("/automation/watches", json={"platform": "youtube", "channel": "UC0123456789abcdefABCDEF"})
    got = env.client.get("/automation").json()
    assert got["enabled"] is False
    assert (got["watches"], got["watching"], got["folders"], got["folders_watching"]) == (1, 1, 1, 1)
    assert [w["platform"] for w in env.client.get("/automation/watches").json()] == ["youtube"]
    assert [w["platform"] for w in env.client.get("/automation/folders").json()] == ["folder"]
    live = env.client.get("/automation/activity").json()
    assert live["now"]["text"] == "Watching 1 folder" and live["watching"] == 0
    env.client.patch("/automation", json={"enabled": True})
    assert env.client.get("/automation/activity").json()["now"]["text"] == "Watching 1 channel and 1 folder"
    env.put("old.mkv")
    env.look()
    assert env.client.get("/automation/items").json() == []


def test_the_creator_is_optional_and_can_be_changed(env):
    env.run(lambda d: __import__("creator.identity", fromlist=["x"]).resolve(d, "", "NightOwl", platform="twitch"))
    assert env.add()["creator"] is None
    got = env.client.patch("/automation/watches/1", json={"name": "nightowl"}).json()
    assert got["creator"]["name"] == "NightOwl"  # the profile they already have
    env.put("a.mkv")
    env.settle()
    row = env.run(lambda d: d.conn.execute("SELECT creator_id, title, duration FROM videos").fetchone())
    assert (row["creator_id"], row["title"], row["duration"]) == (got["creator"]["id"], "a", 600)
    assert env.client.patch("/automation/watches/1", json={"name": ""}).json()["creator"] is None


@pytest.mark.parametrize("path, words", [
    ("nowhere", "doesn't exist"), ("file", "doesn't exist"), ("data", "its own files"), ("inside", "its own files"),
    ("drive", "whole drive"), ("network", "network"), ("relative", "Pick a folder"), ("export", "exported")])
def test_folders_that_are_refused(env, path, words):
    (env.data / "clips").mkdir()
    paths = {"nowhere": str(env.dir / "nope"), "file": str(env.put("f.mp4")), "data": str(env.data),
             "inside": str(env.data / "clips"), "drive": os.path.abspath(os.sep), "network": r"\\nas\rec" if os.name == "nt"
             else "//nas/rec", "relative": "Videos", "export": str(env.dir)}
    got = env.client.post("/automation/folders", json={
        "path": paths[path], "export_folder": str(env.dir) if path == "export" else ""})
    assert got.status_code == 400 and words in got.json()["detail"], got.text


def test_the_same_folder_twice_is_one(env):
    assert env.add()["created"] is True
    assert env.add(path=str(env.dir) + os.sep)["created"] is False


def test_a_vertical_live_folder_takes_the_vertical_copy(env):
    env.add(options={"vertical_live": True})
    env.put("live.mp4")
    env.put("live-vert.mp4", size="1080x1920")
    env.settle()
    assert env.clipped() == ["live-vert"]
    assert env.status("live.mp4") == ("skipped", folders.NOT_VERTICAL)


def test_a_vertical_live_folder_leaves_landscape_recordings(env):
    env.add(options={"vertical_live": True})
    env.put("wide.mkv")
    env.put("tall.mkv", size="1080x1920")
    env.settle()
    assert env.clipped() == ["tall"] and env.status("wide.mkv") == ("skipped", folders.NOT_VERTICAL)


def test_a_removed_folder_forgets_its_list_and_keeps_the_files(env):
    env.put("old.mkv")
    env.add()
    env.client.delete("/automation/watches/1")
    env.settle()
    assert (env.dir / "old.mkv").exists() and env.client.get("/automation/folders").json() == []
    assert env.add()["counts"] == {"baseline": 1}


def test_a_skipped_recording_stays_skipped(env):
    env.add()
    env.put("a.mkv")
    env.look()
    env.client.post(f"/automation/items/{env.items()['a.mkv']['id']}/skip")
    env.settle()
    assert env.jobs() == [] and env.status("a.mkv")[1] == "Skipped by you."


def test_a_recording_already_clipped_by_hand_is_not_done_again(env):
    env.add()
    src = picked_file(str(env.put("a.mkv")), folders.SUFFIXES)
    video = local_video_id(src[0], src[2])
    env.run(lambda d: (d.upsert_video(video, title="a"), d.set_video_status(video, "done")))
    env.settle()
    assert env.jobs() == [] and env.status("a.mkv") == ("skipped", folders.ALREADY)


def test_five_thousand_files_are_one_quick_look(env):
    for n in range(5000):
        (env.dir / f"{n}.mp4").write_bytes(b"x")
    env.add()
    assert env.client.get("/automation/folders").json()[0]["counts"] == {"baseline": 5000}
    env.look()
    best = 9.0
    for _ in range(5):
        began = time.perf_counter()
        env.folders.tick()
        best = min(best, time.perf_counter() - began)
    assert best < 0.5


def test_nothing_is_looked_at_without_a_folder(env):
    assert env.folders.tick() is False


# ---- with real files ------------------------------------------------------------------------


def test_real_files_are_read_and_asked_about(tmp_path):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg or not shutil.which("ffprobe"):
        pytest.skip("FFmpeg is not installed")
    path = tmp_path / "it's a test, ünï 🎮.mkv"
    subprocess.run([ffmpeg, "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=30", "-t", "2",
                    "-c:v", "mpeg4", str(path)], check=True)
    facts = folders.probe(str(path))
    assert (facts["codec"], facts["width"], facts["height"]) == ("mpeg4", 320, 180)
    assert 1.9 < facts["seconds"] < 2.2
    (tmp_path / "broken.mp4").write_bytes(b"\0" * 5000)
    assert folders.probe(str(tmp_path / "broken.mp4")) == {}
    assert folders.is_open(str(path)) is False
    with open(path, "ab"):
        assert folders.is_open(str(path)) is (os.name == "nt")
    with open(path, "rb"):
        assert folders.is_open(str(path)) is False


def test_the_other_systems_wait_longer_instead(env, monkeypatch):
    """No question to ask there, so two looks more."""
    monkeypatch.setattr(folders, "WINDOWS", False)
    monkeypatch.setattr(folders, "QUIET_SECONDS", 44)
    env.add()
    env.put("a.mkv")
    env.look(3)
    assert env.jobs() == []
    env.look(2)
    assert env.clipped() == ["a"]
