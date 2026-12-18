"""Shared set-up for the publishing tests that talk to the stand-ins.

A real StateDB in a temp folder, the real WoopSocial and Upload-Post clients
pointed at the stand-ins through the loopback-only test override, and a fake
key (never a real one). Clips are tiny files of a chosen size.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from fakes.uploadpost_standin import UploadPostStandIn
from fakes.woopsocial_standin import WoopSocialStandIn

from core.state import StateDB
from server import uploadpost_service, woopsocial_service


@dataclass
class Env:
    db: StateDB
    data_dir: Path
    woop: WoopSocialStandIn
    up: UploadPostStandIn
    tmp: Path

    def clip(self, n: int, *, size: int = 2000, video: str = "vid1") -> int:
        self.db.upsert_video(video, title="A video")
        f = self.tmp / f"{video}_{n}.mp4"
        f.write_bytes(os.urandom(size))
        return self.db.add_clip(video, n * 10.0, n * 10.0 + 8, 90 - n, f"Clip hook {n}",
                                path=str(f))

    def row(self, clip_id: int, platform: str = "youtube"):
        return self.db.conn.execute(
            "SELECT * FROM clip_publishes WHERE clip_id = ? AND platform = ?", (clip_id, platform)
        ).fetchone()

    def ledger(self):
        return self.db.conn.execute("SELECT * FROM woopsocial_media ORDER BY uploaded_at").fetchall()

    def publish(self, clip_ids, platforms=("youtube",), **kwargs):
        return woopsocial_service.publish_clips(self.db, self.data_dir, clip_ids=list(clip_ids),
                                                platforms=list(platforms), **kwargs)


def make_env(tmp_path: Path, monkeypatch, *, youtube_accounts: int = 1,
             profiles=("clips-kitty",)) -> Env:
    woop = WoopSocialStandIn(youtube_accounts=youtube_accounts).start()
    up = UploadPostStandIn(profiles=profiles).start()
    monkeypatch.setenv(woopsocial_service.TEST_URL_ENV, woop.url)
    monkeypatch.setenv(uploadpost_service.TEST_URL_ENV, up.url)
    monkeypatch.setattr(woopsocial_service, "load_key", lambda _d: "test-woop-key-0000")
    monkeypatch.setattr(uploadpost_service, "load_key", lambda _d: "test-up-key-0000")
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    db = StateDB(tmp_path / "state.db")
    woopsocial_service.save_settings(db, {"enabled": True})
    uploadpost_service.save_settings(db, {"enabled": True, "profile": profiles[0]})
    return Env(db=db, data_dir=data_dir, woop=woop, up=up, tmp=tmp_path)


def close_env(env: Env) -> None:
    env.db.close()
    env.woop.stop()
    env.up.stop()
