"""Shared state for WoopSocial publishing: settings, the API key, the project.

A sibling of server/uploadpost_service.py, kept separate for the same reason
that one is kept separate from the YouTube service: the two providers share
no configuration, and a change to one must not be able to break the other.
A creator uses whichever they already have an account with, or both.

The API key goes through core/secrets.py, not into the settings blob.
"""

import json
import re
import threading
from collections import Counter
from contextlib import contextmanager, nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core import in_use, secrets
from server import posts

SETTINGS_KEY = "woopsocial"
KEY_SECRET_NAME = "woopsocial_key"  # where core/secrets keeps the API key
KEY_SECRET = KEY_SECRET_NAME

# A WoopSocial "project" is what their UI calls a Business Profile: the thing
# connected social accounts belong to. Created on demand under this name so a
# creator is never asked to invent one.
DEFAULT_PROJECT_NAME = "Clips Kitty"

# The approved WoopSocial referral URL, shipped to everyone.
#
# A value saved in one install's settings only affects that machine, so the
# link users actually see has to live here, in the code that ships. Setting
# it turns on the affiliate CTA and, with it, the disclosure that has to sit
# beside it — the two are never shown apart.
AFFILIATE_URL = "https://woopsocial.com/?via=clipskitty"

DEFAULTS = {
    "enabled": False,
    # Their project id, resolved once and remembered.
    "project_id": "",
    "platforms": [],
    "common_description": "",
    # Overrides AFFILIATE_URL above for this install only, for trying a link
    # before committing it.
    "affiliate_url": "",
    # Send a clip over WoopSocial's 100 MB as a smaller copy instead of being
    # refused (publish/woopsocial.py WoopSocialPublisher). Off unless chosen.
    "smaller_copy": False,
    # The last "Post to" choice, {platform: account id}. Empty: every
    # connected account of each platform, as before.
    "accounts": {},
}


def load_settings(db) -> dict:
    try:
        stored = json.loads(db.get_flag(SETTINGS_KEY, "") or "{}")
    except (ValueError, TypeError):
        stored = {}
    return {**DEFAULTS, **(stored if isinstance(stored, dict) else {})}


def save_settings(db, patch: dict) -> dict:
    merged = {**load_settings(db), **{k: v for k, v in patch.items() if k in DEFAULTS}}
    db.set_flag(SETTINGS_KEY, json.dumps(merged))
    return merged


def is_enabled(db) -> bool:
    return bool(load_settings(db).get("enabled"))


# ---- the API key -----------------------------------------------------------


def save_key(data_dir: Path, api_key: str) -> None:
    secrets.save(Path(data_dir), KEY_SECRET, {"api_key": (api_key or "").strip()})


def load_key(data_dir: Path) -> str:
    got = secrets.load(Path(data_dir), KEY_SECRET) or {}
    return str(got.get("api_key") or "")


def has_key(data_dir: Path) -> bool:
    return bool(load_key(data_dir))


def wipe_key(data_dir: Path) -> bool:
    return secrets.wipe(Path(data_dir), KEY_SECRET)


def key_tail(data_dir: Path) -> str:
    key = load_key(data_dir)
    return key[-4:] if len(key) > 8 else ""


# For tests and the desktop test rounds only: a stand-in WoopSocial on this
# computer. Honoured only for 127.0.0.1 or localhost, so it can never send a
# key anywhere else; any other value is ignored (and said once in the log).
TEST_URL_ENV = "CLIPS_KITTY_TEST_WOOPSOCIAL_URL"
_ignored_override_said: set[str] = set()


def loopback_override(env_name: str) -> str:
    """The test base URL from `env_name`, only when it points at this computer."""
    import os
    import urllib.parse

    raw = (os.environ.get(env_name) or "").strip()
    if not raw:
        return ""
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme in ("http", "https") and parsed.hostname in ("127.0.0.1", "localhost"):
        return raw.rstrip("/")
    if env_name not in _ignored_override_said:
        _ignored_override_said.add(env_name)
        print(f"  {env_name} is ignored: it only takes an address on this computer.")
    return ""


def make_client(data_dir: Path):
    from publish.woopsocial import WoopSocialClient

    base = loopback_override(TEST_URL_ENV)
    if base:
        return WoopSocialClient(load_key(data_dir), base_url=base)
    return WoopSocialClient(load_key(data_dir))


WAITING_FOR_ROOM = ("Waiting for room on WoopSocial. Clips Kitty tries again as your "
                    "scheduled posts go out.")

NONE_CONNECTED = ("None of those platforms are connected to WoopSocial yet. "
                  "Open Manage Social Accounts to connect them.")


def _gone_row(db, clip_id: int, clip, platform: str, reason: str, *, project_id: str,
              accounts, plan: dict | None, campaign_id: int = 0) -> None:
    """A background send's platform whose chosen account isn't connected any
    more: nothing goes there, and the row says why. A person picks the
    channel in Try again; nothing sends it by itself."""
    title = (clip["title"] or clip["hook"] or f"Clip {clip_id}").strip()
    pinned = [str(a) for a in ([accounts.get(platform)] if isinstance(accounts, dict) else [])
              for a in (a if isinstance(a, (list, tuple)) else [a]) if a]
    db.record_clip_publish(clip_id, platform, {
        "provider": "woopsocial", "created_at": posts.sent_stamp(),
        "video_id": clip["video_id"] or "", "start_s": clip["start_s"] or 0,
        "end_s": clip["end_s"] or 0, "post_id": "", "post_url": "", "request_id": "",
        "scheduled_for": "", "account_id": "", "account_label": "", "child_id": "",
        "job_id": "", "provider_project": project_id or "", "media_id": "", "retries": 0,
        "retry_at": "", "state": "failed", "error": reason[:300], "error_kind": "needs_person",
        "campaign_id": campaign_id,
        "send_spec": send_spec(title=title, text="", overrides=None,
                               accounts={platform: pinned}, platform=platform, plan=plan),
    })


def record_upload(db, *, media_id: str, project_id: str, clip_id: int, clip, post_id: str,
                  size: int) -> None:
    """Write the app's own upload into the ledger (woopsocial_media).

    Every send, a person's own Publish too, so the app always knows which
    copies on WoopSocial are its own and which clip each one is a copy of."""
    if not media_id:
        return
    db.conn.execute(
        "INSERT INTO woopsocial_media (media_id, project_id, clip_id, video_id, start_s, end_s, "
        "title, post_id, bytes, uploaded_at) VALUES (?,?,?,?,?,?,?,?,?,?) "
        # A second write for the same upload (the post it now carries) keeps
        # the first time and size; an empty post id never blanks a known one.
        # A copy shared by another post of the clip keeps the post it named
        # before in earlier_posts: still one the app made.
        "ON CONFLICT(media_id) DO UPDATE SET earlier_posts = CASE WHEN excluded.post_id != '' "
        "AND woopsocial_media.post_id != '' AND woopsocial_media.post_id != excluded.post_id "
        "THEN ltrim(woopsocial_media.earlier_posts || ',' || woopsocial_media.post_id, ',') "
        "ELSE woopsocial_media.earlier_posts END, "
        "post_id = CASE WHEN excluded.post_id != '' "
        "THEN excluded.post_id ELSE woopsocial_media.post_id END, "
        "clip_id = excluded.clip_id",
        (
            str(media_id), str(project_id or ""), int(clip_id),
            (clip["video_id"] or "") if clip is not None else "",
            float((clip["start_s"] or 0) if clip is not None else 0),
            float((clip["end_s"] or 0) if clip is not None else 0),
            ((clip["title"] or clip["hook"] or "") if clip is not None else "")[:200],
            str(post_id or ""), int(size or 0), posts.sent_stamp(),
        ),
    )
    db.conn.commit()


def keep_unsent(db, clip_id: int, clip, platforms, error, *, scheduled_for: str, caption: str,
                visibility, spec: dict, project_id: str, media_id: str = "",
                labels: dict | None = None) -> str:
    """A person's own Publish that WoopSocial didn't take: keep it in the
    schedule when it can still go out, instead of dropping it.

    - No room: it waits, and the retry worker sends it once there is room.
    - The service was busy, or the day's posts were used: the usual automatic
      retry (publish_retry.next_retry_at), which asks WoopSocial first.
    - No clear answer after the upload landed (`media_id`): "sending", so
      reconcile_sending finds out whether the post exists. Never sent blind.

    Anything only a person can fix writes nothing: they are looking at the
    reason. Returns what to tell them, '' when nothing was kept. Only rows are
    written; the clip is never touched."""
    from publish.errors import StorageFull
    from server import publish_retry

    full = isinstance(error, StorageFull)
    message = error.message[:300]
    kind = publish_retry.kind_of("woopsocial", message, error, after_post=bool(media_id))
    # A watched channel re-sends its own failed posts, so no retry from here.
    watched = publish_retry.is_watch_row(db, clip)
    when = "" if full or watched else publish_retry.next_retry_at(kind, 0)
    unsure = bool(media_id) and error.retryable and not when
    if not (full or when or unsure):
        return ""
    fields = {
        "provider": "woopsocial", "created_at": posts.sent_stamp(),
        "video_id": clip["video_id"] or "", "start_s": clip["start_s"] or 0,
        "end_s": clip["end_s"] or 0, "post_id": "", "post_url": "", "request_id": "",
        "scheduled_for": scheduled_for or "", "caption": caption, "account_id": "",
        "account_label": "", "child_id": "", "job_id": "", "provider_project": project_id or "",
        "media_id": media_id or "", "retries": 0, "retry_at": when,
        "state": "failed", "error": message, "error_kind": kind,
    }
    said = f"{message} Clips Kitty tries again by itself."
    if full:
        said = WAITING_FOR_ROOM
        fields.update(state="waiting_space", error=said, error_kind="space")
    elif unsure:
        said = f"{message} Clips Kitty is checking whether it went out."
        fields.update(state="sending", error="", error_kind="")
    for platform in platforms:
        if full:
            fields["retry_at"] = publish_retry.space_retry_at(db, clip_id, platform)
        db.record_clip_publish(clip_id, platform, {
            **fields, "visibility": posts.for_platform(visibility, platform),
            "account_label": (labels or {}).get(platform, ""),
            "send_spec": send_spec(title=spec.get("title") or "", text=spec.get("text") or "",
                                   overrides=spec.get("overrides"), accounts=spec.get("accounts"),
                                   platform=platform, plan=spec.get("plan")),
        })
    return said


def adopt_post(db, clip_id: int, media_id: str, got) -> None:
    """A post that turned out to exist on WoopSocial (its answer never came)
    becomes the post of this clip's rows on the platforms it covers.

    The ledger learns it too: until then the copy counts as one no post uses,
    which is never freed and would be offered to the next send."""
    record_refresh(db, clip_id, got)
    ledger = ledger_row(db, media_id)
    if ledger is not None and got.request_id and ledger["post_id"] != got.request_id:
        record_upload(db, media_id=media_id, project_id=ledger["project_id"], clip_id=clip_id,
                      clip=db.get_clip(clip_id), post_id=got.request_id, size=0)


def ledger_row(db, media_id: str):
    if not media_id:
        return None
    return db.conn.execute(
        "SELECT * FROM woopsocial_media WHERE media_id = ?", (str(media_id),)
    ).fetchone()


def resolve_project(db, client) -> str:
    """The project id, created on first use.

    Their accounts hang off a project, and a creator should never be asked to
    make one — so if none is remembered, an existing one is adopted or a new
    one is created under a fixed name.
    """
    settings = load_settings(db)
    existing = settings.get("project_id") or ""
    if existing:
        return existing
    projects = client.projects()
    if projects:
        found = str(projects[0].get("id") or "")
    else:
        found = str((client.create_project(DEFAULT_PROJECT_NAME) or {}).get("id") or "")
    if found:
        save_settings(db, {"project_id": found})
    return found


def tags_of(clip) -> list[str]:
    """A clip's hashtags, stored as a JSON list in one column."""
    raw = clip["hashtags"] if "hashtags" in clip.keys() else ""
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, list):
        return []
    # One tag per word. Clips made before analysis/metadata.py split them can
    # carry "#creatorname#drama#apology" as a single entry, which would go
    # into a caption as one unreadable hashtag.
    out: list[str] = []
    for entry in parsed:
        for part in re.split(r"[#\s]+", str(entry)):
            if part.strip() and part not in out:
                out.append(part.strip())
    return out


def chosen_for(accounts: dict | None, platform: str) -> list[str]:
    """The account ids "Post to" chose for one platform, [] for every one."""
    want = (accounts or {}).get(platform)
    if isinstance(want, str):
        return [] if want in ("", "all") else [want]
    if isinstance(want, (list, tuple)):
        return [str(w) for w in want if str(w) not in ("", "all")]
    return []


def account_names(rows: list[dict] | None, accounts: dict | None, platform: str) -> str:
    """The channels one platform's post is for, by name, for its row in the
    schedule before WoopSocial says anything about it ("a" or "a, @b"). ''
    when a name isn't known."""
    from publish import targets

    ids = chosen_for(accounts, platform)
    if not rows or not ids:
        return ""
    names = {str(a.get("id") or ""): str(a.get("username") or "") for a in rows}
    got = [names.get(i, "") for i in ids]
    return targets.named(got) if all(got) else ""


def connected_rows(client, project_id: str) -> list[dict]:
    """The connected accounts as publish/targets.py reads them. Raises
    PublishError when WoopSocial can't be asked."""
    from publish.woopsocial import account_rows

    return account_rows(client.social_accounts(project_id))


def pin_accounts(rows: list[dict] | None, accounts, platforms, *,
                 keep_gone: bool = False) -> tuple[dict[str, list[str]], dict[str, str]]:
    """The exact account ids each platform goes to, from a choice in any form
    publish/targets.py reads: ({platform: [ids]}, {platform: why not}).

    A platform with no choice, or "all", gets every account connected to it
    now, so a channel connected later never gets this post. A platform with
    nothing connected is left out. A chosen account that isn't connected is
    refused (AccountChoiceError), or with `keep_gone` set aside with the
    reason, so the other platforms still go.

    With `rows` None (the accounts couldn't be read) the choice is kept as it
    was asked for, and every platform must have one: the caller checks that
    (unpinned)."""
    from publish import targets
    from publish.errors import PublishError

    read = targets.read_accounts(accounts) if accounts else {}
    loose: dict[str, list[dict]] = {}
    if rows is not None and read.get(""):
        # Names without a platform: the connected accounts say whose they are.
        loose = targets.match_accounts({"": read[""]}, rows, list(platforms))
        read = {p: n for p, n in read.items() if p}
    choice = targets.keep_choice(read, list(platforms)) if read else {}
    pinned: dict[str, list[str]] = {}
    gone: dict[str, str] = {}
    for platform in platforms:
        want = choice.get(platform)
        if platform in loose and not want:
            pinned[platform] = [a["id"] for a in loose[platform]]
            continue
        if rows is None:
            if want:
                pinned[platform] = [want] if isinstance(want, str) else list(want)
            continue
        if not want:
            ids = [a["id"] for a in rows if a.get("platform") == platform and a.get("id")]
            if ids:
                pinned[platform] = ids
            continue
        try:
            picked = targets.match_accounts({platform: [want] if isinstance(want, str) else list(want)},
                                            rows, [platform])
        except PublishError as e:
            if not keep_gone:
                raise
            gone[platform] = e.message
            continue
        pinned[platform] = [a["id"] for a in picked.get(platform, [])]
    return pinned, gone


def unpinned(accounts, platforms) -> list[str]:
    """The platforms a choice says nothing about (or only "all")."""
    from publish import targets

    choice = targets.keep_choice(targets.read_accounts(accounts), list(platforms)) if accounts else {}
    return [p for p in platforms if not choice.get(p)]


def several_message(platforms: list[str], rows: list[dict]) -> str:
    """For a post with no channel kept (made by an older version, or queued
    while the channels couldn't be read) on a platform with several."""
    from publish import targets

    names = "; ".join(
        f"{targets.platform_label(p)}: @{targets.named([a['username'] or a['id'] for a in rows if a['platform'] == p])}"
        for p in platforms)
    return (f"More than one {' and '.join(map(targets.platform_label, platforms))} channel is connected "
            f"({names}), and this post doesn't say which, so it wasn't sent. "
            "Press Try again and pick the channel.")


def pin_then(db, data_dir: Path, then):
    """A job's "publish when done" (server/jobs.py), with the exact accounts
    it goes to kept from the moment it is queued: the ones named, or every one
    connected now. A name that isn't connected is refused (AccountChoiceError).
    When WoopSocial is off or can't be read, kept as it was asked; the end of
    the job then sends only where that can't mean the wrong channel."""
    from publish import targets
    from publish.errors import PublishError

    if not isinstance(then, dict) or then.get("action") != "publish":
        return then
    platforms = targets.read_platforms(then.get("platforms"))
    choice = targets.read_accounts(targets.choice_from_args(then))
    platforms = targets.settle_platforms(platforms, choice, default="")
    if not platforms or not (is_enabled(db) and has_key(data_dir)):
        return then
    try:
        client = make_client(data_dir)
        rows = connected_rows(client, resolve_project(db, client))
    except PublishError:
        return then
    pinned, _ = pin_accounts(rows, choice, platforms)
    out = {k: v for k, v in then.items() if not targets.names_a_channel(k)}
    return {**out, "platforms": platforms, "accounts": pinned, "pinned": True}


def hold_unsent(db, clip_ids, platforms, reason: str, *, retry: bool, plan: dict | None) -> int:
    """Rows for posts that can't be sent yet because their channel isn't
    known (a job queued while it couldn't be read): failed, with the reason,
    and no channel kept, so a retry goes to the one channel connected then,
    or waits for a person to pick one (publish_retry._target). `retry`: tried
    again by itself (the accounts couldn't be read). Returns how many."""
    from server import publish_retry

    held = 0
    for clip_id in clip_ids:
        clip = db.get_clip(int(clip_id))
        if clip is None:
            continue
        title = (clip["title"] or clip["hook"] or f"Clip {clip_id}").strip()
        for platform in platforms:
            if platform in already_sent(db, clip, [platform]):
                continue
            db.record_clip_publish(int(clip_id), platform, {
                "provider": "woopsocial", "created_at": posts.sent_stamp(),
                "video_id": clip["video_id"] or "", "start_s": clip["start_s"] or 0,
                "end_s": clip["end_s"] or 0, "post_id": "", "post_url": "", "request_id": "",
                "scheduled_for": "", "account_id": "", "account_label": "", "child_id": "",
                "job_id": "", "provider_project": "", "media_id": "", "retries": 0,
                "retry_at": publish_retry.next_retry_at("transient", 0) if retry else "",
                "state": "failed", "error": reason[:300],
                "error_kind": "transient" if retry else "needs_person",
                "send_spec": send_spec(title=title, text="", overrides=None, accounts=None,
                                       platform=platform, plan=plan),
            })
            held += 1
    return held


def remembered_accounts(settings: dict, platforms, chosen: dict | None,
                        rows: list[dict] | None = None, *, every_is_all: bool = True) -> dict:
    """The "Post to" choice to offer next time: this send's, with the other
    platforms' kept. The window offers one account or all of them, so a send
    to several leaves what it offered before. With `rows` (the connected
    accounts), a platform with one account offers nothing to keep, and every
    one of a platform's ids is the window's "All" (`every_is_all`; an app's
    or a model's send of all of them leaves the window's choice alone)."""
    kept = settings.get("accounts")
    out = dict(kept) if isinstance(kept, dict) else {}
    for platform in platforms:
        want = (chosen or {}).get(platform)
        if isinstance(want, (list, tuple)) and len(want) == 1:
            want = str(want[0])
        if rows is not None and want:
            group = {a["id"] for a in rows if a.get("platform") == platform}
            given = {want} if isinstance(want, str) else {str(w) for w in want}
            if len(group) < 2 or (every_is_all and given == group):
                want = None
        if isinstance(want, str) and want and want != "all":
            out[platform] = want
        elif not want or want == "all":
            out.pop(platform, None)
    return out


def send_spec(*, title: str, text: str, overrides: dict | None, accounts: dict | None,
              platform: str, plan: dict | None = None) -> str:
    """What one send asked for on one platform, kept on its row as JSON, so a
    retry sends the same words, title and options to the same accounts.

    `plan` ({per_day, gap_hours, day_start}) is the daily plan the send was
    spread on, when it was: a send that waited for room goes out in the next
    free slot of that plan, not all at once (publish_retry.retry_row)."""
    import json

    mine = (overrides or {}).get(platform)
    spec = {
        "title": title or "",
        "text": text or "",
        "overrides": {platform: mine} if isinstance(mine, dict) and mine else {},
        "accounts": chosen_for(accounts, platform),
    }
    if plan and int(plan.get("per_day") or 0) > 0:
        spec["plan"] = {"per_day": int(plan["per_day"]),
                        "gap_hours": float(plan.get("gap_hours") or 1),
                        "day_start": str(plan.get("day_start") or "")}
    return json.dumps(spec, ensure_ascii=False)


#: States of another platform's post whose copy of the clip a send may use
#: too. A failed post's copy is left alone: WoopSocial keeps that post, and its
#: copy is freed only once the app's re-post has gone out (superseded).
SHARE_STATES = ("queued", "processing", "sending", "waiting_space", "published")


def reusable_media(db, clip, project_id: str, platforms=None) -> str:
    """A copy of this clip already on WoopSocial, to be used again instead of
    uploading once more.

    A send that failed after its upload (the post refused, or no room on
    WoopSocial yet) used to leave that upload behind, one more on every try,
    in storage nothing in the app could free. Now the upload is in the ledger
    the moment it lands (post_id ''), and the next send of the same clip uses
    it, provided the clip's file hasn't changed since.

    With `platforms` (the ones this send goes to), the copy another platform's
    post of this clip is using is taken too: WoopSocial takes one media id in
    several posts, so a post to two platforms sent again one platform at a
    time (the retry worker, Try again) needs one copy, not one per platform.
    Never a copy this send's own platforms posted on before, nor one a failed
    post uses (a copy a row holds with no post on it is not used by any post). A copy that was freed is never used again (freed_at), and neither
    is one uploaded before the clip's file last changed."""
    from datetime import datetime as _dt
    from pathlib import Path as _Path

    if clip is None or not clip["path"]:
        return ""
    try:
        changed = _dt.fromtimestamp(_Path(clip["path"]).stat().st_mtime).isoformat(timespec="seconds")
    except OSError:
        return ""
    try:
        row = db.conn.execute(
            "SELECT media_id FROM woopsocial_media WHERE clip_id = ? AND project_id = ? "
            "AND post_id = '' AND freed_at = '' AND uploaded_at >= ? "
            "ORDER BY uploaded_at DESC LIMIT 1",
            (int(clip["id"]), str(project_id or ""), changed),
        ).fetchone()
        if row is not None:
            return str(row["media_id"])
        if not platforms:
            return ""
        rows = [r for r in db.clip_publishes(int(clip["id"])) if r["provider"] == "woopsocial"]
    except Exception:   # no ledger to read: upload as always
        return ""
    wanted = set(platforms)
    own = [r for r in rows if r["platform"] in wanted]
    # Only a copy a post was made on counts. A row can hold a copy with no
    # post on it (WoopSocial was full or refused at post creation, after the
    # upload landed): nothing on WoopSocial uses that copy, so it is shared.
    avoid_media = {r["media_id"] for r in own if r["media_id"] and r["request_id"]}
    avoid_media |= {r["media_id"] for r in rows
                    if r["media_id"] and r["request_id"] and r["state"] == "failed"}
    avoid_posts = {r["request_id"] for r in own if r["request_id"]}
    others = sorted((r for r in rows if r["platform"] not in wanted and r["media_id"]
                     and r["state"] in SHARE_STATES), key=lambda r: r["updated_at"] or "",
                    reverse=True)
    for other in others:
        media_id = other["media_id"]
        if media_id in avoid_media or (other["request_id"] or "") in avoid_posts:
            continue
        ledger = ledger_row(db, media_id)
        if (ledger is None or ledger["freed_at"] or ledger["project_id"] != str(project_id or "")
                or (ledger["uploaded_at"] or "") < changed or ledger["post_id"] in avoid_posts):
            continue
        return str(media_id)
    return ""


def upload_recorder(db, *, project_id: str, clip_id: int, clip, landed: list | None = None):
    """The publisher's on_uploaded hook: the upload goes into the ledger the
    moment it lands, before any post exists (post_id ''). `landed` collects
    its id, for a send that fails after it (keep_unsent)."""

    def recorded(media_id: str, size: int) -> None:
        if landed is not None:
            landed.append(media_id)
        record_upload(db, media_id=media_id, project_id=project_id, clip_id=clip_id, clip=clip,
                      post_id="", size=size)

    return recorded


def record_outcomes(db, clip_id: int, clip, result, *, scheduled_for: str = "",
                    caption="", visibility="", project_id: str = "",
                    fresh: bool = True, spec: dict | None = None, campaign_id: int = 0) -> None:
    """Write one row per platform for a fan-out that was just sent.

    Publish time only: this is what the post IS. The identity (video_id and
    the window) is written only while the clip row exists, never blanked.
    `scheduled_for` is when the post is actually due ('' for now). It is kept
    because a run spread over days is otherwise invisible: the app sent the
    times and then forgot them, so the only way to see the plan was the
    provider's own site. `caption` is the text that went out and `visibility`
    the one asked for; either may be one value or {platform: value}.

    A later status check goes through record_refresh, which learns states and
    links and leaves all of this alone. This is a send, so the row's clock
    starts again (created_at): a clip sent again to a platform is due from
    this send, not the first one.

    `spec` ({title, text, overrides, accounts}) is what the send asked for;
    it is kept per platform (send_spec) for an exact retry.
    """
    sent, rows = posts.sent_stamp(), []
    for outcome in result.outcomes:
        fields = {
            "provider": "woopsocial",
            "created_at": sent,
            "state": outcome.state,
            "post_id": outcome.post_id,
            "post_url": outcome.post_url,
            "error": outcome.error,
            "request_id": result.request_id,
            "scheduled_for": scheduled_for or "",
            "caption": posts.for_platform(caption, outcome.platform),
            "visibility": posts.for_platform(visibility, outcome.platform),
            # Where it went, and a fresh start for the retry bookkeeping: this
            # is a send.
            "account_id": getattr(outcome, "account_id", "") or "",
            "account_label": getattr(outcome, "account_label", "") or "",
            "child_id": getattr(outcome, "child_id", "") or "",
            "provider_project": project_id or "",
            "media_id": getattr(result, "media_id", "") or "",
            "job_id": "",   # Upload-Post's, from an earlier post of this clip
            "error_kind": "",
            "retry_at": "",
            "campaign_id": campaign_id,
        }
        if fresh:
            # A new send starts the retry count again; the retry worker's own
            # send (fresh=False) keeps it, so no kind goes past its limit.
            fields["retries"] = 0
        if clip is not None:
            fields["video_id"] = clip["video_id"] or ""
            fields["start_s"] = clip["start_s"] or 0
            fields["end_s"] = clip["end_s"] or 0
        if not fields["media_id"]:
            del fields["media_id"]   # a background send already wrote it
        if spec is not None:
            fields["send_spec"] = send_spec(
                title=spec.get("title") or "", text=posts.for_platform(spec.get("text") or "",
                                                                        outcome.platform),
                overrides=spec.get("overrides"), accounts=spec.get("accounts"),
                platform=outcome.platform, plan=spec.get("plan"))
        rows.append((outcome.platform, fields))
    # The platforms of one post as one write: stopped between two of them, the
    # one left at "sending" would be taken for never sent and posted again
    # (reconcile_sending leaves out a post another row already names).
    with db.transaction():
        for platform, fields in rows:
            db.record_clip_publish(clip_id, platform, fields)
    for outcome in result.outcomes:
        if outcome.state == "failed":
            from server import publish_retry

            publish_retry.after_failure(db, clip_id, outcome.platform, outcome.error)


def record_refresh(db, clip_id: int, result, *, known=None) -> int:
    """Write what a status check learned: state, ids, link and error only.

    The row's clip_id may by now be a re-rendered clip with a different
    window (StateDB.follow_clip_id), so a refresh must never write the post's
    identity, caption or time: those describe the post that went out.

    With `known`, the request's rows as stored, an outcome that only repeats
    its row is not written, nor one for a platform sent again since under a
    newer request (server/posts.py news). Returns how many were.
    """
    outcomes = result.outcomes if known is None else posts.news(known, result)
    for outcome in outcomes:
        fields = {
            "state": outcome.state,
            "post_id": outcome.post_id,
            "post_url": outcome.post_url,
            "error": outcome.error,
            "request_id": result.request_id,
        }
        if "," in getattr(outcome, "account_id", ""):
            fields["account_label"] = outcome.account_label   # which channel has it
        posts.write_refresh(db, clip_id, outcome.platform, fields)
    return len(outcomes)


def committed_times(db, provider: str = "woopsocial") -> list[str]:
    """Every slot already spoken for, so a new batch queues behind them.

    A daily budget is per day, not per batch: without this, publishing a
    second video while the first is still going out puts two runs on the same
    days and the platform rejects the overflow. That is how 32 posts were
    lost the first time.

    Counted: anything still queued or processing with a time on it, and
    anything published today, which has already spent part of today's
    allowance. Not counted: failures, which hold nothing (except one that never
    reached the service and is tried again for its slot), and other providers'
    posts, which spend their own allowance rather than this one's.
    """
    rows = db.conn.execute(
        "SELECT clip_id, state, scheduled_for, updated_at FROM clip_publishes "
        "WHERE (state IN ('queued', 'processing', 'published', 'sending', 'waiting_space') "
        "OR (state = 'failed' AND retry_at != '' AND request_id = '')) AND provider = ? "
        "UNION ALL SELECT clip_id, 'published', scheduled_for, updated_at "
        "FROM clip_publishes_past WHERE provider = ?",
        (provider, provider),
    ).fetchall()
    now = datetime.now(timezone.utc)
    today = now.date().isoformat()
    out: list[str] = []
    seen: set[tuple[int, str]] = set()
    for r in rows:
        when = r["scheduled_for"] or ""
        if r["state"] in ("waiting_space", "failed"):
            # A send waiting for room keeps its slot while that is still
            # ahead: it goes out there once there is room. A slot already
            # past holds nothing; the send takes the next free one then.
            try:
                ahead = datetime.fromisoformat(when.replace("Z", "+00:00")) > now
            except ValueError:
                ahead = False
            if not ahead:
                continue
        if r["state"] == "published":
            # Only today's posts matter; older ones spent an allowance that
            # has since reset.
            stamp = when or (r["updated_at"] or "")
            if not stamp.startswith(today):
                continue
            when = stamp
        # A clip fanned out to YouTube and TikTok is one scheduling slot.
        # Separate clips at the same instant must still count separately.
        identity = (r["clip_id"], when)
        if when and identity not in seen:
            seen.add(identity)
            out.append(when)
    return out


def freed_times(db, provider: str = "woopsocial") -> list[str]:
    """The slots of posts deleted on the service, so the next clip can have
    them. daily_after leaves out any that is past or no longer fits."""
    rows = db.conn.execute(
        "SELECT DISTINCT scheduled_for FROM clip_publishes "
        "WHERE state = 'removed' AND scheduled_for != '' AND provider = ?",
        (provider,),
    ).fetchall()
    return [r["scheduled_for"] for r in rows]


def slots_ahead(db, provider: str = "woopsocial") -> int:
    """How many posts still to come hold a place in the daily plan."""
    now = datetime.now(timezone.utc)
    moments = [posts._parse(when, naive_is_local=False) for when in committed_times(db, provider)]
    return sum(1 for m in moments if m is not None and m > now)


# The start of the description analysis/metadata.py wrote when the model could
# not, until it stopped. Existing clips still carry it.
FALLBACK_PREFIX = "Clip from: "

# The daily budget used when a request asks to publish but says nothing about
# spacing: from the chat box, an MCP client, or a job that was queued with
# "publish when done". WoopSocial rations YouTube to five posts a day to protect
# the Google Cloud quota it shares between all its users, and 37 clips sent at
# once lost 32 of them. Five a day is the shape that fits.
DEFAULT_PER_DAY = 5


def first_slot_at(day_start: str, *, now: datetime | None = None) -> datetime:
    """The next moment, local time, that is `day_start` ("HH:MM") and far
    enough ahead for the scheduler's lead time. A day's run is anchored there,
    so "first post at 09:00" means 09:00 every day, not 09:00 once."""
    from datetime import timedelta

    from publish.schedule import MIN_LEAD_SECONDS

    hours, minutes = (int(part) for part in day_start.split(":", 1))
    earliest = ((now or datetime.now().astimezone()) + timedelta(seconds=MIN_LEAD_SECONDS + 60)).astimezone()
    # astimezone() returns the offset for that instant, not a timezone with
    # future DST rules. Choose the local calendar date before converting it.
    first = earliest.replace(hour=hours, minute=minutes, second=0, microsecond=0, tzinfo=None)
    if first.astimezone() < earliest:
        first += timedelta(days=1)
    return first.astimezone(timezone.utc)


def schedule_times(db, count: int, *, per_day: int, gap_hours: float = 1,
                   start_at: str = "", day_start: str = "",
                   provider: str = "woopsocial") -> list[str]:
    """When each of `count` posts goes out on a daily budget.

    One copy for the publish and for the plan shown before it, so the plan a
    person agrees to is the schedule that is sent. `day_start` ("HH:MM", local)
    puts each day's first post at that time; empty starts as soon as allowed.
    `provider` is whose posts already hold slots (Upload-Post's batch uses the
    same plan, around its own posts).
    """
    from datetime import timedelta

    from publish.schedule import MIN_LEAD_SECONDS, daily_after, to_rfc3339

    if not count or not per_day:
        return []
    first = datetime.now(timezone.utc) + timedelta(seconds=MIN_LEAD_SECONDS + 60)
    if day_start and not start_at:
        first = first_slot_at(day_start)
    if start_at:
        try:
            first = datetime.fromisoformat(start_at.replace("Z", "+00:00"))
        except ValueError:
            start_at = ""
    # "Start now" cannot mean this instant: every generated time goes through
    # the same validator a hand-picked one does, and that refuses anything
    # inside the lead time, so it begins at the first moment it would accept.
    # Without a start it also queues behind whatever is already scheduled
    # rather than on top of it; an explicit start_at is an instruction, so it
    # still wins.
    return daily_after(
        [] if start_at else committed_times(db, provider),
        int(count),
        int(per_day),
        float(gap_hours or 1),
        to_rfc3339(first),
        local_start=bool(day_start and not start_at),
        freed=[] if start_at else freed_times(db, provider),
    )


# States in which a clip counts as sent, or on its way, to a platform.
ALIVE = ("queued", "processing", "published", "sending")

# Also left alone by a background (once) run: a post the person deleted on the
# service on purpose, and a send already waiting for room. Only the person's
# own Publish sends a removed clip again.
HELD_BACK = ("removed", "waiting_space")

# How long a post may sit at "sending" before it is treated as interrupted.
# Longer than the upload and create timeouts together can run, so a slow send
# that is still in progress is never mistaken for one that died. A smaller copy
# (the creator's smaller_copy setting) is made inside the send, before the
# upload, and has no such bound, so with the copy on, publish_clips holds a
# background send as under way until it ends (_hold), and reconcile_sending
# leaves a held send alone.
STALE_SENDING_SECONDS = 20 * 60

# The background sends this process has under way with the copy on:
# (clip_id, platform) -> how many. In memory only, on purpose: a send the app
# stopped in the middle of is no longer held, so it is settled as before.
_held: Counter[tuple[int, str]] = Counter()
_held_lock = threading.Lock()


@contextmanager
def _hold(clip_id: int, platforms):
    """Hold a clip's background send as under way until the block ends,
    however it ends."""
    keys = {(int(clip_id), str(p)) for p in platforms}
    with _held_lock:
        _held.update(keys)
    try:
        yield
    finally:
        with _held_lock:
            for key in keys:
                _held[key] -= 1
                if _held[key] <= 0:
                    del _held[key]


def already_sent(db, clip, platforms: list[str], *, retrying: bool = False) -> set[str]:
    """The platforms this clip already went to, or is on its way to.

    Matched on the clip's lasting identity as well as its id, because a
    re-render gives the same clip a new id. A plain failure or a skip holds
    nothing: those are exactly what a retry is for. A post removed on the
    service, one waiting for room and a failure with an automatic retry due
    are held too, so a watch pass never sends what the retry worker owns.
    The retry worker itself (`retrying`) is let through for those last two."""
    states = ALIVE + (("removed",) if retrying else HELD_BACK)
    marks = ",".join("?" * len(states))
    pending = "" if retrying else " OR (state = 'failed' AND retry_at != '')"
    rows = db.conn.execute(
        f"SELECT platform FROM clip_publishes WHERE (state IN ({marks}){pending}) AND "
        "(clip_id = ? OR (video_id != '' AND video_id = ? AND start_s = ? AND end_s = ?))",
        (*states, clip["id"], clip["video_id"] or "", clip["start_s"], clip["end_s"]),
    ).fetchall()
    return {r["platform"] for r in rows} & set(platforms)


def _resend_failed_only(db, data_dir: Path, clip_id: int, wanted: list[str],
                        accounts: dict | None) -> tuple[list[str], dict | None]:
    """A background re-send (a watched channel's) of a platform whose last
    post failed: ask WoopSocial first, the way the retry worker does, and send
    only to the accounts whose entry failed. With two channels where one
    published and one failed, re-sending to every account would post the clip
    a second time on the channel where it already went out.

    Returns the platforms still to send and the accounts to send them to. A
    platform that turns out settled (went out after all, re-posted on the
    site, removed) is dropped, and so is one WoopSocial can't be asked about
    right now: never a blind send."""
    from publish.errors import PublishError
    from publish.woopsocial import FROM_PLATFORM, pick_accounts
    from server import publish_retry

    keep: list[str] = []
    out = dict(accounts) if accounts else None
    for platform in wanted:
        prior = publish_retry._row(db, clip_id, platform)
        if prior is not None and prior["state"] == "failed" and (prior["provider"] or "") == "woopsocial":
            # The accounts that post was for: a channel connected since, and
            # added to the choice, never gets it, unless none of them is in
            # the choice now (the person changed the channel).
            before = chosen_for({platform: (publish_retry.spec_of(prior) or {}).get("accounts")}, platform)
            now = chosen_for(out, platform)
            both = [a for a in now if a in before]
            if before and both and both != now:
                out = {**(out or {}), platform: both[0] if len(both) == 1 else both}
        if (prior is None or prior["state"] != "failed"
                or (prior["provider"] or "") != "woopsocial"
                or "," not in (prior["account_id"] or "")):
            # Only a post that went to several accounts can have gone out on
            # some of them; one that went to a single account is sent as before.
            keep.append(platform)
            continue
        try:
            verdict, failed_ids = publish_retry._woop_settle_first(db, data_dir, prior)
        except PublishError:
            continue   # can't ask now: the next pass tries again
        if verdict != "send":
            continue
        if failed_ids:
            chosen = chosen_for(out, platform)
            narrowed = [a for a in failed_ids if not chosen or a in chosen]
            if not narrowed:
                # The channel was changed since: only to the one chosen now,
                # and not again where that post already went out.
                try:
                    client = make_client(data_dir)
                    rows = [a for a in client.social_accounts(resolve_project(db, client))
                            if FROM_PLATFORM.get(str(a.get("platform") or "").upper()) == platform]
                    now_ids = [str(a["id"]) for a in pick_accounts(rows, {platform: chosen})]
                except PublishError:
                    continue   # can't check it now: nothing is sent
                before = (prior["account_id"] or "").split(",")
                narrowed = [a for a in now_ids if a in failed_ids or a not in before]
                if not narrowed:
                    continue
            out = {**(out or {}), platform: narrowed}
        keep.append(platform)
    return keep, out


# Every clip of the run is held from before the first upload until the
# loop ends (core/in_use.py): each post is recorded only once its upload is
# done, and Make clips again must not delete a clip still to be sent.
@in_use.holds_clips
def publish_clips(
    db,
    data_dir: Path,
    *,
    clip_ids: list[int],
    platforms: list[str],
    hashtags: list[str] | None = None,
    every_hours: float = 0,
    start_at: str = "",
    overrides: dict | None = None,
    exclude: dict | None = None,
    per_day: int = 0,
    gap_hours: float = 1,
    footer: str = "",
    once: bool = False,
    remember: bool = True,
    lead_hashtags: list[str] | None = None,
    ai_hashtags: bool = True,
    day_start: str = "",
    discord_destination_id: int | None = None,
    accounts: dict | None = None,
    retrying: bool = False,
    keep_retries: bool = False,
    resend: dict | None = None,
    keep_plan: dict | None = None,
    from_window: bool = True,
    caption_lead: str = "",
    campaign_id: int = 0,
) -> dict:
    """Publish a set of clips, optionally spaced out over time.

    Lives here rather than in the route because several callers need it: the
    /woopsocial/batch endpoint, the worker finishing a job that was asked to
    publish when it was queued (server/jobs.py), and watched channels
    (server/automation.py). A second copy of this loop would drift from the
    first the moment either changed.

    One post per clip, because each clip is different media. The spacing uses
    WoopSocial's own scheduler rather than a timer here, so a run stretching
    over days keeps going with Clips Kitty closed.

    `once` is for callers nobody is watching, which may run this again for the
    same clips after a restart or to retry failures. WoopSocial has no
    idempotency key, so the guard is here: a clip already sent or on its way to
    a platform is left alone, and each send is recorded as "sending" before any
    request goes out, then tagged with its media the moment the upload lands,
    so reconcile_sending can settle it if Clips Kitty stops halfway. Without
    `once` nothing changes: a person pressing Publish again means it.

    `footer` goes under the standing text. `remember` keeps a background run
    from changing the platforms the publish dialog offers next time.

    `lead_hashtags` are a creator's own, set once ("#creatorname #twitch"):
    they open the hashtag line, so a platform that trims the end never loses
    them. `ai_hashtags=False` leaves out the ones the model chose. `day_start`
    anchors each day's posts at a local "HH:MM". All three default to exactly
    what every other caller has always had.

    `accounts` ({platform: account id}) is the "Post to" choice; a platform
    without one goes to every account connected to it now. Either way the
    exact ids are read before anything is sent and kept on every row, retry
    and wait (pin_accounts), so a channel connected later never gets these
    posts. `from_window`: the send is the Publish window's, whose "All" is
    remembered as its choice for next time. `retrying` is the
    retry worker sending a row it owns (server/publish_retry.py). `resend`
    ({title, text}) is that worker sending exactly what the first send said,
    instead of building the text again from the clip. `keep_plan`
    ({per_day, gap_hours, day_start}) is the daily plan that first send was
    spread on, kept on the rows when this send goes at a set time
    (`start_at`), so one that waits for room again still keeps to it.

    When WoopSocial's storage is full, the app's own copies of clips that are
    already posted are freed (server/woopsocial_space.py, oldest first, only
    as much as needed) and the send is tried once more. The clips themselves
    stay in Clips Kitty. A send that still finds no room waits
    ("waiting_space") and the retry worker sends it once there is room. A
    person's send kept that way, or kept for a retry (keep_unsent), comes back
    in `waiting`, apart from the `skipped` ones nothing more happens to.

    `caption_lead` ("#ad") opens the caption, so nothing trims it off, and is
    not said again among the hashtags. `campaign_id` marks the posts as made
    for that campaign (Clipto Mining); a post without it is the person's own.
    """
    from datetime import datetime, timedelta
    from datetime import timezone as tz
    from pathlib import Path as _Path

    from publish import targets
    from publish.errors import NotConnected, PublishError, StorageFull
    from publish.woopsocial import PlatformOutcome, WoopSocialPublisher
    from server import publish_retry, woopsocial_space

    asked_for = accounts
    if accounts:
        # In one form ({platform: name or names}) before any row is written:
        # a choice this can't read is refused, never taken as every account.
        accounts = targets.keep_choice(targets.read_accounts(accounts), platforms)
    client = make_client(data_dir)
    settings = load_settings(db)
    # Only a creator who turned the smaller copy on gets it; everyone else's
    # publisher is made exactly as it always was.
    shrink = {"smaller_copy": True} if settings.get("smaller_copy") else {}
    project_id = resolve_project(db, client)
    # The exact accounts, from now on: every row, retry and wait of this send
    # keeps their ids, so a channel connected later never gets these posts.
    # No choice (or "all") is every account connected now.
    try:
        rows: list[dict] | None = connected_rows(client, project_id)
    except PublishError as e:
        if unpinned(accounts, platforms):
            raise targets.unread(e, "WoopSocial") from e
        rows = None   # each platform has its choice: start() checks it
    pinned, gone = pin_accounts(rows, accounts, platforms, keep_gone=once)
    accounts = {p: ids[0] if len(ids) == 1 else ids for p, ids in pinned.items()}
    publisher = WoopSocialPublisher(client, project_id, **shrink)
    publisher.on_storage_full = woopsocial_space.room_maker(db, data_dir)
    standing = (settings.get("common_description") or "").strip()

    start = datetime.now(tz.utc)
    if start_at:
        try:
            start = datetime.fromisoformat(start_at.replace("Z", "+00:00"))
        except ValueError:
            start = datetime.now(tz.utc)

    # A daily budget, when one was asked for. Posting limits are daily, so
    # "five a day, an hour apart" is the shape that works, and a flat interval
    # cannot express it.
    slot_times = schedule_times(
        db, len(clip_ids), per_day=per_day, gap_hours=gap_hours, start_at=start_at,
        day_start=day_start,
    )
    # Kept with each send, so one that waits for room keeps to the plan.
    plan = {"per_day": per_day, "gap_hours": gap_hours, "day_start": day_start} if per_day else None
    if plan is None and keep_plan and int(keep_plan.get("per_day") or 0) > 0:
        plan = dict(keep_plan)

    # Exceptions, keyed by clip id. JSON turns integer keys into strings on
    # the way in, so both are accepted rather than one silently missing.
    skip_map: dict[int, set[str]] = {}
    for key, values in (exclude or {}).items():
        try:
            skip_map[int(key)] = {str(v) for v in values}
        except (TypeError, ValueError):
            continue

    started: list[dict] = []
    skipped: list[dict] = []
    waiting_now: list[dict] = []
    slot = 0
    for index, clip_id in enumerate(clip_ids):
        clip = db.get_clip(clip_id)
        if clip is None:
            skipped.append({"clip_id": clip_id, "reason": "no such clip"})
            continue

        # Some platforms are stricter than others, so a clip that is fine on
        # one is held back from another rather than dropped everywhere.
        wanted = [p for p in platforms if p not in skip_map.get(clip_id, set())]
        if not wanted:
            skipped.append({"clip_id": clip_id, "reason": "excluded from every platform"})
            continue
        if not (clip["path"] and _Path(clip["path"]).exists()):
            skipped.append({"clip_id": clip_id, "reason": "no rendered file yet"})
            continue
        # A chosen account that isn't connected any more: that platform gets
        # nothing, and its row says why (a background send only; a person's
        # own was refused above).
        for platform in [p for p in wanted if p in gone]:
            if not (once and platform in already_sent(db, clip, [platform], retrying=retrying)):
                _gone_row(db, clip_id, clip, platform, gone[platform], project_id=project_id,
                          accounts=asked_for, plan=plan, campaign_id=campaign_id)
                skipped.append({"clip_id": clip_id, "reason": gone[platform]})
        wanted = [p for p in wanted if p not in gone]
        if not wanted:
            continue
        send_accounts = {p: v for p, v in accounts.items() if p in wanted}
        if once:
            sent = already_sent(db, clip, wanted, retrying=retrying)
            wanted = [p for p in wanted if p not in sent]
            if not retrying:
                wanted, send_accounts = _resend_failed_only(db, data_dir, clip_id, wanted,
                                                            send_accounts)
            if not wanted:
                # Not a slot: nothing is being sent.
                skipped.append({"clip_id": clip_id, "reason": "already sent"})
                continue
        elif not retrying:
            # A person's send: a platform where this clip still has a post
            # waiting is left out, because the one row per clip and platform
            # would be written over and that post would leave the schedule.
            waiting = posts.still_waiting(db, clip_id, wanted)
            if waiting:
                wanted = [p for p in wanted if p not in waiting]
                # Said even when the clip still goes to its other platforms,
                # so nobody wonders where the left-out one went.
                skipped.append({"clip_id": clip_id, "reason": posts.still_waiting_message(
                    waiting, provider="woopsocial")})
                if not wanted:
                    continue

        # The title leads. Only YouTube has a title field, so everywhere else
        # it used to be discarded and the caption opened with the description:
        # on TikTok the hook, which is the whole reason the line was written,
        # never reached the post at all. Skipped when the description already
        # opens with it, so nothing reads twice.
        headline = (clip["title"] or clip["hook"] or "").strip()
        body = (clip["description"] or "").strip()
        post_title = (clip["title"] or clip["hook"] or f"Clip {clip_id}").strip()
        # What analysis/metadata.py used to write when the model failed. A
        # caption announcing it is a clip of someone else's video got TikTok
        # posts flagged as unoriginal, so an old one is never sent, and the
        # generic #clips that came with it goes too.
        fallback_caption = body.startswith(FALLBACK_PREFIX)
        if fallback_caption:
            body = ""
        if headline and not body.casefold().startswith(headline.casefold()):
            text = (headline + "\n\n" + body).strip()
        else:
            text = body or headline
        if standing:
            text = (text + "\n\n" + standing).strip()
        if footer.strip():
            text = (text + "\n\n" + footer.strip()).strip()
        # The clip's own tags first, then anything asked for across the whole
        # run, with duplicates dropped so a tag the clip already had is not
        # repeated.
        tags = tags_of(clip) if ai_hashtags else []
        if fallback_caption:
            tags = [t for t in tags if t.lower() != "clips"]
        for extra in hashtags or []:
            cleaned = str(extra).lstrip("#").strip()
            if cleaned and cleaned.lower() not in {t.lower() for t in tags}:
                tags.append(cleaned)
        # A creator's own set-ahead tags lead, ahead of everything else.
        lead = []
        for extra in lead_hashtags or []:
            cleaned = str(extra).lstrip("#").strip()
            if cleaned and cleaned.lower() not in {t.lower() for t in lead}:
                lead.append(cleaned)
        if lead:
            chosen = {t.lower() for t in lead}
            tags = lead + [t for t in tags if t.lower() not in chosen]
        if caption_lead:
            tags = [t for t in tags if t.casefold() != caption_lead.lstrip("#").casefold()]
        if tags:
            text = (text + "\n\n" + " ".join("#" + t for t in tags)).strip()
        if caption_lead:
            text = f"{caption_lead} {text}".strip()
        if resend is not None:
            # A retry: the words and title the first send went out with.
            text = str(resend.get("text") or text)
            post_title = str(resend.get("title") or post_title)

        when = ""
        if slot_times:
            # `slot` counts clips actually being sent, not the loop index: a
            # clip skipped for being excluded or unrendered must not burn one
            # of the day's five slots.
            when = slot_times[slot] if slot < len(slot_times) else slot_times[-1]
        elif every_hours or start_at:
            at = start + timedelta(hours=every_hours * slot)
            # Their scheduler wants UTC and refuses a past time; the first slot
            # of a "starting now" run would otherwise be a second or two behind
            # by the time it arrives.
            if at <= datetime.now(tz.utc):
                at = datetime.now(tz.utc) + timedelta(minutes=2)
            when = at.isoformat()

        # A platform with no account connected when this send was made is
        # skipped, as start() skips it, and never gets one connected later.
        unlinked = [p for p in wanted if p not in send_accounts] if send_accounts else []
        none_linked = not send_accounts
        if unlinked:
            wanted = [p for p in wanted if p in send_accounts]
        visibility = posts.visibilities("woopsocial", wanted, overrides)
        if discord_destination_id is not None:
            from campaigns import post_links

            post_links.prepare(db, destination_id=discord_destination_id, clip_id=clip_id,
                               platforms=wanted, provider="woopsocial")
        # Read before this send's own rows are written: a copy its platforms
        # used before is never the one it shares (reusable_media).
        reuse = reusable_media(db, clip, project_id, platforms=wanted)
        uploaded: list[str] = []
        on_media = None
        if once:
            for platform in wanted:
                db.record_clip_publish(clip_id, platform, {
                    # A send: the row's clock starts again (record_outcomes).
                    "provider": "woopsocial", "created_at": posts.sent_stamp(),
                    "video_id": clip["video_id"] or "",
                    "start_s": clip["start_s"] or 0, "end_s": clip["end_s"] or 0,
                    "state": "sending", "post_id": "", "post_url": "", "error": "",
                    # A shared copy is marked busy from here on, so making
                    # room never frees it under this send (woopsocial_space).
                    "request_id": "", "media_id": reuse, "scheduled_for": when,
                    # Kept from the start, so a post reconcile_sending adopts
                    # later still says what it said.
                    "caption": text, "visibility": visibility[platform],
                    # And exactly what was asked for, for a retry.
                    "send_spec": send_spec(title=post_title, text=text, overrides=overrides,
                                           accounts=send_accounts, platform=platform, plan=plan),
                    # Its channel by name, so a send that fails before
                    # WoopSocial answers still says where it was going.
                    "account_label": account_names(rows, send_accounts, platform),
                    "campaign_id": campaign_id,
                })

            def on_media(media_id, clip_id=clip_id, targets=tuple(wanted), uploaded=uploaded):
                uploaded.append(media_id)
                for platform in targets:
                    db.record_clip_publish(clip_id, platform, {"media_id": media_id})

        # Only a background run asks to hear about the media; a person's
        # publish calls start() exactly as it always has.
        extra = {"on_media": on_media} if on_media is not None else {}
        if send_accounts:
            extra["accounts"] = send_accounts
        # The upload goes into the ledger as soon as it lands, and an earlier
        # upload of this clip that no post took is used instead of a new one.
        landed = [reuse] if reuse else []
        publisher.on_uploaded = upload_recorder(db, project_id=project_id, clip_id=clip_id,
                                                clip=clip, landed=landed)
        publisher.reuse_media = reuse
        asked = {"title": post_title, "text": text, "overrides": overrides,
                 "accounts": send_accounts, "plan": plan}
        kept = {"scheduled_for": when, "caption": text, "visibility": visibility,
                "spec": asked, "project_id": project_id,
                "labels": {p: account_names(rows, send_accounts, p) for p in wanted}}
        # The smaller copy is made inside start() and can outlast the window
        # reconcile_sending allows a send (STALE_SENDING_SECONDS), so with the
        # copy on, a background send is held as under way until start() is
        # done. With it off, nothing is held.
        holding = _hold(clip_id, wanted) if once and shrink else nullcontext()
        try:
            with holding:
                if none_linked:
                    raise NotConnected(NONE_CONNECTED)
                result = publisher.start(
                    _Path(clip["path"]),
                    platforms=wanted,
                    title=post_title,
                    text=text,
                    scheduled_for=when,
                    overrides=overrides or {},
                    **extra,
                )
            if unlinked:
                result.outcomes = sorted(
                    [*result.outcomes, *(PlatformOutcome(platform=p, state="skipped",
                                                         error="Not connected to WoopSocial yet.")
                                         for p in unlinked)], key=lambda o: o.platform)
        except StorageFull as e:
            # Still no room after freeing what could be freed.
            if once:
                skipped.append({"clip_id": clip_id, "reason": WAITING_FOR_ROOM})
                for platform in wanted:
                    db.record_clip_publish(clip_id, platform, {
                        "state": "waiting_space", "error": WAITING_FOR_ROOM,
                        "error_kind": "space",
                        "retry_at": publish_retry.space_retry_at(db, clip_id, platform),
                    })
            else:
                waiting_now.append({"clip_id": clip_id, "scheduled_for": when,
                                    "reason": keep_unsent(db, clip_id, clip, wanted, e, **kept,
                                                          media_id=landed[-1] if landed else "")})
            # The waiting send keeps its slot (scheduled_for), so the rest of
            # the run stays spread over the plan instead of all landing on
            # one time.
            slot += 1
            continue
        except PublishError as e:
            # One clip's problem must not cost the rest of the batch.
            if not once:
                reason = keep_unsent(db, clip_id, clip, wanted, e, **kept,
                                     media_id=landed[-1] if landed else "")
                if reason:
                    waiting_now.append({"clip_id": clip_id, "scheduled_for": when, "reason": reason})
                    slot += 1
                    continue
            skipped.append({"clip_id": clip_id, "reason": e.message})
            if once and not (uploaded and e.retryable):
                # Refused outright, or stopped before the upload landed: no
                # post exists, so it is safe to send again. A copy shared
                # with another platform's post is not this row's: it lets go
                # of it, so the copy is freed with that post and a retry
                # shares or uploads afresh.
                shared = ledger_row(db, reuse) if reuse else None
                drop = {"media_id": ""} if shared is not None and shared["post_id"] else {}
                for platform in wanted:
                    now_row = publish_retry._row(db, clip_id, platform) if drop else None
                    current = (now_row["media_id"] or "") if now_row is not None else ""
                    db.record_clip_publish(
                        clip_id, platform, {"state": "failed", "error": e.message[:300],
                                            **(drop if current == reuse else {})}
                    )
                    publish_retry.after_failure(db, clip_id, platform, e.message, exc=e)
            elif once and retrying and not publish_retry.is_watch_row(db, clip):
                # The service was busy after the upload landed. The retry
                # worker looks for a post with this upload before it sends
                # again, so the next try needn't wait to be settled first.
                kind = publish_retry.kind_of("woopsocial", e.message, e, after_post=True)
                for platform in wanted:
                    now_row = publish_retry._row(db, clip_id, platform)
                    if publish_retry.next_retry_at(kind, int(now_row["retries"] or 0)):
                        db.record_clip_publish(clip_id, platform,
                                               {"state": "failed", "error": e.message[:300]})
                        publish_retry.after_failure(db, clip_id, platform, e.message, exc=e,
                                                    after_post=True)
            # A timeout after the upload may or may not have created the post.
            # That row stays "sending" for reconcile_sending to settle.
            continue

        record_outcomes(db, clip_id, clip, result, scheduled_for=when, caption=text,
                        visibility=visibility, project_id=project_id, fresh=not keep_retries,
                        spec=asked, campaign_id=campaign_id)
        record_upload(db, media_id=getattr(result, "media_id", ""), project_id=project_id,
                      clip_id=clip_id, clip=clip, post_id=result.request_id,
                      size=getattr(result, "media_bytes", 0))
        if discord_destination_id is not None:
            post_links.recover(db, completed_clip=clip_id, provider="woopsocial")
        started.append(
            {"clip_id": clip_id, "request_id": result.request_id, "scheduled_for": when}
        )
        slot += 1

    if remember:
        save_settings(db, {"platforms": platforms,
                           **({"accounts": remembered_accounts(settings, platforms, accounts, rows,
                                                               every_is_all=from_window)}
                              if asked_for is not None else {})})
    return {"started": started, "skipped": skipped, "waiting": waiting_now}


def reconcile_sending(db, data_dir: Path, *, older_than: float = STALE_SENDING_SECONDS) -> dict:
    """Settle posts Clips Kitty stopped in the middle of sending.

    A row still at "sending" long after any send could have finished means the
    app stopped between writing it and learning the result. Either the post
    was never created, and the clip can safely be sent again, or it was, and
    sending again would post it twice. The uploaded media tells which: no media
    means no post could exist, and a post carrying the media is adopted with
    its id, so the ordinary status refresh follows it from there.

    A send this process still has under way (publish_clips holds one that may
    make a smaller copy) has not stopped, however long it has taken, and is
    left alone: it records its own outcome when it ends.
    """
    from datetime import timedelta

    from publish.errors import PublishError
    from publish.woopsocial import WoopSocialPublisher

    cutoff = (datetime.now() - timedelta(seconds=older_than)).isoformat(timespec="seconds")
    rows = db.conn.execute(
        "SELECT * FROM clip_publishes WHERE state = 'sending' AND updated_at <= ? "
        "ORDER BY clip_id",
        (cutoff,),
    ).fetchall()
    with _held_lock:
        held = set(_held)
    rows = [r for r in rows if (int(r["clip_id"]), r["platform"]) not in held]
    if not rows:
        return {"adopted": 0, "failed": 0}

    groups: dict[tuple[int, str], list] = {}
    for row in rows:
        groups.setdefault((int(row["clip_id"]), row["media_id"] or ""), []).append(row)

    publisher = None
    adopted = failed = 0
    never_sent = "Clips Kitty stopped before this was sent. It is safe to send again."
    for (clip_id, media_id), group in groups.items():
        platforms = [r["platform"] for r in group]
        found: list = []
        if media_id:
            try:
                if publisher is None:
                    client = make_client(data_dir)
                    publisher = WoopSocialPublisher(client, resolve_project(db, client))
                # The app's ledger may already know the post this upload went
                # into. Then it is asked about directly, freed or not: a copy
                # is freed only once its post was published, so a freed copy
                # means the post exists and must never be sent again.
                ledger = ledger_row(db, media_id)
                # A copy shared with another platform's post (reusable_media)
                # names that post in the ledger, and other rows follow it:
                # it is not this send's post, so this send's own is looked
                # for by its media on its own platforms, those posts left out.
                known = {r["request_id"] for r in db.conn.execute(
                    "SELECT request_id FROM clip_publishes WHERE media_id = ? AND request_id != ''",
                    (media_id,),
                ).fetchall()}
                if ledger is not None and ledger["post_id"] and ledger["post_id"] not in known:
                    got = publisher.check(ledger["post_id"])
                    got.outcomes = [o for o in got.outcomes if o.platform in platforms]
                    found.append(got)
                    known.add(ledger["post_id"])
                covered = {o.platform for got in found for o in got.outcomes}
                left = [p for p in platforms if p not in covered]
                if left:
                    got = publisher.find_by_media(media_id, left, skip=known)
                    if got is not None:
                        got.outcomes = [o for o in got.outcomes if o.platform in left]
                        found.append(got)
            except PublishError:
                continue  # unreachable now; a later refresh tries again
        for got in found:
            if not got.outcomes:
                continue
            # The "sending" row already holds the post's identity, caption and
            # time; adopting it only learns the post's id and state.
            adopt_post(db, clip_id, media_id, got)
            adopted += 1
            platforms = [p for p in platforms if p not in {o.platform for o in got.outcomes}]
        for platform in platforms:
            db.record_clip_publish(clip_id, platform, {"state": "failed", "error": never_sent})
            failed += 1
    return {"adopted": adopted, "failed": failed}


def in_flight(db, provider: str = "woopsocial") -> list[str]:
    """Request ids with at least one destination still unfinished, newest first.

    One id per fan-out, not per row: a 37-clip batch is 37 rows but they were
    accepted as separate posts, so this returns each distinct request once and
    the caller asks about each once.

    Only this provider's: Upload-Post rows carry a request_id too, and asking
    WoopSocial about one of those can only fail. Filtered in SQL.
    """
    rows = db.conn.execute(
        "SELECT DISTINCT request_id FROM clip_publishes "
        "WHERE request_id != '' AND state IN ('queued', 'processing') AND provider = ? "
        "ORDER BY created_at DESC",
        (provider,),
    ).fetchall()
    return [r["request_id"] for r in rows]


#: How far ahead of its time a post is already worth asking about.
DUE_AHEAD_SECONDS = 120


def due_in_flight(db, *, now=None, provider: str = "woopsocial") -> list[str]:
    """The in-flight requests that are due, oldest-due first.

    A watch spreads its clips over days, so the newest requests are the ones
    due last: checking those first left a day-one post unchecked for a week.
    A request is due at the earliest due time of its rows (server/posts.py);
    one due more than two minutes from now is left out, since there is
    nothing to learn about a post that has not gone out yet, and so is one
    due more than 14 days ago, as Upload-Post's are (posts.FOLLOW_DAYS).
    """
    current = posts.as_utc(now)
    rows = db.conn.execute(
        "SELECT request_id, created_at, scheduled_for FROM clip_publishes "
        "WHERE request_id != '' AND state IN ('queued', 'processing') AND provider = ?",
        (provider,),
    ).fetchall()
    earliest: dict = {}
    for row in rows:
        due = posts.due_time(row, now=current)
        request_id = row["request_id"]
        if request_id not in earliest or due < earliest[request_id]:
            earliest[request_id] = due
    horizon = current + timedelta(seconds=DUE_AHEAD_SECONDS)
    oldest = current - timedelta(days=posts.FOLLOW_DAYS)
    due_now = [(due, rid) for rid, due in earliest.items() if oldest <= due <= horizon]
    return [rid for _, rid in sorted(due_now)]


#: Request id -> unix time the background refresh last asked about it. In
#: memory only, like the worker's Upload-Post check times: after a restart
#: every due request is new again.
_last_checked: dict[str, float] = {}


def refresh_in_flight(db, data_dir: Path, *, limit: int = 60, ids=None, now=None,
                      last_checked: dict | None = None) -> dict:
    """Ask WoopSocial what became of everything still in the air.

    Nothing did this before, so a batch stayed at "processing" forever: the
    clips were delivered at WoopSocial's own pace and the app never looked
    again, which left no way to tell a slow queue from a failure. That is the
    whole reason this exists.

    Without `ids` it checks the requests that are due (due_in_flight), the
    ones never asked about first, oldest-due first, then the ones asked about
    longest ago. Requests whose check keeps failing (a post deleted on
    WoopSocial answers 404 for good) stay in flight, and with more than
    `limit` of them a plain oldest-first pick would ask only about those,
    every pass, and never about a post that came due after them. The check
    times live in `last_checked` (the module's own when not given). A caller
    that wants particular requests names them in `ids`.

    Failures are counted, not raised. A refresh is a read; one unreachable
    request must not stop the rest being updated.
    """
    from publish.errors import PublishError
    from publish.woopsocial import WoopSocialPublisher

    current = posts.as_utc(now)
    checked = None
    if ids is None:
        checked = _last_checked if last_checked is None else last_checked
        due = due_in_flight(db, now=current)
        keep = set(due)
        for gone in [r for r in list(checked) if r not in keep]:
            checked.pop(gone, None)
        # sorted() is stable: among requests asked about equally long ago,
        # due_in_flight's oldest-due order stands.
        ids = sorted(due, key=lambda r: checked.get(r, 0.0))
    ids = list(ids)[:limit]
    if not ids:
        return {"checked": 0, "updated": 0, "still_waiting": 0, "failed": 0}

    client = make_client(data_dir)
    publisher = WoopSocialPublisher(client, resolve_project(db, client))

    updated = failed = 0
    for request_id in ids:
        if checked is not None:
            checked[request_id] = current.timestamp()
        rows = db.publishes_for_request(request_id)
        if not rows:
            continue
        clip_id = int(rows[0]["clip_id"])
        try:
            result = publisher.check(request_id)
        except PublishError:
            failed += 1
            continue
        except Exception:
            failed += 1
            continue
        # Only what changed is written: a check that repeats the rows leaves
        # updated_at alone (server/posts.py news).
        if result.outcomes and record_refresh(db, clip_id, result, known=rows):
            updated += 1

    return {
        "checked": len(ids),
        "updated": updated,
        "still_waiting": len(in_flight(db)),
        "failed": failed,
    }


def refresh_missing_urls(db, data_dir: Path, *, now=None) -> dict:
    """Ask again about posts WoopSocial called published without a link, for
    a day after each one was due (server/posts.py missing_url_requests)."""
    ids = posts.missing_url_requests(db, "woopsocial", now=now)
    return refresh_in_flight(db, data_dir, ids=ids, now=now)


def upcoming(db, *, limit: int = 200, provider: str | None = "", every_state: bool = False) -> list[dict]:
    """What is due, soonest first, with the clip's own title.

    The point of storing scheduled_for: a run spread across eight days is a
    plan, and a plan you cannot see is indistinguishable from a queue that
    silently dropped your posts. Which is exactly what happened.

    Posts removed on the service are left out: they are not in the plan any
    more. `provider` narrows it to one provider ('' or None: all of them,
    as before). `every_state` also lists posts with no time: the ones still
    waiting, failed or waiting for room, so nothing unfinished is hidden, and
    the ones that went out right away, at the time they were sent (`sent_at`),
    so their link is there too. It also lists a clip's earlier posts on a
    platform it was sent to again (clip_publishes_past). When there are more
    than `limit`, the oldest posted ones are left out first.
    """
    where = ["p.state != 'removed'"]
    params: list = []
    if every_state:
        where.append("(p.scheduled_for != '' OR p.state != 'skipped')")
    else:
        where.append("p.scheduled_for != ''")
    if provider:
        where.append("p.provider = ?")
        params.append(provider)
    freed = ("LEFT JOIN woopsocial_media m ON m.media_id = p.media_id AND p.media_id != '' "
             "AND p.provider = 'woopsocial' ")
    rows = [dict(r) for r in db.conn.execute(
        "SELECT p.*, c.title, c.hook, m.freed_at AS freed_at "
        f"FROM clip_publishes p LEFT JOIN clips c ON c.id = p.clip_id {freed}"
        f"WHERE {' AND '.join(where)} ORDER BY p.scheduled_for ASC LIMIT ?",
        (*params, -1 if every_state else int(limit)),
    ).fetchall()]
    if every_state:
        for r in db.conn.execute(
            "SELECT p.*, 'published' AS state, m.freed_at AS freed_at "
            f"FROM clip_publishes_past p {freed}" + ("WHERE p.provider = ?" if provider else ""),
            params,
        ).fetchall():
            row = dict(r)
            # One that split over two channels went out on the first part.
            row["account_label"] = (row["account_label"].split(", failed on ")[0]
                                    .removeprefix("Posted on ").replace("@", ""))
            rows.append(row)
    out = []
    for r in rows:
        sent_at = ""
        if not r["scheduled_for"] and r["state"] != "waiting_space":
            sent_at = posts.due_time(r).isoformat(timespec="seconds").replace("+00:00", "Z")
        out.append(
            {
                "clip_id": r["clip_id"],
                "platform": r["platform"],
                "state": r["state"],
                "scheduled_for": r["scheduled_for"],
                "sent_at": sent_at,
                "post_url": r["post_url"] or "",
                "error": r.get("error") or "",
                "title": (r.get("title") or r.get("hook") or f"Clip {r['clip_id']}"),
                "provider": r["provider"] or "",
                "request_id": r["request_id"] or "",
                "account_label": r.get("account_label") or "",
                "error_kind": r.get("error_kind") or "",
                "retries": int(r.get("retries") or 0),
                "retry_at": r.get("retry_at") or "",
                "freed": bool(r["freed_at"]),
            }
        )
    if not every_state:
        return out

    def moment(p: dict) -> str:
        got = posts._parse(p["scheduled_for"] or p["sent_at"], naive_is_local=False)
        return got.isoformat() if got else "9"   # no time yet: last

    finished = [p for p in out if p["state"] in ("published", "skipped")]
    going = [p for p in out if p["state"] not in ("published", "skipped")]
    finished.sort(key=moment, reverse=True)
    return sorted(going + finished[:max(0, int(limit) - len(going))], key=moment)


def status_payload(db, data_dir: Path) -> dict:
    """What the renderer is allowed to know. No key, ever."""
    settings = load_settings(db)
    return {
        "enabled": bool(settings.get("enabled")),
        "has_key": has_key(data_dir),
        "key_tail": key_tail(data_dir),
        "project_id": settings.get("project_id") or "",
        "platforms": settings.get("platforms") or [],
        "common_description": settings.get("common_description") or "",
        "affiliate_url": settings.get("affiliate_url") or AFFILIATE_URL,
        "storage": secrets.backend_name(),
        "smaller_copy": bool(settings.get("smaller_copy")),
        "accounts": settings.get("accounts") if isinstance(settings.get("accounts"), dict) else {},
    }
