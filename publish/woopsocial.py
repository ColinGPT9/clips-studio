"""WoopSocial: a second multi-platform publishing provider.

Alongside Upload-Post rather than instead of it. The two do the same job and
a creator should be able to use whichever they already pay for — or, on
WoopSocial's free tier, whichever costs them nothing.

It reaches the same destinations by a different shape, and the differences
are what this module exists to absorb:

* **Two steps, not one.** The clip is uploaded to a media library first
  (`POST /media`), then a post references it by id. Upload-Post takes the
  file and the metadata in a single multipart request.
* **Accounts, not platform names.** A post names `socialAccountId`s, so the
  connected accounts have to be listed and matched to platforms before
  anything can be sent. Upload-Post takes `platform[]=youtube` directly.
* **One parent post, several children.** The fan-out is a `socialAccounts`
  array inside one request, and each child carries its own per-platform
  fields — YouTube's `title` and `privacy` live there, for instance.

Stdlib only, like the rest of `publish/`.
"""

import json
import re
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path

from publish import targets
from publish.errors import (
    AuthRequired,
    MediaGone,
    NotConnected,
    PostGone,
    PublishError,
    QuotaExceeded,
    RateLimited,
    StorageFull,
)
from publish.multipart import encode as _encode_multipart
from publish.uploadpost import FanOutResult, PlatformOutcome

BASE_URL = "https://api.woopsocial.com/v1"

TIMEOUT = 30
UPLOAD_TIMEOUT = 900

# The single-request upload endpoint is documented up to 100 MB; past that
# their chunked upload-session flow is required. Most clips are well under.
SINGLE_UPLOAD_MAX_BYTES = 100 * 1024 * 1024

# What a smaller copy of a clip over that aims for, when the creator turned
# the copy on (WoopSocialPublisher's smaller_copy; off by default): about 95 MB,
# room to spare under the limit.
SMALLER_COPY_BYTES = 95_000_000

# Their platform identifiers are upper case. Mapped to the same lower-case
# names Clips Kitty uses everywhere else, so the UI and the database do not
# have to care which provider delivered a post.
PLATFORMS = {
    "youtube": "YOUTUBE",
    "tiktok": "TIKTOK",
    "instagram": "INSTAGRAM",
    "facebook": "FACEBOOK",
    "x": "X",
    "threads": "THREADS",
    "linkedin": "LINKEDIN",
    "pinterest": "PINTEREST",
}
FROM_PLATFORM = {v: k for k, v in PLATFORMS.items()}

VIDEO_PLATFORMS = tuple(PLATFORMS)


class WoopSocialError(PublishError):
    """A WoopSocial failure that is not one of the shared classes."""


# What a full media library looks like. WoopSocial documents no storage error,
# so this is a pattern rather than a code: a code naming STORAGE, or a storage
# word with a fullness word close to it in the same sentence ("storage limit
# exceeded", "not enough space"), never "credit". "space" counts only as a
# whole word, so "workspace", "whitespace", "namespace" and "spaces" never
# match, and a validation error ("must not exceed 100 characters") has no
# storage word at all. 401 and 429 are never storage. A miss is the safe side:
# a plain error, nothing freed.
_STORAGE_WORD = r"(?:storage|disk|media library|(?<![a-z])space(?![a-z]))"
_FULL_WORD = r"(?:full|limit|exceed(?:s|ed)?|quota|insufficient|not enough|reached|no room|out of|used up)"
_STORAGE_FULL = re.compile(
    rf"{_STORAGE_WORD}[^.;:!?\n]{{0,40}}?{_FULL_WORD}|{_FULL_WORD}[^.;:!?\n]{{0,40}}?{_STORAGE_WORD}"
)

# Logged once per run, redacted, so the pattern can be checked against the
# real answer the first time one arrives.
_storage_logged = False


def _code_of(payload: dict) -> str:
    code = payload.get("code") or ""
    inner = payload.get("error")
    if not code and isinstance(inner, dict):
        code = inner.get("code") or ""
    return str(code)


def _is_storage_full(status: int, code: str, text: str) -> bool:
    if not ((400 <= status < 500 and status not in (401, 429)) or status == 507):
        return False
    lowered = text.lower()
    if "credit" in lowered:
        return False
    if "STORAGE" in code.upper():
        return True
    return bool(_STORAGE_FULL.search(lowered))


def _classify(status: int, payload: dict, body: str) -> PublishError:
    global _storage_logged
    inner = payload.get("error")
    detail = str(
        payload.get("message") or payload.get("error_message")
        or (inner.get("message") if isinstance(inner, dict) else inner)
        or payload.get("detail") or body
    )[:500]
    code = _code_of(payload)

    if _is_storage_full(status, code, f"{code} {detail} {body}"):
        if not _storage_logged:
            _storage_logged = True
            print(f"  WoopSocial storage answer ({status}): {code} {detail[:300]}")
        return StorageFull("There is no room left on WoopSocial for this clip.", detail=detail)
    if status == 404 and code.upper() == "POST_NOT_FOUND":
        return PostGone("Removed on WoopSocial.", detail=detail)
    if status == 404 and code.upper() == "MEDIA_NOT_FOUND":
        return MediaGone("That upload is no longer on WoopSocial.", detail=detail)

    if status == 401 or status == 403:
        return AuthRequired(
            "WoopSocial did not accept that API key. Check it in Settings.",
            detail=detail,
        )
    if status == 404:
        return NotConnected(
            "WoopSocial could not find that project or account. Reconnect in Settings.",
            detail=detail,
        )
    if status == 429:
        # Their plans meter credits rather than uploads, so a 429 here is
        # rate limiting; running out of credits comes back as a 4xx with a
        # message rather than this.
        return RateLimited(
            "WoopSocial asked us to slow down. Trying again shortly.", detail=detail
        )
    problem = (str(payload.get("code") or "").replace("_", " ") + " " + detail).lower()
    if 400 <= status < 500 and ("social account" in problem or "connected account" in problem) and any(
        word in problem for word in ("limit", "maximum", "quota", "too many")
    ):
        return WoopSocialError(
            "WoopSocial's connected-account limit is reached. Manage your connected accounts before adding another profile.",
            detail=detail,
        )
    if "credit" in problem:
        return QuotaExceeded(
            "WoopSocial reports insufficient credits for this request.", detail=detail
        )
    if status == 402:
        return QuotaExceeded(
            "WoopSocial's current plan or usage allowance does not permit this request. Check your limits in WoopSocial.",
            detail=detail,
        )
    if status >= 500:
        err = WoopSocialError("WoopSocial had a server error.", detail=detail)
        err.retryable = True
        return err
    return WoopSocialError(f"WoopSocial rejected the request. {detail}", detail=detail)


# WoopSocial's own ids are opaque alphanumeric strings. Anything else is either
# a bug in our caller or an attempt to steer the request somewhere it was not
# meant to go, and the difference does not matter here: reject both.
_ID_SHAPE = re.compile(r"[A-Za-z0-9_-]{1,128}")


def _safe_id(value: str) -> str:
    """An id that is safe to interpolate into a URL path.

    quote() defaults to safe="/", so a slash in an id survives into the path
    and walks the request off its endpoint. Validating the shape is what
    actually closes that; quoting with safe="" is the belt to its braces.
    """
    value = (value or "").strip()
    if not _ID_SHAPE.fullmatch(value):
        raise WoopSocialError("That does not look like a WoopSocial post id.")
    return urllib.parse.quote(value, safe="")


class WoopSocialClient:
    """Everything Clips Kitty needs from the WoopSocial API.

    The key is held here and never returned by any method, the same rule the
    Upload-Post client follows.
    """

    def __init__(self, api_key: str, *, base_url: str = BASE_URL):
        self._key = (api_key or "").strip()
        self.base_url = base_url.rstrip("/")

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict | None = None,
        json_body: dict | None = None,
        files: list[tuple[str, Path]] | None = None,
        timeout: int = TIMEOUT,
    ):
        if not self._key:
            raise NotConnected(
                "No WoopSocial API key is set. Add one in Settings to publish."
            )

        url = self.base_url + path
        if params:
            url += "?" + urllib.parse.urlencode(
                {k: v for k, v in params.items() if v not in (None, "")}
            )

        headers = {"Authorization": f"Bearer {self._key}", "Accept": "application/json"}
        data = None
        if files is not None:
            data, content_type = _encode_multipart([], files)
            headers["Content-Type"] = content_type
        elif json_body is not None:
            data = json.dumps(json_body).encode("utf-8")
            headers["Content-Type"] = "application/json"

        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as e:
            # Best effort: the real error is the status code, and a body that
            # will not read or will not parse must never mask it.
            try:
                body = e.read().decode("utf-8", "replace")
            except OSError:
                body = ""
            try:
                parsed = json.loads(body) if body else {}
            except ValueError:
                parsed = {}
            err = _classify(int(e.code), parsed if isinstance(parsed, dict) else {}, body)
            err.status = int(e.code)   # so a caller can tell a plain 404 apart
            raise err from e
        except urllib.error.URLError as e:
            err = WoopSocialError(
                "Could not reach WoopSocial. Check your internet connection.",
                detail=str(getattr(e, "reason", e))[:200],
            )
            err.retryable = True
            raise err from e
        except TimeoutError as e:
            err = WoopSocialError("WoopSocial did not respond in time.", detail="timeout")
            err.retryable = True
            raise err from e

        if not raw:
            return {}
        try:
            return json.loads(raw)
        except ValueError as e:
            raise WoopSocialError(
                "WoopSocial sent a reply Clips Kitty could not read.", detail=raw[:200]
            ) from e

    # ---- account -----------------------------------------------------------

    def validate_key(self) -> dict:
        """Prove the key works.

        Their health endpoint needs no auth, so it would pass with any key at
        all. Listing projects is the cheapest call that actually checks it.
        """
        got = self._request("GET", "/projects")
        projects = got if isinstance(got, list) else (got.get("data") or [])
        return {"projects": projects}

    def projects(self) -> list[dict]:
        got = self._request("GET", "/projects")
        return got if isinstance(got, list) else (got.get("data") or [])

    def create_project(self, name: str) -> dict:
        return self._request("POST", "/projects", json_body={"name": name})

    def social_accounts(self, project_id: str = "") -> list[dict]:
        got = self._request(
            "GET", "/social-accounts", params={"projectId": project_id} if project_id else None
        )
        return got if isinstance(got, list) else (got.get("data") or [])

    def connected_platforms(self, project_id: str = "") -> list[str]:
        """Lower-case platform names for the accounts that can publish now."""
        found = set()
        for account in self.social_accounts(project_id):
            name = FROM_PLATFORM.get(str(account.get("platform") or "").upper())
            if name:
                found.add(name)
        return sorted(found)

    def connect_url(self, project_id: str, platform: str) -> str:
        """A browser page for linking one social account to a project."""
        got = self._request(
            "POST",
            "/social-accounts/authorization-url",
            json_body={
                "projectId": project_id,
                "platform": PLATFORMS.get(platform, platform.upper()),
            },
        )
        return str(got.get("url") or got.get("authorizationUrl") or "")

    # ---- publishing --------------------------------------------------------

    def upload_media(self, video: Path, project_id: str) -> str:
        """Put the clip in the media library and return its id.

        Step one of two: a post references media rather than carrying it.
        """
        size = video.stat().st_size
        if size > SINGLE_UPLOAD_MAX_BYTES:
            raise WoopSocialError(
                f"That clip is {size // (1024 * 1024)} MB. WoopSocial takes up to "
                "100 MB in one piece — shorten the clip or lower the quality."
            )
        got = self._request(
            "POST",
            "/media",
            params={"projectId": project_id},
            files=[("file", video)],
            timeout=UPLOAD_TIMEOUT,
        )
        media_id = str(got.get("id") or got.get("mediaId") or "")
        if not media_id:
            raise WoopSocialError("WoopSocial accepted the clip but returned no media id.")
        return media_id

    def create_post(self, body: dict) -> dict:
        return self._request("POST", "/posts", json_body=body, timeout=UPLOAD_TIMEOUT)

    def get_post(self, post_id: str) -> dict:
        return self._request("GET", f"/posts/{_safe_id(post_id)}")

    def delete_post(self, post_id: str) -> None:
        """Take one scheduled post off WoopSocial. They do it only while no
        platform of it has started (409 otherwise). One that isn't there any
        more raises PostGone."""
        self._request("DELETE", f"/posts/{_safe_id(post_id)}")

    def _paged(self, path: str, params: dict, *, key: str, max_pages: int = 50) -> list[dict]:
        """Every item of a cursor-paged list, following nextCursor."""
        out: list[dict] = []
        cursor = ""
        for _ in range(max_pages):
            got = self._request("GET", path, params={**params, "cursor": cursor or None})
            if isinstance(got, list):
                out.extend(i for i in got if isinstance(i, dict))
                return out
            items = got.get(key) or got.get("data") or []
            out.extend(i for i in items if isinstance(i, dict))
            cursor = str(got.get("nextCursor") or "")
            if not cursor:
                return out
        # Ran past the page cap: say so rather than hand back a partial list
        # that a caller could read as complete.
        raise WoopSocialError("WoopSocial's list was longer than Clips Kitty reads in one go.")

    def posts_by_ids(self, project_id: str, post_ids: list[str]) -> list[dict]:
        """One entry per target account for each of these posts (read only).

        Asked in groups of 50, the most the filter is meant to carry."""
        ids = [_safe_id(str(p)) for p in post_ids if p]
        out: list[dict] = []
        for i in range(0, len(ids), 50):
            out += self._paged(
                "/social-account-posts",
                {"projectId": project_id, "postId": ",".join(ids[i:i + 50]), "limit": 100},
                key="socialAccountPosts",
            )
        return out

    def open_posts(self, project_id: str, statuses=("NOT_STARTED", "SENDING", "FAILED"),
                   account_id: str = "") -> list[dict]:
        """Every post entry in these delivery states, all pages (read only)."""
        params = {"projectId": project_id, "deliveryStatus": ",".join(statuses), "limit": 100}
        if account_id:
            params["socialAccountId"] = _safe_id(account_id)
        return self._paged("/social-account-posts", params, key="socialAccountPosts")

    def delete_media(self, media_id: str) -> None:
        """Delete one upload from the media library. Never a clip in the app."""
        self._request("DELETE", f"/media/{_safe_id(media_id)}")

    def social_account_posts(self, account_ids: list[str], *, limit: int = 100) -> list[dict]:
        """The newest posts on some connected accounts, one entry per account."""
        ids = ",".join(_safe_id(str(a)) for a in account_ids if a)
        if not ids:
            return []
        got = self._request(
            "GET", "/social-account-posts", params={"socialAccountId": ids, "limit": limit}
        )
        if isinstance(got, list):
            return got
        return got.get("socialAccountPosts") or got.get("data") or []


def _media_missing(e: Exception) -> bool:
    """WoopSocial says the media a post names isn't there (deleted on the
    site): a 404 MEDIA_NOT_FOUND, or a refused post whose message says so."""
    if isinstance(e, MediaGone):
        return True
    if isinstance(e, StorageFull) or getattr(e, "retryable", False):
        return False
    text = f"{getattr(e, 'message', '')} {getattr(e, 'detail', '')}".lower()
    return "media" in text and any(w in text for w in ("not found", "does not exist", "unknown"))


def _readable_error(raw: str) -> str:
    """A delivery failure as a person should read it.

    Theirs arrive as a chain of wrapped messages ending in the platform's raw
    JSON ("failed to send post to platform: failed to create video: ... API
    returned status 429. Response: {...}"). A posting limit is the failure
    people actually hit, so that one is said plainly; anything else keeps its
    own words, trimmed."""
    text = raw.strip()
    lowered = text.lower()
    # "organization posting restricted: org 1760... has published 5 YOUTUBE
    # posts in the past 24 hours, limit is 5": WoopSocial's own daily allowance.
    allowance = re.search(r"published (\d+) (\w+) posts in the past 24 hours", text)
    if "posting restricted" in lowered and allowance:
        platform = FROM_PLATFORM.get(allowance.group(2).upper(), allowance.group(2).lower())
        shown = {"youtube": "YouTube", "tiktok": "TikTok", "linkedin": "LinkedIn"}.get(
            platform, platform.title()
        )
        return (
            f"WoopSocial allows {allowance.group(1)} {shown} posts a day on "
            "your plan, and they were used. Retry this one tomorrow."
        )
    if "rate_limit" in lowered or "status 429" in lowered:
        return (
            "The platform's posting limit was reached. Post fewer a day, "
            "then retry this one."
        )
    return text[:300]


def _flag(overrides: dict, name: str, default: bool) -> bool:
    """A required boolean, taken from the caller only when actually given.

    `or default` would be wrong: it turns an explicit False back into True for
    every flag whose default is True, which is how a creator asking to disable
    duets would silently get them enabled.
    """
    value = overrides.get(name)
    return default if value is None else bool(value)


def build_post(
    *,
    media_id: str,
    text: str,
    accounts: list[dict],
    title: str = "",
    scheduled_for: str = "",
    overrides: dict[str, dict] | None = None,
) -> dict:
    """The create-post body: one parent, one child per destination.

    Per-platform fields live on the child rather than in a flat namespace, so
    a YouTube title and an Instagram caption genuinely cannot collide — they
    are properties of different objects.
    """
    children: list[dict] = []
    for account in accounts:
        name = FROM_PLATFORM.get(str(account.get("platform") or "").upper())
        if not name:
            continue
        child: dict = {
            "platform": account["platform"],
            "socialAccountId": account["id"],
        }
        mine = (overrides or {}).get(name) or {}
        # Each platform has its own required fields, and a child missing one
        # is rejected outright: TikTok answers with a decode error naming all
        # seven it wanted. This used to special-case YouTube only, so every
        # other destination failed the moment it was actually tried.
        if name == "youtube":
            # A video with no title is rejected rather than defaulted.
            child["title"] = (mine.get("title") or title or "")[:100]
            child["privacy"] = mine.get("privacy") or "public"
        elif name == "tiktok":
            child["postType"] = mine.get("postType") or "VIDEO"
            child["privacyLevel"] = mine.get("privacyLevel") or "PUBLIC_TO_EVERYONE"
            # TikTok's own defaults. Quietly turning off a creator's duets or
            # comments would be a worse failure than a rejected request.
            child["allowComment"] = _flag(mine, "allowComment", True)
            child["allowDuet"] = _flag(mine, "allowDuet", True)
            child["allowStitch"] = _flag(mine, "allowStitch", True)
            # Disclosures, not preferences. These declare a paid partnership
            # and promotion of your own brand, so the app must not assert
            # either on a creator's behalf: false is both the safe default and
            # the true one for an ordinary clip. Anyone doing branded content
            # sets them through overrides.
            child["isYourBrand"] = _flag(mine, "isYourBrand", False)
            child["isBrandedContent"] = _flag(mine, "isBrandedContent", False)
            # Applies to photo posts; required but unused for video, per their
            # own field notes.
            child["autoAddMusic"] = _flag(mine, "autoAddMusic", False)
        elif name in ("instagram", "facebook"):
            # Vertical clips, so a Reel on both rather than a feed post.
            child["postType"] = mine.get("postType") or "REEL"
        elif name == "pinterest":
            # A board id exists only in the creator's own account, so there is
            # nothing sensible to default. Sending the child anyway earns a
            # decode error; leaving it out reports honestly instead.
            board = mine.get("pinterestBoardId") or ""
            if not board:
                continue
            child["pinterestBoardId"] = board
        elif mine.get("title"):
            child["title"] = mine["title"]
        children.append(child)

    return {
        "content": [{"text": text, "media": [{"type": "MEDIA_LIBRARY", "mediaId": media_id}]}],
        "schedule": (
            {"type": "SCHEDULE_FOR_LATER", "scheduledFor": scheduled_for}
            if scheduled_for
            else {"type": "PUBLISH_NOW"}
        ),
        "socialAccounts": children,
    }


def split_label(published: list[str], failed: list[str], total: int) -> str:
    """Where a post to several accounts of one platform went: which account has
    it and which doesn't when it split, else just how many accounts."""
    if published and failed and all(published) and all(failed):
        def names(group):
            return ", ".join("@" + n.lstrip("@") for n in group)

        return f"Posted on {names(published)}, failed on {names(failed)}"
    return f"{total} accounts"


def parse_post(payload: dict, labels: dict[str, str] | None = None) -> FanOutResult:
    """Normalise a post response into the same per-platform shape as Upload-Post.

    `labels` ({account id: name}) names the accounts, when they are known.

    Both providers report through `FanOutResult`, so everything above this —
    the database rows, the UI, the status polling — stays provider-agnostic.
    """
    result = FanOutResult(request_id=str(payload.get("id") or payload.get("postId") or ""))
    children = (
        payload.get("socialAccountPosts")
        or payload.get("socialAccounts")
        or payload.get("children")
        or []
    )
    for child in children if isinstance(children, list) else []:
        if not isinstance(child, dict):
            continue
        name = FROM_PLATFORM.get(str(child.get("platform") or "").upper())
        if not name:
            continue
        # Their field is deliveryStatus: NOT_STARTED, SENDING, PUBLISHED or
        # FAILED. This read "status", which they never send, so every post sat
        # at "processing" for good, including TikTok posts that had failed on a
        # rate limit and YouTube ones that had gone out. "status" stays as a
        # fallback only.
        status = str(child.get("deliveryStatus") or child.get("status") or "").upper()
        if status in ("PUBLISHED", "SUCCESS", "COMPLETED"):
            state = "published"
        elif status in ("FAILED", "ERROR"):
            state = "failed"
        elif status in ("NOT_STARTED", "SCHEDULED", "PENDING", "DRAFT", "QUEUED"):
            state = "queued"
        else:
            state = "processing"
        error = (
            child.get("errorMessage") or child.get("error") or child.get("failureReason") or ""
        )
        result.outcomes.append(
            PlatformOutcome(
                platform=name,
                state=state,
                post_id=str(child.get("externalPostId") or child.get("id") or ""),
                post_url=str(
                    child.get("externalPostUrl") or child.get("permalink") or child.get("url") or ""
                ),
                error=_readable_error(str(error)) if state == "failed" else "",
                account_id=str(child.get("socialAccountId") or ""),
                account_label=(labels or {}).get(str(child.get("socialAccountId") or ""), ""),
                child_id=str(child.get("socialAccountPostId") or ""),
            )
        )
    result.outcomes = combine_outcomes(result.outcomes)
    return result


def combined_state(states) -> str:
    """One state for several children of one platform: failed if any failed,
    else still going if any is not done, else published."""
    states = list(states)
    if any(s == "failed" for s in states):
        return "failed"
    if any(s in ("queued", "processing") for s in states):
        return "processing" if any(s == "processing" for s in states) else "queued"
    return "published" if states else "queued"


def combine_outcomes(outcomes: list[PlatformOutcome]) -> list[PlatformOutcome]:
    """One outcome per platform.

    A post sent to every account of a platform (two YouTube channels, say) has
    a child per account, and the app keeps one row per clip and platform.
    Before, the last child silently won, so a failure on one channel could be
    hidden by the other's success. Now: failed if any failed, the first
    published link, and "2 accounts" as where it went."""
    by_platform: dict[str, list[PlatformOutcome]] = {}
    for o in outcomes:
        by_platform.setdefault(o.platform, []).append(o)
    out: list[PlatformOutcome] = []
    for platform, group in by_platform.items():
        if len(group) == 1:
            out.append(group[0])
            continue
        state = combined_state(o.state for o in group)
        published = [o for o in group if o.state == "published"]
        failed = [o for o in group if o.state == "failed"]
        first = published[0] if published else group[0]
        out.append(PlatformOutcome(
            platform=platform,
            state=state,
            post_id=first.post_id,
            post_url=first.post_url,
            error=failed[0].error if failed else "",
            account_id=",".join(o.account_id for o in group if o.account_id),
            account_label=split_label([o.account_label for o in published],
                                      [o.account_label for o in failed], len(group)),
            child_id=",".join(o.child_id for o in group if o.child_id),
        ))
    out.sort(key=lambda o: o.platform)
    return out


def pick_accounts(accounts: list[dict], chosen) -> list[dict]:
    """Keep only the chosen accounts of each platform that has a choice.

    `chosen` maps a platform to an account id or name, or a list of them, in
    any form publish/targets.py reads. A platform left out, or given "" /
    "all", keeps every account of it. One that can't be understood or isn't
    connected is refused: falling back to all of them would post to a channel
    the person did not pick."""
    choice = targets.read_accounts(chosen)
    rows = account_rows(accounts)
    platforms = list(dict.fromkeys([r["platform"] for r in rows if r["platform"]] + [p for p in choice if p]))
    picked = targets.match_accounts(choice, rows, platforms)
    keep = {r["id"] for p, group in picked.items() for r in group}
    by_id = {r["id"]: r["platform"] for r in rows}
    return [a for a in accounts
            if by_id.get(str(a.get("id") or ""), "") not in picked or str(a.get("id") or "") in keep]


def account_rows(accounts: list[dict]) -> list[dict]:
    """WoopSocial's accounts with the app's platform keys, for publish/targets.py."""
    return [
        {"id": str(a.get("id") or ""), "username": str(a.get("username") or ""),
         "platform": FROM_PLATFORM.get(str(a.get("platform") or "").upper(), "")}
        for a in accounts
    ]


class WoopSocialPublisher:
    """Publishes one clip to several platforms through WoopSocial.

    `smaller_copy` (Settings → WoopSocial, off by default): a clip over the
    100 MB WoopSocial takes in one piece is sent as a copy under about 95 MB,
    made with video/export_presets.py at the clip's own size if that still
    looks right and at 720p if not, then deleted. The copy's video stops at
    100 kbps, so a clip over about 55 minutes comes out over 95 MB, and from
    about 61 minutes over 100 MiB, refused like any clip over it. Off, a clip is uploaded
    exactly as it always was, and one over 100 MB is refused as before.
    """

    name = "woopsocial"

    def __init__(self, client: WoopSocialClient, project_id: str, *, smaller_copy: bool = False):
        self.client = client
        self.project_id = project_id
        self.smaller_copy = smaller_copy
        # Called with the bytes wanted when WoopSocial answers that its storage
        # is full; returns how many of the app's own copies of already-posted
        # clips it freed (server/woopsocial_space.py). Unset, a full library is
        # reported as it always was.
        self.on_storage_full: Callable[[int], int] | None = None
        # How many copies the last start() had freed, for the message shown
        # when even that was not enough.
        self.freed = 0
        self._uploaded_bytes = 0
        # Called with (media_id, bytes) the moment an upload lands, before any
        # post exists, so the caller can keep it in its ledger. None: nothing.
        self.on_uploaded: Callable[[str, int], None] | None = None
        # An earlier upload of this same clip that no post took, to use
        # instead of uploading again. Used by the next start() only; if
        # WoopSocial no longer has it, the clip is uploaded afresh.
        self.reuse_media = ""

    def start(
        self,
        video: Path,
        *,
        platforms: list[str],
        title: str,
        text: str,
        scheduled_for: str = "",
        overrides: dict[str, dict] | None = None,
        on_media: Callable[[str], None] | None = None,
        accounts: dict | None = None,
    ) -> FanOutResult:
        """Upload the clip and create one post for it.

        `accounts` ({platform: account id, or a list of ids}) narrows a
        platform to the accounts chosen in "Post to". A platform with no
        choice goes to every connected account of it, as before. A chosen id
        that is not connected is refused, never widened to all accounts."""
        self.freed = 0
        if not self.project_id:
            raise NotConnected(
                "No WoopSocial project is set up yet. Open Manage Social Accounts "
                "in Settings."
            )
        wanted = {p for p in platforms if p in PLATFORMS}
        if not wanted:
            raise WoopSocialError("Pick at least one platform WoopSocial can post to.")

        chosen = {k: v for k, v in targets.read_accounts(accounts).items() if not k or k in wanted}
        accounts = [
            a
            for a in self.client.social_accounts(self.project_id)
            if FROM_PLATFORM.get(str(a.get("platform") or "").upper()) in wanted
        ]
        if chosen:
            accounts = pick_accounts(accounts, chosen)
        if not accounts:
            raise NotConnected(
                "None of those platforms are connected to WoopSocial yet. "
                "Open Manage Social Accounts to connect them."
            )
        labels = {str(a.get("id") or ""): str(a.get("username") or "") for a in accounts}

        size = video.stat().st_size
        reused, self.reuse_media = str(self.reuse_media or ""), ""

        def fresh_upload() -> str:
            try:
                got_id = self._upload(video)
            except StorageFull:
                if not self._make_room(size):
                    raise
                got_id = self._upload(video)   # a second "full" is raised as it is
            if self.on_uploaded is not None:
                self.on_uploaded(got_id, self._uploaded_bytes)
            return got_id

        def create(got_id: str) -> dict:
            if on_media is not None:
                # Before the post exists, so a caller can find it again by its
                # media if nothing after this line gets the chance to run.
                on_media(got_id)
            body = build_post(
                media_id=got_id,
                text=text,
                accounts=accounts,
                title=title,
                scheduled_for=scheduled_for,
                overrides=overrides,
            )
            try:
                return self.client.create_post(body)
            except StorageFull:
                # Making room never frees an upload no post has taken yet (it
                # has no post in the ledger), so the same media id is used again.
                if not self._make_room(size):
                    raise
                return self.client.create_post(body)

        if reused:
            media_id = reused
            self._uploaded_bytes = 0
            try:
                got = create(media_id)
            except PublishError as e:
                if not _media_missing(e):
                    raise
                # That upload is no longer on WoopSocial: upload afresh.
                media_id = fresh_upload()
                got = create(media_id)
        else:
            media_id = fresh_upload()
            got = create(media_id)
        result = parse_post(got)
        result.media_id = media_id
        result.media_bytes = self._uploaded_bytes
        for outcome in result.outcomes:
            if outcome.account_id and not outcome.account_label:
                outcome.account_label = labels.get(outcome.account_id, "")
        if not result.outcomes:
            linked: dict[str, list[dict]] = {}
            for a in accounts:
                linked.setdefault(FROM_PLATFORM[str(a["platform"]).upper()], []).append(a)
            result.outcomes = [
                PlatformOutcome(
                    platform=p,
                    account_id=",".join(str(a.get("id") or "") for a in group),
                    account_label=(str(group[0].get("username") or "") if len(group) == 1
                                   else f"{len(group)} accounts"),
                )
                for p, group in sorted(linked.items())
            ]
        # A platform the user asked for with no connected account is skipped,
        # not failed — the same distinction Upload-Post makes.
        for missing in sorted(wanted - {o.platform for o in result.outcomes}):
            result.outcomes.append(
                PlatformOutcome(
                    platform=missing,
                    state="skipped",
                    error="Not connected to WoopSocial yet.",
                )
            )
        result.outcomes.sort(key=lambda o: o.platform)
        return result

    def _make_room(self, need_bytes: int) -> bool:
        """Ask the caller to free space; True when anything was freed."""
        if self.on_storage_full is None:
            return False
        try:
            freed = int(self.on_storage_full(int(need_bytes)) or 0)
        except PublishError:
            freed = 0
        self.freed += freed
        return freed > 0

    def _upload(self, video: Path) -> str:
        """Upload the clip, or with smaller_copy on, a copy under the limit
        of one that is over it. The copy is made in a temporary folder and
        deleted once it is uploaded, or once the upload failed."""
        if not self.smaller_copy or video.stat().st_size <= SINGLE_UPLOAD_MAX_BYTES:
            self._uploaded_bytes = video.stat().st_size
            return self.client.upload_media(video, self.project_id)
        from video import export_presets

        size_mb = video.stat().st_size // (1024 * 1024)
        with tempfile.TemporaryDirectory(prefix="clips-kitty-upload-", ignore_cleanup_errors=True) as folder:
            copy = Path(folder) / video.name   # the name WoopSocial shows, as the clip's own upload had
            try:
                export_presets.smaller_copy(video, copy, SMALLER_COPY_BYTES, workdir=Path(folder) / "work")
            except (export_presets.ExportError, export_presets.PresetError, OSError) as e:
                raise WoopSocialError(
                    f"That clip is {size_mb} MB, over the 100 MB WoopSocial takes, and a smaller "
                    f"copy couldn't be made: {e}"
                ) from e
            self._uploaded_bytes = copy.stat().st_size
            return self.client.upload_media(copy, self.project_id)

    def check(self, post_id: str) -> FanOutResult:
        # A post deleted on WoopSocial raises PostGone (404 POST_NOT_FOUND).
        payload = self.client.get_post(post_id)
        result = parse_post(payload)
        if any(o.state == "failed" and o.post_url for o in result.outcomes):
            # Two accounts, one posted and one failed: say which is which.
            try:
                accounts = self.client.social_accounts(self.project_id)
            except PublishError:
                accounts = []
            result = parse_post(payload, {str(a.get("id") or ""): str(a.get("username") or "")
                                          for a in accounts})
        if not result.request_id:
            result.request_id = post_id
        return result

    def find_by_media(self, media_id: str, platforms: list[str],
                      skip=()) -> FanOutResult | None:
        """The post that carries this uploaded clip, if one was ever created.

        Answers the one question a crash between creating a post and recording
        it leaves open. WoopSocial takes no reference of ours, but every post
        names its media. One upload can be shared by the posts of one clip on
        different platforms, so only these platforms' accounts are read, and
        posts already known (`skip`, post ids) are passed over."""
        skip = {str(s) for s in skip if s}
        wanted = {PLATFORMS[p] for p in platforms if p in PLATFORMS}
        accounts = [
            str(a.get("id") or "")
            for a in self.client.social_accounts(self.project_id)
            if str(a.get("platform") or "").upper() in wanted
        ]
        for entry in self.client.social_account_posts(accounts):
            for item in entry.get("content") or []:
                for media in (item or {}).get("media") or []:
                    if (str((media or {}).get("mediaId") or "") == media_id and entry.get("postId")
                            and str(entry["postId"]) not in skip):
                        return self.check(str(entry["postId"]))
        return None
