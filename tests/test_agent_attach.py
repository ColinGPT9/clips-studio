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

    def get(self, url, timeout=None):
        return Resp(200, {"models": [{"name": "gemma4:e4b", "modified_at": "2026-11-01"}]})

    def post(self, url, json=None, timeout=None):
        if url.endswith("/api/show"):
            return Resp(200, {"capabilities": ["completion", "tools"]})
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


# ---- the plain cases: decided by code, no model ---------------------------------------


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


def test_a_topic_is_the_clips_focus(app, video):
    r = app.chat("Clip this video, the robberies", attachment={"path": video})
    assert r.status_code == 200, r.text
    assert app.asked == []
    assert _local_calls(app)[0]["focus"] == "the robberies"


def test_a_one_word_topic_makes_a_job(app, video):
    # fix:attach-r3: the placeholder invites one word; "robberies" got
    # "I need a source video first" and no job.
    r = app.chat("robberies", attachment={"path": video})
    assert r.status_code == 200, r.text
    assert app.asked == []
    assert r.json()["attachment"]["state"] == "queued"
    assert _local_calls(app)[0]["focus"] == "robberies"


@pytest.mark.parametrize("topic", ["car chases", "boss fight"])
def test_a_bare_topic_makes_a_job(app, video, topic):
    # fix:attach-r4: "car chases" went to the model, which asked for a video
    # source first and made no job.
    r = app.chat(topic, attachment={"path": video})
    assert r.status_code == 200, r.text
    assert app.asked == []
    assert r.json()["attachment"]["state"] == "queued"
    assert _local_calls(app)[0]["focus"] == topic


@pytest.mark.parametrize("message", ["turn it off", "turn this down", "turn this video"])
def test_turn_without_into_shorts_makes_no_job(app, video, message):
    app.say("What should I do with it?")
    r = app.chat(message, attachment={"path": video})
    assert r.status_code == 200, r.text
    assert "queue_local_file" not in _tool_names(app.asked[0])
    assert _local_calls(app) == []


def test_turn_it_into_shorts_makes_a_job(app, video):
    r = app.chat("turn it into shorts", attachment={"path": video})
    assert r.status_code == 200, r.text
    assert app.asked == []
    assert r.json()["attachment"]["state"] == "queued"


def test_a_retry_word_goes_to_the_model_with_the_queue_tool(app, video):
    app.say("Say if you want them made again.")
    r = app.chat("redo", attachment={"path": video})
    assert r.status_code == 200, r.text
    assert "queue_local_file" in _tool_names(app.asked[0])
    assert _local_calls(app) == []


def test_a_remark_is_never_offered_the_queue_tool(app, video):
    app.say("Thanks! Say Clip this video when you want Shorts.")
    r = app.chat("nice video", attachment={"path": video})
    assert r.status_code == 200, r.text
    assert "queue_local_file" not in _tool_names(app.asked[0])
    assert _local_calls(app) == []


def test_open_it_in_the_editor_is_the_windows_job(app, video):
    r = app.chat("open it in the editor vertical", attachment={"path": video})
    assert r.status_code == 200, r.text
    assert app.asked == [] and _local_calls(app) == []
    assert r.json()["attachment"]["state"] == "edit" and r.json()["attachment"]["shape"] == "9:16"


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
    # The editor was not asked for, so it is not offered (fix:attach-r2).
    assert "open_attached_video" not in tools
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


# ---- only what the words ask (fix:attach-r2) ----------------------------------------------


@pytest.mark.parametrize("message", ["summarize this video", "oops wrong file", "nevermind", "wrong video"])
def test_words_that_ask_for_no_clips_make_no_job(app, video, message):
    # gemma4:e4b called both tools for "summarize this video" when they were
    # offered: neither is offered now, and either one written anyway is refused.
    app.say([("open_attached_video", {}), ("queue_local_file", {"focus": "key moments and summary"})],
            "I can't watch videos. Say \"Clip this video\" for Shorts.")
    r = app.chat(message, attachment={"path": video})
    assert r.status_code == 200, r.text
    assert app.asked, "the model answers these"
    names = _tool_names(app.asked[0])
    assert "queue_local_file" not in names and "open_attached_video" not in names
    seen = json.dumps(app.asked[0]["messages"])
    assert "call queue_local_file" not in seen and "call open_attached_video" not in seen
    assert _local_calls(app) == []
    assert all(s["result"] == attachments.NOT_ASKED for s in r.json()["steps"])
    # Nothing was done: the chip goes back for the next message.
    assert r.json()["attachment"]["state"] == "unused"
    assert not agent.changed_something(r.json()["steps"])


def test_asking_for_the_editor_offers_only_the_editor(app, video):
    app.say([("queue_local_file", {}), ("open_attached_video", {"shape": "source"})], "Opened.")
    r = app.chat("open it in the editor, is it long?", attachment={"path": video})
    assert r.status_code == 200, r.text
    names = _tool_names(app.asked[0])
    assert "open_attached_video" in names and "queue_local_file" not in names
    assert _local_calls(app) == []
    assert r.json()["attachment"]["state"] == "edit"


# ---- a long import (fix:attach-r2) ------------------------------------------------------------


def test_the_import_has_no_timeout(app, video):
    app.chat("", attachment={"path": video})
    assert app.waits == [None]


def test_an_import_past_the_wait_finds_its_job_and_is_never_queued_twice(app, video):
    from server.api import _local_video_id

    src = Path(video).resolve()
    vid = _local_video_id(src, src.stat())
    d = app.db()
    try:
        d.upsert_video(vid, title="stream")
        job = d.add_job("process", "{}", video_id=vid, title="stream")
    finally:
        d.conn.close()
    app.answer(TimeoutError("timed out"))
    app.say([("queue_local_file", {}), ("queue_local_file", {"force": True})], "It is being added.")
    r = app.chat("clip it with captions off", attachment={"path": video})
    assert r.status_code == 200, r.text
    assert len(_local_calls(app)) == 1
    steps = r.json()["steps"]
    assert steps[0]["result"] == attachments.IMPORTING_TEXT
    assert "something failed" not in steps[0]["result"]
    assert steps[1]["result"].startswith("Not done: this video was already queued")
    got = r.json()["attachment"]
    assert got["state"] == "queued" and got["job_id"] == job and got["video_id"] == vid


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
