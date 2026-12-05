"""AI Chat's "Attach a video", through /agent/chat on the real app.

The model is a scripted stand-in for Ollama's /api/chat (as tests/test_agent_box.py
fakes Ollama), so the real exchange runs: the tools it is offered, what it is told,
the log it writes. The engine's local API is faked at server.mcp._request, which
records what would reach POST /videos/local.
"""

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")
pytest.importorskip("numpy")
pytest.importorskip("yt_dlp")

from core import queue
from core.state import StateDB
from llm.signin import catalog as signin
from server import agent, attachments, mcp

ROOT = Path(__file__).resolve().parent.parent


class Resp:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self._body = body if body is not None else {}
        self.headers = {}
        self.text = json.dumps(self._body)

    def json(self):
        return self._body

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)


class ScriptedOllama:
    """/api/tags and /api/show say gemma4:e4b can use tools; /api/chat answers
    from a script: each entry is a list of (tool, arguments) calls, or a str
    reply. Every request the model got is kept in `asked`."""

    def __init__(self, script=()):
        self.script = list(script)
        self.asked = []
        self.judged = []

    def get(self, url, timeout=None):
        return Resp(200, {"models": [{"name": "gemma4:e4b", "modified_at": "2026-11-01"}]})

    def post(self, url, json=None, timeout=None):
        if url.endswith("/api/show"):
            return Resp(200, {"capabilities": ["completion", "tools"]})
        if json and json.get("format") == agent.JUDGE_FORMAT:
            # The claim check's second look (fix-1205): no claim, and not
            # one of the chat's own turns.
            self.judged.append(json)
            return Resp(200, {"message": {"role": "assistant", "content": '{"did": false}'}})
        self.asked.append(json)
        step = self.script.pop(0) if self.script else "All done."
        if isinstance(step, str):
            return Resp(200, {"message": {"role": "assistant", "content": step}, "done_reason": "stop"})
        calls = [{"function": {"name": n, "arguments": a}} for n, a in step]
        return Resp(200, {"message": {"role": "assistant", "content": "", "tool_calls": calls},
                          "done_reason": "stop"})


@pytest.fixture
def app(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from main import BUNDLED_CONFIG, load_config
    from server.api import create_app

    settings = tmp_path / "settings.yaml"
    shutil.copy(ROOT / "config" / "settings.yaml", settings)
    config = load_config(BUNDLED_CONFIG)
    config["paths"]["data_dir"] = str(tmp_path / "data")
    config["llm"]["ollama_host"] = "http://127.0.0.1:1"
    created = create_app(config, settings)
    ollama = ScriptedOllama()
    monkeypatch.setitem(sys.modules, "requests", ollama)
    monkeypatch.setattr(signin, "all_for", lambda data_dir: [])
    engine = []

    def fake_request(method, path, body=None, timeout=60.0):
        engine.append((method, path, body))
        if path == "/videos/local":
            engine_waits.append(timeout)
            if isinstance(engine_answer[0], BaseException):
                raise engine_answer[0]
            if callable(engine_answer[0]):
                return engine_answer[0]()
            return engine_answer[0]
        return {}

    engine_waits = []

    engine_answer = [{"job_id": 7, "video_id": "local_abc123"}]
    monkeypatch.setattr(mcp, "_request", fake_request)

    class App:
        client = TestClient(created, base_url="http://127.0.0.1")
        data = tmp_path / "data"

        @staticmethod
        def say(*script):
            ollama.script = list(script)

        @staticmethod
        def answer(value):
            engine_answer[0] = value

        asked = ollama.asked
        calls = engine
        waits = engine_waits

        @staticmethod
        def chat(message="", **extra):
            body = {"message": message, "model": "ollama/gemma4:e4b", **extra}
            return App.client.post("/agent/chat", json=body)

        @staticmethod
        def db():
            return StateDB(tmp_path / "data" / "state.db")

    return App


def _ffmpeg_or_skip() -> str:
    from core.binaries import ffmpeg

    try:
        subprocess.run([ffmpeg(), "-version"], capture_output=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("FFmpeg isn't available")
    return ffmpeg()


@pytest.fixture
def video(tmp_path):
    folder = tmp_path / "My Videos"
    folder.mkdir()
    path = folder / "stream.mp4"
    subprocess.run([_ffmpeg_or_skip(), "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x180:rate=25",
                    "-f", "lavfi", "-i", "sine", "-t", "2", "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-shortest", str(path)], check=True)
    return str(path)


def _local_calls(app):
    return [body for _m, path, body in app.calls if path == "/videos/local"]


def _tool_names(request) -> list[str]:
    return [t["function"]["name"] for t in request["tools"]]


# ---- without an attachment, no file on this PC can be queued --------------------


def test_without_an_attachment_the_chat_cannot_queue_a_file(app):
    app.say([("queue_local_file", {"path": "D:/x/other.mp4"})], "Done.")
    r = app.chat("clip D:/x/other.mp4")
    assert r.status_code == 200, r.text
    assert "queue_local_file" not in _tool_names(app.asked[0])
    assert "open_attached_video" not in _tool_names(app.asked[0])
    step = r.json()["steps"][0]
    assert step["result"] == attachments.NOT_ATTACHED and "paperclip" in step["result"]
    assert _local_calls(app) == []
    assert "attachment" not in r.json()
    # Refused, so it changed nothing: the claim check and the history agree.
    assert not agent.changed_something(r.json()["steps"])


def test_an_empty_message_still_needs_words_without_an_attachment(app, video):
    assert app.chat("").status_code == 400
    assert app.chat("", attachment={"path": video}).status_code == 200


# ---- nothing typed: clipped by code, no model ---------------------------------------


def test_an_empty_message_with_a_video_clips_it_with_no_model_and_the_bars_defaults(app, video):
    defaults = {"gaming": True, "captions": False, "watermark_profile_id": 3,
                "publish_when_done": ["youtube"]}
    r = app.chat("", attachment={"path": video}, defaults=defaults)
    assert r.status_code == 200, r.text
    assert app.asked == []  # no model call
    [body] = _local_calls(app)
    assert body["path"] == str(Path(video).resolve())
    assert body["gaming"] is True and body["captions"] is False and body["watermark_profile_id"] == 3
    assert "focus" not in body and "force" not in body and "then" not in body
    out = r.json()
    assert out["reply"] == ""
    assert out["attachment"]["state"] == "queued"
    assert out["attachment"]["job_id"] == 7 and out["attachment"]["video_id"] == "local_abc123"
    assert out["attachment"]["name"] == "stream.mp4" and out["attachment"]["seconds"] > 1
    # The step shows (so the history knows something changed), without the path.
    assert out["steps"][0]["tool"] == "queue_local_file"
    assert "path" not in out["steps"][0]["arguments"]
    assert video not in r.text and str(Path(video).resolve()) not in r.text


def test_a_file_that_is_not_a_video_is_refused_in_plain_words(app, tmp_path):
    notes = tmp_path / "notes.mp4"
    notes.write_text("not a video", encoding="utf-8")
    _ffmpeg_or_skip()
    r = app.chat("", attachment={"path": str(notes)})
    assert r.status_code == 200, r.text
    got = r.json()["attachment"]
    assert got["state"] == "refused" and got["reason"] == "That file doesn't look like a video."
    assert got["name"] == "notes.mp4"
    missing = app.chat("", attachment={"path": str(tmp_path / "gone.mp4")}).json()["attachment"]
    assert missing["state"] == "refused" and missing["reason"] == attachments.CANNOT_OPEN
    assert app.asked == [] and _local_calls(app) == []


# ---- the model's path: only the attached file -------------------------------------------


def test_the_model_can_only_queue_the_attached_file(app, video, tmp_path):
    app.say([("queue_local_file", {"path": "C:/Windows/win.ini", "captions": False})], "Queued it.")
    r = app.chat("clip it with captions off", attachment={"path": video})
    assert r.status_code == 200, r.text
    tools = {t["function"]["name"]: t["function"] for t in app.asked[0]["tools"]}
    assert "path" not in tools["queue_local_file"]["parameters"]["properties"]
    assert "path" not in (tools["queue_local_file"]["parameters"].get("required") or [])
    # Both of the attached video's tools are always offered (fix:attach-r5).
    assert "open_attached_video" in tools
    [body] = _local_calls(app)
    assert body["path"] == str(Path(video).resolve()) and body["captions"] is False
    assert "focus" not in body  # the model said something of its own
    assert r.json()["attachment"]["state"] == "queued"
    assert "path" not in r.json()["steps"][0]["arguments"]


def test_the_model_is_told_the_name_and_length_never_the_path(app, video):
    app.say("It is a short test video.")
    r = app.chat("what is in this video?", attachment={"path": video})
    assert r.status_code == 200, r.text
    seen = json.dumps(app.asked[0]["messages"])
    assert "stream.mp4" in seen and "2 seconds long" in seen
    assert "My Videos" not in seen and str(Path(video).parent) not in seen
    # It only answered: the chip goes back for the next message.
    assert r.json()["attachment"]["state"] == "unused"
    log = (app.data / "logs" / "agent.jsonl").read_text(encoding="utf-8")
    assert "My Videos" not in log and "stream.mp4" not in log


def test_the_model_opens_it_in_the_editor(app, video):
    app.say([("open_attached_video", {"shape": "1:1"})], "Opened it in the editor.")
    r = app.chat("open it in the editor. Is it long?", attachment={"path": video})
    assert r.status_code == 200, r.text
    assert r.json()["attachment"]["state"] == "edit" and r.json()["attachment"]["shape"] == "1:1"
    assert r.json()["reply"] == "Opened it in the editor."
    assert _local_calls(app) == []


def test_the_model_queues_it_at_most_once(app, video):
    app.say([("queue_local_file", {}), ("queue_local_file", {"force": True})], "Done.")
    r = app.chat("make clips of the funny bits and add a lower third", attachment={"path": video})
    assert r.status_code == 200, r.text
    assert len(_local_calls(app)) == 1
    assert r.json()["steps"][1]["result"].startswith("Not done: this video was already queued")


# ---- already clipped, force, the queue ------------------------------------------------------


def test_a_video_made_before_says_how_many_shorts_it_has(app, video):
    d = app.db()
    try:
        d.upsert_video("local_abc123", title="stream")
        for n in range(3):
            d.add_clip("local_abc123", n, n + 10, 80, "hook", path=f"c{n}.mp4")
        # A Longform run's 16:9 output is not a Short.
        d.add_clip("local_abc123", 0, 60, 80, "long", path="long.mp4",
                   render_opts=json.dumps({"profile": "longform"}))
    finally:
        d.conn.close()
    app.answer({"job_id": None, "already_processed": True, "video_id": "local_abc123"})
    r = app.chat("", attachment={"path": video})
    assert r.status_code == 200, r.text
    got = r.json()["attachment"]
    assert got["state"] == "already" and got["clips"] == 3 and got["video_id"] == "local_abc123"
    assert "force" not in _local_calls(app)[0]
    # Only the panel's Make clips again button sends force.
    app.answer({"job_id": 8, "video_id": "local_abc123"})
    again = app.chat("", attachment={"path": video, "force": True})
    assert _local_calls(app)[1]["force"] is True
    assert again.json()["attachment"]["state"] == "queued"


def test_a_stopped_queue_starts_for_an_attached_video_only(app, video, tmp_path):
    d = app.db()
    try:
        queue.set_paused(d, True)
    finally:
        d.conn.close()
    # Refused: nothing queued, the queue is left stopped.
    app.answer({"job_id": None, "already_processed": True, "video_id": "local_abc123"})
    app.chat("", attachment={"path": video})
    d = app.db()
    try:
        assert queue.is_paused(d)
    finally:
        d.conn.close()
    app.answer({"job_id": 9, "video_id": "local_abc123"})
    app.chat("", attachment={"path": video})
    d = app.db()
    try:
        assert not queue.is_paused(d)
    finally:
        d.conn.close()


# ---- these clips, later in the chat -----------------------------------------------------------


def test_these_clips_are_the_attached_videos(app):
    d = app.db()
    try:
        d.upsert_video("local_abc123", title="My stream")
        low = d.add_clip("local_abc123", 0, 10, 40, "low", path="a.mp4")
        high = d.add_clip("local_abc123", 20, 30, 90, "high", path="b.mp4")
    finally:
        d.conn.close()
    app.say("Which effect?")
    app.chat("add a lower third to these clips", attached_video="local_abc123")
    seen = app.asked[0]["messages"][0]["content"]
    assert '"My stream", video_id local_abc123' in seen
    assert f"best first: clip_id {high}, {low}." in seen
    # No attachment in this ask: the box can't queue a file.
    assert "queue_local_file" not in _tool_names(app.asked[0])
    app.say("ok")
    app.chat("add a lower third to these clips", attached_video="local_nothere")
    assert "attached earlier" not in app.asked[1]["messages"][0]["content"]


# ---- outside agents are unchanged ---------------------------------------------------------------


def test_outside_mcp_clients_keep_queue_local_file_with_its_path():
    names = {t["name"]: t for t in mcp.TOOLS}
    assert "open_attached_video" not in names
    assert "path" in names["queue_local_file"]["inputSchema"]["properties"]
    assert names["queue_local_file"]["inputSchema"]["required"] == ["path"]
    # box_tools copies: the MCP list itself is never changed.
    agent.box_tools(mcp.TOOLS, True)
    assert names["queue_local_file"]["inputSchema"]["required"] == ["path"]


# ---- a long import (fix:attach-r2) ------------------------------------------------------------


def test_the_import_has_no_timeout(app, video):
    app.chat("", attachment={"path": video})
    assert app.waits == [None]


def test_an_import_past_the_wait_finds_its_job_and_is_never_queued_twice(app, video):
    from server.api import _local_video_id

    src = Path(video).resolve()
    vid = _local_video_id(src, src.stat())
    made = []

    def engine_adds_the_job_then_the_wait_ends():
        d = app.db()
        try:
            d.upsert_video(vid, title="stream")
            made.append(d.add_job("process", "{}", video_id=vid, title="stream"))
        finally:
            d.conn.close()
        raise TimeoutError("timed out")

    app.answer(engine_adds_the_job_then_the_wait_ends)
    app.say([("queue_local_file", {}), ("queue_local_file", {"force": True})], "It is being added.")
    r = app.chat("clip it with captions off", attachment={"path": video})
    assert r.status_code == 200, r.text
    assert len(_local_calls(app)) == 1
    steps = r.json()["steps"]
    assert steps[0]["result"] == attachments.IMPORTING_TEXT
    assert "something failed" not in steps[0]["result"]
    assert steps[1]["result"].startswith("Not done: this video was already queued")
    got = r.json()["attachment"]
    assert got["state"] == "queued" and got["job_id"] == made[0] and got["video_id"] == vid


def test_an_import_past_the_wait_with_no_job_yet_says_it_is_still_adding(app, video):
    import urllib.error

    app.answer(urllib.error.URLError(TimeoutError("timed out")))
    r = app.chat("", attachment={"path": video})
    assert r.status_code == 200, r.text
    got = r.json()["attachment"]
    assert got["state"] == "refused" and got["reason"] == attachments.IMPORTING_LINE
    assert "something failed" not in r.text


def test_clipped_and_opened_in_one_reply(app, video):
    app.say([("queue_local_file", {"captions": True}), ("open_attached_video", {"shape": "9:16"})], "Both done.")
    r = app.chat("clip it with captions on and open it in the editor", attachment={"path": video})
    assert r.status_code == 200, r.text
    got = r.json()["attachment"]
    assert got["state"] == "queued" and got["open"] == "9:16"


# ---- the model reads every typed message (fix:attach-r5) --------------------------------------
#
# No word list decides what typed words mean: with a video attached they go to
# the model, which is always offered the attached video's two tools.


@pytest.mark.parametrize("message", ["car chases", "kills only", "send", "summarize this video",
                                     "open it in the editor", "clip this video and publish it to my accounts"])
def test_every_typed_message_goes_to_the_model_with_both_tools(app, video, message):
    app.say("What should I do with it?")
    r = app.chat(message, attachment={"path": video})
    assert r.status_code == 200, r.text
    assert app.asked, "the model reads it"
    names = _tool_names(app.asked[0])
    assert "queue_local_file" in names and "open_attached_video" in names
    seen = app.asked[0]["messages"][0]["content"]
    assert "A video file IS attached" in seen and '"stream.mp4"' in seen
    # A question back starts nothing, and the chip comes back.
    assert _local_calls(app) == []
    assert r.json()["attachment"]["state"] == "unused"


def test_the_focus_is_the_models_argument(app, video):
    app.say([("queue_local_file", {"focus": "the car chases"})], "Queued. The Queue page shows it.")
    r = app.chat("clip this video about the car chases", attachment={"path": video},
                 defaults={"gaming": True})
    assert r.status_code == 200, r.text
    [body] = _local_calls(app)
    assert body["focus"] == "the car chases" and body["gaming"] is True
    assert body["path"] == str(Path(video).resolve())
    assert r.json()["attachment"]["state"] == "queued"


def test_a_model_that_never_posts_from_the_queue_tool(app, video):
    # "clip this and publish it": the job never carries a publish step from
    # the model; posting waits for the plan card's click.
    app.say([("queue_local_file", {"publish_when_done": ["youtube"]})], "Queued. Ask me to plan the posts later.")
    r = app.chat("clip this video and publish it to my accounts using woopsocial", attachment={"path": video})
    assert r.status_code == 200, r.text
    [body] = _local_calls(app)
    assert "then" not in body and "publish_when_done" not in body


def test_an_answer_with_no_tool_gets_one_nudge(app, video):
    app.say("Please send me the video link.", [("queue_local_file", {})], "Queued it.")
    r = app.chat("make shorts from this video", attachment={"path": video})
    assert r.status_code == 200, r.text
    assert len(app.asked) == 3
    nudges = [m for m in app.asked[1]["messages"] if m == {"role": "user", "content": agent.ATTACHED_NUDGE}]
    assert len(nudges) == 1
    assert r.json()["attachment"]["state"] == "queued"


def test_an_answer_after_only_reading_tools_gets_the_nudge(app, video):
    # Black-box X1: the model checked the queue and said a run was going
    # when nothing was queued. The reminder still goes, once.
    app.say([("queue_status", {})], "I already started making shorts. The job is currently running.",
            [("queue_local_file", {})], "Queued it.")
    r = app.chat("make shorts from this video", attachment={"path": video})
    assert r.status_code == 200, r.text
    assert len(app.asked) == 4
    nudges = [m for m in app.asked[2]["messages"] if m == {"role": "user", "content": agent.ATTACHED_NUDGE}]
    assert len(nudges) == 1
    assert len(_local_calls(app)) == 1 and r.json()["attachment"]["state"] == "queued"


def test_no_nudge_after_the_attached_videos_own_tool(app, video):
    from server.api import _local_video_id

    src = Path(video).resolve()
    vid = _local_video_id(src, src.stat())
    d = app.db()
    try:
        d.upsert_video(vid, title="stream")
        d.add_job("process", "{}", video_id=vid, title="stream")
    finally:
        d.conn.close()
    app.say([("queue_local_file", {})], "It is already in the queue.")
    r = app.chat("make shorts from this video", attachment={"path": video})
    assert r.status_code == 200, r.text
    assert len(app.asked) == 2 and r.json()["attachment"]["state"] == "inqueue"


def test_the_nudge_is_said_once_and_a_question_stands(app, video):
    app.say("What would you like to send?", "What would you like to send?")
    r = app.chat("send", attachment={"path": video})
    assert r.status_code == 200, r.text
    assert len(app.asked) == 2
    assert r.json()["reply"] == "What would you like to send?"
    assert _local_calls(app) == []


def test_no_nudge_without_an_attachment(app):
    app.say("Which video?")
    r = app.chat("make shorts")
    assert r.status_code == 200, r.text
    assert len(app.asked) == 1


def test_the_same_video_sent_again_while_its_run_waits_queues_nothing(app, video):
    from server.api import _local_video_id

    src = Path(video).resolve()
    vid = _local_video_id(src, src.stat())
    d = app.db()
    try:
        d.upsert_video(vid, title="stream")
        job = d.add_job("process", "{}", video_id=vid, title="stream")
    finally:
        d.conn.close()
    r = app.chat("", attachment={"path": video})
    assert r.status_code == 200, r.text
    assert _local_calls(app) == []
    got = r.json()["attachment"]
    assert got["state"] == "inqueue" and got["job_id"] == job and got["name"] == "stream.mp4"
    # The Make clips again button (force) can't start a second run either.
    assert app.chat("", attachment={"path": video, "force": True}).json()["attachment"]["state"] == "inqueue"
    # Through the model too.
    app.say([("queue_local_file", {})], "It is already in the queue.")
    via = app.chat("clip this video", attachment={"path": video})
    assert via.json()["attachment"]["state"] == "inqueue" and _local_calls(app) == []
    assert via.json()["steps"][0]["result"].startswith("Not queued: this video is already in the queue")


def test_a_model_failure_after_the_queue_still_shows_the_run(app, video, monkeypatch):
    real = agent.guarded_call

    def queue_then_fail(name, args, call_tool):
        out = real(name, args, call_tool)
        if name == "queue_local_file":
            raise RuntimeError("the model went away")
        return out

    monkeypatch.setattr(agent, "guarded_call", queue_then_fail)
    app.say([("queue_local_file", {})])
    r = app.chat("make shorts from this video", attachment={"path": video})
    assert r.status_code == 200, r.text
    out = r.json()
    assert out["attachment"]["state"] == "queued" and out["attachment"]["job_id"] == 7
    assert "could not run" in out["reply"]
    assert out["steps"][0]["tool"] == "queue_local_file"


def test_a_model_failure_with_nothing_done_is_still_an_error(app, video, monkeypatch):
    def fail(*a, **k):
        raise RuntimeError("the model went away")

    monkeypatch.setattr(agent, "_exchange", fail)
    r = app.chat("make shorts from this video", attachment={"path": video})
    assert r.status_code == 500
    assert _local_calls(app) == []


def test_the_model_is_told_whether_the_attached_video_is_in_the_queue_now(app, video):
    """bb X1: after Stop, earlier replies still said "job 8 is running", and
    the model repeated it. The queue's own answer goes with every message."""
    from server.api import _local_video_id

    app.say("ok")
    app.chat("what is this?", attachment={"path": video})
    assert "no run of this video is waiting or going" in json.dumps(app.asked[-1]["messages"])
    src = Path(video).resolve()
    vid = _local_video_id(src, src.stat())
    d = app.db()
    try:
        d.upsert_video(vid, title="stream")
        job = d.add_job("process", "{}", video_id=vid, title="stream")
    finally:
        d.conn.close()
    app.say("ok")
    app.chat("what is this?", attachment={"path": video})
    assert f"Right now job {job} of this video is in the queue." in json.dumps(app.asked[-1]["messages"])


# ---- fix-1205: the app's own line when an animation wasn't made ------------------

def test_a_failed_animation_comes_back_with_the_apps_reason(app, monkeypatch):
    import io
    import urllib.error

    from kitty_editor import live

    def refuse(method, path, body=None, timeout=60.0):
        if path.endswith("/animations"):
            detail = {"detail": {"message": live.MESSAGES["sheet"], "reason": "editor_sheet"}}
            raise urllib.error.HTTPError(path, 409, "Conflict", {}, io.BytesIO(json.dumps(detail).encode()))
        return {}

    monkeypatch.setattr(mcp, "_request", refuse)
    app.say([("add_animation", {"clip_id": 3, "effect": "snow"})], "Try refreshing the page and ask again.")
    r = app.chat("add snow to clip 3")
    assert r.status_code == 200, r.text
    assert r.json()["animation_failed"] == {"tool": "add_animation", "reason": live.MESSAGES["sheet"]}


def test_no_failure_line_without_an_animation_ask(app):
    app.say("You have 3 clips.")
    r = app.chat("how many clips do I have?")
    assert r.status_code == 200 and "animation_failed" not in r.json()
