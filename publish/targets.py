"""Which channel a post goes to, as people, apps and AI models write it.

One rule on every way to publish: a channel somebody chose never turns into
"every channel". A choice is read here (read_accounts, read_platforms,
read_profile) and matched to the connected accounts here (match_accounts).
What can't be understood, or isn't connected, is refused with a sentence that
says what to send instead; it is never left out and then posted everywhere.

A choice is kept as {platform: [names or ids]}. Names given without a
platform sit under "" until the connected accounts say whose they are.
"""

from __future__ import annotations

import json
import re

from publish.errors import NotConnected, PublishError

_LABELS = {
    "youtube": "YouTube", "tiktok": "TikTok", "instagram": "Instagram", "facebook": "Facebook",
    "x": "X", "threads": "Threads", "linkedin": "LinkedIn", "pinterest": "Pinterest",
    "bluesky": "Bluesky", "reddit": "Reddit", "google_business": "Google Business",
}
_ALSO = {"twitter": "x", "x.com": "x", "yt": "youtube", "youtubeshorts": "youtube",
         "ig": "instagram", "fb": "facebook"}
_KEYS = {re.sub(r"[\s_-]", "", k): k for k in _LABELS} | _ALSO

# A record about one account: {"platform": "youtube", "username": "channel2"}.
_ID_FIELDS = ("id", "account_id", "username", "handle", "account", "accounts", "channel", "name", "profile")
_PLATFORM_FIELDS = ("platform", "network")

#: An argument that names a channel, whatever the caller called it.
_CHOICE_ARG = re.compile(r"account|channel|profile|handle|username|post_to", re.IGNORECASE)

HOW = 'Send accounts as {"youtube": "channel name"}.'


class AccountChoiceError(NotConnected):
    """The channel that was asked for can't be used. Nothing was posted."""


def platform_label(platform: str) -> str:
    return _LABELS.get(platform, platform.title())


def platform_key(text) -> str:
    """"YouTube", " TIKTOK " or "Twitter" as the app's own key, '' if unknown."""
    if not isinstance(text, str):
        return ""
    return _KEYS.get(re.sub(r"[\s_-]", "", text).lower(), "")


def _short(value) -> str:
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False, default=str)
    return text if len(text) <= 60 else text[:60] + "..."


def _unclear(value) -> AccountChoiceError:
    return AccountChoiceError(f"The account {_short(value)} could not be understood, so nothing was posted. {HOW}")


def read_platforms(value, *, supported=None, service: str = "") -> list[str]:
    """Platforms from a list, one name or "YouTube, TikTok", any letter case."""
    if isinstance(value, str):
        text = value.strip()
        if text[:1] in ("[", "{"):
            try:
                value = json.loads(text)
            except ValueError:
                value = [text]
        else:
            value = [p for p in re.split(r"[,;&\n]", text) if p.strip()]
    if value is None:
        return []
    if not isinstance(value, (list, tuple)):
        raise AccountChoiceError(f'The platforms {_short(value)} could not be understood. '
                                 f'Send platforms as ["youtube", "tiktok"], and a channel in accounts.')
    out: list[str] = []
    for item in value:
        if item in (None, ""):
            continue
        key = platform_key(item)
        if not key:
            raise AccountChoiceError(f'"{_short(item)}" is not a platform. Send platforms as '
                                     f'["youtube", "tiktok"], and a channel in accounts.')
        if supported is not None and key not in supported:
            raise AccountChoiceError(f"{service or 'This service'} can't post to {platform_label(key)}.")
        if key not in out:
            out.append(key)
    return out


def read_accounts(value, *, keep_all: bool = False) -> dict[str, list[str]]:
    """The channels that were chosen, {} when none were.

    Takes a name, "@name", a list of them, {"youtube": name or list}, the same
    as JSON text, "youtube: name", "YouTube (@name)" and a record such as
    {"platform": "youtube", "username": "name"}. "all" is no choice; `keep_all`
    keeps it, to tell every account said out loud from nothing said."""
    found: dict[str, list[str]] = {}

    def add(platform: str, name: str) -> None:
        names = found.setdefault(platform, [])
        if name not in names:
            names.append(name)

    def walk(item, platform: str) -> None:
        if item is None:
            return
        if isinstance(item, bool):
            raise _unclear(value)
        if isinstance(item, int):
            add(platform, str(item))
        elif isinstance(item, str):
            walk_text(item.strip(), platform)
        elif isinstance(item, (list, tuple)):
            for one in item:
                walk(one, platform)
        elif isinstance(item, dict):
            walk_dict(item, platform)
        else:
            raise _unclear(value)

    def walk_text(text: str, platform: str) -> None:
        if not text:
            return
        if text[0] in "{[":
            try:
                parsed = json.loads(text)
            except ValueError:
                raise _unclear(value) from None
            walk(parsed, platform)
            return
        if not platform:
            parts = [p.strip() for p in re.split(r"[,;\n]", text) if p.strip()]
            if len(parts) > 1 and any(_with_platform(p) for p in parts):
                for part in parts:
                    walk_text(part, "")
                return
            pair = _with_platform(text)
            if pair:
                walk_text(pair[1], pair[0])
                return
        add(platform, "all" if text.lower() in ("all", "*") else text)

    def walk_dict(item: dict, platform: str) -> None:
        fields = {str(k).strip().lower(): v for k, v in item.items()}
        keyed = [k for k in item if platform_key(k)]
        if not keyed and any(f in fields for f in _ID_FIELDS + _PLATFORM_FIELDS):
            named = next((fields[f] for f in _PLATFORM_FIELDS if fields.get(f)), None)
            where = platform_key(named) if named is not None else platform
            who = next((fields[f] for f in _ID_FIELDS if fields.get(f)), None)
            if (named is not None and not where) or who is None or (platform and where != platform):
                raise _unclear(value)
            walk(who, where)
            return
        for key, names in item.items():
            where = platform_key(key)
            if not platform and not where and platform_key(names):
                walk(key, platform_key(names))   # {"name": "youtube"}, the wrong way round
                continue
            if platform or (not where and key != ""):
                raise _unclear(value)
            walk(names, where)

    walk(value, "")
    out: dict[str, list[str]] = {}
    for platform, names in found.items():
        if names == ["all"] and not keep_all:
            continue   # every account, said out loud
        if "all" in names and len(names) > 1:
            raise _unclear(value)
        out[platform] = names
    return out


def _with_platform(text: str) -> tuple[str, str] | None:
    """("youtube", "name") from "youtube: name", "YouTube (@name)" or "name (YouTube)"."""
    got = re.match(r"^([^:=]+?)\s*[:=]\s*(.+)$", text)
    if got and platform_key(got.group(1)):
        return platform_key(got.group(1)), got.group(2)
    got = re.match(r"^(.+?)\s*\((.+)\)$", text)
    if got:
        for where, who in (got.groups(), got.groups()[::-1]):
            if platform_key(where):
                return platform_key(where), who
    return None


def names_a_channel(key) -> bool:
    """Whether an argument's name says it carries a channel (choice_from_args)."""
    return bool(_CHOICE_ARG.search(str(key))) and not str(key).startswith("watermark")


def choice_from_args(args: dict) -> object:
    """The channel in a tool call, whatever the model called the argument, so
    "channel": "name" is never an unknown argument that is left out."""
    given = {k: v for k, v in (args or {}).items() if _CHOICE_ARG.search(str(k))
             and not str(k).startswith("watermark") and v not in (None, "", [], {})}
    if not given:
        return None
    if len(given) > 1 and len({json.dumps(read_accounts(v), sort_keys=True) for v in given.values()}) > 1:
        raise AccountChoiceError(f"The channel was given in more than one way ({', '.join(given)}). {HOW}")
    return next(iter(given.values()))


def settle_platforms(platforms: list[str], choice: dict, *, default: str = "youtube") -> list[str]:
    """The platforms of a send, checked against its choice: a channel chosen
    on a platform the posts don't go to is a mistake, not something to skip."""
    chosen = [p for p in choice if p]
    if not platforms:
        return chosen or ([default] if default else [])
    for p in chosen:
        if p not in platforms:
            raise AccountChoiceError(f"An account was chosen for {platform_label(p)}, but these posts don't go "
                                     f"there. Add {p} to platforms, or leave that account out.")
    return platforms


def keep_choice(choice: dict, platforms: list[str]) -> dict[str, str | list[str]]:
    """The choice as it was asked for, for a plan made while the connected
    accounts can't be read. It is matched when the posts are sent."""
    out = {p: _plain(names) for p, names in choice.items() if p}
    if choice.get(""):
        if len(platforms) != 1 or out:
            raise AccountChoiceError(f"Say which platform each channel is on. {HOW}")
        out[platforms[0]] = _plain(choice[""])
    return out


def _plain(names: list[str]) -> str | list[str]:
    return names[0] if len(names) == 1 else list(names)


def named(names) -> str:
    """One or more account names for a line of text: "a" or "a, @b"."""
    names = [names] if isinstance(names, str) else list(names)
    return ", @".join(str(n).lstrip("@") for n in names)


def _find(name: str, group: list[dict]) -> dict | None:
    """The account an id or a username means; one that fits two is refused."""
    by_id = [a for a in group if str(a.get("id") or "") == name]
    if by_id:
        return by_id[0]
    plain = name.lstrip("@").strip()
    users = [(str(a.get("username") or "").lstrip("@").strip(), a) for a in group]
    for hits in ([a for u, a in users if u and u == plain],
                 [a for u, a in users if u and u.casefold() == plain.casefold()]):
        if len(hits) > 1:
            raise AccountChoiceError(f"Two connected accounts are called {_short(plain)}, so nothing was posted. "
                                     "Choose one in the Publish window.")
        if hits:
            return hits[0]
    return None


def _find_all(name: str, group: list[dict]) -> list[dict]:
    """The accounts in one piece of text: a name, or "name, other name"."""
    hit = _find(name, group)
    if hit is not None:
        return [hit]
    parts = [p.strip() for p in re.split(r",|;|\band\b|&", name) if p.strip()]
    hits = [_find(p, group) for p in parts] if len(parts) > 1 else []
    return [h for h in hits if h is not None] if hits and all(h is not None for h in hits) else []


def _missing(platform: str, group: list[dict]) -> AccountChoiceError:
    names = [str(a.get("username") or a.get("id") or "") for a in group]
    there = f" Connected now: @{named(names[:8])}." if names else ""
    return AccountChoiceError(
        f"The {platform_label(platform) + ' ' if platform else ''}account that was chosen isn't connected to "
        f"WoopSocial, so nothing was posted.{there} Choose one that is connected, or connect it in Settings.")


def match_accounts(choice: dict, rows: list[dict], platforms: list[str]) -> dict[str, list[dict]]:
    """{platform: the connected accounts that were chosen}. `rows` carry the
    app's platform key, an id and a username. A platform with no choice is
    left out: it goes to every account of it."""
    groups = {p: [a for a in rows if a.get("platform") == p] for p in platforms}
    out: dict[str, list[dict]] = {}

    def add(platform: str, hits: list[dict]) -> None:
        mine = out.setdefault(platform, [])
        mine += [h for h in hits if h not in mine]

    for platform, names in choice.items():
        if not platform or platform not in groups:
            continue
        for name in names:
            hits = _find_all(name, groups[platform])
            if not hits:
                raise _missing(platform, groups[platform])
            add(platform, hits)
    for name in choice.get("") or []:
        found = False
        for platform, group in groups.items():
            hits = _find_all(name, group)
            if hits:
                found = True
                add(platform, hits)
        if not found:
            # Text with several names that are on different platforms.
            parts = [p.strip() for p in re.split(r",|;|\band\b|&", name) if p.strip()]
            if len(parts) < 2:
                raise _missing(platforms[0] if len(platforms) == 1 else "", [a for g in groups.values() for a in g])
            for platform, hits in match_accounts({"": parts}, rows, platforms).items():
                add(platform, hits)
    if choice.get(""):
        for platform, group in groups.items():
            if platform not in out and len(group) > 1:
                raise AccountChoiceError(f"More than one {platform_label(platform)} account is connected, and none "
                                         f"of them was chosen. Say which one for each platform. {HOW}")
    return out


def said_all(choice: dict, platform: str) -> bool:
    """Whether a choice read with `keep_all` asks for every account there."""
    return choice.get(platform, choice.get("")) == ["all"]


def without_all(choice: dict) -> dict[str, list[str]]:
    return {p: names for p, names in choice.items() if names != ["all"]}


def left_open(choice: dict, rows: list[dict], platforms: list[str], picked) -> dict[str, list[dict]]:
    """The platforms with several connected accounts where the choice (read
    with `keep_all`) says neither which one nor all of them."""
    groups = {p: [a for a in rows if a.get("platform") == p] for p in platforms}
    return {p: g for p, g in groups.items() if len(g) > 1 and p not in picked and not said_all(choice, p)}


def ask_which(groups: dict[str, list[dict]], *, card: bool = False) -> AccountChoiceError:
    """The refusal for an app or a model that left the channel out; on AI
    Chat's `card`, for the person, whose boxes then show the channels."""
    if card:
        return AccountChoiceError(f"More than one {' and '.join(map(platform_label, groups))} channel is connected, "
                                  "so nothing was posted. Tick the ones you want.")
    where = "; ".join(f"{platform_label(p)}: @{named([a['username'] or a['id'] for a in g])}"
                      for p, g in groups.items())
    one, every = (json.dumps(dict.fromkeys(groups, word)) for word in ("channel name", "all"))
    return AccountChoiceError(
        f"Several channels are connected and none was chosen, so nothing was posted. Connected now: {where}. "
        f"Send accounts as {one}, with commas between several names, or {every} for every one of them. "
        "If the person didn't say which, ask them.")


def boxes(choice: dict, rows: list[dict], platforms: list[str]) -> tuple[dict, dict, list[str]]:
    """The channels AI Chat's plan card shows, from the model's own call (read
    with `keep_all`): ({platform: [{id, name, ticked}]} for each platform with
    several connected, {platform: id} chosen where only one is, and a line for
    each name that isn't connected).

    Nothing is ticked where the call named no channel, or one that isn't
    connected: the person ticks it. A platform with one channel goes to it
    (its id is in the second dict, also when the call named none), and one
    whose single channel isn't the one named gets a box, not ticked. A name
    on a platform with nothing connected is refused as ever."""
    groups = {p: [a for a in rows if a.get("platform") == p] for p in platforms}
    several = [p for p in platforms if len(groups[p]) > 1]
    boxed = list(several)
    found: dict[str, list[dict]] = {p: list(groups[p]) for p in platforms if said_all(choice, p)}
    unclear: set[str] = set()
    unknown: list[tuple[str, str]] = []

    def hits(name: str, platform: str) -> list[dict]:
        try:
            return _find_all(name, groups[platform])
        except AccountChoiceError:
            return []   # two accounts of that name: the person ticks one

    for platform, names in without_all(choice).items():
        if not platform:
            continue
        for name in names:
            got = hits(name, platform)
            if got:
                found.setdefault(platform, []).extend(got)
            elif not groups[platform]:
                raise _missing(platform, groups[platform])
            else:
                if platform not in boxed:
                    boxed.append(platform)
                unclear.add(platform)
                unknown.append((platform, name))
    for text in without_all(choice).get("") or []:
        parts = [p.strip() for p in re.split(r",|;|\band\b|&", text) if p.strip()]
        for name in [text] if len(parts) < 2 or any(hits(text, p) for p in platforms) else parts:
            got = {p: h for p in platforms if (h := hits(name, p))}
            for platform, some in got.items():
                found.setdefault(platform, []).extend(some)
            if not got:
                open_ = several or [p for p in platforms if groups[p]]
                if not open_:
                    raise _missing(platforms[0] if len(platforms) == 1 else "",
                                   [a for g in groups.values() for a in g])
                boxed.extend(p for p in open_ if p not in boxed)
                unclear.update(open_)
                unknown.append((open_[0] if len(open_) == 1 else "", name))
    out = {p: [{"id": a["id"], "name": a["username"] or a["id"],
                "ticked": p not in unclear and a in found.get(p, [])} for a in groups[p]]
           for p in platforms if p in boxed}
    single = {p: groups[p][0]["id"] for p in platforms if p not in boxed and len(groups[p]) == 1}
    notes = [f"No connected {platform_label(p) + ' ' if p else ''}channel is called {_short(n.lstrip('@'))}."
             for p, n in unknown]
    return out, single, notes


def read_profile(value) -> str:
    """One Upload-Post profile from a name, "@name", a list of one or a record."""
    names = [n for group in read_accounts(value).values() for n in group]
    if len(names) > 1:
        raise AccountChoiceError("Upload-Post posts from one profile at a time, so nothing was posted. "
                                 'Send profile as "profile name".')
    if not names and value not in (None, "", [], {}):
        raise AccountChoiceError(f"The profile {_short(value)} could not be understood, so nothing was posted. "
                                 'Send profile as "profile name".')
    return names[0] if names else ""


def unread(error: PublishError, service: str) -> PublishError:
    """`error`, saying that the choice couldn't be checked and nothing went out.
    The same class, so a busy service is still tried again where that is done."""
    error.message = (f"{error.message.rstrip()} The connected accounts could not be checked on {service}, "
                     "so nothing was posted. Try again in a moment.")
    error.args = (error.message,)
    return error
