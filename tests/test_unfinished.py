"""What the engine says closing the app would interrupt (server/unfinished.py),
and that what it promises for each kind is what the next start really does."""

import json

import pytest

from core import queue
from core.state import StateDB
from server import unfinished


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "state.db"
    d = StateDB(path)
    d.upsert_video("vid", title="Friday stream")
    d.conn.execute("INSERT INTO clips (id, video_id, start_s, end_s, score, title, hook, created_at) "
                   "VALUES (7, 'vid', 0, 9, 90, 'Big win', '', '')")
    d.conn.commit()
    queue.set_paused(d, False)
    d.close()
    return lambda: StateDB(path)


def _job(db, type_, payload, *, status="running", **kw):
    d = db()
    job = d.add_job(type_, json.dumps(payload), **kw)
    d.set_job(job, status=status)
    d.close()
    return job


def _items(db, tmp_path, lane=None):
    return unfinished.items(db, data_dir=tmp_path, editor_lane=lane)


def test_waiting_videos_are_not_unfinished(db, tmp_path):
    _job(db, "process", {"url": "x"}, status="queued", video_id="vid")
    assert _items(db, tmp_path) == []          # the queue on, between two videos
    d = db()
    queue.set_paused(d, True)
    d.close()
    assert _items(db, tmp_path) == []          # and stopped


@pytest.mark.parametrize(("type_", "payload", "what", "title"), [
    ("process", {"url": "x"}, "video", "Friday stream"),
    ("render", {"clip_id": 7}, "clip", "Big win"),
    ("translate", {"clip_ids": [7], "languages": ["es"]}, "translation", "Big win"),
    ("translate", {"clip_ids": [7, 8], "languages": ["es"]}, "translation", ""),
    ("editor_languages", {"project_id": "p", "languages": ["es"]}, "translation", ""),
    ("editor_layout", {"project_id": "p", "crop": "auto"}, "layout", ""),
])
def test_a_running_job_is_named_and_really_carries_on(db, tmp_path, type_, payload, what, title):
    job = _job(db, type_, payload, video_id="vid" if type_ == "process" else "")
    assert _items(db, tmp_path) == [{"what": what, "title": title, "next": "carries_on"}]
    d = db()
    d.recover_interrupted_jobs()               # what the next start does
    assert d.get_job(job)["status"] == "queued" and not queue.is_paused(d)
    d.close()


def test_a_stopped_queue_waits_for_start_but_a_layout_change_does_not(db, tmp_path):
    _job(db, "process", {"url": "x"}, title="My video")
    _job(db, "editor_layout", {"project_id": "p"}, title="Big win")
    d = db()
    queue.set_paused(d, True)
    d.close()
    assert _items(db, tmp_path) == [{"what": "video", "title": "My video", "next": "press_start"},
                                    {"what": "layout", "title": "Big win", "next": "carries_on"}]


def test_a_dub_in_a_paid_voice_waits_for_retry(db, tmp_path, monkeypatch):
    import voice

    monkeypatch.setattr(voice, "paid_dub", lambda data_dir, job: {"elevenlabs"} if job.get("dub") else set())
    _job(db, "translate", {"clip_ids": [7], "languages": ["es"], "dub": True})
    assert [i["next"] for i in _items(db, tmp_path)] == ["press_retry"]


def test_an_upload_is_never_sent_again_by_itself(db, tmp_path):
    d = db()
    post = d.add_publish_job(7, json.dumps({"title": "My post"}))
    waiting = d.add_publish_job(7, json.dumps({"title": "Later"}))
    d.conn.execute("UPDATE publish_jobs SET status = 'running' WHERE id = ?", (post,))
    d.conn.commit()
    assert _items(db, tmp_path) == [{"what": "upload", "title": "My post", "next": "check_account"}]
    d.recover_running_publish_jobs()
    assert d.get_publish_job(post)["status"] == "interrupted" and d.get_publish_job(waiting)["status"] == "queued"
    d.close()


def test_work_inside_a_request_is_noted_while_it_runs(db, tmp_path):
    with pytest.raises(RuntimeError), unfinished.during("thumbnail", [7]):
        with unfinished.during("upload", [7, 8], after="check_account"):
            assert _items(db, tmp_path) == [
                {"what": "thumbnail", "title": "Big win", "next": "make_again"},
                {"what": "upload", "title": "", "next": "check_account"}]
        raise RuntimeError
    assert _items(db, tmp_path) == []


def test_work_with_a_name_of_its_own_is_called_by_it(db, tmp_path):
    with unfinished.during("campaign_join", title="Example Clipping", after="joins_next"):
        assert _items(db, tmp_path) == [{"what": "campaign_join", "title": "Example Clipping", "next": "joins_next"}]
        assert unfinished.running("campaign_join", "campaign_link") == 1 and unfinished.running("upload") == 0
    assert unfinished.running("campaign_join") == 0


def test_an_export_is_called_by_its_clip(db, tmp_path):
    class Lane:
        def jobs(self):
            return [{"status": "running", "name": "big-win-7", "clip_id": 7},
                    {"status": "running", "name": "My whole video", "clip_id": None},
                    {"status": "running", "name": "gone-99", "clip_id": 99}]

    assert [i["title"] for i in _items(db, tmp_path, Lane())] == ["Big win", "My whole video", "gone-99"]


def test_exports_and_downloads_are_listed(db, tmp_path):
    from llm import pulls

    class Lane:
        def jobs(self):
            return [{"status": s, "name": s} for s in ("running", "queued", "done", "failed")]

    pulls.started("gemma3:4b")
    try:
        assert _items(db, tmp_path, Lane()) == [
            {"what": "export", "title": "running", "next": "make_again"},
            {"what": "export", "title": "queued", "next": "make_again"},
            {"what": "model", "title": "gemma3:4b", "next": "models_page"}]
    finally:
        pulls.finished("gemma3:4b")


def test_the_engine_answers_it(tmp_path):
    for module in ("fastapi", "httpx", "yaml", "numpy", "yt_dlp"):
        pytest.importorskip(module)
    import shutil
    from pathlib import Path

    from fastapi.testclient import TestClient

    from main import BUNDLED_CONFIG, load_config
    from server.api import create_app

    settings = tmp_path / "settings.yaml"
    shutil.copy(Path(__file__).resolve().parent.parent / "config" / "settings.yaml", settings)
    config = load_config(BUNDLED_CONFIG)
    config["paths"]["data_dir"] = str(tmp_path / "data")
    client = TestClient(create_app(config, settings), base_url="http://127.0.0.1")
    assert client.get("/unfinished").json() == {"items": []}
    _job(lambda: StateDB(tmp_path / "data" / "state.db"), "process", {"url": "x"}, title="My video")
    assert client.get("/unfinished").json()["items"][0]["title"] == "My video"
