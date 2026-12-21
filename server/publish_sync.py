"""Keep the app's posting schedule in step with WoopSocial and Upload-Post.

A post deleted or moved on the provider's site used to stay in the app as it
was sent: still "queued", still holding a slot of the daily plan, and only
asked about once its time came (and never after 14 days). This reads what the
services really have and writes it into clip_publishes:

- deleted there: the row becomes ``removed``, leaves the schedule and frees
  its slot (the clip itself stays in Clips Kitty, untouched);
- moved there: the new time shows here;
- published or failed there: the state, the link or the reason.

A sync only reads. It sends GET requests and nothing else: it never creates,
changes or deletes anything on either service, and never touches a clip.

Guards against a false "removed": only a clear "not found" counts (WoopSocial
404 POST_NOT_FOUND, or a child missing from a post that was read fine; for
Upload-Post a schedule 404 *and* a status "not found"); nothing is removed
when every post of a pass answered "not found" (a changed key looks like
that), when the key wasn't confirmed in the same pass, or when the post was
sent under another WoopSocial project.
"""

from __future__ import annotations

import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from server import posts

_locks = {"woopsocial": threading.Lock(), "upload_post": threading.Lock()}
_last: dict[str, dict] = {}

#: An Upload-Post post this far ahead is looked for on the schedule; one
#: nearer or past is asked about through its status.
UP_AHEAD_SECONDS = 60

REMOVED_WOOP = "Removed on WoopSocial."
REMOVED_UP = "Removed on Upload-Post."
CANT_FOLLOW_UP = "Clips Kitty can't follow this post. Check it on Upload-Post."

_DELIVERY = {"NOT_STARTED": "queued", "SENDING": "processing", "PUBLISHED": "published",
             "FAILED": "failed"}


def _empty() -> dict:
    return {"checked": 0, "changed": 0, "removed": 0, "published": 0, "failed": 0,
            "time_changed": 0, "errors": 0, "notes": [], "removed_posts": []}


def _moment(text) -> datetime | None:
    try:
        got = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return got if got.tzinfo else got.replace(tzinfo=timezone.utc)


def _same_time(a: str, b: str) -> bool:
    pa, pb = _moment(a), _moment(b)
    if pa is None or pb is None:
        return (a or "") == (b or "")
    return abs((pa - pb).total_seconds()) < 1


def _open_rows(db, provider: str, *, now) -> list:
    """Rows still worth asking about. No due-time filter and no 14-day
    cut-off: that is what left deleted posts stuck for good."""
    rows = db.conn.execute(
        "SELECT * FROM clip_publishes WHERE provider = ? AND state IN "
        "('queued', 'processing', 'failed', 'published')",
        (provider,),
    ).fetchall()
    day_ago = now - timedelta(days=1)
    out = []
    for r in rows:
        if r["state"] == "failed" and not r["retry_at"]:
            continue
        if r["state"] == "published":
            # Only one still missing its link, for a day after it was due.
            if r["post_url"] or posts.due_time(r, now=now) < day_ago:
                continue
        out.append(r)
    return out


def _write(db, row, fields: dict, counts: dict) -> bool:
    changed = {k: v for k, v in fields.items() if (row[k] if k in row.keys() else None) != v}
    if not changed:
        return False
    db.record_clip_publish(int(row["clip_id"]), row["platform"], changed)
    counts["changed"] += 1
    if "state" in changed:
        if changed["state"] == "published":
            counts["published"] += 1
        elif changed["state"] == "failed":
            counts["failed"] += 1
    return True


def _note_removed(db, row, counts: dict, provider: str) -> None:
    """Which clip a post removed on the service was of, once per clip and
    service: one post to two platforms is one post to the person."""
    clip_id = int(row["clip_id"])
    if any(p["clip_id"] == clip_id and p["provider"] == provider for p in counts["removed_posts"]):
        return
    clip = db.get_clip(clip_id)
    title = ((clip["title"] or clip["hook"] or "") if clip is not None else "").strip()
    counts["removed_posts"].append({"clip_id": clip_id, "provider": provider,
                                    "title": title or f"Clip {clip_id}"})


def _say(counts: dict, provider: str) -> None:
    if not (counts["removed"] or counts["time_changed"] or counts["published"] or counts["failed"]):
        return
    try:
        from server.events import broadcaster

        broadcaster.publish({
            "type": "publish_sync", "provider": provider, "removed": counts["removed"],
            "time_changed": counts["time_changed"], "published": counts["published"],
            "failed": counts["failed"],
        })
    except Exception:
        pass


# ---- WoopSocial -------------------------------------------------------------


def _next_time(kids: list[dict]) -> str:
    """When the next of these goes out, as WoopSocial wrote it ('' when it gave
    no time that can be read). A post to several channels has a time for each:
    they move together, unless the person moved one of them on its own."""
    times = [str((k.get("schedule") or {}).get("scheduledFor") or "") for k in kids
             if str(k.get("deliveryStatus") or "").upper() == "NOT_STARTED"]
    return min((x for x in times if _moment(x)), key=_moment, default="")


def _apply_children(db, row, kids: list[dict], counts: dict, labels: dict | None = None) -> str:
    """Write what this row's children say. Returns the row's new state."""
    from publish.woopsocial import _readable_error, combined_state, split_label
    from server import publish_retry

    state = combined_state(_DELIVERY.get(str(k.get("deliveryStatus") or "").upper(), "processing")
                           for k in kids)
    fields: dict = {"state": state}
    published = [k for k in kids if str(k.get("deliveryStatus") or "").upper() == "PUBLISHED"]
    failed = [k for k in kids if str(k.get("deliveryStatus") or "").upper() == "FAILED"]
    if published:
        fields["post_url"] = str(published[0].get("externalPostUrl") or row["post_url"] or "")
        fields["post_id"] = str(published[0].get("externalPostId") or row["post_id"] or "")
    if state == "failed":
        fields["error"] = _readable_error(str(failed[0].get("errorMessage") or "")) or "Failed on WoopSocial."
    elif state in ("queued", "processing", "published"):
        fields["error"] = ""
    if len(kids) > 1:
        def names(group):
            return [(labels or {}).get(str(k.get("socialAccountId") or ""), "") for k in group]

        fields["account_label"] = split_label(names(published), names(failed), len(kids))
    if len(kids) == 1 and kids[0].get("socialAccountPostId") and not row["child_id"]:
        fields["child_id"] = str(kids[0]["socialAccountPostId"])
    if state == "queued":
        when = _next_time(kids)
        # A time changed on WoopSocial shows here. The one place a post's time
        # is rewritten after it was sent, and only while it hasn't started.
        if when and not _same_time(when, row["scheduled_for"] or ""):
            fields["scheduled_for"] = when
            counts["time_changed"] += 1
    was_failed = row["state"] == "failed"
    if state != "failed" and row["retry_at"]:
        fields["retry_at"] = ""
    _write(db, row, fields, counts)
    if state == "failed" and not was_failed:
        publish_retry.after_failure(db, int(row["clip_id"]), row["platform"], fields.get("error", ""))
    return state


def _match(row, kids: list[dict]) -> list[dict]:
    from publish.woopsocial import FROM_PLATFORM

    if row["child_id"]:
        ids = set(row["child_id"].split(","))
        got = [k for k in kids if str(k.get("socialAccountPostId") or "") in ids]
        if got:
            return got
    if row["account_id"]:
        ids = set(row["account_id"].split(","))
        got = [k for k in kids if str(k.get("socialAccountId") or "") in ids]
        if got:
            return got
        return []
    return [k for k in kids if FROM_PLATFORM.get(str(k.get("platform") or "").upper()) == row["platform"]]


def sync_woopsocial(db, data_dir: Path, *, now=None, client=None) -> dict:
    from publish.errors import PostGone, PublishError
    from server import publish_retry
    from server import woopsocial_service as woop

    current = posts.as_utc(now)
    counts = _empty()
    rows = [r for r in _open_rows(db, "woopsocial", now=current) if r["request_id"]]
    if not rows:
        return counts
    if client is None:
        client = woop.make_client(data_dir)
    project = woop.resolve_project(db, client)
    # The key and project are confirmed in this pass before anything can be
    # marked removed: after a key change every old post answers "not found".
    key_ok = False
    labels: dict[str, str] = {}
    try:
        labels = {str(a.get("id") or ""): str(a.get("username") or "")
                  for a in client.social_accounts(project)}
        key_ok = True
    except PublishError:
        counts["errors"] += 1

    by_post: dict[str, list] = {}
    for r in rows:
        by_post.setdefault(r["request_id"], []).append(r)
    ids = list(by_post)
    listed: dict[str, list[dict]] = {}
    try:
        for entry in client.posts_by_ids(project, ids):
            listed.setdefault(str(entry.get("postId") or ""), []).append(entry)
    except PublishError:
        counts["errors"] += 1
        listed = {}

    gone: list[str] = []
    removed_rows: list = []
    became_published = 0
    for post_id, group in by_post.items():
        counts["checked"] += 1
        kids = listed.get(post_id) or []
        read_whole = False
        if not kids or any(not _match(r, kids) for r in group):
            try:
                payload = client.get_post(post_id)
            except PostGone:
                gone.append(post_id)
                continue
            except PublishError:
                counts["errors"] += 1
                continue
            kids = [k for k in (payload.get("socialAccountPosts") or payload.get("socialAccounts")
                                or payload.get("children") or []) if isinstance(k, dict)]
            read_whole = True
        for r in group:
            mine = _match(r, kids)
            if not mine:
                if read_whole:
                    removed_rows.append(r)   # that one child was deleted there
                continue
            before = r["state"]
            after = _apply_children(db, r, mine, counts, labels)
            if after == "published" and before != "published":
                became_published += 1
        if kids and all(str(k.get("deliveryStatus") or "").upper() == "PUBLISHED" for k in kids):
            done = sorted(str(k.get("deliveryCompletedAt") or "") for k in kids)
            db.conn.execute(
                "UPDATE woopsocial_media SET published_at = ? WHERE post_id = ? AND published_at = ''",
                (done[-1] or posts.sent_stamp(), post_id),
            )
            db.conn.commit()

    for post_id in gone:
        removed_rows += by_post[post_id]
    if removed_rows and key_ok:
        for r in removed_rows:
            if r["provider_project"] and r["provider_project"] != project:
                continue   # sent under another project: never removed from here
            db.record_clip_publish(int(r["clip_id"]), r["platform"], {
                "state": "removed", "error": REMOVED_WOOP, "retry_at": "",
            })
            _note_removed(db, r, counts, "woopsocial")
            counts["removed"] += 1
            counts["changed"] += 1
    if became_published:
        # Room may have opened on WoopSocial: sends waiting for it go next.
        publish_retry.nudge_waiting(db, now=current)
    _say(counts, "woopsocial")
    return counts


# ---- Upload-Post ------------------------------------------------------------


def sync_uploadpost(db, data_dir: Path, *, now=None, client=None) -> dict:
    from publish.errors import PublishError
    from publish.uploadpost import parse_results
    from server import uploadpost_service as up

    current = posts.as_utc(now)
    counts = _empty()
    rows = [r for r in _open_rows(db, "upload_post", now=current)
            if r["state"] != "published" or r["request_id"]]
    if not rows:
        return counts
    if client is None:
        client = up.make_client(data_dir)
    default_profile = up.load_settings(db).get("profile") or up.DEFAULT_PROFILE
    key_ok = False
    try:
        client.list_profiles()
        key_ok = True
    except PublishError:
        counts["errors"] += 1

    def apply_status(row, payload) -> None:
        result = parse_results(payload)
        mine = [o for o in result.outcomes if o.platform == row["platform"]]
        if not mine:
            return
        o = mine[0]
        fields = {"state": o.state, "post_id": o.post_id or row["post_id"],
                  "post_url": o.post_url or row["post_url"], "error": o.error}
        was_failed = row["state"] == "failed"
        if o.state != "failed" and row["retry_at"]:
            fields["retry_at"] = ""
        _write(db, row, fields, counts)
        if o.state == "failed" and not was_failed:
            from server import publish_retry

            publish_retry.after_failure(db, int(row["clip_id"]), row["platform"], o.error)

    schedules: dict[str, list[dict] | None] = {}
    gone: list = []
    for row in rows:
        counts["checked"] += 1
        profile = row["account_id"] or default_profile
        due = posts.due_time(row, now=current)
        ahead = bool(row["scheduled_for"]) and due > current + timedelta(seconds=UP_AHEAD_SECONDS)
        job_id = row["job_id"] or ""
        if not row["request_id"] and not job_id:
            # Sent before this update without any id: can't be matched.
            if row["created_at"] and posts.as_utc(None) - due > timedelta(days=30) and not row["error"]:
                db.record_clip_publish(int(row["clip_id"]), row["platform"], {"error": CANT_FOLLOW_UP})
            continue
        if ahead or (not row["scheduled_for"] and job_id):
            if profile not in schedules:
                try:
                    schedules[profile] = client.schedule_list(profile)
                except PublishError:
                    counts["errors"] += 1
                    schedules[profile] = None
            listed = schedules[profile]
            if listed is None:
                continue
            found = next((j for j in listed if job_id and str(j.get("job_id") or "") == job_id), None) \
                or next((j for j in listed if row["request_id"]
                         and str(j.get("external_id") or "") == row["request_id"]), None)
            if found is not None:
                fields: dict = {"state": "queued"}
                if not job_id and found.get("job_id"):
                    fields["job_id"] = str(found["job_id"])
                when = str(found.get("scheduled_date") or "")
                if when and not _same_time(when, row["scheduled_for"] or ""):
                    fields["scheduled_for"] = when
                    counts["time_changed"] += 1
                _write(db, row, fields, counts)
                continue
            if not job_id:
                continue
            # Not on the schedule. Removed only when the schedule says 404 AND
            # its status says "not found": a job that already ran (or was moved
            # earlier there) may leave the schedule too.
            try:
                client.schedule_get(job_id)
                continue   # still there after all
            except PublishError as e:
                if not _is_404(e):
                    counts["errors"] += 1
                    continue
            try:
                payload = client.get_status(job_id=job_id)
            except PublishError as e:
                if _is_404(e):
                    gone.append(row)
                else:
                    counts["errors"] += 1
                continue
            if str(payload.get("status") or "").lower() == "not_found":
                gone.append(row)
            else:
                apply_status(row, payload)
            continue
        # Due, or past: ask its status.
        try:
            payload = client.get_status(row["request_id"], job_id=job_id) if job_id \
                else client.get_status(row["request_id"])
        except PublishError:
            counts["errors"] += 1
            continue
        apply_status(row, payload)

    if gone and key_ok:
        for r in gone:
            db.record_clip_publish(int(r["clip_id"]), r["platform"], {
                "state": "removed", "error": REMOVED_UP, "retry_at": "",
            })
            _note_removed(db, r, counts, "upload_post")
            counts["removed"] += 1
            counts["changed"] += 1
    _say(counts, "upload_post")
    return counts


def _is_404(e) -> bool:
    """Only an HTTP 404 counts as "not found"; nothing is read from wording."""
    return getattr(e, "status", None) == 404


# ---- both ---------------------------------------------------------------------


def sync(db, data_dir: Path, *, provider: str | None = None, now=None,
         include_off: bool = False) -> dict:
    """Sync one provider or every one that is set up. One at a time per
    provider: a second caller waits for the running pass and gets its result.

    `include_off` (the schedule window) also reads a provider that was
    switched off but still has a key and posts on their way: those go out
    there all the same, and the window lists them."""
    from server import uploadpost_service as up
    from server import woopsocial_service as woop

    total = _empty()
    jobs = []
    if provider in (None, "", "woopsocial") and (woop.is_enabled(db) or include_off) and woop.has_key(data_dir):
        jobs.append(("woopsocial", sync_woopsocial))
    if provider in (None, "", "upload_post") and (up.is_enabled(db) or include_off) and up.has_key(data_dir):
        jobs.append(("upload_post", sync_uploadpost))
    for name, fn in jobs:
        lock = _locks[name]
        if not lock.acquire(blocking=False):
            with lock:   # wait for the running one, then hand back its result
                got = dict(_last.get(name) or _empty())
        else:
            try:
                try:
                    got = fn(db, data_dir, now=now)
                except Exception as e:   # a pass that blew up changes nothing
                    got = _empty()
                    got["errors"] += 1
                    got["notes"].append(str(e)[:200])
                _last[name] = got
            finally:
                lock.release()
        for k, v in got.items():
            if k in ("notes", "removed_posts"):
                total[k] = list(total.get(k) or []) + list(v or [])
            else:
                total[k] = total.get(k, 0) + int(v or 0)
    return total
