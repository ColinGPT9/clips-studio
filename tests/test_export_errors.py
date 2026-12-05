"""A clip export Windows refuses to write says why instead of a bare 500.

Controlled folder access, an antivirus or the folder's own permissions can
block new files in the export folder a user picked. The copy then raises
PermissionError; the request must answer 400 with a reason the UI shows, and
leave no partial file behind.
"""

import shutil
from pathlib import Path

import pytest

from core.state import StateDB

NOW = "2026-09-15T09:00:00"


@pytest.fixture
def api_env(tmp_path):
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from main import BUNDLED_CONFIG, load_config
    from server.api import create_app

    data_dir = tmp_path / "data"
    config = load_config(BUNDLED_CONFIG)
    config["paths"]["data_dir"] = str(data_dir)
    app = create_app(config, tmp_path / "settings.yaml")
    db = StateDB(data_dir / "state.db")
    db.conn.execute(
        "INSERT INTO videos (video_id, title, status, created_at, updated_at)"
        " VALUES ('vid1', 'A stream', 'done', ?, ?)",
        (NOW, NOW),
    )
    media = tmp_path / "media"
    media.mkdir()
    src = media / "a.mp4"
    src.write_bytes(b"not really a video")
    cur = db.conn.execute(
        "INSERT INTO clips (video_id, start_s, end_s, score, hook, path, title, created_at)"
        " VALUES ('vid1', 0, 30, 80, 'a', ?, 'Clip a', ?)",
        (str(src), NOW),
    )
    db.conn.commit()
    client = TestClient(app, base_url="http://127.0.0.1")
    yield client, db, cur.lastrowid, tmp_path
    db.conn.close()


def _denied_copy(src, dst, *args, **kwargs):
    Path(dst).write_bytes(b"partial")  # a copy that got partway, then was refused
    raise PermissionError(13, "Permission denied", str(dst))


def test_refused_copy_answers_400_with_the_reason_and_leaves_no_file(api_env, monkeypatch):
    client, db, cid, tmp_path = api_env
    out = tmp_path / "out"
    monkeypatch.setattr(shutil, "copy2", _denied_copy)

    r = client.post(f"/clips/{cid}/export", json={"folder": str(out)})

    assert r.status_code == 400
    detail = r.json()["detail"]
    assert "can't save into that folder" in detail
    assert "Permission denied" in detail
    assert "Controlled folder access" in detail
    assert list(out.iterdir()) == []
    row = db.conn.execute("SELECT exported_at FROM clips WHERE id=?", (cid,)).fetchone()
    assert row["exported_at"] == ""  # nothing was copied, so not marked


def test_refused_batch_copy_answers_400(api_env, monkeypatch):
    client, _, cid, tmp_path = api_env
    out = tmp_path / "out"
    monkeypatch.setattr(shutil, "copy2", _denied_copy)

    r = client.post("/export/batch", json={"clip_ids": [cid], "folder": str(out)})

    assert r.status_code == 400
    assert "can't save into that folder" in r.json()["detail"]
    assert list(out.iterdir()) == []


def test_folder_that_cannot_be_made_answers_400(api_env):
    client, _, cid, tmp_path = api_env
    blocker = tmp_path / "taken"
    blocker.write_bytes(b"a file where the folder should go")

    r = client.post(f"/clips/{cid}/export", json={"folder": str(blocker / "sub")})

    assert r.status_code == 400
    assert "can't save into that folder" in r.json()["detail"]


def test_export_that_works_is_unchanged(api_env):
    client, _, cid, tmp_path = api_env
    out = tmp_path / "out"

    r = client.post(f"/clips/{cid}/export", json={"folder": str(out)})

    assert r.status_code == 200
    assert [Path(p).name for p in r.json()["exported"]] == ["clip-a.mp4"]
    assert (out / "clip-a.mp4").read_bytes() == b"not really a video"
