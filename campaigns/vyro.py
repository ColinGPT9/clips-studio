"""Vyro (vyro.com) for Clipto Mining: its public list, and what a campaign's
brief says. Everything of the engine's that depends on Vyro's pages is here;
ui/src/main/vyro.ts is the browser's half. When Vyro changes its pages, these
two files are the only ones to change.

The list is public. A brief is only there for somebody who is signed in, so
the background browser reads it. Nobody has seen those pages yet: what is
here follows Vyro's own help pages.
"""

from __future__ import annotations

import re
import urllib.parse
from collections.abc import Iterable

from campaigns import sites
from campaigns.sites import Campaign, Listed

ID = r"[a-z0-9][a-z0-9-]*-[A-Za-z0-9_-]{8}"
#: Vyro takes these. Facebook isn't supported, and on X it wants X's own paid
#: label on every post, which the publisher can't set.
PLACES = ("youtube", "tiktok", "instagram")
#: Without it Vyro doesn't take a post.
HASHTAG = "VyroPartner"

_LABELS = frozenset({"platforms", "video length", "hashtags", "caption", "audio", "disclosure"})
CONTENT = "content to use"
_ROW = re.compile(rf"^\[(?P<top>[^\n]*?)\d+[a-z]+ ago(?P<flags>[^\n]*)\n+(?P<title>[^\n]+)\n(?P<rest>.*?)"
                  rf"\]\(https?://[^\s/()]+/campaigns/(?P<id>{ID})\)", re.M | re.S)
_SHORT = {"yt": "youtube", "youtube": "youtube", "shorts": "youtube", "tt": "tiktok", "tiktok": "tiktok",
          "ig": "instagram", "instagram": "instagram", "reels": "instagram"}


def address(id: str) -> str:
    return f"{sites.home(sites.VYRO)}/campaigns/{id}"


def id_in(url: urllib.parse.SplitResult) -> str:
    """The id in a campaign's address, as a person may paste it, or ''. Upper
    and lower case count."""
    host = url.netloc.lower().removeprefix("www.")
    if host == urllib.parse.urlsplit(sites.home(sites.VYRO)).netloc:
        found = re.fullmatch(rf"/campaigns/({ID})(?:\.md)?/?", url.path)
        return found.group(1) if found else ""
    if host == "app.vyro.com" and url.path.rstrip("/") == "/campaigns":
        given = urllib.parse.parse_qs(url.query).get("c", [""])[0]
        return given if re.fullmatch(ID, given) else ""
    return ""


# ---- the public list ----------------------------------------------------------------


def board(text: str) -> list[Listed]:
    """Every campaign on the board. ValueError when it isn't the board any
    more, so nobody takes a changed page for an empty one."""
    part = text.partition("## Available campaigns")
    rows = list(_ROW.finditer(part[2]))
    if not part[1] or len(rows) != len(re.findall(r"\]\([^\s()]*/campaigns/[^\s()]+\)", part[2])):
        raise ValueError("the board changed")
    out = []
    for row in rows:
        title = sites._plain(row["title"])
        pay = re.findall(r"\$([\d,]+(?:\.\d+)?)", row["rest"].rpartition("Per 1M")[0])
        out.append(Listed(sites.VYRO, address(row["id"]), name=title, facts={
            "open": "locked for new posts" not in row["flags"].lower(), "platforms": in_title(title), "pool": False,
            # Dollars for a million views, as cents for a thousand.
            "rate": round(float(pay[-1].replace(",", "")) / 10) if pay else 0}))
    return out


def text_page(address: str, text: str) -> Listed:
    """A campaign's small public page: the only place its brand stands alone."""
    title = re.search(r"^# (.+)$", text, re.M)
    brand = re.search(r"^(?!# |\[Back)([^\n]+)\n+\d+[a-z]+ ago", text, re.M)
    if not title or not brand:
        raise ValueError("not a campaign's text page")
    return Listed(sites.VYRO, address, name=sites._plain(title.group(1)), brand=sites._plain(brand.group(1)))


def in_title(title: str) -> list[str]:
    """The platforms a title names in brackets: "(YT only)", "(IG & TT)"."""
    said = [w for part in re.findall(r"\(([^()]*)\)", title) for w in re.findall(r"[a-z]+", part.lower())]
    if not said or any(w not in _SHORT and w not in ("only", "and", "x") for w in said):
        return []
    return list(dict.fromkeys(_SHORT[w] for w in said if w in _SHORT))


# ---- the brief ---------------------------------------------------------------------------


def campaign(id: str, name: str, facts: dict, page: dict) -> Campaign:
    """One campaign from its brief, as the browser's `read` gives it, and what
    the board said. ValueError when there is no brief to go by."""
    lines = [str(line) for line in page.get("lines") or ()]
    links = [link for link in page.get("links") or () if isinstance(link, dict) and link.get("url")]
    parts = _parts(lines, {str(h).casefold().rstrip(":") for h in page.get("heads") or ()} | _LABELS | {CONTENT})
    if len(lines) < 3:
        raise ValueError("no brief")
    content = [link["url"] for link in links if link.get("under") == CONTENT]
    sounds = [link["url"] for link in links if re.search(r"tiktok\.com/(?:music|t/)|instagram\.com/reels?/audio", link["url"], re.I)]
    # Vyro's audio rule is about TikTok and Instagram only.
    said = [f"{label}: {part[0]}" if label in _LABELS and part else label for label, part in parts]
    texts = []
    for (label, part), first in zip(parts, said, strict=True):
        if (label == CONTENT and content) or (label == "audio" and sounds):
            continue        # what they point at is looked at itself, not the words around it
        if label == "hashtags":
            texts.append(f"hashtags: {' '.join(part)}")
            continue
        texts += [first, *part[1 if label in _LABELS else 0:]]
    shown = " ".join(texts)
    texts += [link["url"] for link in links if link["url"] not in content and link["url"] not in sounds and link["url"] not in shown]
    platforms = in_title(name) or list(dict.fromkeys(_SHORT[w] for icon in page.get("icons") or () for w in re.findall(r"[a-z]+", str(icon).lower()) if w in _SHORT))
    platforms = platforms or list(PLACES)
    if sounds:
        platforms = [p for p in platforms if p == "youtube"]
    own_label = any(re.search(r"\bnative platform label\b|\bpaid partnership label\b", t, re.I) for t in texts)
    if own_label and not any(HASHTAG.casefold() in line.casefold() for line in lines):
        # TikTok's own switch is on for every campaign post; the others have none here.
        platforms, native = [p for p in platforms if p == "tiktok"], True
    else:
        native = False
    length = next((int(m.group(1)) for label, part in parts if label == "video length" for line in part[:1]
                   if (m := re.search(r"\b(\d{1,3})\s*(?:s|secs?|seconds?)\b", line, re.I))), None)
    rate = int(facts.get("rate") or 0)
    return Campaign(uuid=id, name=name, status="active", application=False, private=False, draft_first=False,
                    platforms=platforms, rates=dict.fromkeys(platforms, rate) if rate else {}, rules=texts,
                    settings={"min_s": length, "sound": bool(sounds), "label": native}, content=content)


def _parts(lines: list[str], heads: set[str]) -> list[tuple[str, list[str]]]:
    """The lines under each heading or label; ("", ...) before the first."""
    out: list[tuple[str, list[str]]] = [("", [])]
    for line in lines:
        name, _, rest = line.partition(":")
        if line.casefold().rstrip(":") in heads:
            out.append((line.casefold().rstrip(":"), []))
        elif rest and name.casefold() in _LABELS | {CONTENT}:       # "Video length: 15 seconds" in one line
            out.append((name.casefold(), [rest.strip()]))
        else:
            out[-1][1].append(line)
    return [part for part in out if part[0] or part[1]]


def cannot(campaign: Campaign, places: Iterable[str]) -> str:
    """A key of rules.REASONS for what the brief leaves no way to do, or ''."""
    left = campaign.settings
    if not set(campaign.platforms or ()) & set(places):
        if left.get("label"):
            return "label"
        if left.get("sound"):
            return "sound_needed"
        return "places"
    return ""


def footage(campaign: Campaign, who) -> bool:
    """Whether what the brief lets people use is this creator's channel or
    this very video. Without such a part in it nothing is ruled out: anything
    else than what it names may be refused, says Vyro."""
    if not campaign.content:
        return True
    names = who.names()
    return any(who.is_video(url) for url in campaign.content) or any(
        who.is_channel(link) or link.partition(":")[2].casefold() in names for url in campaign.content for link in sites.channels(url))


def hashtags(found: Iterable[str]) -> list[str]:
    """Vyro's own first, on top of the campaign's."""
    return [HASHTAG, *(tag for tag in found if tag.casefold() != HASHTAG.casefold())]
