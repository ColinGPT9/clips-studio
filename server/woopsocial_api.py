"""HTTP routes for publishing through WoopSocial.

Mirrors server/uploadpost_api.py: same route shapes, same rules, same
`clip_publishes` table underneath, so the renderer talks to whichever
provider is switched on without caring which it is. Installed with one call
from create_app().

The two rules that hold everywhere here:

* A switched-off feature 404s and /woopsocial/status says only
  `{"enabled": false}`. Off should read as absent.
* **The API key never leaves the backend.** The UI gets `has_key` and four
  characters. Errors go through redact().
"""

from pathlib import Path
from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, Field

from campaigns import post_links
from core import in_use
from publish import targets
from publish.errors import PublishError
from publish.woopsocial import FROM_PLATFORM, PLATFORMS, account_rows
from server import posts, publish_retry, publish_sync, unfinished, woopsocial_space
from server import woopsocial_service as service
from server.feedback import redact


class KeyIn(BaseModel):
    api_key: str


class SettingsIn(BaseModel):
    enabled: bool | None = None
    platforms: list[str] | None = None
    common_description: str | None = None
    affiliate_url: str | None = None
    # Send a clip over 100 MB as a smaller copy (off unless chosen).
    smaller_copy: bool | None = None


class ConnectIn(BaseModel):
    platform: str = ""


class BatchIn(BaseModel):
    discord_destination_id: int | None = Field(default=None, ge=1)
    clip_ids: list[int] = []
    platforms: list[str] = []
    overrides: dict[str, dict] = {}
    # Hours between posts. 24 is one a day, which is the usual shape for
    # spreading a video's clips across a month.
    every_hours: float = 0
    start_at: str = ""
    # Added to every clip in the run, on top of whatever tags each clip
    # already carries. The "#" is optional; duplicates are dropped.
    hashtags: list[str] = []
    # Clip id -> platforms to hold it back from. Absent means every clip
    # goes to every platform picked, which is the usual case; this is for
    # the handful a stricter platform should not get.
    exclude: dict[str, list[str]] = {}
    # A daily budget, which is the shape posting limits actually take:
    # WoopSocial allows five YouTube posts a day. per_day 0 keeps the old
    # flat every_hours behaviour for anything already calling it.
    per_day: int = 0
    gap_hours: float = 1
    # "Post to": {platform: account id or username}. A platform left out goes
    # to every connected account of it, as before. Other forms an app or a
    # model may send are read too (publish/targets.py); what can't be
    # understood is refused, never left out.
    accounts: dict | list | str | None = None
    # What happens on a platform with several connected accounts and no choice
    # in `accounts` ("all" is one). "": it goes to all of them, as before (the
    # Publish window shows that choice). "named": refused, with the list of
    # them (apps and AI models). "card": AI Chat's plan card. The plan answers
    # `channels`, its tick boxes, and the button's send is refused like "named".
    channel_rule: Literal["", "named", "card"] = ""


class PublishIn(BaseModel):
    discord_destination_id: int | None = Field(default=None, ge=1)
    platforms: list[str] = []
    title: str = ""
    description: str = ""
    tags: list[str] = []
    overrides: dict[str, dict] = {}
    scheduled_date: str = ""
    accounts: dict | list | str | None = None   # as BatchIn.accounts


class SpaceFreeIn(BaseModel):
    dry_run: bool = True


class RetryIn(BaseModel):
    clip_id: int
    platforms: list[str] = []
    # The channel a person picked in Try again, {platform: account id}, for a
    # post that doesn't say which by itself (publish_retry._target).
    accounts: dict[str, str | list[str]] | None = None


def install(app, *, config, db, data_dir, publish_worker=None) -> None:
    data_path = Path(data_dir)

    def _guard(d):
        if not service.is_enabled(d):
            raise HTTPException(404, "WoopSocial publishing is not enabled")

    def _fail(e: Exception) -> HTTPException:
        message = e.message if isinstance(e, PublishError) else str(e)
        return HTTPException(400, redact(message)[:500])

    def _client():
        if not service.has_key(data_path):
            raise HTTPException(400, "No WoopSocial API key is set.")
        return service.make_client(data_path)

    def _project(d, client) -> str:
        """The project id, created on first use.

        Their accounts hang off a project, and a creator should never be
        asked to make one — so if none is remembered, an existing one is
        adopted or a new one is created under a fixed name.
        """
        settings = service.load_settings(d)
        existing = settings.get("project_id") or ""
        if existing:
            return existing
        projects = client.projects()
        if projects:
            found = str(projects[0].get("id") or "")
        else:
            found = str((client.create_project(service.DEFAULT_PROJECT_NAME) or {}).get("id") or "")
        if found:
            service.save_settings(d, {"project_id": found})
        return found

    def _read_targets(platforms, accounts, *, default: str = "") -> tuple[list[str], dict]:
        """The platforms and the account choice of a request, checked against
        each other. Refused with a 400 when either can't be understood."""
        try:
            choice = targets.read_accounts(accounts)
            return targets.settle_platforms(
                targets.read_platforms(platforms, supported=PLATFORMS, service="WoopSocial"),
                choice, default=default), choice
        except PublishError as e:
            raise _fail(e) from e

    def _resolve_accounts(client, project: str, choice: dict, platforms: list[str],
                          said: dict | None = None, card: bool = False,
                          seen: list | None = None) -> dict:
        """Turn the choice (targets.read_accounts) into {platform: id, or a
        list of ids}. An account that isn't connected is refused before
        anything is uploaded, and so is a choice that can't be checked. With
        `said` (the choice with every "all" in it, channel_rule "named"), so
        is a platform whose several accounts were left open."""
        try:
            rows = client.social_accounts(project)
        except PublishError as e:
            raise targets.unread(e, "WoopSocial") from e
        rows = account_rows(rows)
        if seen is not None:
            seen[:] = rows
        picked = targets.match_accounts(choice, rows, platforms)
        if said is not None:
            still = targets.left_open(said, rows, platforms, picked)
            if still:
                raise targets.ask_which(still, card=card)
        if card:
            # The card sends the ids of every channel it shows; a platform
            # with a channel now that the plan didn't have one for (connected
            # since, or not known then) is ticked by the person first.
            late = [p for p in platforms if p not in picked and any(a["platform"] == p for a in rows)]
            if late:
                raise targets.AccountChoiceError(
                    f"Tick the {' and '.join(map(targets.platform_label, late))} channel on the card first. "
                    "It wasn't on the card when this plan was made, so nothing was posted.")
        # Every platform's exact accounts from here on: no choice is every
        # account connected now, never one connected later.
        pinned, _ = service.pin_accounts(rows, choice, platforms)
        return {p: ids[0] if len(ids) == 1 else ids for p, ids in pinned.items()}

    # ---- status and settings --------------------------------------------

    @app.get("/woopsocial/status")
    def woopsocial_status():
        d = db()
        try:
            return service.status_payload(d, data_path)
        finally:
            d.close()

    @app.patch("/woopsocial/settings")
    def woopsocial_settings(body: SettingsIn):
        d = db()
        try:
            service.save_settings(
                d, {k: v for k, v in body.model_dump().items() if v is not None}
            )
            return service.status_payload(d, data_path)
        finally:
            d.close()

    # ---- the key ---------------------------------------------------------

    @app.put("/woopsocial/key")
    def put_key(body: KeyIn):
        key = (body.api_key or "").strip()
        if not key:
            raise HTTPException(400, "Enter your WoopSocial API key.")
        service.save_key(data_path, key)
        d = db()
        try:
            try:
                account = service.make_client(data_path).validate_key()
            except PublishError as e:
                # A key that does not work is discarded rather than left
                # making the card claim a connection that is not there.
                service.wipe_key(data_path)
                raise _fail(e) from e
            return {
                **service.status_payload(d, data_path),
                "projects": len(account.get("projects") or []),
            }
        finally:
            d.close()

    @app.delete("/woopsocial/key")
    def delete_key():
        removed = service.wipe_key(data_path)
        d = db()
        try:
            return {"removed": removed, **service.status_payload(d, data_path)}
        finally:
            d.close()

    # ---- social accounts -------------------------------------------------

    @app.get("/woopsocial/connections")
    def connections():
        d = db()
        try:
            _guard(d)
            client = _client()
            try:
                rows = client.social_accounts(_project(d, client))
                accounts = []
                for row in rows:
                    platform = FROM_PLATFORM.get(str(row.get("platform") or "").upper())
                    identifier = row.get("id")
                    if not platform or not identifier:
                        continue
                    username = row.get("username")
                    accounts.append({"id": str(identifier), "platform": platform,
                                     "username": username[:100] if isinstance(username, str) else ""})
                return {"connected": sorted({row["platform"] for row in accounts}), "accounts": accounts}
            except PublishError as e:
                raise _fail(e) from e
        finally:
            d.close()

    @app.post("/woopsocial/connect")
    def connect(body: ConnectIn):
        """A browser link for connecting one platform.

        Unlike Upload-Post's single hosted page, WoopSocial authorises one
        platform at a time, so the caller names which.
        """
        d = db()
        try:
            _guard(d)
            if not body.platform:
                raise HTTPException(400, "Which platform?")
            client = _client()
            try:
                url = client.connect_url(_project(d, client), body.platform)
            except PublishError as e:
                raise _fail(e) from e
            if not url:
                raise HTTPException(
                    400, "WoopSocial did not return a connection link. Try again."
                )
            return {"url": url, "platform": body.platform}
        finally:
            d.close()

    # ---- publishing ------------------------------------------------------

    @app.post("/woopsocial/clips/{clip_id}/publish")
    def publish_clip(clip_id: int, body: PublishIn):
        # Held until its post is recorded, which is only once the upload is
        # done: Make clips again can't delete the clip meanwhile.
        with in_use.holding([clip_id]), unfinished.during("upload", [clip_id], after="check_account"):
            return _publish_clip(clip_id, body)

    def _publish_clip(clip_id: int, body: PublishIn):
        from publish.errors import NotConnected
        from publish.uploadpost import validate_schedule
        from publish.woopsocial import PlatformOutcome, WoopSocialPublisher

        d = db()
        try:
            _guard(d)
            clip = d.get_clip(clip_id)
            if clip is None:
                raise HTTPException(404, "no such clip")
            if not body.title.strip():
                raise HTTPException(400, "A title is required.")
            platforms, choice = _read_targets(body.platforms, body.accounts)
            if not platforms:
                raise HTTPException(400, "Pick at least one platform.")
            if not (clip["path"] and Path(clip["path"]).exists()):
                raise HTTPException(
                    400, "This clip has no rendered file yet. Apply your edits first."
                )
            # One row per clip and platform: a second send while the first is
            # still waiting would hide the first from the schedule and from
            # sync. Checked before anything is uploaded.
            waiting = posts.still_waiting(d, clip_id, platforms)
            if waiting:
                raise HTTPException(400, posts.still_waiting_message(waiting, provider="woopsocial"))

            settings = service.load_settings(d)
            text = body.description
            standing = (settings.get("common_description") or "").strip()
            if standing:
                text = f"{text}\n\n{standing}".strip()
            if body.tags:
                text = f"{text}\n\n{' '.join('#' + t.lstrip('#') for t in body.tags)}".strip()

            try:
                when = validate_schedule(body.scheduled_date)
            except PublishError as e:
                raise _fail(e) from e

            client = _client()
            # The smaller copy only for a creator who turned it on.
            shrink = {"smaller_copy": True} if settings.get("smaller_copy") else {}
            try:
                project = _project(d, client)
            except PublishError as e:
                raise _fail(e) from e
            publisher = WoopSocialPublisher(client, project, **shrink)
            # A full WoopSocial library frees the app's copies of clips that
            # are already posted, then tries once more. Clips stay in the app.
            publisher.on_storage_full = woopsocial_space.room_maker(d, data_path)
            seen: list = []
            try:
                chosen = _resolve_accounts(client, project, choice, platforms, seen=seen)
            except PublishError as e:
                raise _fail(e) from e
            try:
                post_links.prepare(d, destination_id=body.discord_destination_id, clip_id=clip_id,
                                   platforms=platforms, provider="woopsocial", title=body.title.strip())
            except ValueError as e:
                raise HTTPException(400, str(e)) from e
            # The upload is in the ledger the moment it lands, and an earlier
            # upload of this clip that no post took, or the copy another
            # platform's post of it uses, is used again.
            reuse = service.reusable_media(d, clip, project, platforms=platforms)
            landed = [reuse] if reuse else []
            publisher.on_uploaded = service.upload_recorder(d, project_id=project, clip_id=clip_id,
                                                            clip=clip, landed=landed)
            publisher.reuse_media = reuse
            visibility = posts.visibilities("woopsocial", platforms, body.overrides)
            spec = {"title": body.title.strip(), "text": text, "overrides": body.overrides,
                    "accounts": chosen}
            remember = {"platforms": platforms,
                        **({"accounts": service.remembered_accounts(settings, platforms, chosen, seen)}
                           if body.accounts else {})}
            linked = [p for p in platforms if p in chosen]
            try:
                if not linked:
                    raise NotConnected(service.NONE_CONNECTED)
                result = publisher.start(
                    Path(clip["path"]),
                    platforms=linked,
                    title=body.title.strip(),
                    text=text,
                    scheduled_for=when,
                    overrides=body.overrides,
                    accounts=chosen,
                )
            except PublishError as e:
                # No room, or the service was busy: it stays in the schedule
                # and goes out from there.
                kept = service.keep_unsent(
                    d, clip_id, clip, linked or platforms, e, scheduled_for=when, caption=text,
                    visibility=visibility, spec=spec, project_id=project,
                    media_id=landed[-1] if landed else "",
                    labels={p: service.account_names(seen, chosen, p) for p in platforms})
                if not kept:
                    raise _fail(e) from e
                service.save_settings(d, remember)
                return {**_payload(d, clip_id, ""), "waiting": kept}

            # A platform with nothing connected is skipped, as start() would.
            result.outcomes = sorted([*result.outcomes, *(
                PlatformOutcome(platform=p, state="skipped", error="Not connected to WoopSocial yet.")
                for p in platforms if p not in linked)], key=lambda o: o.platform)
            # Publish time: the post's identity, its time, its text and the
            # visibility asked for. With no time the post is due now.
            service.record_outcomes(
                d, clip_id, clip, result, scheduled_for=when, caption=text,
                visibility=visibility, project_id=project, spec=spec,
            )
            service.record_upload(d, media_id=result.media_id, project_id=project, clip_id=clip_id,
                                  clip=clip, post_id=result.request_id, size=result.media_bytes)
            if body.discord_destination_id is not None:
                post_links.recover(d, completed_clip=clip_id, provider="woopsocial")
            service.save_settings(d, remember)
            return _payload(d, clip_id, result.request_id)
        finally:
            d.close()

    @app.post("/woopsocial/batch/plan")
    def plan_batch(body: BatchIn):
        """Work out what a batch WOULD do. Creates and publishes nothing.

        This is the half of batch publishing the assistant is allowed to
        call. It resolves the clips, the platforms and the exact time each
        post would land, and hands that back for a person to look at and
        agree to — the same shape as /publish/plan for YouTube, and for the
        same reason: an upload cannot be taken back, so a model may describe
        one but never start one.
        """
        from datetime import datetime, timedelta
        from datetime import timezone as tz

        d = db()
        try:
            _guard(d)
            clip_ids = list(body.clip_ids)
            if not clip_ids:
                raise HTTPException(400, "No clips were chosen.")
            platforms, choice = _read_targets(body.platforms, body.accounts, default="youtube")

            start = datetime.now(tz.utc) + timedelta(minutes=2)
            if body.start_at:
                try:
                    start = datetime.fromisoformat(body.start_at.replace("Z", "+00:00"))
                except ValueError as e:
                    raise HTTPException(400, "That start time could not be read.") from e

            items, warnings = [], []
            for index, clip_id in enumerate(clip_ids):
                clip = d.get_clip(clip_id)
                if clip is None:
                    warnings.append(f"Clip {clip_id} no longer exists.")
                    continue
                if not (clip["path"] and Path(clip["path"]).exists()):
                    warnings.append(f"Clip {clip_id} has not been rendered yet.")
                    continue
                at = start + timedelta(hours=body.every_hours * index)
                items.append(
                    {
                        "clip_id": clip_id,
                        "title": (clip["title"] or clip["hook"] or f"Clip {clip_id}").strip(),
                        "publish_at": at.isoformat() if body.every_hours or body.start_at else "",
                    }
                )
            if body.per_day:
                # The same slots publish_clips will use, so the plan a person
                # agrees to is the schedule that is sent.
                slots = service.schedule_times(
                    d, len(items), per_day=body.per_day, gap_hours=body.gap_hours,
                    start_at=body.start_at,
                )
                for item, when in zip(items, slots, strict=False):
                    item["publish_at"] = when

            # The choice is in the answer from here on. Matched to the
            # connected accounts when those can be read; as it was asked for
            # when they can't, and then the send checks it (never "everyone").
            rows: list[dict] | None = None
            try:
                client = _client()
                rows = account_rows(client.social_accounts(_project(d, client)))
            except (PublishError, HTTPException):
                rows = None
            account_labels: dict[str, str] = {}
            channels: dict[str, list[dict]] = {}
            said = targets.read_accounts(body.accounts, keep_all=True)
            try:
                if rows is not None and body.channel_rule == "card":
                    channels, accounts, notes = targets.boxes(said, rows, platforms)
                    warnings += notes
                    for p in platforms:
                        going = ([c["name"] for c in channels[p] if c["ticked"]] if p in channels
                                 else [a["username"] or a["id"] for a in rows if a["platform"] == p])
                        if going:
                            account_labels[p] = targets.named(going)
                        ids = [c["id"] for c in channels.get(p, []) if c["ticked"]]
                        if ids:
                            accounts[p] = ids[0] if len(ids) == 1 else ids
                elif rows is None:
                    accounts = targets.keep_choice(choice, platforms)
                    account_labels = {p: targets.named(names) for p, names in accounts.items()}
                else:
                    picked = targets.match_accounts(choice, rows, platforms)
                    still = targets.left_open(said, rows, platforms, picked)
                    if still and body.channel_rule == "named":
                        raise targets.ask_which(still)
                    # The exact ids, also where none was named: the ones
                    # connected now, which the execute is to send.
                    pinned, _ = service.pin_accounts(rows, choice, platforms)
                    accounts = {p: ids[0] if len(ids) == 1 else ids for p, ids in pinned.items()}
                    for p in platforms:
                        # With no choice too: the card names every channel.
                        going = picked.get(p) or [a for a in rows if a["platform"] == p]
                        if going:
                            account_labels[p] = targets.named([a["username"] or a["id"] for a in going])
            except PublishError as e:
                raise _fail(e) from e
            if rows is None:
                # Worth planning anyway: the person may be about to connect.
                warnings.append(
                    "Could not check which accounts are connected. They are checked again before anything "
                    "is posted, and nothing goes out if the chosen account isn't there."
                    if accounts else "Could not check which accounts are connected.")
            elif rows:
                for p in platforms:
                    if p not in account_labels and p not in channels:
                        warnings.append(f"{targets.platform_label(p)} is not connected yet and would be skipped.")

            return {
                "provider": "woopsocial",
                "platforms": platforms,
                "every_hours": body.every_hours,
                "per_day": body.per_day,
                "gap_hours": body.gap_hours,
                # Handed back so the confirm sends it: without it a plan made
                # for "tomorrow at 9" was scheduled from now instead.
                "start_at": body.start_at,
                "hashtags": [h.lstrip("#").strip() for h in body.hashtags if h.strip()],
                "items": items,
                "warnings": warnings,
                # "Post to": the account ids the execute sends (a platform left
                # out has no choice: every account of it), and for the card the
                # names of the accounts each platform goes to.
                "accounts": accounts,
                "account_labels": account_labels,
                # For AI Chat's card: the channels to tick on each platform
                # with several connected, and whether they could be read.
                "channels": channels,
                "accounts_read": rows is not None,
            }
        finally:
            d.close()

    @app.post("/woopsocial/batch")
    def publish_batch(body: BatchIn):
        """Publish several clips, spaced out over time.

        The loop itself lives in woopsocial_service.publish_clips, because the
        worker needs the same behaviour when a job was queued with "publish
        when done" (server/jobs.py). Two copies would drift.
        """
        from publish.uploadpost import validate_schedule

        if not body.clip_ids:
            raise HTTPException(400, "No clips were chosen.")
        platforms, choice = _read_targets(body.platforms, body.accounts)
        if not platforms:
            raise HTTPException(400, "Pick at least one platform.")
        if body.start_at:
            try:
                validate_schedule(body.start_at)
            except PublishError as e:
                raise _fail(e) from e

        d = db()
        try:
            _guard(d)
            try:
                post_links.validate_destination(d, body.discord_destination_id)
            except ValueError as e:
                raise HTTPException(400, str(e)) from e
            chosen: dict = {}
            named = body.channel_rule != ""
            if choice or named:
                try:
                    client = _client()
                    chosen = _resolve_accounts(
                        client, _project(d, client), choice, platforms,
                        targets.read_accounts(body.accounts, keep_all=True) if named else None,
                        body.channel_rule == "card")
                except PublishError as e:
                    raise _fail(e) from e
            try:
                with unfinished.during("upload", body.clip_ids, after="check_account"):
                    return service.publish_clips(
                        d,
                        data_path,
                        # None when no choice was sent, so the remembered one stays.
                        accounts=chosen if chosen or (body.accounts and not named) else None,
                        clip_ids=body.clip_ids,
                        platforms=platforms,
                        hashtags=body.hashtags,
                        every_hours=body.every_hours,
                        start_at=body.start_at,
                        overrides=body.overrides,
                        exclude=body.exclude,
                        per_day=body.per_day,
                        gap_hours=body.gap_hours,
                        discord_destination_id=body.discord_destination_id,
                        # Only the Publish window's "All" is its choice for next time.
                        from_window=not named,
                    )
            except PublishError as e:
                raise _fail(e) from e
        finally:
            d.close()

    @app.post("/woopsocial/refresh")
    def refresh_all():
        """Catch up on every publish still in the air.

        A batch is accepted in one go and then delivered at WoopSocial's own
        pace, so without this the rows stay at "processing" and there is no
        way to tell a slow queue from a failure.
        """
        d = db()
        try:
            _guard(d)
            try:
                # The newest 60 in flight, as this has always checked; the
                # background refresh is the one that picks the due ones.
                out = service.refresh_in_flight(d, data_path, ids=service.in_flight(d)[:60])
            except PublishError as e:
                raise _fail(e) from e
            # Then the full sync, so posts deleted or moved on WoopSocial show
            # here too (server/publish_sync.py). Read only.
            synced = publish_sync.sync(d, data_path, provider="woopsocial")
            return {**out, "removed": synced.get("removed", 0),
                    "time_changed": synced.get("time_changed", 0)}
        finally:
            d.close()

    @app.get("/woopsocial/schedule")
    def schedule():
        """WoopSocial's posts with a time on them, soonest first. Kept for old
        callers; /publish/schedule lists every provider's."""
        d = db()
        try:
            _guard(d)
            return {"posts": service.upcoming(d, provider="woopsocial")}
        finally:
            d.close()

    # ---- room on WoopSocial ----------------------------------------------

    @app.get("/woopsocial/space")
    def space():
        """The app's own uploads on WoopSocial, from its ledger alone (no
        request to WoopSocial). WoopSocial reports no total or plan size."""
        d = db()
        try:
            _guard(d)
            return woopsocial_space.summary(d, service.load_settings(d).get("project_id") or "")
        finally:
            d.close()

    @app.post("/woopsocial/space/free")
    def space_free(body: SpaceFreeIn):
        """Free the app's copies of clips that are already posted ("Free up
        space"). A dry run lists them and deletes nothing. Clips in Clips
        Kitty are never touched. Not an AI Chat or MCP tool."""
        d = db()
        try:
            _guard(d)
            _client()
            try:
                out = woopsocial_space.free_space(d, data_path, need_bytes=None, reason="button",
                                                  dry_run=body.dry_run)
            except PublishError as e:
                raise _fail(e) from e
            return {**out, "dry_run": body.dry_run}
        finally:
            d.close()

    @app.post("/woopsocial/retry")
    def retry_posts(body: RetryIn):
        """Try a failed post again (the schedule's Try again). WoopSocial is
        asked first, so a post that went out after all is never sent twice."""
        d = db()
        try:
            _guard(d)
            _client()
            try:
                results = publish_retry.retry_clip(d, data_path, body.clip_id, body.platforms,
                                                   providers=("woopsocial",), accounts=body.accounts)
            except PublishError as e:
                raise _fail(e) from e
            if results is None:
                raise HTTPException(400, "Nothing failed on that clip.")
            return {"results": results, **_payload(d, body.clip_id, "")}
        finally:
            d.close()

    @app.get("/woopsocial/in-flight")
    def in_flight_count():
        """How much is still unfinished, without asking WoopSocial."""
        d = db()
        try:
            return {"request_ids": service.in_flight(d)}
        finally:
            d.close()

    @app.post("/woopsocial/refresh/{post_id}")
    def refresh(post_id: str):
        from publish.woopsocial import WoopSocialPublisher

        d = db()
        try:
            _guard(d)
            rows = d.publishes_for_request(post_id)
            if not rows:
                raise HTTPException(404, "no such publish")
            clip_id = int(rows[0]["clip_id"])
            client = _client()
            publisher = WoopSocialPublisher(client, _project(d, client))
            try:
                result = publisher.check(post_id)
            except PublishError as e:
                raise _fail(e) from e
            if result.outcomes:
                # With the request's rows, so a platform sent again since
                # under a newer request keeps that request's row.
                service.record_refresh(d, clip_id, result, known=rows)
            return _payload(d, clip_id, post_id)
        finally:
            d.close()

    def _payload(d, clip_id: int, request_id: str) -> dict:
        rows = [dict(r) for r in d.clip_publishes(clip_id)]
        live = [r for r in rows if r.get("state") in ("queued", "processing")]
        return {
            "clip_id": clip_id,
            "request_id": request_id,
            "platforms": rows,
            "done": not live,
        }
