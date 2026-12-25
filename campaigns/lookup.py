"""Finding a creator's open campaign on the sites' own public lists.

    look = Lookup(Web(version))
    look.refresh(d, stop=...)                      # the lists, then unknown campaigns' names
    look.find(d, look.who(d, watch), places, llm)  # an Answer

The library keeps a list of names (`clipto_pages`), shared by all channels. It
only says which pages are worth reading: every decision reads the campaign's
own page. Nothing here signs in, presses anything or tells a site which
channel it is about.

A list is asked for at most once an hour, and again when a person looks for a
campaign and it is over two minutes old (server/clipto_page.py), a site at most once a second, and
only a site the person signed in to (`sites.used`). Vyro's briefs aren't
public: whoever asks for a campaign brings the way to read one (`inside`).
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from campaigns import match, rules, sites, vyro
from campaigns.match import Match, Who
from campaigns.rules import Rules
from campaigns.sites import CONTENT_REWARDS, REACH, VYRO, Campaign, Listed, ReachPage

LIST_EVERY = 3600.0
UNDATED_EVERY = 7 * 86400.0     # a campaign the sitemap gives no date for
PAGE_KEPT = 3600.0              # one read serves every decision of that hour
HITS = 10
TIMEOUT = 20.0
LARGEST = 5 * 1024 * 1024
#: Every list, the short ones first: a creator may be on one of those.
LISTS = (("vyro", VYRO), ("reach_live", REACH), ("clipping", CONTENT_REWARDS), ("reach", CONTENT_REWARDS), ("sitemap", CONTENT_REWARDS))
SHORT = ("vyro", "reach_live", "clipping", "reach")


class Unreachable(Exception):
    """A page that couldn't be read. `why`: offline, refused, gone, broken
    (their server's error) or changed (it isn't what it was)."""

    def __init__(self, why: str, address: str = ""):
        super().__init__(f"{why}: {address}")
        self.why = why


class _SameHost(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl)[:2] != urllib.parse.urlsplit(req.full_url)[:2]:
            raise Unreachable("changed", req.full_url)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class Web:
    """Plain GETs, one a second to a site, under the app's own name."""

    def __init__(self, version: str = "", *, every: float = 1.0):
        self.name, self.every = f"ClipsKitty/{version or 'dev'}", every
        self._open = urllib.request.build_opener(_SameHost()).open
        self._lock, self._next = threading.Lock(), {}

    def get(self, address: str) -> str:
        host = urllib.parse.urlsplit(address).netloc
        with self._lock:
            at = max(time.monotonic(), self._next.get(host, 0.0))
            self._next[host] = at + self.every
        time.sleep(max(0.0, at - time.monotonic()))
        request = urllib.request.Request(address, headers={"User-Agent": self.name})
        try:
            with self._open(request, timeout=TIMEOUT) as page:
                until, parts, size = time.monotonic() + 3 * TIMEOUT, [], 0
                while part := page.read(65536):
                    parts.append(part)
                    size += len(part)
                    if size > LARGEST or time.monotonic() > until:
                        raise Unreachable("broken", address)
        except urllib.error.HTTPError as e:
            e.close()
            why = "gone" if e.code in (404, 410) else "refused" if e.code in (401, 403, 429) else "broken"
            raise Unreachable(why, address) from None
        except (OSError, ValueError, EOFError) as e:      # no connection, or one that broke off
            raise Unreachable("offline", address) from e
        return b"".join(parts).decode("utf-8", "replace")


@dataclass
class Found:
    """One campaign whose page was read for this creator."""

    uuid: str
    campaign: Campaign | None = None
    reach: ReachPage | None = None
    match: Match = field(default_factory=lambda: Match("no"))
    rules: Rules = field(default_factory=Rules)
    name: str = ""
    reason: str = ""            # a key of rules.REASONS: why it is passed over
    missing: str = ""           # why it can't be told now

    def facts(self) -> dict:
        """What is kept with the campaign (campaigns.facts)."""
        c, r = self.campaign, self.rules
        return {"why": self.match.why, "platforms": c.platforms or [], "pool": c.pool, "ends_at": rules.ends_at(c, self.reach),
                "created": c.created, "reach": self.reach.address if self.reach else "", "hashtags": r.hashtags,
                "mention": r.mention}


@dataclass
class Answer:
    """`state`: campaign (`fits`, the best first), none (`reason`, a key of
    rules.REASONS) or later (`reason`, what is in the way)."""

    state: str
    reason: str = ""
    site: str = CONTENT_REWARDS     # whose page is in the way
    late: Found | None = None       # and the campaign it is, when it is about one
    fits: list[Found] = field(default_factory=list)
    skipped: list[Found] = field(default_factory=list)


class _Remembering:
    """The app's AI, asked the same thing only once while the app runs. What
    it didn't answer is asked again."""

    def __init__(self, llm, said: dict[str, str]):
        self._llm, self._said, self.name = llm, said, getattr(llm, "name", "")
        self.supports_schema = getattr(llm, "supports_schema", False)

    def generate(self, prompt: str, **how) -> str:
        key = f"{self.name}\n{prompt}"
        if key not in self._said:
            if len(self._said) > 500:
                self._said.clear()
            self._said[key] = self._llm.generate(prompt, **how)
        return self._said[key]


class Lookup:
    """One for the whole app. It holds what was read in the last hour; what
    has to last is in the library."""

    def __init__(self, web: Web, *, now: Callable[[], float] = time.time):
        self.web, self.now = web, now
        self._pages: dict[str, tuple[float, object]] = {}
        self._failed: dict[str, float] = {}         # pages their site had trouble with
        self._said: dict[str, str] = {}
        self._handles: dict[str, str] = {}

    # ---- the list of names --------------------------------------------------------

    def refresh(self, d, *, stop: Callable[[], bool] = lambda: False, only=None, older: float = LIST_EVERY) -> str:
        """Bring the names up to date: "complete", "stopped" (`stop` said so;
        the next call goes on from there) or what is in the way. `only` reads
        some of the lists and no campaign's page (SHORT, for a person who is
        looking for a campaign). `older`: only lists asked for this long ago."""
        trouble, used = "", sites.used(d.clipto_signin())
        for which, site in LISTS:
            asked = d.clipto_lists()
            if site not in used or (only and which not in only) or 0 <= self.now() - asked.get(which, 0) < older:
                continue
            if stop():
                return "stopped"
            try:
                rows = sites.read_list(which, self.web.get(sites.lists(site)[which]))
            except ValueError:
                if site == VYRO:        # answered, but not a list: nobody waits for that
                    d.set_clipto_list(which, self.now())
                    d.set_clipto_list(which + "_odd", self.now())
                    continue
                trouble = trouble or "changed"
                d.set_clipto_list(which, self.now())
                continue
            except Unreachable as e:
                trouble = trouble or e.why
                if trouble != "offline":    # it was asked, so not again for an hour
                    d.set_clipto_list(which, self.now())
                continue
            self._keep(d, site, rows)
            d.set_clipto_list(which, self.now())
            d.set_clipto_list(which + "_read", self.now())
        if only:
            return trouble or "complete"
        for site in (VYRO, REACH, CONTENT_REWARDS):
            in_a_row = 0
            if site not in used:
                continue
            # A Vyro campaign's own page only adds its brand, and that stays.
            for row in self._unread(d, site, 0 if site == VYRO else self.now() - UNDATED_EVERY):
                if stop():
                    return "stopped"
                try:
                    self._read_name(d, row)
                    in_a_row = 0
                except Unreachable as e:
                    in_a_row += 1
                    if e.why in ("offline", "refused") or in_a_row == 3:
                        trouble = trouble or e.why      # it isn't this one page: the rest another time
                        break
                    self._failed[row["address"]] = self.now()
        return trouble or self._behind(d) or "complete"

    def _unread(self, d, site: str, undated_before: float) -> list:
        return [row for row in d.clipto_pages_to_read(site, undated_before=undated_before)
                if self.now() - self._failed.get(row["address"], 0) >= LIST_EVERY]

    def _behind(self, d) -> str:
        """Why "there is none" can't be said yet, or ''."""
        asked, used = d.clipto_lists(), sites.used(d.clipto_signin())
        if any(self.now() - max(asked.get(f"{which}_read", 0), asked.get(f"{which}_odd", 0)) > 2 * LIST_EVERY
               for which, site in LISTS if site in used):
            return "reading"
        return "reading" if any(self._unread(d, site, 0) for site in used) else ""

    def _keep(self, d, site: str, rows: list[Listed]) -> None:
        d.list_clipto_pages([(r.site, r.address, r.lastmod) for r in rows])
        kept = {r["address"]: r for r in d.clipto_pages()}
        for row in rows:
            if row.name:
                self._save(d, kept[row.address], row)
        if site in (REACH, VYRO):       # their list has every live one: the others are over
            for address in {a for a, r in kept.items() if r["site"] == site and _open(r)} - {r.address for r in rows}:
                self._save(d, kept[address], Listed(site, address, name=kept[address]["name"], facts={"open": False}))

    @staticmethod
    def _save(d, kept, row: Listed, **more) -> None:
        """What a list or page says, over what others said before it."""
        fields = {"name": row.name, "facts": json.dumps({**json.loads(kept["facts"]), **row.facts}), **more}
        if row.brand:
            fields["brand"] = row.brand
        if row.links is not None:
            fields["links"] = json.dumps(row.links)
        d.save_clipto_page(row.site, row.address, **fields)

    def _read_name(self, d, kept) -> None:
        """One campaign's name, brand and state from its smallest page."""
        address, now = kept["address"], self.now()
        try:
            if kept["site"] == REACH:
                page = sites.reach_rules(address, self.web.get(address))
                row = Listed(REACH, address, name=kept["name"] or page.name, links=page.links)
            elif kept["site"] == VYRO:
                row = vyro.text_page(address, self.web.get(address + ".md"))
            else:
                row = sites.text_page(address, self.web.get(address + ".md"))
        except Unreachable as e:
            if e.why != "gone":
                raise
            row = Listed(kept["site"], address, name=kept["name"], facts={"open": False})
        except ValueError:
            raise Unreachable("changed", address) from None
        self._save(d, kept, row, read_at=now)

    # ---- one creator -----------------------------------------------------------------

    def who(self, d, watch, video: str = "") -> Who:
        """The creator of a watched channel, with the aliases saved for them.
        `video`: the address of the video a campaign is looked for."""
        from server.automation import watch_creator

        names, creator = (), watch_creator(d, watch)
        if creator is not None:
            row = d.conn.execute("SELECT display_name, aliases FROM creators WHERE creator_id = ?", (creator,)).fetchone()
            names = (row["display_name"], *json.loads(row["aliases"] or "[]"))
        picked = tuple(filter(None, map(sites.campaign_uuid, json.loads(watch["clipto_links"] or "[]"))))
        handle = self._handle(watch["channel_key"]) if watch["platform"] == "youtube" else ""
        return Who(watch["platform"], watch["channel_key"], name=watch["name"] or "", handle=handle, aliases=names, picked=picked,
                   video=sites.video(video))

    def _handle(self, channel: str) -> str:
        """A YouTube channel's @name: pages link to that, a watch knows only
        the id. Asked once while the app runs; '' when YouTube doesn't say."""
        if channel not in self._handles:
            from sources.ytdlp_common import extract_info

            try:
                said = extract_info(f"https://www.youtube.com/channel/{channel}",
                                    {"quiet": True, "no_warnings": True, "extract_flat": True, "playlist_items": "1"})
            except Exception:
                return ""
            name = str(said.get("uploader_id") or "")
            self._handles[channel] = name if name.startswith("@") else ""
        return self._handles[channel]

    def hits(self, d, who: Who) -> list[tuple[str, object]]:
        """(its id, its Reach row or None) of every campaign
        that may be this creator's: picked, then open, then the newest. A
        Reach campaign that isn't on Content Rewards has no id."""
        index = _Index(d)
        named = [(kind, row) for row in index.campaigns.values()
                 if (kind := match.listed(who, row["name"], _brand(row, index.reach_of(row)), _links(row, index.reach_of(row))))]
        named.sort(key=lambda hit: (hit[0] != "part", hit[1]["lastmod"]), reverse=True)
        named.sort(key=lambda hit: not _open(hit[1]))
        out = {uuid: index.reach_of(index.campaigns.get(uuid)) for uuid in who.picked if sites.site_of(uuid) in index.used}
        of = {site: [hit for hit in named if hit[1]["site"] == site][:HITS] for site in (CONTENT_REWARDS, VYRO)}
        for _, row in (hit for hit in named if hit in of[hit[1]["site"]]):
            out.setdefault(sites.campaign_uuid(row["address"]), index.reach_of(row))
        alone = [("", row) for row in index.reach if row["address"] not in index.placed and _open(row)
                 and match.listed(who, row["name"], row["brand"], json.loads(row["links"]))]
        return [*out.items(), *alone]

    def find(self, d, who: Who, places: Iterable[str], llm=None, inside: Callable[[str, str], dict] | None = None) -> Answer:
        """The campaigns for this creator's next video that take one of
        `places` (instagram, tiktok, x, youtube, facebook). `llm` is the app's
        AI, or None. `inside(id, name)` reads a Vyro brief, signed in: what
        the browser's `read` answers, or Unreachable."""
        places, found = list(places), []
        listed = {sites.campaign_uuid(r["address"]): r for r in d.clipto_pages(VYRO)}
        llm = _Remembering(llm, self._said) if llm is not None else None
        for uuid, row in self.hits(d, who):
            one = Found(uuid, name=row["name"] if row else "")
            found.append(one)
            if not uuid:
                one.reason = "not_there"
                continue
            try:
                if sites.site_of(uuid) == VYRO:
                    self.read_brief(one, listed.get(uuid), inside)
                else:
                    self.read(one, row["address"] if row else "")
            except Unreachable as e:
                if e.why == "gone":
                    one.reason = "none"
                elif e.why == "region":
                    one.reason = e.why
                else:
                    one.missing = e.why
                    one.name = one.name or next((r["name"] for r in d.clipto_pages(CONTENT_REWARDS)
                                                 if r["address"] == sites.campaign_address(uuid)), "")
                continue
            one.match = match.decide(who, one.campaign, one.reach, row["brand"] if row else "", llm)
        found = [one for one in found if one.match.sure != "no" or one.reason or one.missing]
        two = {uuid for site in (CONTENT_REWARDS, VYRO) for uuid in match.disagree(
            [(one.campaign, one.reach, one.match) for one in found if one.campaign and sites.site_of(one.uuid) == site])}
        for one in found:
            if one.reason or one.missing:
                continue
            can, why = rules.can_join(one.campaign, one.reach, places, self.now())
            if can == "no" and why == "none":
                one.reason = why        # closed: whose it is doesn't matter
            elif one.match.sure == "unsure" and one.match.why == "channel":
                one.missing = "offline"     # YouTube didn't say which channel the page links to
            elif one.match.sure != "yes" or one.uuid in two:
                one.reason = "unsure"
            elif can == "no":
                one.reason = why
            elif can == "later":
                one.missing = "changed"
            else:
                one.rules = rules.read(one.campaign, one.reach, name=who.name)
        fits = [one for one in found if not one.reason and not one.missing]
        fits.sort(key=lambda one: _worth(one, who, places))
        skipped = [one for one in found if one.reason and one.reason != "none"]
        if fits:
            return Answer("campaign", fits=fits, skipped=skipped)
        if late := next((one for one in found if one.missing), None):
            return Answer("later", late.missing, sites.site_of(late.uuid), late, skipped=skipped)
        if waits := self._behind(d):
            return Answer("later", waits, CONTENT_REWARDS if CONTENT_REWARDS in sites.used(d.clipto_signin()) else VYRO, skipped=skipped)
        return Answer("none", skipped[0].reason if skipped else "none", skipped=skipped)

    def read(self, one: Found, reach_address: str = "", *, fresh: bool = False) -> None:
        """Read a campaign's own page, and its page on Reach's site when it
        has one. `fresh`: also when it was read within the hour."""
        one.campaign = self._page(sites.campaign_address(one.uuid), lambda text: sites.campaign_page(text, one.uuid), fresh)
        one.name = one.campaign.name
        address = one.campaign.reach or reach_address or (one.reach.address if one.reach else "")
        try:
            one.reach = self._page(address, lambda text: sites.reach_rules(address, text), fresh) if address else None
        except Unreachable as e:
            if e.why != "gone":
                raise
            one.reach = None

    def read_brief(self, one: Found, row, inside: Callable[[str, str], dict] | None, *, fresh: bool = False) -> None:
        """Read a Vyro campaign's brief. `row` is what its list says: one that
        is locked or no longer on it isn't opened at all."""
        if row is None or not _open(row):
            raise Unreachable("gone", sites.campaign_address(one.uuid))
        one.name, facts = row["name"], json.loads(row["facts"])
        if inside is None:
            raise Unreachable("signed_out", row["address"])
        one.campaign = self._page(row["address"], lambda page: vyro.campaign(one.uuid, one.name, facts, page), fresh,
                                  get=lambda _address: inside(one.uuid, one.name))
        one.campaign.brand = row["brand"]

    def _page(self, address: str, understand: Callable, fresh: bool, get: Callable | None = None):
        at, page = self._pages.get(address, (0.0, None))
        if page is None or fresh or self.now() - at >= PAGE_KEPT:
            text = (get or self.web.get)(address)
            try:
                page = understand(text)
            except ValueError:
                raise Unreachable("changed", address) from None
            self._pages = {a: p for a, p in self._pages.items() if self.now() - p[0] < PAGE_KEPT}
            self._pages[address] = (self.now(), page)
        return page

    # ---- a person who looks for a campaign -----------------------------------------------

    def reach_address(self, d, uuid: str) -> str:
        """Its page on Reach's site as the lists have it, for a campaign's
        page that doesn't link there; '' when there is none."""
        index = _Index(d)
        row = index.reach_of(index.campaigns.get(uuid))
        return row["address"] if row else ""

    def search(self, d, text: str, known: Iterable[str] = (), limit: int = 40) -> list[dict]:
        """The open campaigns that fit what was typed; `known` are the names
        of the creators the person has, and their campaigns come first."""
        index = _Index(d)
        if uuid := sites.campaign_uuid(text):
            row = index.campaigns.get(uuid)
            return [_shown(uuid, row, index.reach_of(row))]
        wanted = match.words(text)
        names = {n for one in known if (n := match.key(one)) and not match.common(n)}
        rows = [(sites.campaign_uuid(r["address"]), r, index.reach_of(r)) for r in index.campaigns.values() if r["name"] and _open(r)]
        rows += [("", r, r) for r in index.reach if r["address"] not in index.placed and _open(r)]
        out = []
        for uuid, row, reach in rows:
            said = f"{row['name']} {_brand(row, reach)}"
            if all(any(w.startswith(t) for w in match.words(said)) for t in wanted) or (wanted and match.key(text) in match.key(said)):
                mine = bool(match.in_title(names, said) or any(match.key(x.partition(":")[2]) in names for x in _links(row, reach)))
                out.append((mine, row["lastmod"], _shown(uuid, row, reach)))
        out.sort(key=lambda o: o[:2], reverse=True)
        return [shown for _, _, shown in out[:limit]]


class _Index:
    """The kept list of the sites in use, with each Reach campaign beside its page on Content
    Rewards: the one that links to it, or the one with the same title."""

    def __init__(self, d):
        self.used = sites.used(d.clipto_signin())
        rows = [r for r in d.clipto_pages() if r["site"] in self.used]
        self.reach = [r for r in rows if r["site"] == REACH]
        self.campaigns = {sites.campaign_uuid(r["address"]): r for r in rows if r["site"] != REACH}
        self.campaigns.pop("", None)
        by_address = {r["address"]: r for r in self.reach}
        self._reach_of: dict[str, object] = {}
        self.placed: set[str] = set()
        ours = [r for r in self.campaigns.values() if r["brand"] == sites.REACH_BRAND]
        ours.sort(key=lambda r: not _open(r))
        for row in ours:
            if page := by_address.get(json.loads(row["facts"]).get("reach")):
                self._put(row, page)
        titles = {_title(r): r for r in self.reach}
        for row in ours:
            page = titles.get(_title(row))
            if page and row["address"] not in self._reach_of and page["address"] not in self.placed:
                self._put(row, page)

    def _put(self, row, page) -> None:
        self._reach_of[row["address"]] = page
        self.placed.add(page["address"])

    def reach_of(self, row):
        return self._reach_of.get(row["address"]) if row else None


def _title(row) -> tuple:
    """A title without the words that come and go, in any order."""
    return tuple(sorted(w for w in match.words(row["name"]) if w not in sites.FILLER or w == "pool"))


def _open(row) -> bool:
    return json.loads(row["facts"]).get("open", True)


def _brand(row, reach) -> str:
    return reach["brand"] if reach else "" if row["brand"] == sites.REACH_BRAND else row["brand"]


def _links(row, reach) -> list[str]:
    return [*json.loads(row["links"]), *(json.loads(reach["links"]) if reach else ())]


def _shown(uuid: str, row, reach) -> dict:
    facts = json.loads(row["facts"]) if row else {}
    return {"uuid": uuid, "name": row["name"] if row else "", "address": row["address"] if row else sites.campaign_address(uuid),
            "platforms": facts.get("platforms") or [], "pool": facts.get("pool"), "links": _links(row, reach) if row else [],
            "reason": "" if uuid else "not_there", "site": sites.site_of(uuid)}


def _worth(one: Found, who: Who, places: list[str]) -> tuple:
    """The best first: one the person picked, pay per view before a pool,
    then the higher pay."""
    c = one.campaign
    pay = c.budget if c.pool else max((cents for place, cents in c.rates.items() if place in places), default=0)
    return one.uuid not in who.picked, c.pool, -pay
