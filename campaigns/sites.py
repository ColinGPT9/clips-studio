"""The campaign sites Clipto Mining reads: their addresses, their words and
where their pages keep things. When a site changes its pages, this is the only
file of the engine to change (ui/src/main/sites.ts is the browser's half).

Everything here works on text somebody else fetched (campaigns/lookup.py).
Nothing opens a page.
"""

from __future__ import annotations

import html
import json
import re
import urllib.parse
from dataclasses import dataclass, field

CONTENT_REWARDS = "content_rewards"
REACH = "reach"             # lists rules only: joining is always on Content Rewards
VYRO = "vyro"               # its pages are campaigns/vyro.py's

_HOMES = {CONTENT_REWARDS: ("https://contentrewards.com", "CLIPS_KITTY_TEST_CR_URL"),
          REACH: ("https://reachclipping.com", "CLIPS_KITTY_TEST_REACH_URL"),
          VYRO: ("https://vyro.com", "CLIPS_KITTY_TEST_VYRO_URL")}
UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
#: Reach's name as an organization on Content Rewards.
REACH_BRAND = "Reach"
#: Their own channels, on every page of theirs.
_REACH_OWN = frozenset({"reachclipping"})


def home(site: str) -> str:
    """A site's address, or its stand-in's on this computer."""
    from server.woopsocial_service import loopback_override

    real, switch = _HOMES[site]
    return loopback_override(switch) or real


def lists(site: str) -> dict[str, str]:
    """The site's public lists, the short ones first."""
    if site == REACH:
        return {"reach_live": home(REACH) + "/llms.txt"}
    if site == VYRO:
        return {"vyro": home(VYRO) + "/campaigns.md"}
    base = home(CONTENT_REWARDS)
    return {"clipping": f"{base}/c/discover/clipping.md", "reach": f"{base}/reach",
            "sitemap": f"{base}/sitemap-campaigns.xml"}


def site_of(uuid: str) -> str:
    """Whose campaign an id is: the two kinds can't be mistaken."""
    from campaigns import vyro

    return VYRO if re.fullmatch(vyro.ID, uuid) and not re.fullmatch(UUID, uuid) else CONTENT_REWARDS


def signed_in(signin: dict[str, str]) -> set[str]:
    """The sites that can be used now, from core/state.py `clipto_signin`."""
    out = {CONTENT_REWARDS} if signin.get("site") == signin.get("api") == "ok" else set()
    return out | {VYRO} if signin.get("vyro") == "ok" else out


def used(signin: dict[str, str]) -> set[str]:
    """The sites whose lists are read: the ones the person signed in to, also
    while that has ended. Content Rewards' as long as there is none."""
    vyro = {VYRO} if signin.get("vyro") else set()
    return vyro if vyro and not signin.get("api") else {CONTENT_REWARDS, REACH} | vyro


def campaign_address(uuid: str) -> str:
    if site_of(uuid) == VYRO:
        from campaigns import vyro

        return vyro.address(uuid)
    return f"{home(CONTENT_REWARDS)}/c/campaigns/{uuid}"


def campaign_uuid(address: str) -> str:
    """The id in a campaign's address, as a person may paste it, or ''."""
    url = _parsed(address)
    if url is None:
        return ""
    if _host(url) != _host(_parsed(home(CONTENT_REWARDS))):
        from campaigns import vyro

        return vyro.id_in(url)
    found = re.fullmatch(rf"/c/campaigns/({UUID})(?:\.md)?/?", url.path.lower())
    return found.group(1) if found else ""


def reach_page(address: str) -> str:
    """The plain address of one campaign's page on Reach's site, or ''."""
    url = _parsed(address)
    if url is None or _host(url) != _host(_parsed(home(REACH))):
        return ""
    found = re.fullmatch(r"/([A-Za-z0-9_-]{1,80})/?", url.path)
    return f"{home(REACH)}/{found.group(1)}" if found else ""


def _parsed(address: str):
    text = str(address or "").strip()
    try:
        url = urllib.parse.urlsplit(text if "://" in text else f"https://{text}")
        port = url.port
    except ValueError:
        return None
    return url if url.scheme in ("http", "https") and url.hostname and not url.username and port != 0 else None


def _host(url) -> str:
    port = f":{url.port}" if url.port else ""
    return url.hostname.lower().removeprefix("www.") + port


# ---- channels named on a page -----------------------------------------------------

#: No more of one text is looked at. A page's own are under 2,000 characters.
LONGEST = 20_000
_LINK = re.compile(r"(?:https?://)?(?:[\w-]{1,63}\.){0,4}(youtube\.com|twitch\.tv|kick\.com)/([^\s<>\"')\]]+)", re.I)
_NOT_A_CHANNEL = frozenset({
    "watch", "playlist", "shorts", "live", "embed", "results", "feed", "hashtag", "redirect", "clip", "clips",
    "videos", "directory", "category", "categories", "search", "video", "downloads", "settings"})


def channels(text: str) -> list[str]:
    """The channels a text links to, as "youtube:<handle or UC id>",
    "twitch:<login>" or "kick:<slug>". A link to one video names none."""
    found = []
    for host, path in _LINK.findall((text or "")[:LONGEST]):
        platform = host.lower().split(".")[0]
        parts = [p for p in re.split(r"[?#]", path)[0].split("/") if p]
        if not parts:
            continue
        name = parts[0].rstrip(".,;:!")
        if platform == "youtube" and name.lower() in ("channel", "c", "user") and len(parts) > 1:
            name = parts[1].rstrip(".,;:!")
        elif platform == "youtube" and not name.startswith("@") and len(parts) > 1:
            continue
        name = urllib.parse.unquote(name.removeprefix("@"))
        # An id's letters count as they are written, a handle's don't.
        name = name if re.fullmatch(r"UC[\w-]{22}", name) else name.lower()
        if name and name.lower() not in _NOT_A_CHANNEL and name.lower() not in _REACH_OWN:
            found.append(f"{platform}:{name}")
    return list(dict.fromkeys(found))


_VIDEO = re.compile(r"(?:https?://)?(?:[\w-]{1,63}\.){0,4}(?:(youtube)\.com/(?:watch\?(?:[^\s#]*&)?v=|live/|shorts/|embed/)([\w-]{11})"
                    r"|(youtu)\.be/([\w-]{11})|(twitch)\.tv/videos/(\d+)|(kick)\.com/[\w-]+/videos/([\w-]+))", re.I)


def video(address: str) -> str:
    """The one video an address is, as "youtube:<id>", "twitch:<number>" or
    "kick:<id>", or ''."""
    found = _VIDEO.match(str(address or "").strip())
    if not found:
        return ""
    platform, name = (g for g in found.groups() if g)
    return f"{'youtube' if platform.lower() == 'youtu' else platform.lower()}:{name}"


# ---- the lists --------------------------------------------------------------------

@dataclass
class Listed:
    """One campaign as a list names it. Only what that list says."""

    site: str
    address: str
    lastmod: str = ""
    name: str = ""
    brand: str = ""
    links: list[str] | None = None
    facts: dict = field(default_factory=dict)


def read_list(which: str, text: str) -> list[Listed]:
    """The campaigns on one of `lists`. ValueError when the text is not that
    list any more, so nobody takes a changed page for an empty one."""
    if which == "vyro":
        from campaigns import vyro

        return vyro.board(text)
    found = {"sitemap": _sitemap, "clipping": _clipping, "reach": _organization, "reach_live": _live}[which](text)
    if not found and which != "reach_live":
        raise ValueError(f"no campaigns in the {which} list")
    return found


def _sitemap(text: str) -> list[Listed]:
    out = []
    for row in re.findall(r"<url>(.*?)</url>", text, re.S):
        where = re.search(r"<loc>\s*([^<]+?)\s*</loc>", row)
        when = re.search(r"<lastmod>\s*([^<]+?)\s*</lastmod>", row)
        uuid = campaign_uuid(html.unescape(where.group(1))) if where else ""
        if uuid:
            out.append(Listed(CONTENT_REWARDS, campaign_address(uuid), lastmod=when.group(1)[:40] if when else ""))
    return out


def _clipping(text: str) -> list[Listed]:
    out = []
    for name, address in re.findall(r"^\s*- \[(.+)\]\(<?([^)>\s]+)>?\)", text, re.M):
        if uuid := campaign_uuid(address):
            out.append(Listed(CONTENT_REWARDS, campaign_address(uuid), name=_plain(name)))
    return out


def _organization(text: str) -> list[Listed]:
    """Reach's page on Content Rewards: whole cards for the newest, and a row
    with name and status for each."""
    data = _script_text(text)
    out: dict[str, Listed] = {}
    for row in _objects(data, '{"id":'):
        uuid, name = str(row.get("id") or ""), _text(row.get("name"))
        if re.fullmatch(UUID, uuid) and name and isinstance(row.get("status"), str):
            out[uuid] = Listed(CONTENT_REWARDS, campaign_address(uuid), name=name, brand=REACH_BRAND,
                               facts={"open": row["status"] == "Live"})
    for card in _objects(data, '{"availableBudgetRaw":'):
        uuid, name = str(card.get("id") or ""), _text(card.get("title"))
        if not re.fullmatch(UUID, uuid) or not name:
            continue
        about = _text(card.get("description"))
        facts = {"open": out[uuid].facts["open"] if uuid in out else True, "platforms": _platforms(card.get("platforms")), "pool": card.get("type") == "pool"}
        if page := _reach_link(about):
            facts["reach"] = page
        out[uuid] = Listed(CONTENT_REWARDS, campaign_address(uuid), name=name, brand=_text(card.get("brand")),
                           links=channels(about), facts=facts)
    return list(out.values())


def _live(text: str) -> list[Listed]:
    """Reach's own list of live campaigns."""
    part = re.search(r"^## Live campaigns\s*$(.*?)(?=^## |\Z)", text, re.M | re.S)
    if part is None:
        raise ValueError("no live campaigns in Reach's list")
    out = []
    for name, address, about in re.findall(r"^\s*- \[(.+?)\]\(([^)\s]+)\)(.*)$", part.group(1), re.M):
        page = reach_page(address)
        if page:
            who = re.search(r"powered by ([^;]+)", about)
            out.append(Listed(REACH, page, name=_plain(name), brand=who.group(1).strip() if who else "",
                              facts={"open": True, "pool": "pool" in about.lower(), "platforms": _named_platforms(about)}))
    return out


def text_page(address: str, text: str) -> Listed:
    """A campaign's small text page: names and terms, no rules."""
    said = {k.lower(): v.strip() for k, v in re.findall(r"^- ([A-Z][\w ]{2,30}): (.+)$", text, re.M)}
    if "campaign" not in said:
        raise ValueError("not a campaign's text page")
    brand = re.fullmatch(r"\[(.+)\]\(.*\)", said.get("brand", ""))
    return Listed(CONTENT_REWARDS, address, name=_plain(said["campaign"]),
                  brand=_plain(brand.group(1) if brand else said.get("brand", "")),
                  facts={"open": said.get("status", "").lower() == "accepting clips",
                         "platforms": _named_platforms(said.get("platforms", "")),
                         "pool": "pool" in said.get("payout model", "").lower()})


# ---- a campaign's page ----------------------------------------------------------------

@dataclass
class Campaign:
    """One campaign, from its page's data (Vyro's: campaigns/vyro.py). A field the page
    doesn't have is None: that is never taken for a no."""

    uuid: str
    name: str = ""
    brand: str = ""
    description: str = ""
    status: str | None = None
    application: bool | None = None
    private: bool | None = None
    draft_first: bool | None = None
    platforms: list[str] | None = None
    pool: bool = False
    rates: dict[str, int] = field(default_factory=dict)      # cents per 1,000 views
    budget: int = 0
    ends: str = ""
    created: str = ""
    rules: list[str] = field(default_factory=list)           # its texts, whole
    settings: dict = field(default_factory=dict)             # rule fields of older pages
    reach: str = ""                                          # its page on Reach's site
    content: list[str] = field(default_factory=list)         # the only footage a Vyro brief allows, as links

    @property
    def address(self) -> str:
        return campaign_address(self.uuid)


def campaign_page(page: str, uuid: str) -> Campaign:
    """ValueError when the page doesn't hold this campaign the way it should."""
    return campaign_from(_campaign_data(page, uuid), uuid)


def campaign_from(data: dict, uuid: str) -> Campaign:
    """The same from the page's data alone: what the browser's `read` gives
    as its `campaign`, for the page a person who joined sees."""
    if not data or data.get("id") != uuid or not _text(data.get("name")):
        raise ValueError("the page changed")
    config = _dict(data.get("configuration"))
    need, rule = _dict(config.get("requirement")), _dict(config.get("rules"))
    content = _dict(config.get("content"))
    private = [data.get(k) for k in ("private", "organizationPrivate")]
    pays = [p for p in _list(data.get("payouts")) if isinstance(p, dict)]
    about = _text(data.get("description"))
    items = [_text(i.get("text") or i.get("label") or i.get("title") or i.get("description")) if isinstance(i, dict) else _text(i)
             for i in _list(_dict(data.get("contentRequirements")).get("items") or data.get("contentRequirements"))]
    # `reviewerOnly` is not shown to visitors: a note for their reviewers.
    return Campaign(
        uuid=uuid, name=_text(data["name"]).strip(), description=about,
        brand=_text(data.get("organizationName")) or _text(_dict(data.get("organization")).get("name")),
        status=data["status"] if isinstance(data.get("status"), str) else None,
        application=data["requiresApplication"] if isinstance(data.get("requiresApplication"), bool) else None,
        private=any(private) if all(isinstance(p, bool) for p in private) else None,
        draft_first=need["preApproval"] if isinstance(need.get("preApproval"), bool) else None,
        platforms=_platforms(data["platforms"]) if isinstance(data.get("platforms"), list) else None,
        pool=(data.get("payoutType") or data.get("type")) == "pool",
        rates={str(p.get("platform")): int(p["rateCents"]) for p in pays if isinstance(p.get("rateCents"), (int, float))},
        budget=int(data["budgetCents"]) if isinstance(data.get("budgetCents"), (int, float)) else 0,
        ends=_text(data.get("endDate")), created=_text(data.get("createdAt")),
        rules=[t for t in (about, _text(content.get("guidelines")), *items) if t.strip()],
        settings={"min_s": _dict(rule.get("video")).get("minLengthSec"), "max_s": _dict(rule.get("video")).get("maxLengthSec"),
                  "mentions": _list(_dict(rule.get("caption")).get("mentions")),
                  "logo": _dict(rule.get("branding")).get("logoRequired") is True or need.get("brandLogo") is True},
        reach=_reach_link(about) or _reach_link(_text(content.get("guidelines"))))


@dataclass
class ReachPage:
    address: str
    name: str = ""
    live: bool = True
    ends: str = ""
    links: list[str] = field(default_factory=list)
    rules: list[str] = field(default_factory=list)


def reach_rules(address: str, page: str) -> ReachPage:
    """A campaign's page on Reach's site. ValueError when it has no rules."""
    title = re.search(r"<h1\b[^>]*>(.*?)</h1>", page, re.S)
    rules = []
    listed = _section(page, "requirements")
    listed = listed[max(0, listed.find("<li")):]        # what stands before the list is the same on every page
    for line in re.findall(r"<(?:li|p)\b[^>]*>(.*?)</(?:li|p)>", listed, re.S):
        line = _words(line)
        if re.match(r"what to (look for|avoid)", line, re.I):
            break
        rules.append(line)
    if not title or not rules:
        raise ValueError("the page changed")
    said = [_words(cell) for cell in re.findall(r"<div\b[^>]*>([^<>]*)</div>", _section(page, "campaign-summary"))]
    summary = {k.lower(): v for k, v in zip(said, said[1:], strict=False)}
    whole = _section(page, "requirements") + _section(page, "resources")
    return ReachPage(address, name=_words(title.group(1)), live=summary.get("status", "Live").lower() == "live",
                     ends=summary.get("ends", ""), rules=rules, links=channels(html.unescape(whole)))


def _section(page: str, slug: str) -> str:
    found = re.search(rf"<section\b[^>]*\bdata-slug=\"{slug}\"[^>]*>(.*?)</section>", page, re.S)
    return found.group(1) if found else ""


def _words(markup: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", re.sub(r"</?(?:strong|b|em|i|u|span)\b[^>]*>", "", markup)))).strip()


def _reach_link(text: str) -> str:
    for address in re.findall(r"(?:https?://)?[\w.:-]{1,100}/[A-Za-z0-9_-]+", (text or "")[:LONGEST]):
        if page := reach_page(address):
            return page
    return ""


# ---- Content Rewards' page data ---------------------------------------------------------
#
# A page carries its data as text pieces in its scripts:
# self.__next_f.push([1,"<a JSON string>"]). Joined, they hold JSON objects.
# In them a text that starts with "$" is written "$$...". One that starts with
# a single "$" points at something else: "$ad" at a long text kept apart as
# "ad:T<its size in bytes>,<the text>", "$55:props:..." at a value another
# object on the page has. A campaign's page has three objects that start with
# {"banner"; each has fields the others lack.

_PIECE = re.compile(r'self\.__next_f\.push\(\[1,("(?:[^"\\]|\\.)*")\]\)')


def _script_text(page: str) -> str:
    out = []
    for piece in _PIECE.findall(page):
        try:
            out.append(json.loads(piece))
        except ValueError:
            continue
    return "".join(out)


def _objects(data: str, start: str) -> list[dict]:
    decoder, out, at = json.JSONDecoder(), [], data.find(start)
    while at >= 0:
        try:
            one, _ = decoder.raw_decode(data, at)
            out.append(one)
        except (ValueError, RecursionError):
            pass
        at = data.find(start, at + 1)
    return [o for o in out if isinstance(o, dict)]


def _campaign_data(page: str, uuid: str) -> dict:
    data = _script_text(page)
    found: dict = {}
    for one in _objects(data, '{"banner"'):
        if one.get("id") == uuid:       # "More from ..." shows other campaigns too
            found.update({k: v for k, v in _followed(one, data).items() if v is not None})
    return found


def _followed(value, data: str):
    """`value` with its pointers followed. A pointer at another object's value
    is left out (None): that object is read too."""
    if isinstance(value, dict):
        return {k: _followed(v, data) for k, v in value.items()}
    if isinstance(value, list):
        return [_followed(v, data) for v in value]
    if not isinstance(value, str) or not value.startswith("$"):
        return value
    if value.startswith("$$"):
        return value[1:]
    if not re.fullmatch(r"\$[0-9a-f]+", value):
        return None
    at = re.search(rf"(?<![0-9a-f]){value[1:]}:T([0-9a-f]+),", data)
    if at is None:
        raise ValueError("a long text of the page is missing")
    size = int(at.group(1), 16)
    return data[at.end():at.end() + size].encode("utf-8")[:size].decode("utf-8", "ignore")


def _text(value) -> str:
    """A plain text of the page's data; the lists' names start with "$$" too."""
    if not isinstance(value, str) or (value.startswith("$") and re.fullmatch(r"\$(undefined|[0-9a-f]+|\d+:.*)", value)):
        return ""
    return value[1:] if value.startswith("$$") else value


def _dict(value) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value) -> list:
    return value if isinstance(value, list) else []


def _plain(markdown: str) -> str:
    return re.sub(r"\\(.)", r"\1", markdown).strip()


PLATFORMS = {"tiktok": "tiktok", "instagram": "instagram", "youtube": "youtube", "facebook": "facebook", "x": "x", "twitter": "x"}


def _platforms(value) -> list[str]:
    return [PLATFORMS[p] for p in _list(value) if isinstance(p, str) and p in PLATFORMS]


def _named_platforms(text: str) -> list[str]:
    return list(dict.fromkeys(PLATFORMS[w.lower()] for w in re.findall(r"TikTok|Instagram|YouTube|Facebook|Twitter|\bX\b", text)))


# ---- words around a creator's name --------------------------------------------------------

#: What a campaign's title holds beside the name it is about.
FILLER = frozenset("""
campaign campaigns campagne campana clipping clippers clips clip clipper clipped pool pools cpm rate paid pay per
weekly monthly month week day days official new main principale the a for of and on in with via gaming stream streams streaming
streamer livestream livestreams live vod vods content video videos edits edit reposts repost short shorts reels
twitch youtube kick tiktok instagram twitter x ig yt tt fb facebook us uk usa eu only round part phase wave vol views view k m
""".split())

#: What a channel's name may end with that its owner's other channels lack.
CHANNEL_ENDS = ("vods", "vod", "live", "clips", "gaming", "tv")

#: Names that say nothing about who is meant: everyday words and first names.
EVERYDAY = frozenset("""
able about above account action active actor adult adventure africa after again agency agent alert alex alice alive all alpha
amazing america american angel animal anna answer app apple april arcade area arena army around art artist asia attack audio
august aura auto awake award baby back bad ball band bank bar base baseball basic basketball battle beach bear beast beat
beauty bell best beta better big bike bill bird black block blood blue board boat body bold bolt bomb bond bonus book boom
boost boss bot box boy brain brand bread break bright bring brother brothers brown buddy build bull burn bus business buzz
cake call camera camp candy car card care carl carter cartoon case cash casino castle cat catch cave celebrity center chain
challenge champion chance change channel chaos charge charlie chase chat cheese chef chess chicken chief child chill china
chocolate choice chris christmas church cinema circle city class classic clean clear clever click climb clock close cloud
club coach coast code coffee coin cold collective color comedy comic comics community company control cook cool copy core
corner cosmic country couple course court cousin cowboy crash crazy create creative creator creators crew cricket crime cross crown
crypto culture cute cyber daily dance danger daniel dark data date david dead deal death deep delta demon design desk
detective dev diamond diary digital dinner direct dirty disco discover doctor dog dollar dolphin door double doubt down
dragon drama draw dream dreams dress drew drift drink drive driver drop dude duke dust eagle early earth east easy echo
eddie edge editor education effect eight elite emma empire end energy engine english entertainment epic eric escape esports eternal
europe even event ever every evil evolution exit expert explore extra eye eyes face fact factor facts faith fall fame family
famous fan fans fantasy farm fashion fast fate father favorite fear feed feel fight fighter film final finance find fire
first fish fit fitness five flash flat flex flight flip floor flow fly focus food foot football force forest forever
fortune forward found four fox frame france frank free freedom french fresh friday friend friends frog front frost fruit fuel
full fun funny fusion future galaxy game gamer games gang garage garden gas gate gem general generation genius george german
ghost giant gift girl girls glass global glory goal goat god gold golden golf good grace grand grant graph grass great
green grey grid grind ground group grow growth guard guide guitar gun guy guys gym hack half hall hammer hand happy hard
harry hat haven hawk head health heart heat heaven heavy help henry hero heroes hey hidden high hill history hit hobby hockey hold
hollywood home honest honey hook hope horizon horror horse host hot hotel hour house human hunt hunter hybrid hype ice icon
idea ideas image impact impossible india indie infinite infinity inside insider inspire iron island jack jackson jake james
jason jay jazz jeff jenny jerry jess jessica jet jimmy job joe joey john johnny join joke jordan josh journey joy judge juice julia
july jump june jungle junior just justice justin karma kate keep kelly kevin key kick kid kids kill kind king kingdom
kings kitchen kitty knight knowledge lab lady lake land language laser last late laugh launch laura law league learn left
legacy legend legends legit leo level liam liberty library life light lightning lights limit line link lion liquid list listen little living load
local lock logic london long look loop lost lot loud louis love low loyal luck lucky lucas luke luna lunch luxury machine mad
madison magazine magic main make maker man mango manga map march maria mark market marketing martin mask master match matrix matt matter max maximum
maze media medical meme memes men mercy metal meta metro mexico michael middle midnight mike military milk mind mindful mindset mine mini
minute mirror mission mister mix mobile mode model modern moment moments money monday monkey monster moon more morning
most mother motion motivation motor mountain mouse move movie movies music mystery mystic myth name nation national native
nature need neon network never next nick night nina ninja noah noble noise normal north nothing nova now number ocean off office oil okay
old oliver olivia omega one open orange orbit order organic origin original other outdoor outdoors outside over owner pace pack page paint
panda panic paper paradise paris park part party past path patrick paul peace peak people perfect peter phantom phil philosophy phoenix phone photo piano
picture pilot pink pirate pixel pizza place plan planet plant play player players plus pocket podcast poet point poker polar police pop
popular positive post power prank premium president press pretty price pride prime prince princess private pro problem
product productions professor profit project proof pulse punk pure purple puzzle quack queen quest quick quiet quiz race racing radio rage
rain rainbow random range rapid raw reaction reactions read ready real reality rebel recipe record red reel reset rest
retro return review reviews revolution rich ride right ring rise rising risk river road robert robot rock rocket roll room root rose
rough round royal rule run runner rush russia ryan sad safe saint sale sam same sand sarah saturday savage save school science
score scott scout screen sea search season second secret secrets see seed self senior sense serious set seven sex shadow shake shape share
shark sharp shield shift shine ship shock shoe shop short shot show side sigma signal silence silent silver simon simple sir sister
six skill skills skin sky sleep slice slow small smart smile smith smoke smooth snack snake snow soap soccer social society soft
solar soldier solid solo solution song sonic soul sound source south space spain spark special speed spider spike spirit splash
sport sports spot spring spy square squad stack stage star stars start state station stay steam steel step steve sticky still
stock stone stop storm story storm strange stranger strategy street strike strong student studio studios style sugar summer
sun sunday sunny super support sure surf surprise survival sweet swift switch sword system table tactical take talent tales
talk talks tank target taste taylor tea teacher team tech technology ted ten tennis test texas theory thing things think third thomas
three thunder tiger time tiny tip tips titan today together tom tony top total touch tour town toy toys track trade trader trading train
training trap trash travel treasure tree trend trending trick tricks trip triple trouble truck true trust truth try tuesday tune turbo turn turtle twin
two ultimate ultra uncle under union united unity universe university unknown up update upside urban vault vegas velvet verse vibe vibes victor
victory video view viking villain vince vintage violet viral virtual vision vital voice void volt vortex vote wake walk wall war warrior
wars water wave way wealth weather web wedding week weekend weird welcome west whale what wheel white why wild will
william wind window wine wing winner winter wise wish witch wolf woman women wonder wood word work workout world worlds
worldwide worship worth wrestling write writer wrong yard year yellow yes yoga you young your zebra zen zero zone zoo
""".split())
