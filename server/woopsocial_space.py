"""Room on WoopSocial: free the app's copies of clips that are already posted.

Every clip Clips Kitty posts through WoopSocial is first uploaded into
WoopSocial's media library, and that copy stays there after the post goes out.
When the library is full, new posts can't be scheduled. This frees space by
deleting **only** those copies, and only the ones nothing is waiting on:

- a copy the app itself uploaded (it is in the woopsocial_media ledger);
- whose post WoopSocial reports, right now, as published on every account;
- that no post still waiting, sending or failed uses (checked with one live
  list before the first delete, which also covers a post the person made on
  WoopSocial's site with the same upload);
- whose clip is still in Clips Kitty with its file on disk, so the copy is
  never the person's last one.

Never deleted: the media of posts still waiting, sending, failed or due for a
retry (one exception: a failed post the app made whose clip the app has since
posted again on that platform, and published, is no longer waiting on
anything; see superseded); anything the person put on WoopSocial by hand; anything that can't be
confirmed right now. And nothing in Clips Kitty is ever touched: the clip's
file, its library row, its editor project and exports all stay, so it can be
posted again later (a repost uploads it afresh; a freed id is never reused).

Oldest published first, and only as much as needed when it runs by itself;
the "Free up space" button frees every copy that qualifies, after a confirm.
"""

from __future__ import annotations

import threading
from pathlib import Path

from server import posts

_lock = threading.Lock()

BACKFILLED_FLAG = "woopsocial_media_backfilled"

#: Where the freed line is also kept, beside the live event: the watched
#: channels' Activity panel (server/automation.py registers it), so a
#: background post that freed space still says so when nobody was looking.
_activity_sink = None

#: States in which a post still needs its media.
WAITING_STATES = ("queued", "processing", "sending", "waiting_space", "failed")

FREED_LINE = "Freed space on WoopSocial. Your clips are still in Clips Kitty."


def _media_of(payload: dict) -> set[str]:
    found = (
        str((m or {}).get("mediaId") or "")
        for item in payload.get("content") or []
        for m in (item or {}).get("media") or []
    )
    return {m for m in found if m}


def _children(payload: dict) -> list[dict]:
    kids = payload.get("socialAccountPosts") or payload.get("socialAccounts") or payload.get("children") or []
    return [c for c in kids if isinstance(c, dict)]


def backfill(db, client, project_id: str) -> int:
    """Learn the media of posts the app made before the ledger existed.

    Once only, read only: each distinct WoopSocial post id in clip_publishes
    with no ledger row is read with GET /posts/{id}. Those posts were made by
    the app, so their media is the app's. Rows overwritten by a later send
    can't be found; their media stays on WoopSocial, which is the safe side."""
    from publish.errors import PublishError

    if db.get_flag(BACKFILLED_FLAG, "") == "1":
        return 0
    rows = db.conn.execute(
        "SELECT p.* FROM clip_publishes p WHERE p.provider = 'woopsocial' AND p.request_id != '' "
        "AND NOT EXISTS (SELECT 1 FROM woopsocial_media m WHERE m.post_id = p.request_id) "
        "GROUP BY p.request_id"
    ).fetchall()
    added = 0
    for row in rows:
        try:
            payload = client.get_post(row["request_id"])
        except PublishError:
            continue
        clip = db.get_clip(int(row["clip_id"]))
        size = 0
        if clip is not None and clip["path"] and Path(clip["path"]).exists():
            size = Path(clip["path"]).stat().st_size
        for media_id in _media_of(payload):
            db.conn.execute(
                "INSERT OR IGNORE INTO woopsocial_media (media_id, project_id, clip_id, video_id, "
                "start_s, end_s, title, post_id, bytes, uploaded_at) VALUES (?,?,?,?,?,?,?,?,?,?)",
                (media_id, project_id, int(row["clip_id"]), row["video_id"] or "",
                 float(row["start_s"] or 0), float(row["end_s"] or 0),
                 ((clip["title"] or clip["hook"] or "") if clip is not None else "")[:200],
                 row["request_id"], size, row["created_at"] or posts.sent_stamp()),
            )
            added += 1
    db.set_flag(BACKFILLED_FLAG, "1")
    db.conn.commit()
    return added


def _clip_still_here(db, ledger) -> bool:
    """The ledger's clip is still in Clips Kitty with its rendered file."""
    clip = db.get_clip(int(ledger["clip_id"] or 0)) if ledger["clip_id"] else None
    if clip is None and ledger["video_id"]:
        clip = db.conn.execute(
            "SELECT * FROM clips WHERE video_id = ? AND ABS(start_s - ?) < 0.01 "
            "AND ABS(end_s - ?) < 0.01 ORDER BY id DESC LIMIT 1",
            (ledger["video_id"], float(ledger["start_s"] or 0), float(ledger["end_s"] or 0)),
        ).fetchone()
    return bool(clip is not None and clip["path"] and Path(clip["path"]).exists())


def superseded(db, post_id: str, kid: dict) -> bool:
    """A FAILED entry of a post the app made, for a clip the app has since
    posted again on that platform, to the same account, and that went out
    (published).

    WoopSocial keeps the failed post, and its media used to count as busy
    for good, so every daily-limit failure kept a copy that only WoopSocial's
    site could clear. Once the app's own new post has published, nothing is
    waiting on the failed one. Anything else stays busy: a post the person
    made on the site, a failure the app hasn't re-posted, or a re-post that
    hasn't gone out yet."""
    from publish.woopsocial import FROM_PLATFORM

    if str(kid.get("deliveryStatus") or "").upper() != "FAILED" or not post_id:
        return False
    platform = FROM_PLATFORM.get(str(kid.get("platform") or "").upper(), "")
    if not platform:
        return False
    mine = db.conn.execute(
        "SELECT clip_id FROM woopsocial_media WHERE post_id = ? LIMIT 1", (post_id,)
    ).fetchone()
    if mine is None:
        # A copy shared by the posts of one clip on several platforms names
        # only the newest of them in post_id; the app's earlier posts on it
        # are in earlier_posts. A post on the app's copy that is in neither
        # was made by hand on the site, and stays busy.
        mine = db.conn.execute(
            "SELECT clip_id FROM woopsocial_media WHERE "
            "instr(',' || earlier_posts || ',', ',' || ? || ',') > 0 LIMIT 1", (post_id,)
        ).fetchone()
    if mine is None:
        return False   # not a post the app made
    if db.conn.execute(
        "SELECT 1 FROM clip_publishes WHERE request_id = ? AND platform = ? LIMIT 1",
        (post_id, platform),
    ).fetchone() is not None:
        # The app still follows this post on this platform. Another platform's
        # row on the same post (YouTube published while TikTok failed) says
        # nothing about this failed entry.
        return False
    again = db.conn.execute(
        "SELECT state, request_id, account_id FROM clip_publishes WHERE clip_id = ? "
        "AND platform = ? AND provider = 'woopsocial'",
        (int(mine["clip_id"] or 0), platform),
    ).fetchone()
    if not (again is not None and again["state"] == "published"
            and again["request_id"] and again["request_id"] != post_id):
        return False
    # Only a re-post that went to this entry's own account replaces it. The
    # same clip published on channel2 says nothing about the post that failed
    # on channel1: that one is still failed, so its copy stays.
    account = str(kid.get("socialAccountId") or "")
    covered = {a for a in str(again["account_id"] or "").split(",") if a}
    return bool(account and account in covered)


def candidates(db, project_id: str) -> list:
    """Ledger rows that might be freed, oldest published first. Every one is
    checked again with WoopSocial before anything is deleted."""
    marks = ",".join("?" * len(WAITING_STATES))
    return db.conn.execute(
        "SELECT m.* FROM woopsocial_media m WHERE m.freed_at = '' AND m.post_id != '' "
        "AND m.project_id = ? AND NOT EXISTS (SELECT 1 FROM clip_publishes p "
        f"WHERE (p.media_id = m.media_id OR p.request_id = m.post_id) AND p.state IN ({marks})) "
        "ORDER BY CASE WHEN m.published_at = '' THEN 1 ELSE 0 END, m.published_at, m.uploaded_at",
        (project_id, *WAITING_STATES),
    ).fetchall()


def free_space(db, data_dir: Path, *, need_bytes: int | None, reason: str = "auto",
               dry_run: bool = False, client=None, project_id: str = "") -> dict:
    """Free the app's copies of posted clips on WoopSocial.

    `need_bytes` None frees every copy that qualifies (the button); a number
    stops once that much is freed. No margin: if WoopSocial still says full,
    the publisher asks once more (its second StorageFull path). A dry run checks and lists, and
    deletes nothing. Returns {freed: [{clip_id, title, bytes, media_id}],
    bytes, count (copies), clips (how many clips those are of), candidates}."""
    from publish.errors import MediaGone, PublishError
    from server import woopsocial_service as woop

    with _lock:
        if client is None:
            client = woop.make_client(data_dir)
        if not project_id:
            project_id = woop.resolve_project(db, client)
        backfill(db, client, project_id)
        # Bring the app's rows up to date first (read only), so a post that
        # went out since the last sync counts as published.
        try:
            from server import publish_sync

            publish_sync.sync_woopsocial(db, data_dir, client=client)
        except PublishError:
            pass
        pool = candidates(db, project_id)
        freed: list[dict] = []
        if not pool:
            return {"freed": [], "bytes": 0, "count": 0, "clips": 0, "candidates": 0}

        # Every media id a post still waiting, sending or failed uses, read
        # once, in full. If it can't be read completely, nothing is freed.
        try:
            busy: set[str] = set()
            for entry in client.open_posts(project_id):
                if superseded(db, str(entry.get("postId") or ""), entry):
                    continue
                busy |= _media_of(entry)
        except PublishError:
            return {"freed": [], "bytes": 0, "count": 0, "clips": 0, "candidates": len(pool),
                    "error": "Could not check WoopSocial's waiting posts."}

        total = 0
        target = None if need_bytes is None else int(need_bytes)
        for ledger in pool:
            if target is not None and total >= target and freed:
                break
            media_id = ledger["media_id"]
            if media_id in busy or not _clip_still_here(db, ledger):
                continue
            try:
                payload = client.get_post(ledger["post_id"])
            except PublishError:
                continue   # gone, or can't confirm now: leave it
            kids = _children(payload)
            if not kids or any(
                str(c.get("deliveryStatus") or "").upper() != "PUBLISHED"
                and not superseded(db, ledger["post_id"], c)
                for c in kids
            ):
                continue
            if media_id not in _media_of(payload):
                continue
            if not ledger["published_at"]:
                done = sorted(str(c.get("deliveryCompletedAt") or "") for c in kids)
                db.conn.execute("UPDATE woopsocial_media SET published_at = ? WHERE media_id = ?",
                                (done[-1] or posts.sent_stamp(), media_id))
            entry = {"clip_id": int(ledger["clip_id"] or 0), "title": ledger["title"] or "",
                     "bytes": int(ledger["bytes"] or 0), "media_id": media_id}
            if dry_run:
                freed.append(entry)
                total += entry["bytes"]
                continue
            try:
                client.delete_media(media_id)
            except MediaGone:
                pass   # already gone there: counted as freed
            except PublishError:
                break  # don't hammer a service that is refusing
            db.conn.execute(
                "UPDATE woopsocial_media SET freed_at = ?, freed_reason = ? WHERE media_id = ?",
                (posts.sent_stamp(), reason, media_id),
            )
            db.conn.commit()
            freed.append(entry)
            total += entry["bytes"]
        db.conn.commit()

    if freed and not dry_run:
        _announce(reason, freed)
    return {"freed": freed, "bytes": total, "count": len(freed), "clips": len(clips_of(freed)),
            "candidates": len(pool)}


def clips_of(freed: list[dict]) -> list[dict]:
    """One entry per clip: a clip posted more than once has a copy for each."""
    seen: dict = {}
    for f in freed:
        seen.setdefault(f.get("clip_id") or f.get("media_id") or id(f), f)
    return list(seen.values())


def freed_line(freed: list[dict]) -> str:
    """The Activity line: which clips' copies were freed, and that the clips
    themselves are still in the app."""
    clips = clips_of(freed)
    names = ", ".join(f'"{f["title"]}"' for f in clips[:5] if f.get("title"))
    more = f" and {len(clips) - 5} more" if len(clips) > 5 else ""
    noun = "clip" if len(clips) == 1 else "clips"
    what = f" ({names}{more})" if names else ""
    return (f"Freed space on WoopSocial: removed the copies of {len(clips)} posted {noun}{what}. "
            "Your clips are still in Clips Kitty.")


def set_activity_sink(sink) -> None:
    """Register a callable(text) that keeps the freed line in an Activity list
    that outlives the live event (the watched channels' panel)."""
    global _activity_sink
    _activity_sink = sink


def _announce(reason: str, freed: list[dict]) -> None:
    line = freed_line(freed)
    print(f"  {line}")
    if _activity_sink is not None:
        try:
            _activity_sink(line)
        except Exception:
            pass
    try:
        from server.events import broadcaster

        broadcaster.publish({
            "type": "publish_space", "reason": reason, "message": line,
            "freed": [{k: f[k] for k in ("clip_id", "title", "bytes")} for f in clips_of(freed)],
        })
    except Exception:
        pass


def room_maker(db, data_dir: Path):
    """The publisher's on_storage_full hook: free what is needed, return how
    many copies were freed."""

    def make_room(need_bytes: int) -> int:
        return int(free_space(db, data_dir, need_bytes=need_bytes, reason="auto").get("count") or 0)

    return make_room


def summary(db, project_id: str = "") -> dict:
    """The Settings line, from the ledger alone (no request to WoopSocial).

    WoopSocial reports neither the space used nor the plan size, so only what
    the app uploaded itself is counted, and no total is invented."""
    where = "freed_at = ''" + (" AND project_id = ?" if project_id else "")
    args = (project_id,) if project_id else ()
    row = db.conn.execute(
        f"SELECT COUNT(*) AS n, COALESCE(SUM(bytes), 0) AS b, "
        f"SUM(CASE WHEN bytes = 0 THEN 1 ELSE 0 END) AS unknown FROM woopsocial_media WHERE {where}",
        args,
    ).fetchone()
    marks = ",".join("?" * len(WAITING_STATES))
    hint = db.conn.execute(
        f"SELECT COUNT(*) FROM woopsocial_media m WHERE {where.replace('freed_at', 'm.freed_at').replace('project_id', 'm.project_id')} "
        "AND m.post_id != '' AND NOT EXISTS (SELECT 1 FROM clip_publishes p WHERE "
        f"(p.media_id = m.media_id OR p.request_id = m.post_id) AND p.state IN ({marks}))",
        (*args, *WAITING_STATES),
    ).fetchone()[0]
    recent = db.conn.execute(
        "SELECT clip_id, title, MAX(freed_at) AS freed_at, freed_reason FROM woopsocial_media "
        "WHERE freed_at != '' GROUP BY CASE WHEN clip_id > 0 THEN clip_id ELSE media_id END ORDER BY freed_at DESC LIMIT 20"
    ).fetchall()
    return {
        "copies": int(row["n"] or 0),
        "bytes": int(row["b"] or 0),
        "bytes_unknown": int(row["unknown"] or 0),
        "freeable_hint": int(hint or 0),
        "recently_freed": [
            {"clip_id": r["clip_id"], "title": r["title"] or "", "freed_at": r["freed_at"],
             "reason": r["freed_reason"]}
            for r in recent
        ],
    }
