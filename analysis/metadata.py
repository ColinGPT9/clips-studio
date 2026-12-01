"""LLM-generated upload metadata: title, description, hashtags.

Never fails the pipeline: any LLM misbehavior falls back to metadata
derived from the clip's hook and the source video title.
"""

import json
import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from core.models import ClipCandidate, Segment
from llm.base import LLMBackend, generate_json

PROMPT_PATH = Path(__file__).resolve().parent.parent / "config" / "prompts" / "metadata.txt"

MAX_TITLE_LEN = 95  # leave headroom under YouTube's 100-char limit

# The shapes metadata.txt and metadata_batch.txt ask for. A cloud model on the
# user's key is held to them (llm.base.generate_json); _parse still checks.
_METADATA_FIELDS = {
    "title": {"type": "string"},
    "description": {"type": "string"},
    "hashtags": {"type": "array", "items": {"type": "string"}},
}
METADATA_SCHEMA = {
    "type": "object",
    "properties": _METADATA_FIELDS,
    "required": ["title", "description", "hashtags"],
    "additionalProperties": False,
}
BATCH_SCHEMA = {
    "type": "object",
    "properties": {"items": {"type": "array", "items": {
        "type": "object",
        "properties": {"index": {"type": "integer"}, **_METADATA_FIELDS},
        "required": ["index", "title", "description", "hashtags"],
        "additionalProperties": False,
    }}},
    "required": ["items"],
    "additionalProperties": False,
}


@dataclass
class ClipMetadata:
    title: str
    description: str
    hashtags: list[str] = field(default_factory=list)


def generate_metadata(
    candidate: ClipCandidate,
    segments: list[Segment],
    video_title: str,
    llm: LLMBackend,
) -> ClipMetadata:
    clip_text = " ".join(
        s.text for s in segments if s.end > candidate.start and s.start < candidate.end
    )
    fallback = _fallback(candidate, video_title)
    if not clip_text:
        return fallback

    prompt = (
        PROMPT_PATH.read_text(encoding="utf-8")
        .replace("{video_title}", video_title)
        .replace("{clip_text}", clip_text)
    )
    try:
        raw = generate_json(llm, prompt, METADATA_SCHEMA)
        parsed = _parse(raw)
    except Exception:
        parsed = None
    if parsed is None:
        return fallback

    title = _clean_title(parsed.get("title", "")) or fallback.title
    description = str(parsed.get("description", "")).strip() or fallback.description
    hashtags = _clean_hashtags(parsed.get("hashtags", [])) or fallback.hashtags
    return ClipMetadata(title=title, description=description, hashtags=hashtags)


BATCH_PROMPT_PATH = Path(__file__).resolve().parent.parent / "config" / "prompts" / "metadata_batch.txt"


def generate_metadata_batch(
    candidates: list[ClipCandidate],
    segments: list[Segment],
    video_title: str,
    llm: LLMBackend,
    batch_size: int = 8,
    creator_context: str = "",
    rules: str = "",
) -> list[ClipMetadata]:
    """Metadata for ALL clips in a few LLM calls instead of one per clip —
    on a long stream this cuts dozens of model calls from the analysis time.
    Any clip the model skips or mangles falls back to hook-based metadata.
    creator_context (optional): learned facts about the creator — series
    names, running jokes, collaborators — for more accurate titles/hashtags.
    rules (optional): a sport's own rules for its clips' titles (basketball:
    which player to name); "" for every other job, whose prompt is unchanged."""
    results: list[ClipMetadata] = [_fallback(c, video_title) for c in candidates]
    template = BATCH_PROMPT_PATH.read_text(encoding="utf-8")
    if rules:
        template = template.replace("{clips}", "RULES FOR THESE CLIPS:\n" + rules + "\n\n{clips}")
    if creator_context:
        template = template.replace(
            "{clips}",
            "CREATOR CONTEXT (background knowledge — use for accuracy when relevant,"
            " never invent beyond it):\n" + creator_context + "\n\n{clips}",
        )

    for base in range(0, len(candidates), batch_size):
        batch = candidates[base : base + batch_size]
        blocks = []
        for i, c in enumerate(batch):
            text = _clip_text(c, segments)[:900]
            blocks.append(f"CLIP {i}{_scoreboard_note(c)}{_plugin_notes(c)}:\n{text or '(no speech)'}")
        prompt = (
            template.replace("{video_title}", video_title)
            .replace("{count}", str(len(batch)))
            .replace("{clips}", "\n\n".join(blocks))
        )
        try:
            data = _parse(generate_json(llm, prompt, BATCH_SCHEMA))
        except Exception:
            data = None
        if not data or not isinstance(data.get("items"), list):
            continue  # whole batch falls back
        for item in data["items"]:
            try:
                idx = int(item.get("index", -1))
            except (TypeError, ValueError):
                continue
            if not 0 <= idx < len(batch):
                continue
            fallback = results[base + idx]
            results[base + idx] = ClipMetadata(
                title=_clean_title(item.get("title", "")) or fallback.title,
                description=str(item.get("description", "")).strip() or fallback.description,
                hashtags=_clean_hashtags(item.get("hashtags", [])) or fallback.hashtags,
            )
    for c, m in zip(candidates, results):
        _earned(c, m)
    return results


_PERIODS = {"Q1": "1st quarter", "Q2": "2nd quarter", "Q3": "3rd quarter", "Q4": "4th quarter",
            "H1": "1st half", "H2": "2nd half", "OT": "overtime"}
_SCORE = re.compile(r"\bscore (\d+-\d+)")
# The points a score change was worth, as ScoreChange.label() writes it ("score 81-79 (SAS), +2").
_POINTS = re.compile(r"\bscore \d+-\d+(?: \([^)]*\))?, \+(\d)\b")
_CRUNCH = 120  # seconds left in the last quarter (or overtime) that make crunch time


def _crunch(c: ClipCandidate) -> bool | None:
    """Whether the scoreboard says a clip's moment came in crunch time: the
    last two minutes of the 4th quarter (or 2nd half) or overtime. None for
    a clip with no game clock read (every sport but basketball)."""
    when = str((c.subscores or {}).get("sport_when") or "")
    if not when:
        return None
    period, _, left = when.partition(" ")
    try:
        minutes, seconds = (int(x) for x in left.split(":"))
        return period in ("Q4", "H2", "OT") and minutes * 60 + seconds <= _CRUNCH
    except ValueError:
        return period in ("Q4", "H2", "OT")


def _scoreboard_note(c: ClipCandidate) -> str:
    """What the game's own scoreboard says about a clip's moment, for its
    title: the play, the team, the score in words (whose is whose and who
    leads), the quarter and the clock, and when it was not crunch time. On
    an NBA game the titles called a 3rd quarter put-back "Late-Game" and a
    shot with 11:30 left "Clutch". Only a sport that reads the game's clock
    (basketball) sets one; "" for every other clip, whose prompt is
    unchanged."""
    crunch = _crunch(c)
    if crunch is None:
        return ""
    s = c.subscores or {}
    period, _, left = str(s["sport_when"]).partition(" ")
    play = str(s.get("sport_label") or "a play")
    team = str(s.get("sport_team") or "")
    context = str(s.get("sport_context") or "")
    why = str(s.get("sport_why") or "")
    score, points = _SCORE.search(why), _POINTS.search(why)
    # Its points: on an NBA game a "Step-back" two was described as a three.
    words = [play + (f" ({points.group(1)} points)" if points else "") + (f" by {team}" if team else "")]
    # The score only with whose is whose: "making it 97-86" alone had the
    # titles put the team the commentary named ahead, the wrong one.
    if score and not context and team:
        words[0] += f", making it {score.group(1)}"
    if context:
        words.append(context)
    if points:
        # Who scored, as the commentary says it (sports/basketball/commentary.py):
        # left to the model, a three went to the player who passed for it.
        player = str(s.get("sport_player") or "")
        words.append(f"the commentary says {player} scored it" if player
                     else "the commentary doesn't say who scored it")
    words.append(_PERIODS.get(period, period) + (f" with {left} left" if left else ""))
    if not crunch:
        words.append("not crunch time, so not clutch or late-game")
    return " (the scoreboard: " + "; ".join(words) + ")"


# A note as plugins/steps.py keeps it: the same rules as the SDK's
# host.clean_note, here so analysis/ never imports plugins/.
_NOTE_LEN = 160
_NOTES_LEN = 400
_LINK = re.compile(r"(?:https?://|\bwww\.)\S+", re.IGNORECASE)


def _one_line(text: str) -> str:
    """A plugin's note on one line: control characters removed, links taken
    out, whitespace and newlines collapsed, cut to 160 characters."""
    kept = "".join(ch for ch in str(text or "") if ch.isspace() or unicodedata.category(ch) != "Cc")
    return " ".join(_LINK.sub(" ", " ".join(kept.split())).split())[:_NOTE_LEN].rstrip()


def _plugin_notes(c: ClipCandidate) -> str:
    """What Marketplace plugins said happens in a clip's moment (plugins/steps.py),
    for its title. "" for every clip without notes, whose prompt is unchanged."""
    seen, parts = set(), []
    for n in (c.subscores or {}).get("plugin_notes") or []:
        text = _one_line(str(n.get("text") or "")) if isinstance(n, dict) else ""
        if text and text not in seen:
            seen.add(text)
            parts.append(text)
    if not parts:
        return ""
    return (" (notes from Marketplace plugins about this moment, background only,"
            " never invent beyond them: " + "; ".join(parts)[:_NOTES_LEN] + ")")


def _clip_text(c: ClipCandidate, segments: list[Segment]) -> str:
    """What is said in a clip, for its title: the sentences it overlaps. A
    clip with a game clock read (basketball) gets only the words said inside
    it: a highlights package's commentary runs on from play to play, and on
    an NBA game the sentences around 12 s clips had the titles name players
    from the plays before and after them."""
    if _crunch(c) is None:
        return " ".join(s.text for s in segments if s.end > c.start and s.start < c.end)
    words = []
    for s in segments:
        if s.end <= c.start or s.start >= c.end:
            continue
        if not s.words:
            words.append(s.text)
            continue
        words += [w["word"] for w in s.words if c.start <= (w["start"] + w["end"]) / 2 <= c.end]
    return " ".join(words)


# What only crunch time earns. On an NBA game, with the note saying it wasn't
# crunch time, a 2nd-quarter basket was still titled "Clutch", one with 7:49
# left "Late-Game" and a three at +12 "Game-Changing".
_CLUTCH = re.compile(r"\b(?:clutch|late[- ]game|crunch[- ]time|game[- ]changing)\b[ \t]*", re.IGNORECASE)


def _earned(c: ClipCandidate, metadata: ClipMetadata) -> None:
    """A title and description that don't call a clip clutch (or
    late-game, crunch-time, game-changing) when the scoreboard says it
    wasn't crunch time. Every other clip as written."""
    if _crunch(c) is not False:
        return
    title = re.sub(r"\s{2,}", " ", _CLUTCH.sub("", metadata.title)).strip()
    metadata.title = title if re.search(r"\w", title) else (_clean_title(c.hook) or metadata.title)
    metadata.description = re.sub(r"[ \t]{2,}", " ", _CLUTCH.sub("", metadata.description)).strip()


def _fallback(candidate: ClipCandidate, video_title: str) -> ClipMetadata:
    """What a clip carries when the model could not write its metadata.

    No description and no hashtags. This used to be "Clip from: <video title>"
    with #clips, and every clip of a video whose metadata failed got that same
    caption: seven TikTok posts went out reading "Clip from: my brother exposes
    me… #clips" and were flagged as unoriginal content, which is exactly what a
    caption announcing a repost invites. The title still comes from the hook,
    and the creator's and required hashtags are added where they always were.
    """
    title = _clean_title(candidate.hook) or _clean_title(video_title) or "Clip"
    return ClipMetadata(title=title, description="", hashtags=[])


def _parse(raw: str) -> dict | None:
    text = raw.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start == -1 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _clean_title(title: str) -> str:
    title = re.sub(r"[<>]", "", str(title)).strip().strip('"')
    return title[:MAX_TITLE_LEN].strip()


def _clean_hashtags(tags) -> list[str]:
    """One hashtag per entry, at most five.

    The model sometimes answers with several run together in one string,
    "#creatorname#drama#apology", and keeping that as one tag put it into
    posts as a single unreadable hashtag. Split on every # and every space.
    """
    if not isinstance(tags, list):
        return []
    cleaned: list[str] = []
    for entry in tags:
        for part in re.split(r"[#\s]+", str(entry).lower()):
            word = re.sub(r"[^\w]", "", part)
            tag = f"#{word}"
            if word and tag != "#shorts" and tag not in cleaned:
                cleaned.append(tag)
    return cleaned[:5]


_HOOK_BATCH_SCHEMA = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"index": {"type": "integer"}, "hook": {"type": "string"}},
                "required": ["index", "hook"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["items"],
    "additionalProperties": False,
}


def _abbreviate_hook_numbers(text: str) -> str:
    """Abbreviate spelled-out or comma-separated dollar amounts into compact
    forms like `$290K` / `$1M` and strip redundant `DOLLARS` wording."""
    t = str(text or "")
    # Common spelled-out million/thousand phrases emitted by small local LLMs
    spelled_hundred_k = re.compile(
        r"\b(?:(ONE|TWO|THREE|FOUR|FIVE|SIX|SEVEN|EIGHT|NINE|A)\s+HUNDRED\s+"
        r"(?:(TEN|TWENTY|THIRTY|FORTY|FIFTY|SIXTY|SEVENTY|EIGHTY|NINETY)\s+)?"
        r"THOUSAND(?:\s+DOLLARS?)?)\b",
        re.IGNORECASE,
    )
    _num_map = {
        "A": 1, "ONE": 1, "TWO": 2, "THREE": 3, "FOUR": 4,
        "FIVE": 5, "SIX": 6, "SEVEN": 7, "EIGHT": 8, "NINE": 9,
        "TEN": 10, "TWENTY": 20, "THIRTY": 30, "FORTY": 40, "FIFTY": 50,
        "SIXTY": 60, "SEVENTY": 70, "EIGHTY": 80, "NINETY": 90,
    }

    def _sub_hk(m: re.Match) -> str:
        h = _num_map.get(m.group(1).upper(), 0) * 100
        tens = _num_map.get((m.group(2) or "").upper(), 0)
        return f"${h + tens}K"

    t = spelled_hundred_k.sub(_sub_hk, t)

    # "$200,000" / "200,000 DOLLARS" -> "$200K", "$1,500,000" -> "$1.5M"
    def _sub_digits(m: re.Match) -> str:
        has_dollar = bool(m.group(1))
        num_str = m.group(2).replace(",", "")
        has_dollars_word = bool(m.group(3))
        try:
            val = int(num_str)
        except ValueError:
            return m.group(0)
        if val >= 1_000_000 and val % 100_000 == 0:
            short = f"{val / 1_000_000:g}M"
        elif val >= 1_000 and val % 1_000 == 0:
            short = f"{val // 1_000}K"
        else:
            short = f"{val:,}"
        prefix = "$" if (has_dollar or has_dollars_word) else ""
        return f"{prefix}{short}"

    t = re.sub(
        r"(\$)?\b(\d{1,3}(?:,\d{3})+|\d{4,})\b(\s+DOLLARS?)?",
        _sub_digits,
        t,
        flags=re.IGNORECASE,
    )
    # Collapse "$200K DOLLARS" -> "$200K"
    t = re.sub(r"(\$\d+(?:\.\d+)?[KM]?)\s+DOLLARS?\b", r"\1", t, flags=re.IGNORECASE)
    return t


def _clean_hook_banner(text: str, max_words: int = 5) -> str:
    """Format a punchy 3-5 word uppercase curiosity pill banner."""
    cleaned = re.sub(r"[<>\"'{}]", "", _abbreviate_hook_numbers(text)).strip()
    words = [w for w in cleaned.split() if w]
    if len(words) > max_words:
        words = words[:max_words]
    out = " ".join(words).upper().strip()
    if len(out) > 34:
        # Trim cleanly on a word boundary instead of chopping mid-word
        trimmed: list[str] = []
        for w in out.split():
            cand = " ".join([*trimmed, w])
            if len(cand) <= 32 or not trimmed:
                trimmed.append(w)
            else:
                break
        out = " ".join(trimmed)
    return out


def _fallback_hook_banner(candidate: ClipCandidate, meta: ClipMetadata | None = None) -> str:
    raw = (candidate.hook or (meta.title if meta else "") or "WATCH THIS CLIP").strip()
    return _clean_hook_banner(raw, max_words=5) or "WATCH THIS CLIP"


def generate_hook_banners_batch(
    candidates: list[ClipCandidate],
    segments: list[Segment],
    metas: list[ClipMetadata],
    llm: LLMBackend,
    batch_size: int = 8,
) -> list[str]:
    """Generate a punchy 3-5 word uppercase curiosity hook banner per clip."""
    banners = [_fallback_hook_banner(c, m) for c, m in zip(candidates, metas)]
    for base in range(0, len(candidates), batch_size):
        batch = candidates[base : base + batch_size]
        blocks = []
        for i, c in enumerate(batch):
            text = _clip_text(c, segments)[:600]
            blocks.append(f"CLIP {i}:\n{text or '(no speech)'}")
        prompt = (
            "Write a short 3 to 5 word UPPERCASE curiosity hook title for the top of each vertical gaming/reaction clip.\n"
            "Examples: KAI LOST $500K?! | $100K ONE HEIST | 6 STARS IN VICE CITY | BANNED FOR THIS?! | STUCK IN CUTSCENE\n"
            "Rules:\n"
            "- 3-5 words MAX (under 28 characters) so it stays crisp and centered.\n"
            "- ALWAYS abbreviate money & big numbers as compact digits ($290K not TWO HUNDRED NINETY THOUSAND DOLLARS; $29K not 29,000 DOLLARS).\n"
            "- Focus on high-curiosity stakes/reactions grounded in the transcript; no hashtags, no quotes.\n"
            'Respond ONLY with valid JSON: {"items": [{"index": 0, "hook": "..."}]}\n\n'
            + "\n\n".join(blocks)
        )
        try:
            raw = generate_json(llm, prompt, _HOOK_BATCH_SCHEMA)
            parsed = _parse(raw)
        except Exception:
            parsed = None
        items = (parsed or {}).get("items") if isinstance(parsed, dict) else None
        if not isinstance(items, list):
            continue
        for entry in items:
            if not isinstance(entry, dict):
                continue
            try:
                idx = int(entry["index"])
            except (KeyError, TypeError, ValueError):
                continue
            if 0 <= idx < len(batch):
                cleaned = _clean_hook_banner(entry.get("hook", ""))
                if cleaned:
                    banners[base + idx] = cleaned
    return banners
