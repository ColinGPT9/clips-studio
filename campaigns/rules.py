"""Whether a campaign can be joined, from its page's data, and the words it
wants in the caption.

Clips Kitty is an automation, not a judge. It finds the campaign, joins it,
posts the clips and puts the links in. What the campaign's rules ask of the
person or the clips is between the two of them: nothing here checks them,
skips a campaign for them or changes a clip because of them.
"""

from __future__ import annotations

import datetime
import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from campaigns import sites, vyro
from campaigns.sites import LONGEST, Campaign, ReachPage

#: Why a campaign is passed over, in the words the page shows (through t()).
REASONS = {
    "none": "No open campaign for this creator.",
    "unsure": "Clips Kitty isn't sure this campaign is for this creator.",
    "apply": "You have to apply for this campaign.",
    "invite": "It's by invitation only.",
    "draft_first": "You have to send in a draft first.",
    "places": "It doesn't take the places you post to.",
    "not_there": "It isn't on Content Rewards.",
    "region": "It isn't open where you live.",
}
#: A longer sentence is cut here: some patterns take far longer on a long one.
SENTENCE = 600

_WEB = re.compile(r"(?:https?://|www\.)\S+", re.I)


def sentences(texts: Iterable[str]) -> list[str]:
    out = []
    for text in texts:
        for line in str(text or "")[:LONGEST].splitlines():
            for part in re.split(r"(?<=[.!?;])\s+|\s{2,}|\s[-•*➡⬇]+\s", line):
                part = part.strip(" -•*\t")[:SENTENCE]
                if re.search(r"\w", part):
                    out.append(part)
    return list(dict.fromkeys(out))


# ---- can it be done ----------------------------------------------------------------


def day_end(text: str) -> float:
    """When a date on a page is over, in seconds; 0 when it isn't one."""
    text = str(text or "").strip()
    try:
        moment = datetime.datetime.fromisoformat(re.sub(r"Z$", "+00:00", text))
        whole_day = len(text) <= 10
    except ValueError:
        try:
            moment, whole_day = datetime.datetime.strptime(text, "%B %d, %Y"), True
        except ValueError:
            return 0.0
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=datetime.timezone.utc)
    return moment.timestamp() + (86400 if whole_day else 0)


def ends_at(campaign: Campaign, reach: ReachPage | None = None) -> float:
    """The campaign's end date, 0 when neither page gives one."""
    known = [t for t in (day_end(campaign.ends), day_end(reach.ends if reach else "")) if t]
    return min(known, default=0.0)


def can_join(campaign: Campaign, reach: ReachPage | None, places: Iterable[str], now: float) -> tuple[str, str]:
    """("yes", ""), ("no", a key of REASONS) or ("later", what is missing).
    From the page's data only, never from its button: a paused campaign and
    one with an application say "Join Campaign" too. With a draft first the
    site takes a file, not a link."""
    end = ends_at(campaign, reach)
    if (campaign.status is not None and campaign.status != "active") or (end and end <= now):
        return "no", "none"
    if campaign.private:
        return "no", "invite"
    if campaign.application:
        return "no", "apply"
    if campaign.draft_first:
        return "no", "draft_first"
    if campaign.platforms and not set(campaign.platforms) & set(places):
        return "no", "places"
    needed = {"status": campaign.status, "requiresApplication": campaign.application, "private": campaign.private,
              "preApproval": campaign.draft_first, "platforms": campaign.platforms or None}
    missing = [name for name, value in needed.items() if value is None]
    return ("later", ", ".join(missing)) if missing else ("yes", "")


# ---- the words for the caption ---------------------------------------------------------------

_I = re.I
_NOT = r"\b(?:no|not|never|without|don['’]?t|cannot|can['’]?t|avoid|remove[sd]?|free of|sin|sans|ne|nicht)\b"
_HASHTAG = re.compile(r"#([^\W_]\w{0,29})(?!\w)")
_HANDLE = re.compile(r"(?<![\w./@])@([A-Za-z0-9_][A-Za-z0-9_.]{1,29})")
_NAMED = re.compile(r"\b(?:mention\w*|tag|tags|tagging|credit|caption|description|etiquet\w*|mentionner|menciona\w*|markier\w*)\b", _I)
_NAME = re.compile(r"\bmention\w*\b.{0,60}\bnames?\b|\bnames?\b.{0,40}\b(?:in|on) (?:the|your) (?:caption|title|description)|\bmust (?:mention|credit)\b|\bmention\b.{2,40}\bin (?:the|your) (?:caption|title|description)", _I)


@dataclass
class Rules:
    """What goes into the caption of a campaign's posts."""

    hashtags: list[str] = field(default_factory=list)       # without the #
    mention: str = ""           # "@handle", or the creator's name


def read(campaign: Campaign, reach: ReachPage | None = None, *, name: str = "", more: Iterable[str] = ()) -> Rules:
    """`name` is the creator's, for "mention their name". `more` are lines
    that showed only after joining."""
    rules = Rules()
    for line in sentences([*campaign.rules, *(reach.rules if reach else ()), *more]):
        _words_of(_WEB.sub(" ", line), name, rules)
    handles = [m for m in campaign.settings.get("mentions") or () if isinstance(m, str) and _HANDLE.fullmatch(m)]
    if handles:
        rules.mention = " ".join(handles[:3])
    first = {}
    for tag in rules.hashtags:
        first.setdefault(tag.casefold(), tag)
    rules.hashtags = [tag for low, tag in first.items() if low != "ad"][:5]      # every campaign post says #ad already
    if sites.site_of(campaign.uuid) == sites.VYRO:
        rules.hashtags = vyro.hashtags(rules.hashtags)
    return rules


def _words_of(line: str, name: str, rules: Rules) -> None:
    # "#petal, never #fyp": only the ones before the no
    rules.hashtags += [t for t in _HASHTAG.findall(re.split(_NOT, line, maxsplit=1, flags=_I)[0]) if not t.isdigit()]
    if _NAMED.search(line) and not re.search(rf"{_NOT}[^.;,()]{{0,25}}{_NAMED.pattern}", line, _I):
        if handles := _HANDLE.findall(line):
            rules.mention = rules.mention if rules.mention.startswith("@") else " ".join(f"@{h.rstrip('.')}" for h in handles[:3])
        elif _NAME.search(line):
            rules.mention = rules.mention or name
