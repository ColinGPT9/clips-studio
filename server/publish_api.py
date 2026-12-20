"""Routes for the posting schedule across WoopSocial and Upload-Post.

/publish/schedule lists every provider's posts, so someone who only uses
Upload-Post sees theirs too; /publish/sync reads what the services really
have (server/publish_sync.py) and updates the app's rows, and answers 404
unless at least one provider is switched on. The schedule is the app's own
record, so it is there either way.
"""

from pathlib import Path

from fastapi import HTTPException
from pydantic import BaseModel

from publish.errors import PublishError
from server import publish_retry, publish_sync
from server import uploadpost_service as up
from server import woopsocial_service as woop
from server.events import broadcaster
from server.feedback import redact


class SyncIn(BaseModel):
    provider: str = ""
    # Refresh, pressed by a person: posts waiting for room are tried again
    # now too. The timed syncs leave them to their own times.
    retry_waiting: bool = False


class RetryIn(BaseModel):
    clip_id: int
    platforms: list[str] = []
    # The channel a person picked in Try again, {platform: account id}, for a
    # post that doesn't say which by itself (publish_retry._target).
    accounts: dict[str, str | list[str]] | None = None


def install(app, *, db, data_dir) -> None:
    data_path = Path(data_dir)

    def _guard(d):
        if not (woop.is_enabled(d) or up.is_enabled(d)):
            raise HTTPException(404, "No posting service is switched on. Turn one on in Settings.")

    @app.get("/publish/schedule")
    def publish_schedule(provider: str = ""):
        """Every post still in the plan, soonest first, with where it goes,
        why it failed and when it is tried again. Posts removed on the
        service are left out. Read with every provider switched off too: a
        post that failed before must stay findable."""
        if provider not in ("", "woopsocial", "upload_post"):
            raise HTTPException(400, "Unknown provider.")
        d = db()
        try:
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
            out = publish_sync.sync(d, data_path, provider=body.provider or None,
                                    include_off=not body.provider)
            if body.retry_waiting and woop.is_enabled(d):
                publish_retry.nudge_waiting(d)
            return out
        finally:
            d.close()

    @app.get("/publish/slots")
    def publish_slots(provider: str = "woopsocial", count: int = 1, per_day: int = 5,
                      gap_hours: float = 1):
        """When the next `count` clips would go out on a daily plan, around the
        posts already in it: what the Publish window shows before its Yes. The
        batch routes use the same plan."""
        if provider not in ("woopsocial", "upload_post"):
            raise HTTPException(400, "Unknown provider.")
        d = db()
        try:
            _guard(d)
            try:
                times = woop.schedule_times(d, max(0, min(count, 500)), per_day=per_day,
                                            gap_hours=gap_hours, provider=provider)
            except PublishError as e:
                raise HTTPException(400, e.message) from e
            return {"times": times, "queued": woop.slots_ahead(d, provider)}
        finally:
            d.close()

    @app.get("/publish/activity")
    def publish_activity():
        """What the posting schedule did lately (room freed, posts sent again,
        changes found on the services), oldest first, for an Activity feed
        that wasn't open when it happened. Since the app started."""
        return {"events": broadcaster.recent()}

    @app.post("/publish/retry")
    def publish_retry_now(body: RetryIn):
        """Try again, for a failed or waiting post on either provider. The
        service is asked first, so one that went out is never sent twice."""
        d = db()
        try:
            services = {"woopsocial": woop, "upload_post": up}
            on = [name for name, service in services.items()
                  if service.is_enabled(d) and service.has_key(data_path)]
            try:
                results = publish_retry.retry_clip(d, data_path, body.clip_id, body.platforms,
                                                   providers=on, accounts=body.accounts)
            except PublishError as e:
                raise HTTPException(400, redact(e.message)[:500]) from e
            if results is None:
                # A failed post on a service that is off still shows in the
                # schedule, so say what stops it and how to carry on.
                for row in d.clip_publishes(body.clip_id):
                    name = row["provider"]
                    if (name not in services or name in on
                            or row["state"] not in ("failed", "waiting_space")
                            or (body.platforms and row["platform"] not in body.platforms)):
                        continue
                    label = {"woopsocial": "WoopSocial", "upload_post": "Upload-Post"}[name]
                    if not services[name].is_enabled(d):
                        raise HTTPException(400, f"{label} is switched off, so this was not sent. "
                                                 "Turn it on in Settings, then press Try again.")
                    raise HTTPException(400, f"{label} has no API key saved, so this was not sent. "
                                             "Add your key in Settings, then press Try again.")
                _guard(d)
                raise HTTPException(400, "Nothing failed on that clip.")
            return {"results": results}
        finally:
            d.close()
