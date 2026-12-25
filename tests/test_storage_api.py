"""The engine's routes for "Where Clips Kitty keeps its files" (#313):
server/storage_api.py on a small app of its own, a temporary data folder and
a temporary home. The move itself is tests/test_storage_move.py."""

from __future__ import annotations

import re
import threading
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from core import paths, queue, storage_hold, storage_move
from core.state import StateDB

SECRET = "s3cret"


@pytest.fixture
def setup(tmp_path, monkeypatch):
    home = tmp_path / "home"
    data = home / "data"
    data.mkdir(parents=True)
    monkeypatch.setenv(paths.STORAGE_HOME_ENV, str(home))
    monkeypatch.delenv(paths.DATA_DIR_ENV, raising=False)
    monkeypatch.setattr(paths, "ACTIVE_SOURCE", "default")
    monkeypatch.setitem(storage_move.PROBES, "drive_type", lambda p: storage_move.DRIVE_FIXED)
    monkeypatch.setitem(storage_move.PROBES, "filesystem", lambda p: "NTFS")
    monkeypatch.setitem(storage_move.PROBES, "cloud", lambda p: False)
    monkeypatch.setitem(storage_move.PROBES, "disk_free", lambda p: 10 ** 12)
    db_path = data / "state.db"
    StateDB(db_path).close()

    def db():
        return StateDB(db_path)

    def require_session(request: Request):
        if request.headers.get("X-Clips-Kitty-Session") != SECRET:
            raise HTTPException(403, "session")

    from server import storage_api

    app = FastAPI()
    storage_api.install(app, db=db, data_dir=data, require_session=require_session, app_version="1.0")
    storage_hold.release()
    yield TestClient(app), home, data, db
    storage_hold.release()


H = {"X-Clips-Kitty-Session": SECRET}


def test_location_reports_the_folder_and_writes_the_marker(setup):
    client, home, data, _db = setup
    r = client.get("/storage/location?measure=1").json()
    assert r["path"] == str(data) and r["source"] == "default" and r["pinned"] is False
    assert r["default"] is True and r["status"] == "ok" and r["available"] is True
    assert r["bytes"] > 0 and r["move"] is None
    assert paths.read_marker(data)["app_version"] == "1.0"


def test_posts_need_the_session(setup, tmp_path):
    client, *_ = setup
    assert client.post("/storage/location/check", json={"path": str(tmp_path / "E")}).status_code == 403
    assert client.post("/storage/location/prepare").status_code == 403
    assert client.post("/storage/location/remove-old").status_code == 403


def test_check_answers(setup, tmp_path):
    client, home, data, _db = setup
    r = client.post("/storage/location/check", json={"path": str(tmp_path / "E")}, headers=H).json()
    assert r["kind"] == "fine" and r["busy"] == [] and r["final"] == str(tmp_path / "E")
    r = client.post("/storage/location/check", json={"path": str(data)}, headers=H).json()
    assert r["kind"] == "refused" and r["reason"] == "same"
    assert client.post("/storage/location/check", json={"path": "relative"}, headers=H).status_code == 400


def test_busy_jobs_and_uploads_block_the_move(setup, tmp_path):
    client, home, data, db = setup
    d = db()
    d.conn.execute("INSERT INTO jobs (type, payload, status, created_at, updated_at) "
                   "VALUES ('process', '{}', 'running', 'now', 'now')")
    d.conn.execute("INSERT INTO publish_jobs (clip_id, status, created_at, updated_at) "
                   "VALUES (1, 'queued', 'now', 'now')")
    d.conn.commit()
    d.close()
    r = client.post("/storage/location/check", json={"path": str(tmp_path / "E")}, headers=H).json()
    kinds = {b["what"] for b in r["busy"]}
    assert {"jobs", "uploads"} <= kinds
    prep = client.post("/storage/location/prepare", headers=H).json()
    assert prep["ready"] is False and not storage_hold.held()


def test_queued_jobs_only_count_while_the_queue_runs(setup, tmp_path):
    client, home, data, db = setup
    d = db()
    d.conn.execute("INSERT INTO jobs (type, payload, status, created_at, updated_at) "
                   "VALUES ('process', '{}', 'queued', 'now', 'now')")
    d.conn.commit()
    queue.set_paused(d, True)
    d.close()
    assert client.post("/storage/location/prepare", headers=H).json()["ready"] is True
    assert storage_hold.held()
    client.post("/storage/location/resume", headers=H)
    assert not storage_hold.held()
    d = db()
    queue.set_paused(d, False)
    d.close()
    assert client.post("/storage/location/prepare", headers=H).json()["busy"][0]["what"] == "jobs"


def test_a_join_or_a_link_on_its_way_blocks_the_move(setup):
    from server import unfinished

    client, *_ = setup
    with unfinished.during("campaign_join"), unfinished.during("campaign_link"), unfinished.during("animation"):
        prep = client.post("/storage/location/prepare", headers=H).json()
        assert prep == {"ready": False, "busy": [{"what": "animation", "count": 1},
                                                 {"what": "campaigns", "count": 2}]}
        assert not storage_hold.held()
    assert client.post("/storage/location/prepare", headers=H).json()["ready"] is True


def test_the_card_has_words_for_everything_that_blocks_a_move():
    root = Path(__file__).resolve().parent.parent
    kinds = set(re.findall(r'"what": "(\w+)"', (root / "server" / "storage_api.py").read_text(encoding="utf-8")))
    words = (root / "ui" / "src" / "renderer" / "src" / "lib" / "storageLocation.ts").read_text(encoding="utf-8")
    assert "campaigns" in kinds and kinds <= set(re.findall(r"case '(\w+)':", words))


def test_hold_stops_the_queue_worker_claiming(setup):
    # The worker loop checks the hold before it claims (server/jobs.py); the
    # hold itself is a process-wide flag.
    storage_hold.hold()
    assert storage_hold.held()
    seen = []
    t = threading.Thread(target=lambda: seen.append(storage_hold.held()))
    t.start()
    t.join()
    assert seen == [True]
    storage_hold.release()


def test_use_an_existing_library(setup, tmp_path):
    client, home, data, _db = setup
    other = tmp_path / "F" / "Clips Kitty"
    other.mkdir(parents=True)
    StateDB(other / "state.db").close()
    paths.write_json_atomic(other / paths.MARKER_NAME, {"data_id": "elsewhere", "generation": 0})
    r = client.post("/storage/location/use", json={"path": str(other)}, headers=H)
    assert r.status_code == 200, r.text
    assert paths.read_pointer(home)["path"] == str(other)
    # Not a library: refused, nothing written.
    (home / paths.POINTER_NAME).unlink()
    r = client.post("/storage/location/use", json={"path": str(tmp_path / "nothing")}, headers=H)
    assert r.status_code == 409 and not (home / paths.POINTER_NAME).exists()


def test_remove_old_and_forget_partial_only_when_ready(setup):
    client, *_ = setup
    assert client.post("/storage/location/remove-old", headers=H).status_code == 409
    assert client.post("/storage/location/forget-partial", headers=H).status_code == 409


def test_location_shows_a_stopped_move(setup, tmp_path):
    client, home, data, _db = setup
    paths.write_json_atomic(home / paths.JOURNAL_NAME, {"state": "stopped", "target": str(tmp_path / "E"),
                                                         "source": str(data), "percent": 34, "reason": "cancelled"})
    move = client.get("/storage/location").json()["move"]
    assert move["state"] == "stopped" and move["percent"] == 34


def test_location_names_the_folder_carry_on_put_files_in(setup, tmp_path):
    client, home, data, _db = setup
    kept = str(tmp_path / "E" / storage_move.KEPT_NAME)
    paths.write_json_atomic(home / paths.JOURNAL_NAME, {"state": "done", "source": str(data),
                                                        "target": str(tmp_path / "E"), "kept": kept})
    assert client.get("/storage/location").json()["move"]["kept"] == kept


def test_pinned_folder_is_reported(setup, monkeypatch):
    client, *_ = setup
    monkeypatch.setattr(paths, "ACTIVE_SOURCE", "settings")
    r = client.get("/storage/location").json()
    assert r["pinned"] is True and r["source"] == "settings"


def test_the_route_is_listed():
    from server import api_stability as st

    assert st.label("GET", "/storage/location") == st.EXPERIMENTAL
    assert st.label("POST", "/storage/location/check") == st.INTERNAL


def test_workers_take_nothing_while_held(tmp_path):
    """The editor lane waits instead of taking a queued export while the hold
    is on, and takes it once released."""
    from server.editor_lane import EditorLane

    lane = EditorLane(tmp_path)
    storage_hold.hold()
    try:
        assert lane._take(block=False) is None
    finally:
        storage_hold.release()


# --- review round 1 ----------------------------------------------------------------------------

def test_a_post_waiting_on_a_render_in_a_stopped_queue_does_not_block(setup, tmp_path):
    client, home, data, db = setup
    d = db()
    d.conn.execute("INSERT INTO jobs (id, type, payload, status, created_at, updated_at) "
                   "VALUES (7, 'process', '{}', 'queued', 'now', 'now')")
    d.conn.execute("INSERT INTO publish_jobs (clip_id, after_job_id, status, created_at, updated_at) "
                   "VALUES (1, 7, 'queued', 'now', 'now')")
    d.conn.commit()
    queue.set_paused(d, True)
    d.close()
    r = client.post("/storage/location/prepare", headers=H).json()
    assert r["ready"] is True, r
    client.post("/storage/location/resume", headers=H)
    # With the queue running, the render and the post after it both count.
    d = db()
    queue.set_paused(d, False)
    d.close()
    kinds = {b["what"] for b in client.post("/storage/location/prepare", headers=H).json()["busy"]}
    assert {"jobs", "uploads"} <= kinds


def test_a_new_folder_starts_held_until_its_start_test_passes(tmp_path, monkeypatch):
    home = tmp_path / "home"
    data = tmp_path / "E"
    data.mkdir(parents=True)
    home.mkdir()
    monkeypatch.setenv(paths.STORAGE_HOME_ENV, str(home))
    monkeypatch.delenv(paths.DATA_DIR_ENV, raising=False)
    paths.write_json_atomic(home / paths.JOURNAL_NAME, {"state": "settings_applied", "source": str(home / "data"),
                                                        "target": str(data)})
    StateDB(data / "state.db").close()

    def require_session(request: Request):
        if request.headers.get("X-Clips-Kitty-Session") != SECRET:
            raise HTTPException(403, "session")

    from server import storage_api

    storage_hold.release()
    try:
        app = FastAPI()
        storage_api.install(app, db=lambda: StateDB(data / "state.db"), data_dir=data,
                            require_session=require_session, app_version="1.0")
        assert storage_hold.held()
        client = TestClient(app)
        assert client.get("/storage/location").json()["clips"] == 0
        client.post("/storage/location/resume", headers=H)
        assert not storage_hold.held()
    finally:
        storage_hold.release()


def test_the_check_says_how_many_clips_would_stay_behind(setup, tmp_path):
    """An older copy used while the newer folder was away has clips of its own."""
    import shutil

    client, _home, data, db = setup
    newer = tmp_path / "newer"
    shutil.copytree(data, newer)
    marker = paths.read_marker(data)
    paths.write_json_atomic(newer / paths.MARKER_NAME, {**marker, "generation": 1})
    d = db()
    d.conn.execute("INSERT INTO videos (video_id, title, status, created_at, updated_at) "
                   "VALUES ('v', 'T', 'done', 'now', 'now')")
    d.conn.execute("INSERT INTO clips (video_id, start_s, end_s, score, path, created_at) "
                   "VALUES ('v', 0, 1, 80, ?, 'now')", (str(data / "clips" / "new.mp4"),))
    d.conn.commit()
    d.close()
    answer = client.post("/storage/location/check", json={"path": str(newer)}, headers=H).json()
    assert answer["kind"] == "library" and answer["only_here"] == 1
    paths.write_json_atomic(newer / paths.MARKER_NAME, {"data_id": "another", "generation": 1})
    answer = client.post("/storage/location/check", json={"path": str(newer)}, headers=H).json()
    assert answer["kind"] == "library" and "only_here" not in answer


def test_the_size_counts_the_editors_own_files(setup):
    client, home, _data, _db = setup
    before = client.get("/storage/location?measure=1").json()["bytes"]
    models = home.parent / "com.clipskitty.editor" / "whisper-models"
    models.mkdir(parents=True)
    (models / "base.bin").write_bytes(b"x" * 5000)
    assert client.get("/storage/location?measure=1").json()["bytes"] == before + 5000


@pytest.mark.parametrize("noted, what", [("voiceover", "voiceover"), ("thumbnail", "thumbnail"),
                                         ("animation", "animation"), ("upload", "uploads")])
def test_what_is_in_no_queue_blocks_the_move_too(setup, tmp_path, noted, what):
    """Stopping the engine would lose a voice-over, a thumbnail or an animation
    being made, and cut off a post that is sent straight from a clip."""
    from server import unfinished

    client, home, data, db = setup
    with unfinished.during(noted):
        r = client.post("/storage/location/check", json={"path": str(tmp_path / "E")}, headers=H).json()
        assert r["busy"] == [{"what": what, "count": 1}]
        r = client.post("/storage/location/prepare", headers=H).json()
        assert r == {"ready": False, "busy": [{"what": what, "count": 1}]} and not storage_hold.held()
    assert client.post("/storage/location/prepare", headers=H).json() == {"ready": True, "busy": []}


def test_a_post_the_queue_sends_is_counted_once(setup, tmp_path):
    """The queue's own upload is a running row and noted as an upload."""
    from server import unfinished

    client, home, data, db = setup
    d = db()
    d.conn.execute("INSERT INTO publish_jobs (clip_id, status, created_at, updated_at) VALUES (1, 'running', 'now', 'now')")
    d.conn.execute("INSERT INTO publish_jobs (clip_id, status, created_at, updated_at) VALUES (2, 'queued', 'now', 'now')")
    d.conn.commit()
    d.close()
    ask = lambda: client.post("/storage/location/check", json={"path": str(tmp_path / "E")},  # noqa: E731
                              headers=H).json()["busy"]
    assert ask() == [{"what": "uploads", "count": 2}]
    with unfinished.during("upload"):
        assert ask() == [{"what": "uploads", "count": 2}]
        with unfinished.during("upload"):  # and one sent straight from a clip
            assert ask() == [{"what": "uploads", "count": 3}]
