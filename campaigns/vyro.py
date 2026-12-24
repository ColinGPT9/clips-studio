"""Vyro (vyro.com) for Clipto Mining: its public list, and whose campaign a
brief is. Everything of the engine's that depends on Vyro's pages is here;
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
#: A campaign that names no place takes these.
PLACES = ("youtube", "tiktok", "instagram", "x")
#: Without it Vyro doesn't take a post.
HASHTAG = "VyroPartner"

#: The form's answer about a place the campaign doesn't take.
NOT_ON = re.compile(r"\bplatform not in this campaign\b", re.I)

_ROW = re.compile(rf"^\[(?P<top>[^\n]*?)\d+[a-z]+ ago(?P<flags>[^\n]*)\n+(?P<title>[^\n]+)\n(?P<rest>.*?)"
                  rf"\]\(https?://[^\s/()]+/campaigns/(?P<id>{ID})\)", re.M | re.S)
_SHORT = {"yt": "youtube", "youtube": "youtube", "shorts": "youtube", "tt": "tiktok", "tiktok": "tiktok",
          "ig": "instagram", "instagram": "instagram", "reels": "instagram", "x": "x", "twitter": "x"}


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
    if not said or any(w not in _SHORT and w not in ("only", "and") for w in said):
        return []
    return list(dict.fromkeys(_SHORT[w] for w in said if w in _SHORT))


# ---- the brief ---------------------------------------------------------------------------


def campaign(id: str, name: str, facts: dict, page: dict) -> Campaign:
    """One campaign from its brief, as the browser's `read` gives it, and what
    the board said: enough to tell whose it is and what goes into the caption.
    ValueError when there is no brief to go by."""
    lines = [str(line) for line in page.get("lines") or ()]
    if len(lines) < 3:
        raise ValueError("no brief")
    links = [link for link in page.get("links") or () if isinstance(link, dict) and link.get("url")]
    shown = " ".join(lines)
    icons = [_SHORT[w] for icon in page.get("icons") or () for w in re.findall(r"[a-z]+", str(icon).lower()) if w in _SHORT]
    platforms = in_title(name) or list(dict.fromkeys(icons)) or list(PLACES)
    rate = int(facts.get("rate") or 0)
    return Campaign(uuid=id, name=name, status="active", application=False, private=False, draft_first=False,
                    platforms=platforms, rates=dict.fromkeys(platforms, rate) if rate else {},
                    # Under "Caption" the line alone doesn't say that it is about the caption.
                    rules=[f"Caption: {line}" if before.casefold().rstrip(":") == "caption" else line for before, line in zip(["", *lines], lines)]
                    + [link["url"] for link in links if link["url"] not in shown],
                    content=[link["url"] for link in links if link.get("under") == "content to use"])


def hashtags(found: Iterable[str]) -> list[str]:
    """Vyro's own first, on top of the campaign's."""
    return [HASHTAG, *(tag for tag in found if tag.casefold() != HASHTAG.casefold())]
