"""AI Chat's "Attach a video": the checks and the rules, kept out of api.py.

A person attaches a video to an AI Chat message with the paperclip or by
dropping it on the panel. What travels is a LOCAL PATH from the native file
dialog or the drop: nothing is uploaded anywhere. The engine is the authority
on it, not the window:

* check_attachment() applies exactly Add videos' limits (POST /videos/local):
  picked_file() (local, not UNC, a regular file, one of the video suffixes),
  then ffprobe's video-stream check. It runs when the file is attached (the
  chip, POST /agent/attachment) and again inside /agent/chat, as the file may
  have changed or gone in between.
* attach_route() decides, with no model, the two common cases: an empty
  message, a plain clip request ("Clip this video, the robberies"), a topic
  that starts like one ("the robberies", "best clutch plays") or a one-word
  topic ("robberies") is queued by code with the words as the focus; a plain
  "open it in the editor" is opened by the window. Anything else goes to the
  model, which can only use the attached file (server/agent.py box_tools),
  never another path, and only for what the words ask (offers_queue,
  asks_for_editor): "summarize this video" or "oops wrong file" can't start
  a run or open the editor.

The path itself never reaches the model, the history or the logs: the model
is told the file's name and length (attached_line), which matters for a cloud
model, where a path like C:\\Users\\<name>\\... would leave the PC.

The LLM proposes, deterministic code disposes (CONTRIBUTING.md).
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from core.binaries import ffprobe
from core.paths import picked_file

# What Add videos and "Edit a file" accept (server/api.py uses this tuple too,
# so the two can never drift apart).
VIDEO_SUFFIXES = (".mp4", ".mov", ".mkv", ".webm", ".m4v", ".avi", ".flv", ".ts", ".mpg",
                  ".mpeg", ".wmv", ".m2ts", ".mts")

# The refusals, in plain words. The second is the sentence /videos/local
# itself gives, with a capital letter.
CANNOT_OPEN = "Clips Kitty can't open that file. Check that it is still there and that it is a video."
NOT_A_VIDEO = "That file doesn't look like a video."


class AttachRefused(Exception):
    """The attached file can't be used; `reason` is one plain sentence."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Attached:
    """A checked attachment. `path` is the resolved path: only code uses it."""

    path: Path
    name: str
    seconds: float
    width: int
    height: int

    def public(self) -> dict:
        """What the window gets back from the check (no path: it has it)."""
        from core import modes

        return {
            "name": self.name,
            "seconds": round(self.seconds, 2),
            "width": self.width,
            "height": self.height,
            "orientation": modes.orientation(self.width, self.height),
        }


def check_attachment(raw: str) -> Attached:
    """The attached file, checked with Add videos' limits, or AttachRefused.

    No size or length limit: Add videos has none. A file whose length can't
    be read is still accepted (as Add videos does); its seconds are 0."""
    picked = picked_file(str(raw or ""), VIDEO_SUFFIXES)
    if picked is None:
        raise AttachRefused(CANNOT_OPEN)
    src = picked[0]
    # The same probe as /videos/local: a video stream, which catches audio
    # files and anything else wearing a video's name.
    try:
        probe = subprocess.run(
            [ffprobe(), "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=codec_name", "-of", "csv=p=0", str(src)],
            capture_output=True, text=True, timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        raise AttachRefused(NOT_A_VIDEO) from None
    if probe.returncode != 0 or not probe.stdout.strip():
        raise AttachRefused(NOT_A_VIDEO)
    seconds = 0.0
    try:
        dur = subprocess.run(
            [ffprobe(), "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", str(src)],
            capture_output=True, text=True, timeout=60,
        )
        seconds = float(dur.stdout.strip() or 0)
    except (ValueError, OSError, subprocess.SubprocessError):
        seconds = 0.0
    from core import modes

    try:
        width, height = modes.probe_size(src)
    except Exception:
        width, height = 0, 0
    return Attached(path=src, name=src.name, seconds=max(0.0, seconds), width=width, height=height)


def minutes_of(seconds: float) -> int:
    """Whole minutes, at least 1, as the panel's "Made N Shorts" line says."""
    return max(1, round(float(seconds or 0) / 60))


def length_words(seconds: float) -> str:
    """'45 seconds' under a minute, else '12 minutes'."""
    s = float(seconds or 0)
    if 0 < s < 60:
        return f"{max(1, round(s))} seconds"
    m = minutes_of(s)
    return "1 minute" if m == 1 else f"{m} minutes"


# ---- the focus, from the person's words ---------------------------------------
#
# Ported from Clips Kitty Fire Kitty (hosted/chatRun.ts focusFromRequest), so
# the web page and the desktop read "Clip this video, the robberies" the same
# way. "it" and "that" are added to the words after the verb ("clip it").

_LEAD = re.compile(
    r"^\s*(?:please\s+)?(?:can you\s+|could you\s+)?"
    r"(?:(?:clip|cut|make\s+(?:shorts|clips)\s+(?:from|of|out\s+of)|make\s+(?:shorts|clips))"
    r"(?:\s+(?:this|my|the|it|that))?\s*(?:video|mp4|file|upload|clip|vod|stream)?\b"
    r"(?:\s*\b(?:in)?to\s+(?:shorts|clips))?"
    # "turn" is a clip request only with "into shorts/clips": "turn it off" is not.
    r"|turn\s+(?:(?:this|my|the|it|that)\s+)?(?:(?:video|mp4|file|upload|clip|vod|stream)\s+)?"
    r"(?:in)?to\s+(?:shorts|clips)\b)",
    re.IGNORECASE,
)
_JOINER = re.compile(
    r"^[\s,.:;!?\-]*(?:(?:and\s+)?(?:about|on|of|for|with|focus(?:ing)?\s+on|show(?:ing)?)\s+)?",
    re.IGNORECASE,
)
FOCUS_LIMIT = 300
# A polite ending is not part of the focus ("clip this please", "the kills for me").
_POLITE_END = re.compile(r"(?:[\s,]+(?:please|pls|plz|for\s+me|for\s+us|real\s+quick|quickly))+[\s.!]*$",
                         re.IGNORECASE)


def focus_from_request(text: str) -> str:
    """The clips' focus from the typed words. "Clip this video" alone, or
    nothing typed, means no focus (an empty string)."""
    words = " ".join(str(text or "").split())
    if not words:
        return ""
    lead = _LEAD.match(words)
    rest = _POLITE_END.sub("", " " + (words[lead.end():] if lead else words))
    rest = _JOINER.sub("", rest, count=1) if lead else rest
    rest = re.sub(r"[\s.!]+$", "", rest).strip()
    if re.fullmatch(r"(?:some\s+)?(?:shorts?|clips?)", rest, re.IGNORECASE):
        return ""  # "shorts" alone asks for clips; it is not what they are about
    return rest[:FOCUS_LIMIT]


# ---- who decides: code or the model ------------------------------------------

# Words that need the model: it has to choose a tool or an option. When in
# doubt, the model decides; these lists only keep the common, plain cases
# fast and the same every time.
_EDITOR_WORDS = r"edit|editor|editing|open|load"
_EFFECT_WORDS = (r"animation|animations|animate|effect|effects|lower third|title card|overlay|hyperframes|"
                 r"subscribe|intro|outro|transition|text on")
_OPTION_WORDS = (
    r"(?:captions?|subtitles?)\s+(?:on|off)|(?:no|without|with|turn\s+(?:on|off))\s+(?:the\s+)?(?:captions?|subtitles?)"
    r"|caption\s+(?:style|look|size|colou?r|position)|longer|long\s+clips|longform|long\s+form|16:9|horizontal"
    r"|landscape|podcast|vertical|gaming|split|sports?|soccer|football|basketball|watermark|logo|hashtags?"
    r"|max(?:imum)?|at\s+most|only\s+\d+|\d+\s*(?:clips|shorts)|\d+\s*(?:minutes?|mins?|seconds?|secs?)\s+(?:long|clips?)"
    r"|again|redo|retry|restart|once\s+more|one\s+more|force|9:16|portrait|square|1:1|4:5|widescreen|shape|aspect"
)
# A "no", a "not yet", a "thanks" or a time limit is never a topic: the model
# answers those (a negation queued as a topic would start a full GPU run).
_STOP_WORDS = (
    r"don[’']?t|dont|do\s+not|not|no|never|nothing|none|stop|stopped|cancel|wait|hold\s+(?:on|up)|yet|undo"
    r"|later|tomorrow|today|tonight|yesterday|now|soon|asap"
    r"|thanks|thank|thx|hi|hello|hey|ok|okay|yes|yeah|yep|nope"
    r"|first|last|only|just|minutes?|mins?|seconds?|secs?|hours?|hrs?|shorter|longer|start|end|beginning"
)
# Any verb other than "clip" needs the model. Applied to the topic only, after
# a plain clip request ("Make Shorts from this video") has been taken off.
_OTHER_VERBS = re.compile(
    r"\b(?:summari[sz]e[sd]?|summari[sz]ing|summary|translate[sd]?|translating|translation|describe[sd]?"
    r"|describing|explain(?:s|ed|ing)?|tell|say|delete[sd]?|deleting|remove[sd]?|removing|rename[sd]?"
    r"|renaming|add(?:s|ed|ing)?|make|makes|making|made|change[sd]?|changing|replace[sd]?|mute[sd]?"
    r"|speed|slow|trim(?:s|med|ming)?|crop(?:s|ped|ping)?|resize[sd]?|convert(?:s|ed|ing)?|export(?:s|ed|ing)?"
    r"|save[sd]?|download(?:s|ed|ing)?|send|share|give|find|list|transcribe[sd]?|transcript|play|fix|keep"
    r"|skip|help|do|does|did|can|could|would|should|will|is|are|was|were|clip|clips|cut|turn"
    r"|write|writes|writing|wrote|rate[sd]?|rating|score[sd]?|scoring|review(?:s|ed|ing)?|check(?:s|ed|ing)?"
    r"|watch(?:es|ed|ing)?|analy[sz]e[sd]?|analy[sz]ing|analysis|create[sd]?|creating|generate[sd]?|generating"
    r"|get|gets|got|getting|show|shows|showed|look|looks|looked|looking|use[sd]?|using|try|tries|tried"
    r"|trying|let|lets|put|go|pick|choose|upload)\b",
    re.IGNORECASE,
)
TOPIC_WORDS_LIMIT = 12
# Never a topic: a change of mind, a slip or a filler, queued as one, would
# start a full GPU run ("oops wrong file", "my bad").
_WAVER = re.compile(
    r"(?<![\w:])(?:wrong|oops|oop|whoops|sorry|mind|nevermind|nvm|forget|abort|quit|pause|ignore|nah|hmm+"
    r"|my\s+bad|scrap"
    r"|lol+|lmf?ao+|actually|instead|mistake|meant|test|testing|nothing|anything|whatever|idk|huh|um+|uh+)(?![\w:])",
    re.IGNORECASE,
)
# A whole message that is a remark, not a topic: "nice video", "good job",
# "different video", "other file", "wow".
_CHAT_WORDS = (r"nice|good|great|cool|awesome|amazing|perfect|sick|wow|omg|wtf|bruh|bye|goodbye|brb|sure|fine"
               r"|alright|done|cheers|lit|damn|ugh|rip|bet|ready|gg|different|other|another|new|same|right"
               r"|bad|sad|meh|sucks|love|hate|please|pls|plz|lgtm|sup|yo|np|k+|okk+|ty|tyty|tysm|thnx|idc|ngl"
               r"|ight|alr|bro|bros|dude|yessir|facts|asdf|wp|this|that|it")
_CHAT = re.compile(
    rf"^(?:(?:actually|so|all|a|an|the|my|this|that|very|really|such)\s+)*(?:{_CHAT_WORDS})?"
    rf"(?:\s+(?:{_CHAT_WORDS}))*"
    r"(?:\s+(?:video|videos|job|stream|one|work|clip|vod|stuff|file|mp4|upload|it|this|that))?[\s!.]*$",
    re.IGNORECASE)
# A topic never holds "it", "them" or "me": "erase it" and "kill it" are asks.
_PRONOUN = re.compile(r"(?<!of )\b(?:it|them|me|us|you)\b", re.IGNORECASE)
# A topic never names a file: "my other video", "the file in downloads" mean
# another file, which only the paperclip can attach.
_A_FILE = re.compile(
    r"\b(?:other|another|different|same|wrong|new)\s+(?:\w+\s+)?(?:video|videos|vod|stream|mp4|upload|one)\b"
    r"|\b(?:file|files|folder|desktop|downloads)\b", re.IGNORECASE)
# A typed path or file name means another file: the model answers that.
_PATHISH = re.compile(r"[A-Za-z]:[\\/]|\\\\|\w[\\/]\w|\w\.[A-Za-z][A-Za-z0-9]{1,3}\b")
# A rest after "clip this" that starts with "into" is a format ("into a gif",
# "into a trailer"), not a topic. "into shorts" is taken by _LEAD.
_INTO = re.compile(r"^\s*in\s*to\b", re.IGNORECASE)
_POST_WORDS = r"post|posts|posting|publish|upload\s+(?:it|them|to)|schedule|tiktok|youtube|instagram|reels|channel"
_QUESTION = re.compile(r"\?|^\s*(?:what|why|how|who|when|where|which)\b", re.IGNORECASE)
_NEEDS_MODEL = re.compile(
    rf"(?<![\w:])(?:{_EDITOR_WORDS}|{_EFFECT_WORDS}|{_OPTION_WORDS}|{_POST_WORDS}|{_STOP_WORDS})(?![\w:])|#",
    re.IGNORECASE)
_EDIT_START = re.compile(r"^\s*(?:please\s+)?(?:open|edit|put|load)\b", re.IGNORECASE)
_EDIT_NAMED = re.compile(r"\b(?:editor|edit)\b", re.IGNORECASE)
_NOT_EDIT = re.compile(
    rf"\b(?:clip|clips|shorts|cut|{_EFFECT_WORDS}|{_POST_WORDS})\b|#|\?", re.IGNORECASE)
_SHAPES = (
    (re.compile(r"\b(?:vertical|9:16|portrait)\b", re.IGNORECASE), "9:16"),
    (re.compile(r"\b(?:16:9|horizontal|landscape|widescreen)\b", re.IGNORECASE), "16:9"),
    (re.compile(r"\b(?:square|1:1)\b", re.IGNORECASE), "1:1"),
    (re.compile(r"\b4:5\b", re.IGNORECASE), "4:5"),
)
EDITOR_SHAPES = ("source", "16:9", "9:16", "1:1", "4:5")


def shape_from(text: str) -> str:
    """The editor shape the words ask for; "source" (the video's own) else."""
    for pattern, shape in _SHAPES:
        if pattern.search(text or ""):
            return shape
    return "source"


def attach_route(message: str) -> tuple[str, str]:
    """What to do with a message that carries a video, without a model:

    ("clip", focus)  only: an empty message; a plain clip request ("Clip this
                     video", "turn it into shorts") whose rest is empty or a
                     topic; or a bare topic ("car chases"). A topic is what
                     _is_topic accepts: 12 words or fewer, no verb, question,
                     "no", time word, slip, remark, thanks, path, pronoun,
                     option, editor, effect or posting word.
    ("edit", shape)  only "open it in the editor" (and a shape)
    ("model", "")    anything else: the model chooses, with the tools. That
                     includes every negation ("don't clip this yet"), every
                     other verb ("summarize", "turn it off"), shapes, time
                     words, thanks, a remark ("nice video"), a retry ("redo")
                     and a change of mind ("oops wrong file").

    Invariant: "clip" only when offers_queue(message) is true too, so code
    never starts a run the model would not even be offered.
    """
    words = " ".join(str(message or "").split())
    if not words:
        return ("clip", "")
    if _EDIT_START.search(words) and _EDIT_NAMED.search(words) and not _NOT_EDIT.search(words):
        return ("edit", shape_from(words))
    if _clips_by_code(words) and offers_queue(words):
        return ("clip", focus_from_request(words))
    return ("model", "")


def _clips_by_code(words: str) -> bool:
    if _QUESTION.search(words) or _NEEDS_MODEL.search(words) or _WAVER.search(words) or _PATHISH.search(words):
        return False
    lead = _LEAD.match(words)
    if not lead:
        one = words.split()
        if len(one) == 1 and len(re.sub(r"\W", "", one[0])) < 3:
            return False
        return _is_topic(words)
    rest = words[lead.end():]
    if _INTO.match(rest):
        return False
    topic = _JOINER.sub("", _POLITE_END.sub("", " " + rest), count=1).strip(" ,.!")
    return not topic or _is_topic(topic)


def _is_topic(words: str) -> bool:
    """What the clips should be about, and nothing else: the one rule both
    attach_route (code queues it) and offers_queue (the model may) use."""
    return (len(words.split()) <= TOPIC_WORDS_LIMIT and not _QUESTION.search(words)
            and not _OTHER_VERBS.search(words) and not _NO_QUEUE_OFFER.search(words)
            and not _WAVER.search(words) and not _CHAT.match(words)
            and not _PRONOUN.search(words) and not _PATHISH.search(words) and not _A_FILE.search(words))


# What the model may do with the attached file, from the person's words: the
# queue tool only when they ask for clips, Shorts, a cut or a focus, the
# editor only when they name it, editing or opening. Anything else ("summarize
# this video", "oops wrong file") is answered with neither tool.
_CLIP_ASK = re.compile(
    r"\b(?:clip|clips|clipped|clipping|shorts?|cut|cuts|cutting|highlights?|reels?|focus|focused|focusing"
    r"|queue|queued)\b",
    re.IGNORECASE,
)
_EDITOR_ASK = re.compile(r"\b(?:editor|edit|edits|editing|open|opens|opening|load)\b", re.IGNORECASE)


def asks_for_clips(message: str) -> bool:
    """Whether the words ask for clips from the attached video. An empty
    message means "Clip this video"."""
    words = " ".join(str(message or "").split())
    return not words or bool(_CLIP_ASK.search(words))


_NO_QUEUE_OFFER = re.compile(
    rf"(?<![\w:])(?:{_EDITOR_WORDS}|{_EFFECT_WORDS}|{_POST_WORDS}|{_STOP_WORDS})(?![\w:])|#",
    re.IGNORECASE)


def offers_queue(message: str) -> bool:
    """Whether the model is offered queue_local_file for this message: the
    words ask for clips, or they are only a topic (at most 12 words, no
    verb, no "no", no slip or remark), as the placeholder "What should the
    clips be about?" invites ("car chases")."""
    if asks_for_clips(message):
        return True
    return _is_topic(" ".join(str(message or "").split()))


def asks_for_editor(message: str) -> bool:
    """Whether the words ask to open the attached video in the editor."""
    return bool(_EDITOR_ASK.search(str(message or "")))


# ---- what the model is told ---------------------------------------------------


def attached_line(name: str, seconds: float, queue: bool = True, editor: bool = True) -> str:
    """The system line for the model while a video is attached: its name and
    length, never its path, and only the tools this message may use (queue,
    editor: what box_tools offered). Short lines, for a 4B model (N1/N2)."""
    name = " ".join(str(name or "").split())[:120] or "video"
    lines = [
        f'The person attached a video file to this message: "{name}", {length_words(seconds)} long. '
        "It is on their PC. You can't watch or hear it."
    ]
    if queue:
        lines.append("To make clips from it, call queue_local_file. Its file is filled in for you. Pass their "
                     "words about what the clips should be about as focus.")
    if editor:
        lines.append("To open it in the video editor, call open_attached_video.")
    if queue:
        lines.append("Animations can only go on clips that exist. If they also want effects, queue it, and say "
                     "that once the Shorts are made they can ask for the effect on them.")
    if not queue and not editor:
        lines.append("You already have this video: never ask them to upload it or for a link. They did not ask "
                     "for clips or the editor, so do neither and never say you did. You can't summarize or "
                     "describe it. Answer in one or two sentences, and say what you can do: make Shorts from it "
                     "(they say \"Clip this video\") or open it in the editor (\"Open it in the editor\").")
    return "\n".join(lines)


def earlier_video_line(title: str, video_id: str, clip_ids: list[int]) -> str:
    """The facts line for "these clips": the video attached earlier in this
    chat, and its clips, best first."""
    title = " ".join(str(title or "").split())[:120] or video_id
    if not clip_ids:
        return (f'The video attached earlier in this chat is "{title}", video_id {video_id}. '
                "It has no clips yet.")
    ids = ", ".join(str(i) for i in clip_ids[:20])
    return (f'The video attached earlier in this chat is "{title}", video_id {video_id}. '
            f"'These clips', 'its clips' or 'the Shorts' mean its clips, best first: clip_id {ids}. "
            "Use these ids; never pass the title as an id.")


# ---- reading the queue tool's answer ------------------------------------------

_QUEUED = re.compile(r"^Queued as job (\d+) \(video ([^)]*)\)")
_ALREADY_ID = re.compile(r'"video_id":\s*"([^"]+)"')
NOT_ATTACHED = ("Not done: to make clips from a file on this PC, attach it with the paperclip "
                "(Attach a video) below the chat.")
NOT_ASKED = ("Not done: the person did not ask for that in this message. Do not do it; tell them what "
             "you can do with the video.")
# /videos/local ran past the wait (an import that converts a long or old
# file): the engine still finishes it and adds the job. Never queued twice.
STILL_IMPORTING = "Still importing"
IMPORTING_LINE = "Clips Kitty is still adding this video. It will show on the Queue page when it is ready."
IMPORTING_TEXT = ("Still importing: Clips Kitty is still adding this video. It will show on the Queue page "
                  "when it is ready. Do not queue it again.")
ONCE = "Not done: this video was already queued in this reply (job {job}). Say so to the person."


def read_queue_result(text: str) -> dict:
    """The queue tool's answer as the panel's state: queued (job, video),
    already (the video), or refused (the reason, in plain words)."""
    text = str(text or "").strip()
    if text.startswith(STILL_IMPORTING):
        return {"state": "importing"}
    m = _QUEUED.match(text)
    if m:
        return {"state": "queued", "job_id": int(m.group(1)), "video_id": m.group(2)}
    if text.startswith("Not queued:") and '"already_processed": true' in text:
        found = _ALREADY_ID.search(text)
        return {"state": "already", "video_id": found.group(1) if found else ""}
    reason = re.sub(r"^(?:That was refused|Not queued|Not done):\s*", "", text).strip()
    return {"state": "refused", "reason": plain_reason(reason)}


def already_text(count: int) -> str:
    """The model's view of a video made before (the panel shows its own line
    and a Make clips again button)."""
    if count == 0:
        return ("Not queued: Clips Kitty went through this video before and found no Shorts in it. The person "
                "can press Make clips again under this reply. Pass force=true only if they asked to make them again.")
    shorts = "1 Short" if count == 1 else f"{count} Shorts"
    return (f"Not queued: Clips Kitty made {shorts} from this video before. They are in the Library. "
            "The person can press Make clips again under this reply. Pass force=true only if they "
            "asked to make them again.")


def name_of(raw: str) -> str:
    """A path's file name, as text only (nothing reads the disk)."""
    return re.split(r"[\\/]", str(raw or "").strip())[-1][:200]


def plain_reason(reason: str) -> str:
    """One sentence for the panel from the engine's refusal: a capital at the
    start, a full stop at the end, the em dash the engine uses as a comma."""
    reason = " ".join(str(reason or "").split()).replace(" \u2014 ", ", ").replace("\u2014", ", ")
    if not reason:
        return "Clips Kitty couldn't add it to the queue."
    reason = reason[0].upper() + reason[1:]
    return reason if reason[-1] in ".!?" else reason + "."
