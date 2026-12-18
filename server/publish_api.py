"""Routes for the posting schedule across WoopSocial and Upload-Post.

/publish/schedule lists every provider's posts, so someone who only uses
Upload-Post sees theirs too; /publish/sync reads what the services really
have (server/publish_sync.py) and updates the app's rows. Both answer 404
unless at least one provider is switched on.
"""

from pathlib import Path

from fastapi import HTTPException
from pydantic import BaseModel

from server import publish_sync
from server import uploadpost_service as up
from server import woopsocial_service as woop


class SyncIn(BaseModel):
    provider: str = ""


def install(app, *, db, data_dir) -> None:
    data_path = Path(data_dir)

    def _guard(d):
        if not (woop.is_enabled(d) or up.is_enabled(d)):
            raise HTTPException(404, "Publishing is not enabled")

    @app.get("/publish/schedule")
    def publish_schedule(provider: str = ""):
        """Every post still in the plan, soonest first, with where it goes,
        why it failed and when it is tried again. Posts removed on the
        service are left out."""
        if provider not in ("", "woopsocial", "upload_post"):
            raise HTTPException(400, "Unknown provider.")
        d = db()
        try:
            _guard(d)
            return {"posts": woop.upcoming(d, provider=provider, every_state=True)}
        finally:
            d.close()

    @app.post("/publish/sync")
    def publish_sync_now(body: SyncIn):
        """Bring the schedule in step with the services. Read only there."""
        if body.provider not in ("", "woopsocial", "upload_post"):
            raise HTTPException(400, "Unknown provider.")
        d = db()
        try:
            _guard(d)
            return publish_sync.sync(d, data_path, provider=body.provider or None)
        finally:
            d.close()
