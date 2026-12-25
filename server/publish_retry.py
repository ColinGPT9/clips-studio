"""Failed posts: a reason in plain words, a bounded retry, never a duplicate.

Each failure gets a kind (kind_of):

- ``transient``: the service or the network was briefly unwell. Retried
  automatically up to three times, 30 minutes, 2 hours and 6 hours later.
- ``daily_limit``: the day's posts on that platform were used. Retried once,
  in the next free slot of the daily plan.
- ``space``: no room on WoopSocial (server/woopsocial_space.py). A background
  send waits and is tried again as posts go out, at most 6 times a day.
- ``needs_person``: a key, a connection or a field only a person can fix.
  Never retried automatically; the schedule shows Try again.
- ``unknown``: anything else, including a timeout after the post may already
  exist. Never retried automatically; Try again only.

Before any retry the service is asked first. A WoopSocial post is sent again
only when that platform's entry is still FAILED there, only to the accounts
that failed, and not when the person already re-posted the same upload on
WoopSocial's site. Upload-Post's own retry reuses the media it holds, so the
platforms that worked are left alone.

Watched channels already re-send rejected posts themselves
(server/automation.py _retry_rejected_posts), so their failed rows get no
automatic retry here: one owner, never two retries of the same post.

Nothing here touches a clip in Clips Kitty.
"""

from __future__ import annotations

import json
import re
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path

from server import posts, unfinished

#: Automatic retries of a transient failure, in seconds after the failure.
TRANSIENT_DELAYS = (30 * 60, 2 * 3600, 6 * 3600)
#: A daily limit is retried once, into the next free slot.
DAILY_LIMIT_TRIES = 1
#: A send waiting for room is tried again this long after the last try (by how
#: many tries it had in the past 24 hours), and at most SPACE_PER_DAY times in
#: any 24 hours. The waits grow, so the day's tries aren't used up before a
#: post goes out and makes room (nudge_waiting).
SPACE_WAITS = (30 * 60, 3600, 2 * 3600, 4 * 3600, 6 * 3600, 6 * 3600)
SPACE_PER_DAY = 6
SPACE_ATTEMPTS_FLAG = "publish_space_attempts"

#: Retries run per worker pass, at most.
PER_PASS = 5

#: A failure first learned this long after the post was due gets no automatic
#: retry (Try again only): for example the first sync after an update reading
#: a post an older app left weeks ago. Sending it now would surprise people.
LATE_FAILURE_SECONDS = 24 * 3600

#: A send that waited keeps its own slot when that is at least this far ahead:
#: time for the upload, after which WoopSocial must get a time still to come.
OWN_SLOT_LEAD_SECONDS = 5 * 60

#: One retry of a clip at a time, whoever asks (two presses at once, two
#: programs, the worker): the second finds what the first one did, so nothing
#: is sent twice and its platforms share the copy the first one uploaded.
_clip_locks: dict[int, threading.Lock] = {}
_clip_locks_guard = threading.Lock()


@contextmanager
def _one_at_a_time(clip_id: int, *, wait: bool):
    """Yields whether this clip's turn was got; `wait=False` doesn't queue."""
    with _clip_locks_guard:
        lock = _clip_locks.setdefault(int(clip_id), threading.Lock())
    got = lock.acquire(blocking=wait)
    try:
        yield got
    finally:
        if got:
            lock.release()


NO_SPEC_REASON = ("Clips Kitty doesn't have what this post said, so it isn't sent again by itself. "
                  "Use Try again.")

KINDS = ("transient", "daily_limit", "space", "needs_person", "unknown")


def _utc(now=None) -> datetime:
    return posts.as_utc(now)


def _stamp(when: datetime) -> str:
    return when.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _parse(text: str) -> datetime | None:
    if not text:
        return None
    try:
        got = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except ValueError:
        return None
    return got if got.tzinfo else got.replace(tzinfo=timezone.utc)


def kind_of(provider: str, error_text: str, exc: Exception | None = None, *,
            after_post: bool = False) -> str:
    """What sort of failure this is, from the error and the exception class."""
    from publish.errors import AuthRequired, NotConnected, QuotaExceeded, RateLimited, StorageFull

    if isinstance(exc, StorageFull):
        return "space"
    text = (error_text or "").lower()
    if isinstance(exc, (AuthRequired, NotConnected)):
        return "needs_person"
    if ("posting restricted" in text and "past 24 hours" in text) or (
        "posts a day" in text and "were used" in text
    ):
        return "daily_limit"
    if re.search(r"time(d)? ?out|deadline|did not respond in time", text):
        # Before the post existed it is safe to send again; after, the
        # platform may have posted it, so only a person decides.
        return "unknown" if after_post else "transient"
    if isinstance(exc, QuotaExceeded) or "monthly" in text or "allowance" in text:
        return "needs_person"
    if any(w in text for w in (
        "api key", "not connected", "disconnected", "reconnect", "validation",
        "required", "board", "social_account_not_connected", "permission", "unauthor",
    )):
        return "needs_person"
    if isinstance(exc, RateLimited) or getattr(exc, "retryable", False):
        return "transient"
    if any(w in text for w in (
        "status 429", "rate_limit", "rate limit", "server error", "could not reach",
        "status 500", "status 502", "status 503", "temporarily", "try again later",
    )):
        return "transient"
    return "unknown"


def _row(db, clip_id: int, platform: str):
    return db.conn.execute(
        "SELECT * FROM clip_publishes WHERE clip_id = ? AND platform = ?",
        (int(clip_id), platform),
    ).fetchone()


def is_watch_row(db, row) -> bool:
    """Whether this post belongs to a watched channel's video. Those are
    re-sent by the watch itself (_retry_rejected_posts)."""
    video = (row["video_id"] if row is not None else "") or ""
    if not video:
        return False
    try:
        got = db.conn.execute(
            "SELECT 1 FROM watch_items WHERE video_id = ? LIMIT 1", (video,)
        ).fetchone()
    except Exception:
        return False
    return got is not None


def next_retry_at(kind: str, retries: int, *, now=None) -> str:
    """When the next automatic retry of this kind is due, '' for none."""
    current = _utc(now)
    if kind == "transient" and retries < len(TRANSIENT_DELAYS):
        return _stamp(current + timedelta(seconds=TRANSIENT_DELAYS[retries]))
    if kind == "daily_limit" and retries < DAILY_LIMIT_TRIES:
        # The send itself asks for the next free slot (schedule_times), so
        # the retry only has to happen soon.
        return _stamp(current + timedelta(minutes=5))
    return ""


def after_failure(db, clip_id: int, platform: str, error: str, *, exc: Exception | None = None,
                  after_post: bool = False, now=None) -> str:
    """Record why a post failed and when it will be tried again, if ever.

    Returns the kind. Watched channels' rows get the kind but no retry time
    (the watch re-sends its own). A row already at its limit gets none, and
    so does a failure learned more than a day after the post was due
    (LATE_FAILURE_SECONDS)."""
    row = _row(db, clip_id, platform)
    if row is None:
        return ""
    provider = row["provider"] or ""
    if provider not in ("woopsocial", "upload_post"):
        return ""
    kind = kind_of(provider, error, exc, after_post=after_post)
    retries = int(row["retries"] or 0) if "retries" in row.keys() else 0
    late = (_utc(now) - posts.due_time(row, now=now)).total_seconds() > LATE_FAILURE_SECONDS
    when = "" if (is_watch_row(db, row) or late) else next_retry_at(kind, retries, now=now)
    db.record_clip_publish(clip_id, platform, {"error_kind": kind, "retry_at": when})
    return kind


# ---- waiting for room ---------------------------------------------------------


def _space_attempts(db) -> dict:
    try:
        got = json.loads(db.get_flag(SPACE_ATTEMPTS_FLAG, "") or "{}")
    except (TypeError, ValueError):
        got = {}
    return got if isinstance(got, dict) else {}


def _space_key(clip_id: int, platform: str) -> str:
    return f"{int(clip_id)}:{platform}"


def space_tries_today(db, clip_id: int, platform: str, *, now=None) -> int:
    current = _utc(now)
    stamps = _space_attempts(db).get(_space_key(clip_id, platform)) or []
    day_ago = current - timedelta(days=1)
    return sum(1 for s in stamps if (_parse(s) or current) > day_ago)


def note_space_try(db, clip_id: int, platform: str, *, now=None) -> None:
    current = _utc(now)
    data = _space_attempts(db)
    key = _space_key(clip_id, platform)
    day_ago = current - timedelta(days=1)
    kept = [s for s in data.get(key) or [] if (_parse(s) or current) > day_ago]
    kept.append(_stamp(current))
    data[key] = kept[-SPACE_PER_DAY * 2:]
    db.set_flag(SPACE_ATTEMPTS_FLAG, json.dumps(data))


def space_retry_at(db, clip_id: int, platform: str, *, now=None) -> str:
    """The next try of a send waiting for room: 30 minutes on at first, then
    longer, and no more than SPACE_PER_DAY tries in 24 hours."""
    current = _utc(now)
    tries = space_tries_today(db, clip_id, platform, now=current)
    if tries >= SPACE_PER_DAY:
        stamps = sorted(_parse(s) for s in (_space_attempts(db).get(_space_key(clip_id, platform)) or [])
                        if _parse(s))
        recent = [s for s in stamps if s > current - timedelta(days=1)]
        if recent:
            return _stamp(recent[-SPACE_PER_DAY] + timedelta(days=1))
    return _stamp(current + timedelta(seconds=SPACE_WAITS[min(tries, len(SPACE_WAITS) - 1)]))


def nudge_waiting(db, *, now=None) -> int:
    """A post just went out, so there may be room: bring the sends waiting for
    room forward to now, within their daily cap. Returns how many."""
    current = _utc(now)
    rows = db.conn.execute(
        "SELECT clip_id, platform FROM clip_publishes WHERE state = 'waiting_space'"
    ).fetchall()
    moved = 0
    for r in rows:
        if space_tries_today(db, r["clip_id"], r["platform"], now=current) >= SPACE_PER_DAY:
            continue
        db.record_clip_publish(r["clip_id"], r["platform"], {"retry_at": _stamp(current)})
        moved += 1
    return moved


# ---- running retries -----------------------------------------------------------


def due(db, *, now=None, limit: int = PER_PASS) -> list:
    """Rows whose automatic retry is due, oldest due first."""
    current = _utc(now)
    rows = db.conn.execute(
        "SELECT * FROM clip_publishes WHERE retry_at != '' "
        "AND state IN ('failed', 'waiting_space') AND provider IN ('woopsocial', 'upload_post')"
    ).fetchall()
    ready = [(t, r) for r in rows if (t := _parse(r["retry_at"])) is not None and t <= current]
    ready.sort(key=lambda pair: pair[0])
    return [r for _, r in ready[:limit]]


def _say(event: dict) -> None:
    try:
        from server.events import broadcaster

        broadcaster.publish(event)
    except Exception:
        pass


def _title(db, clip_id: int) -> str:
    clip = db.get_clip(int(clip_id))
    if clip is None:
        return f"Clip {clip_id}"
    return (clip["title"] or clip["hook"] or f"Clip {clip_id}").strip()


def _woop_children(payload: dict, platform: str) -> list[dict]:
    from publish.woopsocial import FROM_PLATFORM

    kids = payload.get("socialAccountPosts") or payload.get("socialAccounts") or payload.get("children") or []
    return [
        c for c in kids if isinstance(c, dict)
        and FROM_PLATFORM.get(str(c.get("platform") or "").upper()) == platform
    ]


def _woop_settle_first(db, data_dir: Path, row) -> tuple[str, list[str]]:
    """Ask WoopSocial before sending again.

    Returns ("send", failed_account_ids) when the platform's entry is still
    failed (or there is no post to ask about), or ("stop", []) after recording
    what WoopSocial says instead."""
    from publish.errors import PostGone
    from publish.woopsocial import WoopSocialPublisher, parse_post
    from server import woopsocial_service as woop

    clip_id, platform = int(row["clip_id"]), row["platform"]
    client = woop.make_client(data_dir)
    project = woop.resolve_project(db, client)
    failed_ids: list[str] = []
    request_id = row["request_id"] or ""
    if not request_id and row["media_id"]:
        # Cut off after the upload: adopt the post first if one exists.
        # A copy shared with another platform's post (reusable_media) names
        # that post in the ledger, and other rows follow it: it is not this
        # platform's post. As in reconcile_sending, only this platform's
        # outcomes count, and posts other rows follow are passed over.
        media_id = row["media_id"]
        ledger = woop.ledger_row(db, media_id)
        publisher = WoopSocialPublisher(client, project)
        known = {r["request_id"] for r in db.conn.execute(
            "SELECT request_id FROM clip_publishes WHERE media_id = ? AND request_id != ''",
            (media_id,),
        ).fetchall()}
        found = None
        if ledger is not None and ledger["post_id"] and ledger["post_id"] not in known:
            found = publisher.check(ledger["post_id"])
            known.add(ledger["post_id"])
        if found is None or not any(o.platform == platform for o in found.outcomes):
            found = publisher.find_by_media(media_id, [platform], skip=known)
        if found is not None and any(o.platform == platform for o in found.outcomes):
            # One send makes one post for all its platforms, so the post goes
            # to every row of that send now. Left for the next row's own
            # retry, it would be passed over as one this row follows, and
            # that platform would be posted to twice.
            same_send = {platform} | {r["platform"] for r in db.conn.execute(
                "SELECT platform FROM clip_publishes WHERE clip_id = ? AND media_id = ? "
                "AND request_id = '' AND state = 'failed' AND provider = 'woopsocial'",
                (clip_id, media_id),
            ).fetchall()}
            found.outcomes = [o for o in found.outcomes if o.platform in same_send]
            for outcome in found.outcomes:
                db.record_clip_publish(clip_id, outcome.platform, {"retry_at": ""})
            woop.adopt_post(db, clip_id, media_id, found)
            return "stop", []
    if request_id:
        try:
            payload = client.get_post(request_id)
        except PostGone:
            db.record_clip_publish(clip_id, platform, {
                "state": "removed", "error": "Removed on WoopSocial.", "retry_at": "",
            })
            return "stop", []
        kids = _woop_children(payload, platform)
        failed = [c for c in kids if str(c.get("deliveryStatus") or "").upper() == "FAILED"]
        if kids and not failed:
            # Went out, or is going out, after all: record that and stop.
            woop.record_refresh(db, clip_id, parse_post(payload))
            db.record_clip_publish(clip_id, platform, {"retry_at": ""})
            return "stop", []
        failed_ids = [str(c.get("socialAccountId") or "") for c in failed if c.get("socialAccountId")]
        # The person may have re-posted the same upload on WoopSocial's site.
        media = {str(m.get("mediaId") or "")
                 for item in payload.get("content") or [] for m in (item or {}).get("media") or []
                 if m.get("mediaId")}
        for account in failed_ids or [""]:
            for entry in client.open_posts(project, ("NOT_STARTED", "SENDING", "PUBLISHED"),
                                           account_id=account):
                if str(entry.get("postId") or "") == request_id:
                    continue
                theirs = {str(m.get("mediaId") or "")
                          for item in entry.get("content") or [] for m in (item or {}).get("media") or []}
                if media & theirs:
                    state = {"PUBLISHED": "published", "SENDING": "processing"}.get(
                        str(entry.get("deliveryStatus") or "").upper(), "queued")
                    db.record_clip_publish(clip_id, platform, {
                        "state": state, "request_id": str(entry.get("postId") or ""),
                        "post_url": str(entry.get("externalPostUrl") or ""), "error": "",
                        "retry_at": "",
                    })
                    return "stop", []
    return "send", failed_ids


def daily_limit_slot(db, *, now=None) -> str:
    """The next free slot of the daily plan at least a day from now: the
    service counted the day's posts over the past 24 hours, so an earlier slot
    would meet the same limit."""
    from publish.schedule import daily_after, to_rfc3339
    from server import woopsocial_service as woop

    earliest = _utc(now) + timedelta(days=1)
    slots = daily_after(woop.committed_times(db), 1, woop.DEFAULT_PER_DAY, 1, to_rfc3339(earliest))
    return slots[0] if slots else to_rfc3339(earliest)


def waiting_slot(row, spec: dict | None, *, now=None) -> dict:
    """When a send that waited for room goes out, as publish_clips timing.

    Its own slot (scheduled_for) while there is still time for it, so a spread run
    keeps its plan. A slot already past takes the next free slot of the plan
    it was sent on (or the default daily plan), so a backlog that finds room
    at once is spread again instead of all posting right now and running
    into the platforms' daily limits. A send that was never given a time
    (post now) still goes out now."""
    from server import woopsocial_service as woop

    planned = (row["scheduled_for"] or "") if "scheduled_for" in row.keys() else ""
    plan = (spec or {}).get("plan") or {}
    if not planned and not plan:
        return {}
    at = _parse(planned) if planned else None
    if at is not None and at > _utc(now) + timedelta(seconds=OWN_SLOT_LEAD_SECONDS):
        return {"start_at": planned}
    return {"per_day": int(plan.get("per_day") or woop.DEFAULT_PER_DAY),
            "gap_hours": float(plan.get("gap_hours") or 1),
            "day_start": str(plan.get("day_start") or "")}


def spec_of(row) -> dict | None:
    """What the first send asked for (send_spec), None when it wasn't kept."""
    raw = (row["send_spec"] if "send_spec" in row.keys() else "") or ""
    if not raw:
        return None
    try:
        got = json.loads(raw)
    except (TypeError, ValueError):
        return None
    return got if isinstance(got, dict) else None


def _spec_from_row(db, row) -> dict:
    """For Try again on a row sent before send_spec was kept: the caption it
    went out with, and YouTube's privacy as it was asked for, so a clip sent
    unlisted or private never comes back public."""
    platform = row["platform"]
    clip = db.get_clip(int(row["clip_id"]))
    title = ((clip["title"] or clip["hook"] or "") if clip is not None else "").strip()
    overrides: dict = {}
    seen = (row["visibility"] or "") if "visibility" in row.keys() else ""
    if platform == "youtube" and seen in ("public", "unlisted", "private"):
        overrides = {platform: {"privacy": seen}}
    accounts = [a for a in (row["account_id"] or "").split(",") if a] if row["account_id"] else []
    return {"title": title, "text": (row["caption"] or "") if "caption" in row.keys() else "",
            "overrides": overrides, "accounts": accounts}


def _keep_together(db, clip_id: int, platform: str, planned: str) -> None:
    """A send that waited past its slot took another one: the clip's other
    platforms still waiting for that same slot take the same new time, so one
    clip isn't spread over two slots of the plan."""
    row = _row(db, clip_id, platform)
    new = (row["scheduled_for"] or "") if row is not None else ""
    if not planned or not new or new == planned:
        return
    for other in db.conn.execute(
        "SELECT platform FROM clip_publishes WHERE clip_id = ? AND platform != ? "
        "AND provider = 'woopsocial' AND request_id = '' AND scheduled_for = ? "
        "AND state IN ('failed', 'waiting_space')",
        (clip_id, platform, planned),
    ).fetchall():
        db.record_clip_publish(clip_id, other["platform"], {"scheduled_for": new})


def retry_row(db, data_dir: Path, row, *, by_person: bool = False, now=None,
              pick: list[str] | None = None) -> dict:
    """Send one failed or waiting post again (_retry_row), one at a time per
    clip. A person's press waits for its turn; the worker leaves the row for
    its next pass."""
    with _one_at_a_time(row["clip_id"], wait=by_person) as mine:
        if not mine:
            return {"clip_id": int(row["clip_id"]), "platform": row["platform"], "sent": False,
                    "reason": "already being sent"}
        with unfinished.during("upload", [row["clip_id"]], after="check_account"):
            return _retry_row(db, data_dir, row, by_person=by_person, now=now,
                              pick=pick if by_person else None)


def _retry_row(db, data_dir: Path, row, *, by_person: bool, now, pick=None) -> dict:
    """Send one failed or waiting post again, after asking the service first.

    The retry is the same post: the words, title and options the first send
    asked for (send_spec), to the accounts it chose, never all of them when
    there was a choice."""
    from publish.errors import PublishError
    from server import woopsocial_service as woop

    clip_id, platform, provider = int(row["clip_id"]), row["platform"], row["provider"]
    # Read again: the row may have been settled, sent or claimed since it was
    # listed (two platforms of one request, or another press in between).
    fresh = _row(db, clip_id, platform)
    if (fresh is None or fresh["state"] not in ("failed", "waiting_space")
            or not (by_person or fresh["retry_at"])):
        return {"clip_id": clip_id, "platform": platform, "sent": False, "reason": "already settled"}
    row = fresh
    spec = spec_of(row)
    if spec is None and by_person and (row["send_spec"] if "send_spec" in row.keys() else ""):
        # What it asked for is there and can't be read, the channel with it.
        return {"clip_id": clip_id, "platform": platform, "sent": False,
                "reason": "Clips Kitty can't read which channel this post was for. Publish the clip again."}
    if spec is None and provider == "woopsocial" and not by_person:
        # Without what it said, a retry would rebuild a different post.
        db.record_clip_publish(clip_id, platform, {"retry_at": ""})
        return {"clip_id": clip_id, "platform": platform, "sent": False, "reason": NO_SPEC_REASON}
    kind = (row["error_kind"] or "") if "error_kind" in row.keys() else ""
    attempt = 1 if by_person else int(row["retries"] or 0) + 1
    # Claimed before anything is sent, so a slow pass can't pick it up twice,
    # and counted, so no kind ever goes past its limit.
    db.record_clip_publish(clip_id, platform, {"retry_at": "", "retries": 0 if by_person else attempt})
    if row["state"] == "waiting_space" and not by_person:
        note_space_try(db, clip_id, platform, now=now)

    if provider == "upload_post":
        return _retry_uploadpost(db, data_dir, row, attempt=attempt, by_person=by_person)

    try:
        verdict, failed_ids = ("send", []) if row["state"] == "waiting_space" else \
            _woop_settle_first(db, data_dir, row)
    except PublishError as e:
        # Couldn't ask: try again at the next step rather than send blind.
        if not by_person:
            db.record_clip_publish(clip_id, platform, {
                "retries": attempt - 1,
                "retry_at": _stamp(_utc(now) + timedelta(minutes=30)),
            })
        return {"clip_id": clip_id, "platform": platform, "sent": False, "reason": e.message}
    if verdict == "stop":
        return {"clip_id": clip_id, "platform": platform, "sent": False, "reason": "already settled"}

    if spec is None:
        spec = _spec_from_row(db, row)
    try:
        accounts, why, choose = _target(db, data_dir, row, spec, failed_ids, pick)
    except PublishError as e:
        # Couldn't read the connected accounts: the next step, never blind.
        if not by_person:
            db.record_clip_publish(clip_id, platform, {
                "retries": attempt - 1,
                "retry_at": _stamp(_utc(now) + timedelta(minutes=30)),
            })
        return {"clip_id": clip_id, "platform": platform, "sent": False, "reason": e.message}
    if why:
        # Nothing is sent to a channel this post wasn't for: a person picks.
        db.record_clip_publish(clip_id, platform, {
            "state": "failed", "error": why[:300], "error_kind": "needs_person", "retry_at": ""})
        return {"clip_id": clip_id, "platform": platform, "sent": False, "reason": why,
                "choose": choose}
    timing: dict = {}
    planned = ""
    if kind == "daily_limit":
        timing = {"start_at": daily_limit_slot(db, now=now)}
    elif row["state"] == "waiting_space" or not (row["request_id"] or ""):
        # It never reached the service, so it still goes out at its own time.
        timing = waiting_slot(row, spec, now=now)
        planned = row["scheduled_for"] or ""
    else:
        # It failed on the service before its time: it is sent again for
        # that time, not now, while the time is still ahead.
        at = _parse(row["scheduled_for"] or "")
        if at is not None and at > _utc(now) + timedelta(seconds=OWN_SLOT_LEAD_SECONDS):
            timing = {"start_at": row["scheduled_for"]}
            planned = row["scheduled_for"]
    out = woop.publish_clips(
        db, data_dir, clip_ids=[clip_id], platforms=[platform], once=True, retrying=True,
        remember=False, accounts=accounts, keep_retries=not by_person,
        overrides=spec.get("overrides") or None,
        resend={"title": spec.get("title") or "", "text": spec.get("text") or ""},
        # The plan it was spread on stays on the row when it goes at a set
        # time, so a send that waits for room again keeps to it.
        keep_plan=spec.get("plan") or None,
        campaign_id=row["campaign_id"],     # still the campaign's post, or still nobody's
        **timing,
    )
    sent = bool(out.get("started"))
    _keep_together(db, clip_id, platform, planned)
    if not sent and not by_person:
        after = _row(db, clip_id, platform)
        if after is not None and after["state"] == "failed" and not after["retry_at"]:
            # Refused before anything went out: keep the count, take the
            # next step if there is one.
            db.record_clip_publish(clip_id, platform, {
                "retries": attempt,
                "retry_at": next_retry_at(after["error_kind"] or kind, attempt, now=now),
            })
    limit = {"transient": len(TRANSIENT_DELAYS), "daily_limit": DAILY_LIMIT_TRIES,
             "space": SPACE_PER_DAY}.get(kind, 1)
    _say({"type": "publish_retry", "clip_id": clip_id, "title": _title(db, clip_id),
          "platform": platform, "attempt": attempt, "of": limit, "sent": sent})
    reason = (out.get("skipped") or [{}])[0].get("reason", "") if not sent else ""
    return {"clip_id": clip_id, "platform": platform, "sent": sent, "reason": reason}


PICK = "Press Try again and pick the channel."


def _target(db, data_dir: Path, row, spec: dict, failed_ids: list[str],
            pick: list[str] | None) -> tuple[dict | None, str, list[dict]]:
    """The exact accounts a retry goes to: ({platform: ids} or None, why it
    can't go by itself, the channels a person may pick from then).

    Kept on the row since this version: those, and only the ones whose post
    failed when part of it went out. A row an older version made (no
    accounts kept) goes where its first try went when that is known; else to
    the one channel connected, and with several, nowhere until a person
    picks. A kept channel that isn't connected any more gets nothing either.
    A channel connected later never gets this post. Raises PublishError when
    the connected accounts can't be read."""
    from publish import targets
    from server import woopsocial_service as woop

    platform = row["platform"]
    client = woop.make_client(data_dir)
    rows = woop.connected_rows(client, woop.resolve_project(db, client))
    group = [a for a in rows if a["platform"] == platform]
    chosen = [str(a) for a in spec.get("accounts") or [] if a]
    first = [a for a in (row["account_id"] or "").split(",") if a]
    went = [a for a in first if a not in failed_ids] if failed_ids else []
    choose = [{"id": a["id"], "name": a["username"] or a["id"]} for a in group if a["id"] not in went]
    why = ""
    ids: list[str] = []
    if failed_ids:
        # Only the accounts whose post failed, and never one outside the choice.
        ids = [a for a in failed_ids if not chosen or a in chosen] or failed_ids
    elif chosen:
        ids = chosen
    elif first:
        ids = first   # an older row: where its first try went
    elif len(group) > 1:
        why = woop.several_message([platform], rows)
    else:
        ids = [a["id"] for a in group]
    if ids:
        pinned, gone = woop.pin_accounts(rows, {platform: ids}, [platform], keep_gone=True)
        if gone:
            why = f"{gone[platform]} {PICK}"
        else:
            ids = pinned.get(platform, [])
    if why and pick:
        known = {a["id"] for a in group}
        if any(a not in known for a in pick):
            return None, "That channel isn't connected to WoopSocial now. Pick another one.", choose
        out = [a for a in pick if a in went]
        if out:
            names = {a["id"]: a["username"] or a["id"] for a in group}
            return None, f"It already went out on @{targets.named([names[a] for a in out])}.", choose
        return {platform: list(pick)}, "", choose
    if why:
        return None, why, choose
    return ({platform: ids} if ids else None), "", choose


def _retry_uploadpost(db, data_dir: Path, row, *, attempt: int, by_person: bool) -> dict:
    """Upload-Post's own retry, after a fresh status read shows the platform
    still failed. The media is reused; platforms that worked are left alone."""
    from publish.errors import PublishError
    from publish.uploadpost import UploadPostPublisher
    from server import uploadpost_service as up

    clip_id, platform = int(row["clip_id"]), row["platform"]
    request_id = row["request_id"] or ""
    if not request_id:
        return {"clip_id": clip_id, "platform": platform, "sent": False,
                "reason": "Clips Kitty can't follow this post. Check it on Upload-Post."}
    publisher = UploadPostPublisher(up.make_client(data_dir), row["account_id"] or
                                    up.load_settings(db).get("profile") or "")
    try:
        fresh = publisher.check(request_id, job_id=row["job_id"] or "")
        mine = [o for o in fresh.outcomes if o.platform == platform]
        if mine and mine[0].state != "failed":
            up.record_refresh(db, clip_id, fresh, known=db.publishes_for_request(request_id))
            return {"clip_id": clip_id, "platform": platform, "sent": False,
                    "reason": "already settled"}
        rows = db.publishes_for_request(request_id)
        # One retry re-sends every failed platform of the request, so the
        # request's other rows are claimed with it: never a second retry call.
        for other in rows:
            if other["platform"] != platform and other["retry_at"]:
                db.record_clip_publish(int(other["clip_id"]), other["platform"], {
                    "retry_at": "", "retries": 0 if by_person else attempt,
                })
        result = publisher.retry(request_id)
    except PublishError as e:
        return {"clip_id": clip_id, "platform": platform, "sent": False, "reason": e.message}
    up.record_retry(db, clip_id, result, db.publishes_for_request(request_id))
    _say({"type": "publish_retry", "clip_id": clip_id, "title": _title(db, clip_id),
          "platform": platform, "attempt": attempt, "of": len(TRANSIENT_DELAYS), "sent": True})
    return {"clip_id": clip_id, "platform": platform, "sent": True, "reason": ""}


def retry_clip(db, data_dir: Path, clip_id: int, platforms=(), *,
               providers=("woopsocial", "upload_post"), accounts: dict | None = None) -> list[dict] | None:
    """A person's Try again: every failed or waiting post of one clip, on the
    platforms named (all of them when none are). None: nothing to try.
    `accounts` ({platform: id or ids}) is the channel the person picked, for
    a post that can't tell by itself (_target)."""
    rows = [r for r in db.clip_publishes(clip_id)
            if r["provider"] in providers and r["state"] in ("failed", "waiting_space")
            and (not platforms or r["platform"] in platforms)]

    def picked(platform: str) -> list[str] | None:
        want = (accounts or {}).get(platform)
        if not want:
            return None
        return [str(w) for w in (want if isinstance(want, (list, tuple)) else [want]) if w]

    return [retry_row(db, data_dir, r, by_person=True, pick=picked(r["platform"])) for r in rows] or None


def run_due(db, data_dir: Path, *, now=None, limit: int = PER_PASS) -> list[dict]:
    """Run the retries that are due. Contained: one failing never stops the rest."""
    out = []
    for row in due(db, now=now, limit=limit):
        try:
            out.append(retry_row(db, data_dir, row, now=now))
        except Exception as e:   # a read or a send that blew up: next pass
            out.append({"clip_id": row["clip_id"], "platform": row["platform"], "sent": False,
                        "reason": str(e)[:200]})
    return out
