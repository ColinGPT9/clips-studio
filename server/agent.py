"""The assistant behind the app's Gemma box.

Type "clip this stream, then upload them an hour apart with #mychannel" and a
local model works out which of the engine's own tools to call, in order, and
does it. The tools are exactly the ones server/mcp.py exposes to outside
agents: one list, one set of descriptions, one place to fix a mistake.

Three rules hold it together.

**Posting is not something the model can do.** The tools that post or
schedule (HUMAN_ONLY) are never offered here, and queue_video's
publish_when_done is never taken from the model. The model may build a plan;
the window shows it as a card, and posting takes a person pressing its button.
Thirty posts cannot be taken back, so the confirmation is structural rather
than a matter of the model behaving. (The MCP server, for outside agents,
still offers all of them: this rule is the box's.)

**It needs a model that can call tools.** Gemma 4 can; the app's default
gemma3:4b cannot, and neither can gemma:7b. Ollama reports this per model, so
the box says which model it is using and says plainly when none can, instead of
producing a confident answer having called nothing.

**Nothing here does the work itself.** Every step is a call to the local API,
the same one the window uses. The model decides what to call and in what order;
the engine still processes video, renders clips and talks to YouTube.
"""

import json
import re

from llm.manager import download_gb

# The model gets a handful of turns to reach an answer. Enough for "find the
# video, list its clips, plan the uploads"; short enough that a model looping on
# itself stops rather than running until the user gives up.
MAX_TURNS = 8
TOOL_OUTPUT_LIMIT = 4000
# What the box says when a model answers with nothing at all.
NO_ANSWER = "The model didn't answer that time. Try again, or ask for one thing at a time."

# Never offered to the model, and refused if it calls one anyway.
#
# This was empty from 2026-09-22 ("it should do what i told it to do"), so
# "process this and publish them all" posted with no click. The plan Colin
# approved on 2026-11-25 for the box puts posting behind the plan card again:
# the model plans (publish_plan, schedule_clips_plan), the window shows the
# card, and the person's click on it posts. The model is told so in plain
# words, so the second half of a request is never dropped in silence.
HUMAN_ONLY: set[str] = {"publish_plan_execute", "schedule_clips_execute", "uploadpost_publish"}

# The planning tools whose structured result the window turns into a card.
PLAN_TOOLS = ("publish_plan", "schedule_clips_plan")

# AI Chat's reply when its plan card has channels to tick. The window says it
# in its own language (lib/assistantChat.ts planLine).
PLAN_LINE = ("The plan is on the card below. Nothing has been posted yet. "
             "It goes to the channels on the card, when you press its button.")

# queue_video's argument for "publish when processing finishes". Taken out of
# what the model sees and out of what it sends: it would post with no click.
DEFERRED_PUBLISH = "publish_when_done"

# What the model is told when it reaches for posting.
NEEDS_CLICK = (
    "Not done: posting needs the person's click on the plan card in the app. "
    "Call publish_plan (YouTube) or schedule_clips_plan (other platforms) so the "
    "card shows, and tell them to press its button. If the clips are still being "
    "made, tell them to ask again once they are done."
)

SYSTEM = (
    "You drive Clips Kitty, a local video clipping app, through its tools.\n"
    "NEVER ask the person for something you can look up. If they describe a "
    "video by its subject or title, call list_videos and match it yourself. If "
    "you need clip ids, call list_clips. Asking for an id you could have "
    "fetched is a failure.\n"
    # "schedule my clips 5 a day" came back as "which clip or video ids?",
    # which a person never knows.
    "When they ask about, post or schedule 'my clips' without naming a "
    "video, call list_videos and use the newest finished one (the first "
    "marked done). If none is finished, or two could be meant, ask which "
    "video by its title. Never ask the person for an id of any kind.\n"
    "Work in steps: call a tool, read the result, call the next one. A request "
    "with two halves needs at least two calls.\n"
    "Processing a video takes tens of minutes: queue it, report the job id, and "
    "do not wait for it.\n"
    "When they say how they want the clips, pass it as arguments rather than "
    "mentioning it in your reply: captions on or off and how they look, "
    "longer clips, a watermark by name, podcast footage, or a horizontal "
    "longform video. Ignoring one silently gives them the wrong render.\n"
    "To publish or schedule, call publish_plan (YouTube) or schedule_clips_plan "
    "(other platforms) and describe what it returns. You cannot post: the app "
    "shows the plan as a card and the person presses its button. Say so.\n"
    "If they ask you to process a video AND publish it, the clips do not exist "
    "yet when you queue the job. Queue it, then say that once the clips are "
    "made they can ask you to plan the posts.\n"
    "If they want particular hashtags on every clip, pass hashtags to "
    "queue_video. Adding them afterwards clip by clip is not the way.\n"
    "When they say what the clips should be about or include (a topic, a "
    "moment, a time range, funny moments), pass their words as focus to "
    "queue_video or queue_local_file. It adds weight to those moments and "
    "never removes others.\n"
    "Never drop part of a request in silence. If you cannot do something they "
    "asked for, say which part and why, in the same reply.\n"
    "Keep answers short and concrete.\n"
    # The box shows text as it comes: Markdown reached the person as raw
    # stars, and "check job_status(job_id=5)" told them to run a function.
    "Write plain sentences for a person, not a developer: no Markdown at all "
    "(no ** or * for bold or bullets, no # headings, no backticks, no tables). "
    "For a list, put each item on its own line. Never name a tool, a function "
    "or its arguments: say what you did, or what they can do in the app, "
    "like 'the Queue page shows its progress'.\n"
    # N1/N2/N5/N6 (2026-11-30): short lines, for a 4B model.
    "To animate a clip: find an effect with hyperframes_catalog, then add_animation with that "
    "effect. Leave duration out unless they give a length. For their own words on screen (a lower "
    "third, a title), pick an effect marked text and put their words in its variables.\n"
    "An animation added on the Editor page shows in its preview at once. Never tell them to "
    "save or export to see it.\n"
    "To change an animation already added, use change_animation or add_animation with "
    "replace_last; for a new one, leave replace_last out. Never say you added, changed or fixed something unless a tool did it in this turn.\n"
    # The voice-over tool (voice-over design C7): a clear ask only, the
    # person's own voice unless they name one, never twice.
    "For a voice-over, call make_voiceover only when they gave the words or a clear topic to write "
    "them from; otherwise ask what it should say. Leave voice out unless they named one. If it is "
    "refused, say why and do not call it again in this reply; if they ask again later, try again.\n"
    # bb:voice-1 V8: "draft a 20 second voice-over script for this clip and
    # add it" got "please give me the words" from gemma4:e4b every time.
    "When they ask you to write or draft the voice-over for a clip, you write it, never ask them for "
    "the words: read what the clip says with clip_captions, write the script about it (about 2.5 "
    "words a second of the length they asked, one short sentence per line), then call make_voiceover "
    "with it."
)

# The tools that only read: a reply after them alone changed nothing. Each
# name is a real tool in server/mcp.py TOOLS (tests/test_agent_honesty.py).
READ_ONLY = frozenset({
    "list_videos", "list_clips", "job_status", "queue_status", "engine_status", "hyperframes_catalog",
    "hyperframes_guide", "youtube_status", "woopsocial_status", "publish_plan", "schedule_clips_plan", "uploadpost_status",
    "uploadpost_result", "publish_status", "clip_posts", "clip_captions",
})
# A tool result that says nothing changed (a refusal, a suggestion list).
_NOTHING_CHANGED = re.compile(
    r"^(?:That was refused|Already tried in this reply|Not done|Not queued|Nothing was added|Nothing was changed|Nothing to change|That did not work|There is no tool|"
    r"No ready-made effect|The AI model on this PC picks|Missing argument|The engine refused|Could not reach|This clip isn't open|"
    r"That animation was|Clip \d+ has no animations|The animations in this clip came with)", re.IGNORECASE)

# N4: gemma4:e4b sometimes writes its tool call inside its thinking and ends the
# turn empty. One nudge got the real call (diag-chat probe2/ask1nudge-a.json).
NUDGE = ("You did not call a tool or answer. If a tool does what was asked, call it now. Otherwise answer "
         "in one or two plain sentences.")

# N6: a reply that says it changed something when no tool did (his reply 4,
# "I am adjusting the animation now", with no call). review:anim finding 3
# measured the false alarms and misses this pattern set avoids.
_CLAIM_VERBS = (r"added|adjusted|adjusting|applied|re-?applied|reapplying|applying|updated|updating|changed|"
                r"changing|extended|extending|moved|moving|removed|removing|deleted|retimed|"
                r"created|creating|re-?ran|re-?run|queued|scheduled|fixed|fixing|replaced|replacing|adding|"
                # Comparative and resize verbs: "I've increased the rain intensity"
                # (check:anim-r2 S-A, review:anim-r2 A1).
                r"increased|increasing|decreased|decreasing|raised|raising|lowered|lowering|boosted|boosting|"
                r"reduced|reducing|intensified|amplified|bumped\s+(?:it\s+|them\s+)?up|thickened|doubled|tripled|lengthened|lengthening|shortened|"
                r"stretched|stretching|swapped|swapping|switched|resized|enlarged|tweaked|modified|"
                r"turned\s+(?:it\s+|them\s+)?(?:up|down)|sped\s+(?:it\s+)?up|slowed(?:\s+(?:it\s+)?down)?|"
                r"turned\b(?=[^.!?\n]{0,30}\b(?:up|down)\b)")
_COMPARATIVE = (r"bigger|larger|longer|brighter|heavier|stronger|denser|thicker|shorter|smaller|faster|slower|"
                r"lighter|darker|softer|clearer|more\s+\w+|less\s+\w+")
# made/put/set only with something in the app after them: "I made a short
# list" or "I set up a plan, press Confirm" is not a change (review:anim R2).
_OBJECT_VERBS = r"made|making|put|set"
_APP_OBJECT = (r"(?:layer|animation|effect|overlay|rain|snow|drops?|droplets|leak|it|them|clip)\b(?!\s+together)")
_PROMISE_VERBS = r"add|adjust|apply|re-?apply|update|change|extend|move|remove|delete|retime|make|create|fix|put|replace"
CHANGE_CLAIM = re.compile(
    r"\bI(?:'ve|’ve| have| am|'m|’m)?\s+(?:now\s+|just\s+|also\s+|successfully\s+|already\s+)?(?:" + _CLAIM_VERBS + r")\b"
    r"|\bI(?:'ve|’ve| have)?\s+(?:now\s+|just\s+|also\s+)?(?:" + _OBJECT_VERBS + r")\s+(?:the\s+|your\s+|a\s+|an\s+)?"
    r"(?:[\w-]+\s+){0,2}?" + _APP_OBJECT +
    r"|\bI(?:'ll|’ll| will)\s+(?:now\s+|just\s+|go ahead and\s+)?(?:" + _PROMISE_VERBS + r")\b"
    r"|\bI(?:'ve|’ve| have)?\s+(?:now\s+|just\s+|also\s+)?(?:gave|given)\s+(?:the\s+|your\s+|it\s+|them\s+)?"
    r"(?:[\w-]+\s+){0,2}?(?:more|less|extra)\b"
    # "I've given you more options below" is an answer (review:anim-r3).
    r"(?!\s+(?:options?|choices|details|info|information|ideas|examples|ways|help|context|tips|words)\b)"
    r"|\b(?:is|are|has been|have been|was|were|will be)\s+(?:now\s+)?(?:added|applied|updated|changed|"
    r"extended|adjusted|removed|correctly added|lengthened|shortened|stretched|increased|decreased|boosted|"
    r"reduced|swapped|replaced|moved|retimed|resized|intensified|amplified|thickened|doubled|"
    r"made\s+(?:" + _COMPARATIVE + r")|set\s+to\s+(?:cover|run|span|last|play|fill))\b"
    r"|\bnow (?:spans?|covers?|runs|lasts|continues|goes|plays|fills|on the (?:whole|entire|full))\b"
    r"|\b(?:" + _COMPARATIVE + r") now\b"
    r"|\b(?:is|are|looks?|seems?)\s+now\s+(?:much\s+|far\s+|a\s+(?:lot|bit|little)\s+)?(?:" + _COMPARATIVE + r")\b"
    r"|\b(?:should|will) now (?:be|show|appear|run|play)\b"
    r"|^\s*(?:all\s+)?done\b|^\s*all\s+set\b",
    re.IGNORECASE)
# Not a claim: after if/once/before/when ("once it is added"), or right after a
# negation ("so nothing was added", "Nothing was changed": review:anim R2).
# "No problem", "No worries" and "Not a problem" are not negations, comma or
# not ("No worries I've added ...": review:anim-r2 A1).
_CLAIM_BEFORE = re.compile(r"\b(?:if|once|before|when|whenever|after|unless|ask me|tell me)\b[^.!?\n]*$"
                           # "You can add more drops now", "drag its end to make
                           # it longer now": what can be done (review:anim-r3).
                           r"|\b(?:can|could|may|might|would|to)\b(?:\s+[\w'’]+){0,2}\s*$"
                           r"|(?:\b(?:not|no|nothing|never|none)\b(?!\s+(?:problem|worries|worry|trouble|sweat)\b)"
                           r"(?!\s+a\s+problem\b)|n't|n’t)(?:\s+[\w'’]+){0,2}\s*$", re.IGNORECASE)
_CLAIM_AFTER = re.compile(r"^\s*(?:nothing|no\b|none\b|not\b)|^[^.!?\n]*\b(?:earlier|before|last reply|"
                          r"previous reply|first reply|second reply|already did)\b"
                          # "it is added as a layer once you confirm" (review:anim-r2 A8)
                          r"|^[^.!?\n]*\b(?:once|when|after|if|unless)\s+(?:you|they)\b"
                          # History and reasons, not this reply's change: "The old
                          # editor was replaced by Clips Kitty Editor", "Rain was
                          # removed from the list of ...", "Clips are made faster
                          # now that the GPU is used" (review:anim-r3).
                          r"|^\s+by\s+(?!me\b)|^\s+from\s+the\s+(?:list|catalog|menu|options)\b"
                          r"|^\s*now\s+that\b|^\s+that\s+(?:the|it|you|i|we)\b", re.IGNORECASE)
# The question part of a sentence: "I've added the rain, does that look
# better?" keeps "I've added the rain" for the check (review:anim-r2 A1).
_QUESTION_CLAUSE = re.compile(r"(?:,|;|:|\s[-–—])\s*(?=[^,;:]*\?\s*$)")
# What a person says when they want something in the app changed, and what a
# reply says when it refuses or asks back (review:anim-r2 A1, the stronger check).
ASKS_CHANGE = re.compile(
    r"\b(?:add|make|put|change|remove|delete|replace|swap|extend|lengthen|shorten|stretch|move|retime|"
    r"increase|decrease|turn\s+(?:it\s+)?(?:up|down)|speed\s+up|slow\s+down|apply|animate|"
    r"heavier|lighter|longer|shorter|bigger|smaller|denser|thicker|brighter|darker|stronger|faster|slower|"
    r"whole\s+(?:clip|video)|throughout)\b", re.IGNORECASE)
_ASKS_QUESTION = re.compile(r"^\s*(?:how|what|why|which|where|when|who|does|do|is|are|was|were|did)\b", re.IGNORECASE)
_REFUSES_OR_ASKS = re.compile(
    r"\?|\b(?:can't|cannot|can’t|couldn't|couldn’t|unable|not able|no ready-made|there is no|there's no|"
    r"don't have|do not have|isn't|wasn't|refused|nothing was|not added|not changed|didn't|did not|"
    r"won't|already)\b", re.IGNORECASE)
CHECK_ASKED = ("They asked for a change, but no tool ran in this reply, so nothing in the app changed. If a tool "
               "does what they asked, call it now. If none can, tell them so in one or two plain sentences. "
               "Never say something changed unless a tool changed it. Write to the person, not about this note.")
CHECK = ("No tool ran in this turn, so nothing in the app changed, but your reply says it did. If they asked "
         "for a change and no tool did it, call the tool now; if they asked a question, answer it and call "
         "nothing. Write to the person, not about this note.")
# After a tool refused the change: the reply should say why, never try the
# same thing again (a second 70-190 s render with the same refusal, R2).
CHECK_REFUSED = ("Your reply says something changed, but the tool refused it, so nothing in the app changed. "
                 "Tell them in one or two plain sentences what was refused and why. Call nothing.")
NOTHING_CHANGED_LINE = "Nothing was changed in the app for this reply."
# The second look at a reply after which nothing changed (fix-1205, his
# click-through on Dec 5: after two failed animation tries, "cut the first two
# seconds of this clip" got "I've trimmed the beginning of the clip." with no
# tool call). The patterns above know only the words seen before; this asks
# the model itself, in a short call of its own with no tools and no thinking,
# whether the reply says something was done. Asked only when the turn's own
# structure says nothing changed (no tool that changes things ran, or each was
# refused, and no plan card), so a real change is never second-guessed.
JUDGE_SYSTEM = (
    "You check one reply from the assistant of a video app. Nothing in the app was changed while that "
    "reply was written: no clip, video, animation, job or post. Answer did=true when the reply tells the "
    "person that the assistant did, made or changed something in the app in this reply, or that it is "
    "doing it now. Answer did=false when it only answers a question, explains, describes what the "
    "person can do, asks something back, says it can't or didn't do it, or tells what an earlier reply "
    "did."
)
JUDGE_FORMAT = {"type": "object", "properties": {"did": {"type": "boolean"}}, "required": ["did"]}
# How long the second look may take before the reply goes out unchecked by it.
JUDGE_TIMEOUT = 20


def judge_prompt(message: str, reply: str) -> list[dict]:
    """The second look's own short chat: the person's words and the reply."""
    return [{"role": "system", "content": JUDGE_SYSTEM},
            {"role": "user", "content": f"The person wrote:\n{str(message or '')[:1500]}\n\n"
                                        f"The assistant replied:\n{str(reply or '')[:1500]}"}]


def judge_answer(content: str) -> bool | None:
    """The second look's answer: True (the reply claims a change), False, or
    None when it can't be read (the reply then goes out as it is)."""
    try:
        got = json.loads(content or "")
    except ValueError:
        return None
    did = got.get("did") if isinstance(got, dict) else None
    return did if isinstance(did, bool) else None


# The words of the editing tools (kitty_editor/chat_tools.py), looked for only
# while those tools are offered: "I cut the first 3 seconds" and "I muted it"
# are claims there, and a cloud model has no second look. "The clip is muted"
# may answer "is it muted?", so a plain "is" is none.
_WAS = r"\b(?:(?:is|are)\s+now|has\s+been|have\s+been|was|were)\s+(?:now\s+|successfully\s+)?"
EDIT_CLAIM = re.compile(
    r"\bI(?:'ve|’ve| have)?\s+(?:now\s+|just\s+|also\s+|successfully\s+|already\s+)?"
    r"(?:cut|trimmed|split|muted|unmuted|silenced|undid|undone|took|taken|sped|slowed|halved|titled)\b"
    r"|" + _WAS + r"(?:cut|trimmed|split|muted|unmuted|silenced|deleted|undone|taken\s+back|halved|"
    r"sped\s+up|slowed\s+down)\b"
    r"|\bvolume\s+(?:is\s+now|has\s+been|was)\b|\bnow\s+(?:muted|silent|starts?|ends?)\b",
    re.IGNORECASE)
# One look back after an edit, with what the app sees in the project: half of
# "cut the first 3 seconds and mute it" was left out about one time in two.
# A stretch it cuts again is no change (chat_tools.py CUT_ALREADY), and the new
# length is left out: its times are still the ones the person asked in.
# What the model writes after it is never shown.
DONE_NOTE = ('Their last message was: "{asked}" Done in the editor so far: {done} Compare the two. If they asked for something '
             "more that is not in this list, call the tools for that now. Never do anything they did not ask for, and "
             "nothing twice. If it is all done, answer: Done.")
# "Split it at 10": there is no tool for it, and the model is told what to say
# (chat_tools.py LINE_SPLIT). A reply with that key in it gets these words.
SPLIT_KEY = re.compile(r"\bctrl\s*\+\s*b\b", re.IGNORECASE)
SPLIT_BY_HAND = ("AI Chat can't split the video without cutting something out. In the editor, put the playhead where you want "
                 "the split and press Ctrl+B.")
# gemma4:e4b asks for "the clip's ID" about one time in ten, with the one video
# they can mean open in front of them.
WHICH_NUDGE = ("They mean the whole video open in the editor; you have its pieces. If they said what to change, do it "
               "now with the editing tools. If they did not, call nothing. Write to the person, not about this note.")
_ASKS_WHICH = re.compile(r"\b(?:which|what)\s+(?:clip|video|piece|segment|part)\b|\bclip(?:'s|’s)?\s+id\b", re.IGNORECASE)
# The model failed (twice, on this PC) after a tool had changed something.
STOPPED_AFTER = "The AI model stopped there, so anything else you asked for wasn't done."
TOO_MANY_STEPS = "I stopped there: the rest took too many steps."
# What the message asks of the open video: a short look of its own, before the
# model gets the tools. "Undo that" is then done by the app (offered as a tool,
# gemma4:e4b left it out 17 times in 24 in a longer chat), and a reply after an
# ask for an edit that changed nothing always says so, whatever its wording.
SORTS = ("undo", "edit", "other")
# Under a reply that did nothing about an edit while no video is open: gemma4:e4b
# said "I cannot cut the beginning of the video" and never why.
OPEN_FIRST = "To change a clip you already have, open it in the editor first (press Edit on it), then ask again."
SORT_SYSTEM = (
    "You sort one message a person wrote to the assistant of a video editor. Answer with one word. "
    "undo: the message says to undo, revert or take back what the assistant did last, or to go back to how it was "
    "before. "
    "edit: they tell it to do one or more things to the video: cut, change, add, remove, mute or make something. "
    "Nothing about undoing. "
    "other: a question, thanks, a greeting, or something that is not about changing this video, like posting it. "
    'Answer as JSON: {"wants": "..."}')
# Asked only after "undo": gemma4:e4b sorts "how do I undo something?" there
# too, and one look with all the answers took "cut the start and mute it" for
# an undo and something more.
UNDO_SYSTEM = (
    "A person wrote to the assistant of a video editor. Answer with one word. "
    'undo: they want the assistant to undo its last change now, and nothing else ("undo that", "can you undo it?", '
    '"please go back"). '
    'undo_and_more: they want it to undo its last change now and then do something else too ("undo that and mute it"). '
    "question: they want to know something and nothing should be undone now "
    '("how do I undo?", "did you undo it?", "can I undo this later?"). '
    'no_undo: they do not ask to undo anything, they ask for a new change ("cut the start and mute it"). '
    'Answer as JSON: {"kind": "..."}')
UNDO_KINDS = {"undo": "undo", "undo_and_more": "undo_more", "question": "other", "no_undo": "edit"}


def _one_of(key: str, words) -> dict:
    return {"type": "object", "properties": {key: {"type": "string", "enum": list(words)}}, "required": [key]}


# Longer than the second look's: this call may be the one that loads the model.
SORT_TIMEOUT = 180


def _asked(message: str, asked_back: str = "") -> str:
    """The message for a short question; `asked_back`: the question it
    answers, if it does."""
    before = f"The assistant had asked:\n{asked_back[:500]}\n" if asked_back else ""
    return f"{before}The person wrote:\n{str(message or '')[:1500]}"


def sort_message(message: str, look, elsewhere: bool = False, asked_back: str = "") -> str | None:
    """One of SORTS or "undo_more" (undo, then something else); None when the
    answer can't be read. `look(prompt, shape)` asks the model; `elsewhere`:
    the last change was not on the video, or there is none."""
    def asked(system: str, key: str, words) -> str | None:
        text = look([{"role": "system", "content": system},
                     {"role": "user", "content": _asked(message, asked_back)}], _one_of(key, words))
        m = re.search(rf'"{key}"\s*:\s*"(' + "|".join(words) + r')"', text or "")
        return m.group(1) if m else None

    wants = asked(SORT_SYSTEM, "wants", SORTS)
    if wants != "undo" or elsewhere:
        return "other" if wants == "undo" else wants
    return UNDO_KINDS.get(asked(UNDO_SYSTEM, "kind", UNDO_KINDS))


# Asked before anything is cut: whether they ask for a part to go at all. The
# two looks below only know "gone" and "left", so for "speed up the last 5
# seconds" both agreed with a cut of those 5, and "cut it at 10 seconds" (a
# split) lost all that comes after. Asked for every kind of change, not only
# "does a part go?": with one answer, "trim the first 4 seconds" and "make it 5
# seconds shorter" were the same to gemma4:e4b.
KINDS = ("remove", "split", "shorter", "speed", "sound", "title", "other")
KIND_SYSTEM = (
    "A person told the assistant of a video editor to change a video. What do they ask for? List each kind they ask for, and "
    "no other. "
    'remove: a part they name should be gone, or only a part they name should be left ("cut 4 to 9", "trim the first 3 '
    'seconds", "keep only 4 to 9", "take 2 seconds off each end", "everything but the last 5 seconds can go"), or where it '
    'should start or end ("start at 4 seconds"). '
    'split: it should be divided at one moment, with nothing gone ("split it at 10", "cut it at 10 seconds"). '
    'shorter: it should get shorter, and they do not say which part goes ("make it 5 seconds shorter", "cut it down to 15 '
    'seconds"). '
    "speed: faster or slower. sound: volume or mute. title: words on the video. other: anything else, like a fade, a zoom or "
    'music. Answer as JSON: {"asks": ["..."]}')
KIND_SHAPE = {"type": "object", "required": ["asks"], "properties": {
    "asks": {"type": "array", "minItems": 1, "maxItems": 4, "items": {"type": "string", "enum": list(KINDS)}}}}


def kinds_asked(message: str, asked_back: str, look) -> list[str] | None:
    """Which of KINDS the message asks for; None when the answer can't be read."""
    text = look([{"role": "system", "content": KIND_SYSTEM}, {"role": "user", "content": _asked(message, asked_back)}], KIND_SHAPE)
    try:
        return [x for x in json.loads(re.search(r"\{.*\}", text or "", re.S).group(0))["asks"] if x in KINDS] or None
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


# Asked before a title or an animation is added, changed or taken off, and of an
# ask for an edit after which nothing changed: what it is about. gemma4:e4b took
# an animation off for "remove the title" and said the title was gone, and put
# a second title over the first for "make the title red".
ACTS = ("new_title", "change_title", "remove_title", "remove_animation", "captions", "cut", "silence", "zoom", "music",
        "sound", "speed", "save", "post", "question", "other")
ACTS_SYSTEM = (
    "A person told the assistant of a video editor what to do with the open video. {there} It has captions too. What do they "
    "ask for? List each kind they ask for, and no other. "
    'new_title: words on the video that are not there yet ("add a title that says GG", "put WOW on the screen", "write NICE at '
    '5 seconds"). '
    'change_title: a title that is there should say, look, stand or last otherwise ("make the title red", "change the title to '
    'GG", "make it say WOW", "move it to the top", "show it for 5 seconds"). '
    'remove_title: a title that is there should go ("remove the title", "take the text off", "lose the words"). '
    "remove_animation: an animation or overlay that is there should go. "
    'captions: the captions or subtitles should go, move or look otherwise ("remove the captions", "make the subtitles '
    'yellow"); they are no title and no animation. '
    'cut: a part of the video itself should go, or only a part should stay, or it should get shorter ("cut the first 3 '
    'seconds"). '
    "silence: pauses or quiet parts should go. zoom: zoom in or out. music: add or change music. sound: volume or mute. "
    "speed: faster or slower. save: save, export or download it. post: publish it somewhere. "
    'question: they only want to know something, like how to do it by themselves ("how do I make the title red?"). '
    "other: anything else. "
    'Answer as JSON: {{"asks": ["..."]}}')
ACTS_SHAPE = {"type": "object", "required": ["asks"], "properties": {
    "asks": {"type": "array", "minItems": 1, "maxItems": 4, "items": {"type": "string", "enum": list(ACTS)}}}}


def on_the_video(editing) -> str:
    """The titles and animations of the open video, in a sentence each."""
    def has(what: str, names: list[str]) -> str:
        if not names:
            return f"It has no {what}."
        said = ", ".join(f'"{n}"' for n in names[:8])
        return f"It has one {what}: {said}." if len(names) == 1 else f"It has these {what}s: {said}."

    from kitty_editor.chat_titles import words_of

    titles, animations = [words_of(c) for c in editing.titles()], [a["name"] for a in editing.animations()]
    if not titles and not animations:
        return "It has no title and no animation."
    return f"{has('title', titles)} {has('animation', animations)}" if animations else has("title", titles)


def _talk(message: str, asked_back: str = "", first: str = "") -> str:
    """The message for the short questions about titles: with `asked_back`,
    the question it answers, and `first`, the ask that question was about."""
    if not asked_back:
        return _asked(message)
    return (f"The person wrote:\n{first[:500]}\nThe assistant asked back:\n{asked_back[:500]}\n"
            f"The person answered:\n{str(message or '')[:1500]}")


def acts_asked(said: str, there: str, look) -> set[str] | None:
    """Which of ACTS is asked for in `said` (_talk); None when the answer
    can't be read."""
    text = look([{"role": "system", "content": ACTS_SYSTEM.format(there=there)}, {"role": "user", "content": said}], ACTS_SHAPE)
    try:
        return {x for x in json.loads(re.search(r"\{.*\}", text or "", re.S).group(0))["asks"] if x in ACTS} or None
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


# Asked when a new title was read in the message and the video has one: "make it
# say GG EVERYONE" put a second title over the first.
MORE_SYSTEM = (
    "A video shows a title (words over the picture). A person told the assistant of a video editor something about words on the "
    "video. {there} Do they want the title that is there to say something else, or do they want one more title? "
    'other_words: it should say something else from now on ("make it say WOW", "it should say WOW", "can it say WOW?"). '
    'one_more: they want to add, put, write or make a title ("add a title that says WOW", "put WOW on the screen", "write WOW '
    'at 5 seconds"). Answer as JSON: {{"title": "..."}}')


def other_words(said: str, titles: list[str], look) -> bool:
    """Whether the words in the message are for the title that is there."""
    named = ", ".join(f'"{t}"' for t in titles[:8])
    there = f"The titles there: {named}." if len(titles) > 1 else f"The title there says {named}."
    text = look([{"role": "system", "content": MORE_SYSTEM.format(there=there)}, {"role": "user", "content": said}],
                _one_of("title", ("other_words", "one_more")))
    return bool(re.search(r'"title"\s*:\s*"other_words"', text or ""))


# With several titles: first whether the message says which. Asked for the
# number alone, "make the title red" was the one that is red.
WHICH_SYSTEM = (
    "A video has {n} titles (words shown over the picture). A person told the assistant of a video editor to change or remove "
    "titles. Do they say which title they mean? "
    'all: they mean every title ("remove both titles", "make the titles red", "delete all titles"). '
    'one: they say which by its place in the row, its time, its words, or how it looks now ("the second title", "the title at '
    '5 seconds", "the blue one"). '
    'not_said: only "the title", "that title" or "it" ("remove the title", "no title", "make the title red", "move the title to '
    'the top", "show the title for 4 seconds", "start the title at 8 seconds"): how it should look, where it should go and when '
    "it should show do not say which. "
    'Answer as JSON: {{"which": "..."}}')
NUMBER_SYSTEM = (
    "The video has these titles:\n{rows}\nA person told the assistant of a video editor to change or remove one or more of "
    "them. Which numbers do they mean? Answer with every number they mean. "
    'Answer as JSON: {{"titles": [1]}}')


def titles_meant(message: str, said: str, titles: list[dict], new: str, look) -> list[str]:
    """The ids of the titles a change or a removal is about: the only one,
    those whose words the message says, else what the model reads in it. []
    when it doesn't say which. `new`: the words a title should get."""
    from kitty_editor.chat_titles import by_words, rows, words_of

    if len(titles) < 2:
        return [c["id"] for c in titles]
    found = by_words(titles, message, new)
    if found and len({words_of(c).casefold() for c in found}) == len(found):        # not two that say the same
        return [c["id"] for c in found]
    said = [{"role": "user", "content": said}]
    text = look([{"role": "system", "content": WHICH_SYSTEM.format(n=len(titles))}, *said], _one_of("which", ("all", "one", "not_said")))
    m = re.search(r'"which"\s*:\s*"(all|one|not_said)"', text or "")
    if m is None or m.group(1) == "not_said":
        return []
    if m.group(1) == "all":
        return [c["id"] for c in titles]
    numbered = "\n".join(f"{n}: {row}" for n, row in enumerate(rows(titles), 1))
    text = look([{"role": "system", "content": NUMBER_SYSTEM.format(rows=numbered)}, *said], {
        "type": "object", "required": ["titles"], "properties": {"titles": {
            "type": "array", "minItems": 1, "maxItems": len(titles),
            "items": {"type": "integer", "enum": list(range(1, len(titles) + 1))}}}})
    try:
        picked = {int(n) for n in json.loads(re.search(r"\{.*\}", text or "", re.S).group(0))["titles"]}
    except (AttributeError, KeyError, TypeError, ValueError):
        return []
    # All of them is no answer to "which one".
    return [c["id"] for n, c in enumerate(titles, 1) if n in picked] if len(picked) < len(titles) else []


# Asked before a title is added whose words the person did not write.
WORDS_SYSTEM = (
    "A person told the assistant of a video editor to put a title on a video. Do they say which words the title should show? "
    'yes: "add a title that says GG", "put WOW on it", "titre: BRAVO". no: "add a title", "add a red title at the top". '
    'Answer as JSON: {"words": "yes"} or {"words": "no"}')


def words_given(said: str, look) -> bool:
    """Whether the person gave a new title's words. Those of the call say
    nothing about it: for "add a title" they were "add a title"."""
    text = look([{"role": "system", "content": WORDS_SYSTEM}, {"role": "user", "content": said}],
                _one_of("words", ("yes", "no")))
    return not re.search(r'"words"\s*:\s*"no"', text or "")


# Asked when a title was asked for and the model called nothing: gemma4:e4b
# left out one in five ("add a title that says GG at 10 seconds"). First which
# settings, then those alone: asked for all at once, it filled in every one.
WISH_KINDS_SYSTEM = (
    "A person told the assistant of a video editor {what}. {there} Which of these do they say something about? List each one "
    'they do, and no other. words: the text it should show ("change it to GG", "that says GG"). color: its colour. size: '
    "bigger or smaller. place: where on the picture it should be (top, middle, bottom, higher, lower). start: from which second "
    'on it should show ("at 5 seconds"). seconds: how long it should show ("for 6 seconds", "2 seconds longer"). else: anything '
    'else, like bold, a font, an outline, an effect, or nothing clear ("make it look better", "add a title"). '
    'Answer as JSON: {{"about": ["..."]}}')
WISH_SYSTEM = "A person told the assistant of a video editor {what}. {there} What do they want? {keys} Answer as JSON."
WISHES = {"words": ("words: the {new}text the title should show, exactly as they wrote it.", {"type": "string"}),
          "color": ("color: the colour it should have, in English, or its code.", {"type": "string"}),
          "size": ("size: bigger, much bigger, smaller or much smaller.",
                   {"type": "string", "enum": ["bigger", "much bigger", "smaller", "much smaller"]}),
          "place": ("place: top, middle or bottom.", {"type": "string", "enum": ["top", "middle", "bottom"]}),
          "start": ("start: the second of the video it should start at.", {"type": "number"}),
          "seconds": ("seconds: for how many seconds it should show in all.", {"type": "number"})}


def title_wished(said: str, title: str, length: float, look) -> dict | None:
    """What a title should be like, as title_change takes it: the one in the
    row `title`, or a new one with "". None when the answer can't be read."""
    what, there = (("how a title in the video should change", f"The title now: {title}.") if title
                   else ("to put a new title on the video", f"The video is {length:.0f} s long."))

    def ask(system: str, shape: dict) -> dict:
        text = look([{"role": "system", "content": system}, {"role": "user", "content": said}], shape)
        return json.loads(re.search(r"\{.*\}", text or "", re.S).group(0))

    try:
        about = ask(WISH_KINDS_SYSTEM.format(what=what, there=there), {"type": "object", "required": ["about"], "properties": {
            "about": {"type": "array", "minItems": 1, "maxItems": 6, "items": {"type": "string", "enum": [*WISHES, "else"]}}}})["about"]
        # A new title has words, and a time in the message is where it starts
        # when nothing else is.
        timed = not title and not {"start", "seconds"} & set(about) and _seconds_said(said.rpartition("\n")[2])
        keys = [k for k in WISHES if k in about or (not title and (k == "words" or (k == "start" and timed)))]
        if not keys:
            return {}
        said_so = " ".join(WISHES[k][0].format(new="new ") if k == "words" and title else WISHES[k][0].format(new="") for k in keys)
        got = ask(WISH_SYSTEM.format(what=what, there=there, keys=said_so),
                  {"type": "object", "required": keys, "properties": {k: WISHES[k][1] for k in keys}})
        if timed and "start" not in about:              # the 5 of "TOP 5" is no time
            numbers = _any(_seconds_said(said.rpartition("\n")[2].replace(str(got.get("words") or "\n"), " ")))
            if not any(_same(float(got.get("start") or 0), n) for n in numbers):
                got.pop("start", None)
        return {k: got[k] for k in keys if got.get(k) not in ("", None)}
    except (AttributeError, KeyError, TypeError, ValueError):
        return None


WHAT_WORDS = 'What should the title say? Say it like: add a title that says LETS GO.'


def about_title(question: str) -> bool:
    """Whether the app itself asked this, about a title."""
    from kitty_editor.chat_titles import NO_TITLE_BUT, WHICH_CHANGE, WHICH_GOES

    return any(q.partition("{")[0] in question for q in (WHICH_CHANGE, WHICH_GOES, NO_TITLE_BUT, WHAT_WORDS))


# For the model, when it reaches for the wrong one of these tools.
WANTS_CHANGE = "Not done: they want the title that is there to be different, not one more title. Call title_change."
WANTS_NEW = "Not done: they want one more title. Call title_add."
WANTS_IT_OFF = "Not done: they want the animation that is in the video removed. Call remove_animations."
NOT_ABOUT_TITLE = "Not done: they did not ask for that title to change or go. Do only what they asked, or tell them what you can't do."
NOT_AN_ANIMATION = ("Not done: they did not ask for an animation to go, so none was removed. Do only what they asked, or tell "
                    "them what you can't do.")
ONLY_ASKED = "Not done: they only asked a question. Change nothing. Answer it in one or two short sentences."
# What AI Chat can't do in the editor, and where it is done.
BY_HAND = {
    "zoom": "AI Chat can't zoom. You can do it in the editor: click the video on the timeline and change its scale in the Inspector.",
    "captions": ("AI Chat can't change the captions. You can do it in the editor: click a caption on the timeline and change it "
                 "in the Inspector."),
    "silence": ('AI Chat can\'t find the quiet parts by itself. Say the times to cut, like "cut 4 to 6 seconds", or cut them by '
                "hand in the editor."),
    "music": "AI Chat can't add music. In the editor you can import your own music file and put it on the timeline.",
    "save": ("The project saves itself. To put your changes in the clip in your Library, press Save at the top right of the "
             "editor."),
}
SAVE_FILE = "The project saves itself. To make a video file of it, press Export at the top right of the editor."


# Asked before the first cut of a reply: gemma4:e4b sometimes sends the part
# to keep ("keep only 4 to 9"), or the other side of the cut ("chop off the
# last 5 seconds" as 0 to 20). Asked for the times alone, it knows them.
# Shown its own cut and asked "is this right?", it said yes to everything.
# It is not told how long the video is: with that it worked out "the last 5
# seconds" itself, of 21.92 as from 17.92 every time, and the cut of all that
# is before 16.92 went through. It is asked for every part: with room for one,
# "the first and the last 2 seconds" came back as what lies between them. The
# example with two parts stands by itself: among those of "cut", nine asks of
# 77 with one part were read wrong instead of six, more of them "keep".
# "Trimmed away" is for "trim the first 4 seconds", read as 4 to the end by both
# looks; as one more example of "cut" it turned "everything but" asks around.
CUT_SYSTEM = (
    "A person told the assistant of a video editor to change a video. Do they name what to cut away, or what to keep? "
    "Answer with says and parts: every part they name, with its from and to in seconds. How long the video is isn't known, "
    "so count back from its end below zero, and to 0 is its end: the last 5 seconds are from -5 to 0, everything after 12 "
    "is from 12 to 0. "
    'says "cut": what they name should be gone, cut or trimmed away ("cut 4 to 9", "cut out 4 to 9", "chop off the last 5 seconds", '
    '"cut everything after 12"). '
    'says "keep": what they name is all that should be left ("keep only 4 to 9", "cut everything except 4 to 9", '
    '"cut everything but the last 8 seconds"). '
    'Often it is one part. "The first 3 and the last 5 seconds" are two: 0 to 3, and -5 to 0. '
    'Answer as JSON: {"says": "...", "parts": [{"from": 0, "to": 0}]}')
CUT_SHAPE = {"type": "object", "required": ["says", "parts"], "properties": {
    "says": {"type": "string", "enum": ["cut", "keep"]},
    "parts": {"type": "array", "minItems": 1, "maxItems": 6, "items": {
        "type": "object", "required": ["from", "to"], "properties": {"from": {"type": "number"}, "to": {"type": "number"}}}}}}
CUT_SLACK = 0.25    # seconds two edges may differ by and still be the same one
# Asked first of a message without a digit: "cut the outro" names no time, and
# asked for its parts gemma4:e4b gave the last 5 seconds, its example.
TIME_SYSTEM = (
    "A person told the assistant of a video editor to change a video. Do they say a time or a number of seconds, in digits "
    'or in words ("the last ten seconds", "the first second")? Answer as JSON: {"time": "yes"} or {"time": "no"}')


def cut_named(message: str, asked_back: str, whole: float, look) -> tuple[bool, list[tuple[float, float]]] | None:
    """The parts the message names: (to keep?, [(from, to), ...]); None when
    it names no time, or the answer can't be meant like that. `asked_back`:
    the question it answers, if it does; `whole`: the video's length, to
    count from its end."""
    said = _asked(message, asked_back)
    if not re.search(r"\d", said):              # a digit of any script
        timed = look([{"role": "system", "content": TIME_SYSTEM}, {"role": "user", "content": said}], _one_of("time", ("yes", "no")))
        if re.search(r'"time"\s*:\s*"no"', timed or ""):
            return None
    text = look([{"role": "system", "content": CUT_SYSTEM}, {"role": "user", "content": said}], CUT_SHAPE)
    try:
        got = json.loads(re.search(r"\{.*\}", text or "", re.S).group(0))
        keep, named = {"keep": True, "cut": False}[got["says"]], [(float(p["from"]), float(p["to"])) for p in got["parts"]]
    except (AttributeError, KeyError, TypeError, ValueError):
        return None
    named = sorted((a + whole if a < 0 else a, b + whole if b < 0 or b == 0 != a else min(b, whole)) for a, b in named if a < whole)
    if not named or not all(0 <= a < b for a, b in named):
        return None
    parts = named[:1]
    for a, b in named[1:]:
        if a <= parts[-1][1]:                   # they touch or overlap: one part
            parts[-1] = (parts[-1][0], max(b, parts[-1][1]))
        else:
            parts.append((a, b))
    return (keep, parts) if rest_of(parts, whole) else None


def rest_of(parts: list[tuple[float, float]], whole: float) -> list[tuple[float, float]]:
    """What the video holds beside these parts."""
    edges = [0.0, *(x for part in parts for x in part), whole]
    return [(a, b) for a, b in zip(edges[::2], edges[1::2]) if b - a > CUT_SLACK]


def wrong_side(named: tuple[bool, list[tuple[float, float]]], a: float, b: float) -> str:
    """Whether the cut from a to b takes what the named parts say must stay
    (a part to keep, or more than the parts to cut): "" for no, "some" when
    the rest of the cut is meant to go, "all" when none of it is."""
    keep, parts = named
    inside = sum(max(0.0, min(b, end) - max(a, start)) for start, end in parts)
    stays = inside if keep else b - a - inside
    # A second more than the part to cut goes through: the numbers of the cut
    # are the message's, while "les 6 dernieres secondes" was read as 5 here.
    room = CUT_SLACK if keep else max(CUT_SLACK, min(1.0, inside / 4) + 0.05)       # one of 21.92 s is a hair more than 1
    return "" if stays <= room else "some" if b - a - stays > CUT_SLACK else "all"


def _same(a: float, b: float) -> bool:
    return abs(a - b) <= CUT_SLACK


def _seconds_said(text: str) -> list[set[float]]:
    """What each number the person wrote can mean: seconds or minutes, 1:30 as
    90, "5,5" also as two. For checking a time against the message, never for
    reading it."""
    said = [{int(m) * 60.0 + int(sec)} for m, sec in re.findall(r"(\d+):(\d\d)", text)]
    for n in re.findall(r"\d+(?:[.,]\d+)?", re.sub(r"\d+:\d\d", " ", text)):
        said.append({x * by for x in map(float, {n.replace(",", "."), *n.split(",")}) for by in (1, 60)})
    return said


def who_cuts(takes: list[tuple[float, float]], goes: list[tuple[float, float]], a: float, b: float, whole: float,
             said: list[set[float]]) -> str:
    """The message's parts to go were read as `goes`, and the model's cut from
    a to b means `takes` of them. "app": every time in those is the message's
    or the cut's own, so the app cuts them, whole (of "everything except the
    last 6 seconds can go" the model cut 7.4 of 11.4 s). "model": the cut has
    a time the reading lacks (it was read in part, or as 5 instead of 6), so
    the cut is made as it is. "": neither's times are the message's."""
    theirs, own = _inner((x for part in takes for x in part), whole), _inner((a, b), whole)
    if unread(goes, a, b, whole, said):
        return "model"
    if all(_among(y, [*_any(said), *own], whole) for y in theirs):
        return "app"
    return "model" if all(any(_same(x, y) for y in theirs) for x in own) else ""


def unread(goes: list[tuple[float, float]], a: float, b: float, whole: float, said: list[set[float]]) -> bool:
    """Whether the cut from a to b has a time of the message that `goes`, the
    parts read from it, doesn't have. A number they do have says nothing: in
    a video that is 3 s shorter by now, "the last 4" may end 3 s too early."""
    theirs = _inner((x for part in goes for x in part), whole)
    missing = [one for one in said if not any(_among(y, one, whole) for y in theirs)]
    return any(_among(x, _any(missing), whole) and not any(_same(x, y) for y in theirs) for x in _inner((a, b), whole))


def _overlap(part: tuple[float, float], a: float, b: float) -> float:
    return min(part[1], b) - max(part[0], a)


def _any(said: list[set[float]]) -> set[float]:
    return set().union(*said)


def _inner(times, whole: float) -> list[float]:
    return [x for x in times if not _same(x, 0) and not _same(x, whole)]


def _among(x: float, times, whole: float) -> bool:
    """Whether x is one of `times`, counted from either end of the video."""
    return any(abs(x - n) <= 0.05 or abs(whole - x - n) <= 0.05 for n in times)


# Asked whenever a part was read, also when the cut fits it: of "everything
# except the first 8 seconds can go" the first look and the model's cut had the
# same mistake, and those 8 went. Asked in other words, about what is left,
# gemma4:e4b's mistakes are other ones. When both looks agree, a cut that fits
# is made and one beside the parts is wrong; when they don't, nothing is cut
# and the person gets both ways to say it. That is also so when only some of
# the cut is wrong: the edges differ, and this question says nothing about them.
# What both looks agree on is then cut by the app itself, by the times read
# here (who_cuts): the model's own were wrong more often than either look.
GONE_SYSTEM = (
    "A person told the assistant of a video editor to change a video. It is about one part of the video: {part}. When the "
    "change is made, is that part gone, or is it the only part that is left? "
    'Answer as JSON: {{"part": "gone"}} or {{"part": "left"}}')


def in_words(start: float, end: float, whole: float) -> str:
    """A part of the video as a person says it: "the last 5 seconds"."""
    def seconds(which: str, n: float) -> str:
        return f"the {which} second" if f"{n:g}" == "1" else f"the {which} {n:g} seconds"

    start, end, last = round(start, 2), round(end, 2), round(whole - start, 2)
    if _same(end, whole):       # "after 12", not "the last 19.92": the shorter one is likely theirs
        return seconds("last", last) if len(f"{last:g}") <= len(f"{start:g}") else f"the part after {start:g} seconds"
    if _same(start, 0):
        return seconds("first", end)
    return f"the part from {start:g} to {end:g} seconds"


def _and(words: list[str]) -> str:
    return " and ".join(filter(None, (", ".join(words[:-1]), words[-1])))


def _which_part(text: str) -> str:
    """The app's own line about a cut that wasn't made (WHICH_PART), as it
    stands in a reply; "" without one."""
    from kitty_editor.chat_tools import WHICH_PART

    start = WHICH_PART.partition("{part}")[0]
    return next((line for line in str(text or "").splitlines() if line.startswith(start)), "")


def _line_part(parts: list[tuple[float, float]], whole: float) -> str:
    """What WHICH_PART names: these parts, or what lies beside them when that
    is said in shorter numbers ("the last 6 seconds", not "the first 11.42")."""
    named, beside = (_and([in_words(a, b, whole) for a, b in some]) for some in (parts, rest_of(parts, whole)))
    long, short = (len(re.sub(r"[^\d.]", "", words)) for words in (named, beside))
    return beside if short < long else named


def _offered(message: str, part: str) -> bool | None:
    """Whether `message` is, word for word, what WHICH_PART says to write for
    `part`: True for its "keep only", False for its "cut", None for neither."""
    from kitty_editor.chat_tools import WHICH_PART

    def plain(text: str) -> str:
        return " ".join(re.sub("[\"'\u201c\u201d\u2018\u2019]", "", text).casefold().split()).rstrip(" .")

    cut, keep = map(plain, re.findall('"([^"]+)"', WHICH_PART.format(part=part)))
    return {cut: False, keep: True}.get(plain(message))


def part_gone(message: str, asked_back: str, part: str, look) -> bool | None:
    """Whether `part` (in_words, or several) is what the message wants gone;
    False when it is all that should be left, None when the answer can't be read."""
    text = look([{"role": "system", "content": GONE_SYSTEM.format(part=part)},
                 {"role": "user", "content": _asked(message, asked_back)}], _one_of("part", ("gone", "left")))
    m = re.search(r'"part"\s*:\s*"(gone|left)"', text or "")
    return m.group(1) == "gone" if m else None


def fold_edits(history: list[dict], names) -> tuple[list[dict], str]:
    """The chat without the exchanges that edited the open video (or changed
    nothing), and one line that tells them. As plain talk ("mute it", "The
    sound is off") they taught gemma4:e4b to answer without calling a tool,
    more with every edit; the timeline it gets shows the video as it is."""
    kept: list[dict] = []
    told: list[str] = []
    history = list(history or ())
    for m in history:
        text = str(m.get("content") or "").strip()
        open_cut = _which_part(text)
        waits = m is history[-1] and open_cut       # the new message may answer it
        if m.get("role") == "assistant" and kept and kept[-1].get("role") == "user" and not waits:
            tools = {s.get("tool") for s in m.get("steps") or () if isinstance(s, dict) and s.get("ok", True)}
            if tools & set(names):
                asked = " ".join(str(kept.pop().get("content") or "").split())
                told.append(f'"{asked[:200]}" ({" ".join(text.replace(open_cut, "").split())[:300]})')
                continue
            if open_cut or OPEN_FIRST in text or (text.startswith(NOTHING_CHANGED_LINE) and "?" not in text):
                kept.pop()
                continue
        kept.append(m)
    if not told:
        return kept, ""
    return kept, ("Earlier asks about the open video, already done, never to be done again (the timeline above is how "
                  "it is now): " + "; ".join(told[-6:]) + ".")


def last_question(history: list[dict]) -> str:
    """What the new message may answer: the last thing said in the chat, when
    it asks something (WHICH_PART does too). One further up is over: its
    answer changed the video, left the chat with fold_edits, and it stood
    there as the last one again."""
    last = (history or [{}])[-1]
    text = str(last.get("content") or "")
    return text if last.get("role") == "assistant" and ("?" in text or _which_part(text)) else ""


def undo_elsewhere(history: list[dict], editing) -> bool:
    """Whether the last thing a reply in this chat changed was not the open
    video (a post was planned, say): "undo that" is then not about the video."""
    names = set(editing.names) | editing.last_ran()
    for m in reversed(history or ()):
        did = {s.get("tool") for s in m.get("steps") or () if isinstance(s, dict) and s.get("ok", True)} - READ_ONLY
        if m.get("role") == "assistant" and did:
            return not did & names
    return False


# NUDGE after a tool already did the work: answer, never run it again (R8).
NUDGE_DONE = "The tool already ran. Tell them what it did in one or two plain sentences. Call nothing."
# A call this reply already made and had refused, asked for again (R2).
SAME_REFUSED = "Already tried in this reply and refused, so it was not run again: "


def claims_change(text: str, editing: bool = False) -> bool:
    """Whether a reply says something in the app changed. A question, a
    verb after if/once/before/when, one about an earlier reply, or one
    followed by "nothing" is not a claim (review:anim finding 3). `editing`:
    the editing tools were offered, so their words count too."""
    return _claims(text, CHANGE_CLAIM) or (editing and _claims(text, EDIT_CLAIM))


def _claims(text: str, pattern: re.Pattern) -> bool:
    text = (text or "").strip()
    # Questions are left out: a claim followed by "Is there anything else?"
    # passed whole (fix:anim e2e, his ask 4 replayed). Only the question
    # clause goes, so "I've added the rain, does that look better?" is still
    # read (review:anim-r2 A1).
    text = " ".join(_statement(s) for s in _sentences(text))
    text = text.strip()
    if not text:
        return False
    for m in pattern.finditer(text):
        head = text[max(0, m.start() - 80):m.start()]
        tail = text[m.end():m.end() + 80]
        if _CLAIM_BEFORE.search(head) or _CLAIM_AFTER.search(tail):
            continue
        return True
    return False


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in re.split(r"(?<=[.!?])\s+|\n+", text or "") if s.strip()]


def _statement(sentence: str) -> str:
    """A sentence without its question: "" for a whole question, the part
    before the last comma (or dash) for "claim, question?"."""
    if not sentence.endswith("?"):
        return sentence
    cuts = list(_QUESTION_CLAUSE.finditer(sentence))
    return sentence[:cuts[-1].start()].strip() if cuts else ""


def _question(sentence: str) -> str:
    """The question part of a sentence ("" when it asks nothing)."""
    if not sentence.endswith("?"):
        return ""
    cuts = list(_QUESTION_CLAUSE.finditer(sentence))
    q = sentence[cuts[-1].end():].strip() if cuts else sentence
    return q[:1].upper() + q[1:]


# What makes a message a request and not a thank-you, an explanation or a
# question that merely contains a change word (review:anim-r3: CHECK_ASKED
# fired on 7 of 8 such messages). A part of the message is a request when a
# change word is its verb, alone or after "please", "can you", "I want you
# to" and the like ("make the rain heavier", "ok now add snow", "can you
# animate this video"), or when it says what an effect should do ("it should
# continue throughout the whole video", his ask 4).
_LEAD_INS = (r"(?:(?:hey|hi|ok(?:ay)?|so|now|then|also|and|but|please|pls|just|yes|yeah|yep|no|nope|great|"
             r"nice|cool|good|thanks|thank\s+you)[,!.]?\s+)*")
_POLITE = (r"(?:(?:can|could|will|would)\s+you\s+(?:please\s+|pls\s+|now\s+|also\s+|just\s+)?|please\s+|pls\s+|"
           r"i\s+(?:want|need|would\s+like|'d\s+like|’d\s+like)\s+(?:you\s+to\s+|to\s+|"
           r"(?:it|them|this|that|the\s+[\w-]+(?:\s+[\w-]+)?)\s+to\s+)?|let's\s+|let’s\s+|try\s+to\s+)?")
_REQUEST_VERBS = (r"add|make|put|change|remove|delete|replace|swap|extend|lengthen|shorten|stretch|move|retime|"
                  r"increase|decrease|turn\s+(?:it\s+|them\s+)?(?:up|down)|speed\s+(?:it\s+)?up|slow\s+(?:it\s+)?down|"
                  r"apply|animate|redo|fix|cover|set")
_REQUEST_PART = re.compile(r"^" + _LEAD_INS + _POLITE + r"(?:" + _REQUEST_VERBS + r")\b", re.IGNORECASE)
_SHOULD_PART = re.compile(r"\b(?:it|they|this|that|the\s+[\w-]+|rain|snow|drops|droplets)\s+(?:should|needs?\s+to|has\s+to|"
                          r"must|ought\s+to)\s+(?!not\b)(?:be|continue|cover|run|last|go|play|show|stay|fill|span|start|end)\b",
                          re.IGNORECASE)
# Only a request about an animation gets CHECK_ASKED: other asks ("make clips
# from my latest stream") have their own tools and answers that ask back
# ("paste the link"). "it" and "this" count when the chat before was about one.
_ANIM_WORDS = re.compile(r"\b(?:animat\w*|effects?|layers?|overlays?|hyperframes|rain\w*|snow\w*|drops?|droplets?|"
                         r"water|lens|leak\w*|light\s+leak|lower[- ]?thirds?|titles?|cards?|text|flash\w*|glitch\w*|"
                         r"grain|vignette|confetti|sparkles?|fire|smoke|dust|whole\s+(?:clip|video)|"
                         r"entire\s+(?:clip|video)|throughout)\b", re.IGNORECASE)
_PRONOUN = re.compile(r"\b(?:it|this|that|them|those)\b", re.IGNORECASE)


# Closing offers that ask nothing about the change: "All set: the rain fills
# the whole video. Anything else?" must not pass as asking back (check:anim-r3).
_OFFER = re.compile(r"^(?:is\s+there\s+)?anything\s+else|^(?:do\s+you\s+)?(?:want|need)\s+anything\s+else|"
                    r"^what\s+else|^(?:how\s+)?(?:does|do|is)\s+(?:that|this|it)\s+(?:look|sound|work|feel|seem)|"
                    r"^can\s+i\s+help\s+with\s+anything|^let\s+me\s+know\s+if", re.IGNORECASE)
_ASKS_INFO = re.compile(r"\b(?:paste|send|share)\s+(?:me\s+)?(?:the|a|your)\b|\b(?:which|pick|choose)\b", re.IGNORECASE)


def asks_back(text: str) -> bool:
    """Whether a reply refuses, says why nothing ran, or asks something back.
    A closing offer ("Anything else?") is left out first."""
    parts = []
    for s in _sentences(text):
        q = _question(s)
        if q and _OFFER.match(q):
            s = _statement(s)
        if s and not _OFFER.match(s):
            parts.append(s)
    rest = " ".join(parts)
    return bool(_REFUSES_OR_ASKS.search(rest) or _ASKS_INFO.search(rest))


_BREAKS = ".!?;,\n"
_JOINERS = ("and", "but", "then")


def _message_parts(message: str) -> list[str]:
    r"""The message cut at sentence marks, commas and line breaks, and at
    " and ", " but ", " then " between spaces: what
    re.split(r"[.!?;,\n]+|\s+(?:and|but|then)\s+") gave, read by hand so
    a long run of spaces costs one pass, not one per space
    (py/polynomial-redos)."""
    text = message
    end = len(text)
    parts: list[str] = []
    last = i = 0
    while i < end:
        ch = text[i]
        if ch in _BREAKS:
            j = i
            while j < end and text[j] in _BREAKS:
                j += 1
            parts.append(text[last:i])
            last = i = j
            continue
        if not ch.isspace():
            i += 1
            continue
        k = i
        while k < end and text[k].isspace():
            k += 1
        word = next((w for w in _JOINERS if text.startswith(w, k)), None)
        after = k + len(word) if word else k
        if word and after < end and text[after].isspace():
            while after < end and text[after].isspace():
                after += 1
            parts.append(text[last:i])
            last = i = after
            continue
        # No joiner after this run from any start inside it: go on at the
        # next line break in the run (a break of its own), else after it.
        nl = text.find("\n", i + 1, k)
        i = nl if nl != -1 else k
    parts.append(text[last:])
    return [p.strip() for p in parts if p.strip()]


def asked_for_change(message: str, before: list[dict] | None = None) -> bool:
    """Whether the person's message asks for an animation in the app to
    change ("make the rain heavier", "it should continue throughout the
    whole video"). Thanks, explanations, "don't change anything", how/what
    questions and asks that are not about an animation are not (review:anim-r3).
    `before` is the chat so far, so "make it longer" counts after an add."""
    message = (message or "").strip()
    if not message or _ASKS_QUESTION.match(message):
        return False
    parts = _message_parts(message)
    if not any(_REQUEST_PART.match(p) or _SHOULD_PART.search(p) for p in parts):
        return False
    if _ANIM_WORDS.search(message):
        return True
    if not _PRONOUN.search(message):
        return False
    for m in (before or ())[-6:]:
        if not isinstance(m, dict) or m.get("role") == "system":
            continue
        if _ANIM_WORDS.search(str(m.get("content") or "")) or any(
                isinstance(s, dict) and s.get("tool") in ("add_animation", "change_animation")
                for s in m.get("steps") or ()) or any(
                "animation" in str((c.get("function") or {}).get("name") or "")
                for c in m.get("tool_calls") or () if isinstance(c, dict)):
            return True
    return False


def changed_something(steps: list[dict]) -> bool:
    """Whether a tool that changes things ran and wasn't refused."""
    return any(s.get("tool") not in READ_ONLY and not _NOTHING_CHANGED.match(str(s.get("result") or "").strip())
               for s in steps)


def refused_something(steps: list[dict]) -> bool:
    """Whether a tool that changes things was called and refused."""
    return any(s.get("tool") not in READ_ONLY and _NOTHING_CHANGED.match(str(s.get("result") or "").strip())
               for s in steps)


def apart_from_plans(steps: list[dict]) -> str:
    """What a reply did besides making a plan, in the tools' own words: each
    change, and each change that was refused and never worked."""
    lines = []
    for i, s in enumerate(steps):
        worked_later = any(_changed(t) and t.get("tool") == s.get("tool") for t in steps[i + 1:])
        if _changed(s) or (_refused(s) and not worked_later):
            lines.append(str(s.get("result") or "").strip())
    return "\n\n".join(x for x in dict.fromkeys(lines) if x)


def _refused(step: dict) -> bool:
    return step.get("tool") not in READ_ONLY and bool(_NOTHING_CHANGED.match(str(step.get("result") or "").strip()))


def _changed(step: dict) -> bool:
    return step.get("tool") not in READ_ONLY and not _refused(step)


def refused_still(steps: list[dict]) -> bool:
    """Whether a change was refused and no later call of the same tool did
    it: "replace the rain with snow" as a remove that worked and an add that
    was refused (review:anim-r2 A3). A refused try followed by one that
    worked is not counted."""
    for i, s in enumerate(steps):
        if _refused(s) and not any(_changed(t) and t.get("tool") == s.get("tool") for t in steps[i + 1:]):
            return True
    return False


def last_change(steps: list[dict]) -> str:
    """The result of the last tool call that changed something, as the reply
    when the model says nothing after it (review:anim-r2 A2): the results
    are already plain English ("Added "Rain on the lens" to clip 3 ...")."""
    for s in reversed(steps):
        if _changed(s):
            return str(s.get("result") or "").strip()
    return ""


# The tools that make or change an animation, and the app's own lead-ins of a
# result that says it failed (the engine's refusals, server/api.py run_tool's
# failures, server/mcp.py NOT_IN_EDITOR and NO_CLIP_CHOSEN). A list of
# effects to pick from is an answer, not a failure.
ANIMATION_TOOLS = ("add_animation", "change_animation")
_FAILED = re.compile(r"^(?:That was refused|That did not work|Not done|Nothing was changed)\s*:\s*", re.IGNORECASE)


def animation_failure(steps: list[dict]) -> dict | None:
    """The app's own sentence when an animation was asked of a tool in this
    reply and none was made or changed: {"tool", "reason"} from the last
    failed call, so the window can say it under the reply in its own words
    (fix-1205: the model told the person to "try refreshing the page").
    None when one worked, or none failed."""
    tried = [s for s in steps or () if isinstance(s, dict) and s.get("tool") in ANIMATION_TOOLS]
    if not tried or any(_changed(s) for s in tried):
        return None
    for s in reversed(tried):
        result = str(s.get("result") or "").strip()
        if result.startswith(SAME_REFUSED):
            result = result[len(SAME_REFUSED):].strip()
        m = _FAILED.match(result)
        if m and result[m.end():].strip():
            return {"tool": s["tool"], "reason": result[m.end():].strip()}
    return None


CHECK_PART = ("One tool changed something, but another was refused, so part of what they asked did not happen. "
              "Tell them in one or two plain sentences what changed and what was refused and why. Call nothing.")


def edits_refused(steps: list[dict]) -> list[str]:
    """What was refused in this reply and not done after all: no later call
    of the same tool worked. A stretch that was refused is told unless that
    very one was cut after all: the cut after it may be the other one they
    asked for."""
    from kitty_editor.chat_tools import NOT_MEANT_MORE, NOT_MEANT_PLAIN, NOTHING_LEFT_PLAIN

    out = []
    for i, s in enumerate(steps):
        worked = {t.get("tool") for t in steps[i + 1:] if _changed(t)}
        a_stretch = s.get("tool") == "cut_out" and not str(s.get("result")).endswith(
            (NOTHING_LEFT_PLAIN, NOT_MEANT_PLAIN, NOT_MEANT_MORE)) and not _which_part(
            str(s.get("result")).removeprefix("That was refused: "))
        a_stretch = a_stretch and not any(_changed(t) and t.get("arguments") == s.get("arguments") for t in steps[i + 1:])
        if _refused(s) and (a_stretch or s.get("tool") not in worked):
            text = str(s.get("result") or "").strip()
            if worked and text.startswith("There is no tool called"):       # a wrong name, then the right one
                continue
            if not text.startswith((SAME_REFUSED, "Nothing to change")):    # said with the first, or no refusal
                out.append(text.removeprefix("That was refused: "))
    return list(dict.fromkeys(out))


def edit_reply(steps: list[dict], editing, *more: str) -> dict:
    """The reply once an editing tool ran, by the app: what the project shows
    was done, what the app's own tools said, and what was refused. `said` is
    the same line by line, for the window to say in its own language."""
    from kitty_editor.chat_tools import filled

    lines = editing.lines()
    own = [str(s.get("result") or "").strip() for s in steps if _changed(s) and s.get("tool") not in editing.names]
    said = [*lines, *({"text": x, "values": {}} for x in dict.fromkeys([*own, *edits_refused(steps), *more]) if x)]
    said = said or [{"text": NOTHING_CHANGED_LINE, "values": {}}]
    return {"reply": "\n".join(filled(x) for x in said), "said": said}


def done_so_far(steps: list[dict], editing) -> str:
    """edit_reply for the model: without the video's new length."""
    from kitty_editor.chat_tools import LENGTH, filled

    return "\n".join(filled(x) for x in edit_reply(steps, editing)["said"] if x["text"] != LENGTH)


def without_claims(text: str, editing: bool = False) -> str:
    """What is left of a reply the claim check caught twice (review M3, 'I've
    re-applied the rain ...'): its questions, and its other sentences unless
    they describe the change that didn't happen ("It covers the whole clip
    now", "The rain is heavier": review:anim-r2 A4). An explanation around
    the claim stays, so the answer is not wiped (review:anim-r3)."""
    kept = []
    for s in _sentences(text):
        statement, question = _statement(s), _question(s)
        if statement and not claims_change(statement, editing) and not _DESCRIBES_CHANGE.search(statement):
            kept.append(s if not question else statement.rstrip(",;:-–— ") + ".")
        if question:
            kept.append(question)
    return " ".join(kept)


def questions_of(text: str) -> str:
    """Only the questions of a reply ("" when it asks nothing)."""
    return " ".join(q for q in (_question(s) for s in _sentences(text)) if q)


# A sentence that tells how the effect looks or lasts now: kept out of a
# caught reply, since nothing changed (review:anim-r2 A4).
_DESCRIBES_CHANGE = re.compile(r"\b(?:now|whole|entire|full|throughout|covers?|spans?|fills?|lasts?|visible|"
                               r"you(?:'ll|’ll| will| should)\s+see|from\s+start\s+to\s+finish|"
                               r"from\s+\d+(?:\.\d+)?\s*s?\s+to|" + _COMPARATIVE + r")\b", re.IGNORECASE)


def added_before(history: list[dict], clip_id) -> bool:
    """Whether an earlier reply in this chat added or changed an animation
    on that clip (its steps, sent by the window): only then may
    add_animation replace the newest layer (check:anim S6)."""
    try:
        clip = int(clip_id)
    except (TypeError, ValueError):
        clip = None
    for m in history or ():
        if not isinstance(m, dict) or m.get("role") != "assistant":
            continue
        for s in m.get("steps") or ():
            if not (isinstance(s, dict) and s.get("tool") in ("add_animation", "change_animation") and s.get("ok", True)):
                continue
            # A step counts only for its own clip: one with no clip (or an
            # odd one, from another caller) never lets replace_last replace
            # another clip's layer, and never fails the call (review:anim-r2 A9).
            try:
                step_clip = None if s.get("clip") is None else int(s.get("clip"))
            except (TypeError, ValueError):
                continue
            if step_clip == clip:
                return True
    return False


# Timing never changes whether an animation is refused (invisible, faint,
# solid): a retry with only these changed is the same call (review:anim-r2 A7).
_TIMING_ARGS = frozenset({"start", "duration", "until_end", "replace_last", "replace"})


_GATE_REFUSAL = re.compile(r"came out (?:invisible|too faint|still)|solid background", re.IGNORECASE)


def _gate_key(name: str, args: dict) -> str:
    """An add_animation call without its timing: the key a gate refusal
    (invisible, faint, still, solid) is kept under. Other refusals (a start
    past the clip's end) may well be fixed by new timing."""
    if name != "add_animation" or not isinstance(args, dict):
        return ""
    return "gate:" + _call_key(name, {k: v for k, v in args.items() if k not in _TIMING_ARGS})


def _call_key(name: str, args: dict) -> str:
    try:
        return name + json.dumps(args or {}, sort_keys=True, default=str)
    except (TypeError, ValueError):
        return name + repr(args)


def plan_note(plan: dict, videos: dict) -> str:
    """The plan card in the tool's own terms, for the next message, so "also
    add that clip" keeps its clips and times. Never its channel: what is
    ticked on one card is not carried over to the next. `videos` is {clip id:
    video id}."""
    items = plan.get("items") or []
    call = {"clip_ids": [i["clip_id"] for i in items]}
    call |= {k: plan[k] for k in ("platforms", "per_day", "gap_hours", "every_hours", "start_at", "hashtags")
             if plan.get(k) and (k != "gap_hours" or plan.get("per_day"))}
    names = ", ".join(f'{i["clip_id"]} is "{str(i.get("title") or "")[:60]}"' for i in items[:20])
    ids = list(dict.fromkeys(v for v in videos.values() if v))
    return (f"schedule_clips_plan {json.dumps(call, ensure_ascii=False)}. Clip {names}. "
            f"list_clips shows the other clips of the same video ({', '.join(ids[:3])}).")


def history_line(history: list[dict]) -> str:
    """One system line about earlier replies' tool steps (the window sends
    each past reply's steps beside its text): the model sees what really
    changed, never inside the assistant text it would copy."""
    replies = [m for m in history or () if m.get("role") == "assistant"]
    if not any("steps" in m for m in replies):
        return ""
    did, idle = [], []
    for n, m in enumerate(replies, start=1):
        steps = [s for s in m.get("steps") or () if isinstance(s, dict)]
        changing = [s for s in steps if s.get("ok", True) and s.get("tool") not in READ_ONLY]
        if changing:
            words = ", ".join(f"{s.get('tool')}" + (f" (clip {s['clip']})" if s.get("clip") else "")
                              for s in changing)
            did.append(f"reply {n} {words}")
        elif "steps" in m:
            idle.append(str(n))
    parts = []
    if did:
        parts.append("Earlier replies that changed something: " + "; ".join(did) + ".")
    if replies[-1].get("plan"):
        parts.append(f"The plan card on the screen now: {str(replies[-1]['plan'])[:2500]} When they change it, call "
                     "schedule_clips_plan again with these same arguments plus the change.")
    if idle:
        parts.append(("Reply " if len(idle) == 1 else "Replies ") + ", ".join(idle) + " changed nothing.")
    return " ".join(parts)


def _plain_history(history: list[dict]) -> list[dict]:
    return [{"role": m["role"], "content": str(m.get("content") or "")}
            for m in history or () if m.get("role") in ("user", "assistant")]


# The chat log (N4, N6): one line per model turn, no message text.
LOG_LIMIT = 1_000_000


def log_turn(log_dir, entry: dict) -> None:
    """One JSON line in <data>/logs/agent.jsonl, rotated at 1 MB to
    agent.jsonl.1. Never fails the chat."""
    if not log_dir:
        return
    import os
    from pathlib import Path

    try:
        folder = Path(log_dir)
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / "agent.jsonl"
        if path.exists() and path.stat().st_size > LOG_LIMIT:
            os.replace(path, folder / "agent.jsonl.1")
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(entry) + "\n")
    except Exception:
        pass


def where_note(context: str) -> str:
    """Where the person is in the app, from the window (the page, and the clip
    they have open), so 'this clip' means something. Empty: nothing said."""
    context = " ".join(str(context or "").split())[:300]
    if not context:
        return ""
    return (
        f"Where the person is in the app right now: {context}. When they say "
        "'this clip' or 'this video' without an id, they mean that one."
    )


# The Editor page's place line (ui/src/renderer/src/lib/editorPlace.ts).
EDITOR_PLACE = "the Editor page (Clips Kitty Editor)"
# The tools that re-render a clip (add_animation, remove_animations): on the
# Editor page they change the clip open there, or one the person names by
# number, never one the model picked by itself.
NO_CLIP_CHOSEN = ("Not done: no clip is open on the Editor page and you didn't name one. Open the clip there "
                  "first, or say its number, like clip 12.")


def clip_unchosen(context: str, message: str) -> bool:
    """On the Editor page with no clip open (its list of projects, or a whole
    video or a file), and no clip number in the person's own message."""
    context = " ".join(str(context or "").split())
    return (context.startswith(EDITOR_PLACE) and _OPEN_CLIP.search(context) is None
            and not clips_named(message))


def tool_specs(tools: list[dict], local: bool = False) -> list[dict]:
    """The MCP tool list in the shape Ollama's chat API wants. AI Chat's
    add_animation has no html on any model: a model on this PC picks
    ready-made effects (catalog-first), a cloud one writes through request,
    which is checked frame by frame and covers the whole clip (review:anim
    R9). Outside MCP clients keep html. `local` is kept for callers."""
    del local
    return [
        {
            "type": "function",
            "function": {
                "name": tool["name"],
                "description": tool["description"],
                "parameters": _without_html(_without_deferred_publish(tool["inputSchema"]))
                if tool["name"] == "add_animation" else _without_deferred_publish(tool["inputSchema"]),
            },
        }
        for tool in tools
        if tool["name"] not in HUMAN_ONLY
    ]


# AI Chat's "Attach a video" (server/attachments.py). In the box, a file on
# this PC is clipped or opened only when the person attached it: without an
# attachment queue_local_file is not offered (and refused if called), with one
# it has no path (code sets the attached file's). open_attached_video is the
# box's own: outside MCP clients keep queue_local_file as it is and never see
# it.
OPEN_ATTACHED = "open_attached_video"
OPEN_ATTACHED_TOOL = {
    "name": OPEN_ATTACHED,
    "title": "Open the attached video in the editor",
    "description": (
        "Open the video the person attached to this message in Clips Kitty Editor, on the Editor "
        "page. Makes no clips. shape: the editor's frame, 'source' (the video's own) unless they ask "
        "for vertical (9:16), 16:9, square (1:1) or 4:5."
    ),
    "inputSchema": {
        "type": "object",
        "properties": {
            "shape": {"type": "string", "enum": ["source", "16:9", "9:16", "1:1", "4:5"]},
        },
    },
}
ATTACHED_QUEUE_DESCRIPTION = (
    "Make clips (Shorts) from the video attached to this message. Its file is filled in for you. "
    "focus: their words about what the clips should be about; leave it out if they said nothing about that."
)
# Said once when a video is attached and the model answered without using a
# tool: gemma4:e4b sometimes asked for "the video link" for a video it had.
# A question still stands for words that are not clear (docs/API.md).
ATTACHED_NUDGE = ("A video is attached to this message, so you have it. If they asked for something a tool "
                  "does (clips, the editor, an animation), call that tool now. If their words are not clear, "
                  "ask one short question and call nothing.")


def _attached_tried(steps: list[dict]) -> bool:
    """Whether the model used one of the attached video's tools in this answer."""
    return any(s.get("tool") in ("queue_local_file", OPEN_ATTACHED) for s in steps)


def box_tools(tools: list[dict], attached: bool) -> list[dict]:
    """The tools AI Chat offers for one message. With a video attached, both
    of its tools, always: queue_local_file without its path (code sets the
    attached file's) and open_attached_video. Without one, neither: no file
    on this PC can be queued from the chat."""
    out = []
    for tool in tools:
        if tool["name"] == "queue_local_file":
            if not attached:
                continue
            schema = tool.get("inputSchema") or {}
            props = {k: v for k, v in (schema.get("properties") or {}).items() if k != "path"}
            required = [r for r in schema.get("required") or () if r != "path"]
            tool = {**tool, "description": ATTACHED_QUEUE_DESCRIPTION,
                    "inputSchema": {**schema, "properties": props, "required": required}}
        out.append(tool)
    if attached:
        out.append(OPEN_ATTACHED_TOOL)
    return out


def _without_html(schema: dict) -> dict:
    props = (schema or {}).get("properties") or {}
    return {**schema, "properties": {k: v for k, v in props.items() if k not in ("html", "block")}}


def _without_deferred_publish(schema: dict) -> dict:
    """The schema with publish_when_done (and its accounts) taken out, so the
    model never sees it. A copy: the MCP server's own TOOLS keep it for outside agents."""
    props = (schema or {}).get("properties") or {}
    if DEFERRED_PUBLISH not in props:
        return schema
    return {**schema, "properties": {k: v for k, v in props.items() if k not in (DEFERRED_PUBLISH, "accounts")}}


# The engine's posting refusals, as the step that makes posting work. The
# model turned "WoopSocial publishing is not enabled" into "let me know when
# that service is reactivated". Only the box sees these words.
REFUSAL_NEXT_STEP = {
    "YouTube publishing is not enabled": "Connect YouTube in Settings to post from here.",
    "WoopSocial publishing is not enabled": "Add your WoopSocial key in Settings to post from here.",
}


def refusal_text(detail) -> str:
    """What the box hands the model when the engine says no: the next step
    for a refusal that has one, else the engine's own reason. Some refusals
    are a dict ({"message", "reason", ...}): a render that would undo Clips
    Kitty Editor's changes gets the plain next step, any other dict its
    message, never the raw dict."""
    if isinstance(detail, dict):
        from server.mcp import EDITOR_EXPORT_KEPT

        if detail.get("reason") == "project_export" and not detail.get("separate_file"):
            return EDITOR_EXPORT_KEPT
        detail = detail.get("message") or ""
    detail = str(detail or "").strip()
    return REFUSAL_NEXT_STEP.get(detail) or f"That was refused: {detail}"


# The panel's place line for a clip open in the editor (lib/editorPlace.ts).
_OPEN_CLIP = re.compile(r"\bwith clip (\d+) of video .*? open\b")
_OPEN_PROJECT = re.compile(r"\beditor project ([0-9a-f]{32})\b")
# "clip 29", "clips 3 and 4", "clip #29", "#29": a clip number the person typed.
# A number followed by a time unit ("this clip 6 seconds in") is a time.
_NOT_TIME = r"(?![.:]\d)(?!\s*(?:s|secs?|seconds?|ms|m|mins?|minutes?|h|hours?|%|x)\b)"
_NAMED_CLIP = re.compile(r"\bclips?\s*(?:number\s*|no\.?\s*)?#?\s*(\d+)\b" + _NOT_TIME + r"|#(\d+)\b",
                         re.IGNORECASE)


def _more_numbers(text: str, at: int) -> list[int]:
    """The numbers listed right after a named clip (", 4", " and #5",
    " & 6", " or 7"), read by hand so a long run of spaces costs one pass
    (py/polynomial-redos). Each must end at a word boundary."""
    found: list[int] = []
    end = len(text)
    while True:
        i = at
        while i < end and text[i].isspace():
            i += 1
        if text.startswith((",", "&"), i):
            i += 1
        elif text[i:i + 3].lower() == "and":
            i += 3
        elif text[i:i + 2].lower() == "or":
            i += 2
        else:
            return found
        while i < end and text[i].isspace():
            i += 1
        if i < end and text[i] == "#":
            i += 1
        j = i
        while j < end and text[j].isdecimal():
            j += 1
        if j == i or (j < end and (text[j].isalnum() or text[j] == "_")):
            return found
        found.append(int(text[i:j]))
        at = j


def clips_named(message: str) -> set[int]:
    """The clip numbers the person's own message names ("clip 28", "#28",
    "clips 3 and 4"). Times ("at 6 seconds") are not clip numbers."""
    found: set[int] = set()
    text = message or ""
    for m in _NAMED_CLIP.finditer(text):
        found.add(int(m.group(1) or m.group(2)))
        found.update(_more_numbers(text, m.end()))
    return found


def open_clip_project(context: str, message: str) -> tuple[int, str] | None:
    """The clip open on the Editor page and its editor project (the place
    line), when an animation asked now would go on it: the person's message
    names no other clip. None otherwise."""
    context = " ".join(str(context or "").split())
    opened, shown = _OPEN_CLIP.search(context), _OPEN_PROJECT.search(context)
    if opened is None or shown is None:
        return None
    clip = int(opened.group(1))
    named = clips_named(message)
    if named and named != {clip}:
        return None
    return clip, shown.group(1)


# On the Editor page the open clip has times, speeds and titles asked of it:
# "the clip 2 times faster", "cut the clip 10 to 15 seconds", "the clip 50
# percent", 'a title that says #1 VICTORY' name no clip.
_NO_CLIP_NUMBER = re.compile(
    r"\b(clips?)\s+(?=\d+(?:[.,:]\d+)?\s*(?:(?:times|percent|per\s+cent)\b|(?:to|till|until|through|-|–)\s*\d))"
    r"|#(?=\d+\s+(?!and\b|or\b)\w)|(?<=[\"'“‘])#(?=\d)", re.IGNORECASE)


def names_another_clip(context: str, message: str) -> bool:
    """On the Editor page: the message names a clip by number, and not (only)
    the one open there. A whole video or a file open is no clip at all."""
    opened = _OPEN_CLIP.search(" ".join(str(context or "").split()))
    text = str(message or "")
    # "clip #1 is" keeps its number; a bare "#1 WORDS" does not.
    text = re.sub(r"\b(clips?|number)\s*#\s*(?=\d)", r"\1 ", text, flags=re.IGNORECASE)
    named = clips_named(_NO_CLIP_NUMBER.sub(lambda m: (m.group(1) or "") + " at ", text))
    return bool(named) and named != ({int(opened.group(1))} if opened else set())


def editor_project(context: str, shown: str | None) -> str | None:
    """The project AI Chat may edit for this message: the one the editor
    shows (`shown`, from the live bridge), only from the Editor page. The
    place line names a clip's project and must agree; a whole video's or a
    file's line has no id."""
    context = " ".join(str(context or "").split())
    if not context.startswith(EDITOR_PLACE) or not shown:
        return None
    said = _OPEN_PROJECT.search(context)
    if said is None and _OPEN_CLIP.search(context):
        return None
    return shown if said is None or said.group(1) == shown else None


def no_video_open(context: str) -> bool:
    """Whether the person is where no video is open: any page but the Editor
    page, or its list of projects."""
    context = " ".join(str(context or "").split())
    return not context.startswith(EDITOR_PLACE) or context.endswith("on its list of projects; no clip is open")


_ADDS = re.compile(r"\b(?:add|adds|adding|put|insert|place|give|throw|stick|overlay|drop)\b", re.IGNORECASE)
NOTHING_CHANGED = "Nothing was changed."


def window_refused(message: str, clip: int, sentence: str) -> dict:
    """AI Chat's answer when the editor has a window open and an animation
    was asked (fix-1205b T4): at once, before the model or any make. The
    step reads as a refusal (animation_failure gives the window its line),
    so the next turn's history knows nothing changed."""
    tool = "add_animation" if _ADDS.search(message or "") else "change_animation"
    return {"reply": NOTHING_CHANGED, "plan": None,
            "steps": [{"tool": tool, "arguments": {"clip_id": clip}, "result": f"That was refused: {sentence}"}]}


def aim_at_open_clip(arguments: dict, context: str, message: str, project_exists=None) -> str:
    """add_animation's or remove_animations' clip and editor project, from the
    place line the panel sends (the clip open on the Editor page).

    With a clip open and no clip number in the person's message, the open
    clip is the one meant: a model tends to reuse the last clip the chat
    named instead. A number the person typed wins. Returns a sentence that
    says so when the model's clip was changed, else ""."""
    shown = _OPEN_PROJECT.search(context or "")
    opened = _OPEN_CLIP.search(context or "")
    if opened is None:
        # No clip open: the project (if any) is passed on, and the engine
        # uses it only when it is that clip's own (animations.project_for).
        if shown and not arguments.get("project_id"):
            arguments["project_id"] = shown.group(1)
        return ""
    open_id = int(opened.group(1))
    try:
        asked = int(arguments.get("clip_id"))
    except (TypeError, ValueError):
        asked = None
    named = clips_named(message)
    note = ""
    if not named:
        chosen = open_id
        if asked is not None and asked != open_id:
            note = (f"Clip {open_id} is the one open in the editor, so I used clip {open_id}, "
                    f"not clip {asked}. Name a clip number to use another clip. ")
    elif asked in named:
        chosen = asked
    elif len(named) == 1:
        chosen = next(iter(named))
        if asked is not None:
            note = f"You named clip {chosen}, so I used clip {chosen}, not clip {asked}. "
    else:
        chosen = asked if asked is not None else open_id
    arguments["clip_id"] = chosen
    if chosen == open_id and shown:
        # The open clip: always its open project (the place line's id), so a
        # project id the model copied with a typo (check:anim r4, game_rec)
        # never sends the animation past the editor. The model's own id is
        # kept only when it names another project that exists.
        given = arguments.get("project_id")
        if not (given and given != shown.group(1) and project_exists and project_exists(given)):
            arguments["project_id"] = shown.group(1)
        # Not in the tool's schema: while the clip is open in the editor the
        # engine never falls back to re-rendering the clip's file.
        arguments["in_editor"] = True
    elif chosen != open_id and arguments.get("project_id") == (shown.group(1) if shown else None):
        # The open project is another clip's: never pass it for this one.
        arguments.pop("project_id", None)
    return note


def with_defaults(arguments: dict, defaults: dict | None) -> dict:
    """queue_video's or queue_local_file's arguments with the bar's defaults
    filled in where the model said nothing (an explicit "no captions" still wins). Never
    publish_when_done, even from the defaults: posting waits for a click. Nor
    the bar's Two people beside a layout the chat asked for: the engine
    refuses the two together."""
    if any(arguments.get(k) for k in ("gaming", "sport", "vertical_live", "longform", "whole")):
        defaults = {k: v for k, v in (defaults or {}).items() if k != "two_people"}
    for key, value in (defaults or {}).items():
        if key != DEFERRED_PUBLISH:
            arguments.setdefault(key, value)
    return arguments


def guarded_call(name: str, args: dict, call_tool) -> tuple[str, dict | None]:
    """One tool call from the model, with the posting rule applied: the
    HUMAN_ONLY tools are refused with NEEDS_CLICK, and publish_when_done is
    dropped (and the model told), so nothing posts without a click."""
    if name in HUMAN_ONLY:
        return NEEDS_CLICK, None
    dropped = args.pop(DEFERRED_PUBLISH, None) if isinstance(args, dict) else None
    text, structured = call_tool(name, args)
    if dropped:
        text = f"{text}\n{NEEDS_CLICK}"
    return text, structured


def can_call_tools(host: str, model: str) -> bool:
    """Whether Ollama says this model supports tool calling.

    Asked rather than assumed: the answer differs between gemma3 and gemma4,
    and a model that cannot call tools fails by inventing an answer, which is
    the worst possible failure for something that is supposed to act.
    """
    import requests

    try:
        r = requests.post(f"{host}/api/show", json={"model": model}, timeout=15)
        r.raise_for_status()
        return "tools" in (r.json().get("capabilities") or [])
    except Exception:
        return False


def usable_model(host: str, preferred: str = "") -> str:
    """A tool-capable model that is actually installed, or "".

    Prefers the one already chosen for clip scoring, so most people never think
    about it, and falls back to any installed model that can call tools.
    """
    import requests

    if preferred and can_call_tools(host, preferred):
        return preferred
    try:
        r = requests.get(f"{host}/api/tags", timeout=15)
        r.raise_for_status()
        installed = [m["name"] for m in r.json().get("models", [])]
    except Exception:
        return ""
    # Gemma 4 first, by name. It is what this feature was built around, what
    # the Models page recommends, and what the app ships the rest of its AI on:
    # reaching past it for some other installed model would be a surprise.
    ordered = sorted(installed, key=lambda n: (not n.startswith("gemma4"), n))
    for name in ordered:
        if can_call_tools(host, name):
            return name
    return ""


# What a fresh pull of each build downloads, in GB, from the one table setup
# uses: a figure to put beside the button so nobody starts it on a metered
# connection unawares, not a promise.
GEMMA4_DOWNLOAD_GB = {tag: download_gb(tag) for tag in ("gemma4:e4b", "gemma4:e2b")}


def install_offer(vram_gb: float | None) -> dict:
    """The Gemma 4 build the box offers when no installed model can call tools.

    The same two edge builds and the same 6 GB line as RECOMMENDATIONS in
    llm/manager.py: e4b where it fits the card, e2b on anything smaller, which
    includes a PC with no graphics card at all. It is installed beside the
    model that picks the clips, never in place of it, so a 12 GB card is
    offered e4b too: the box needs nothing bigger.
    """
    model = "gemma4:e4b" if vram_gb and vram_gb >= 6 else "gemma4:e2b"
    return {"model": model, "size_gb": GEMMA4_DOWNLOAD_GB[model]}


def _opening(message: str, history: list[dict], context: str, facts: str = "") -> list[dict]:
    """The system prompt (with the time, where they are, the clip's facts and
    the earlier replies' tool steps), the plain history, and the message."""
    from datetime import datetime

    now = datetime.now().astimezone()
    # A model has no clock. Without this, "tomorrow at noon" came back as a
    # date in 2025 and the schedule was refused as being in the past.
    when = (
        f"The time right now is {now.isoformat(timespec='seconds')}. "
        "Work out any 'tomorrow' or 'tonight' from that, and always pass times "
        "in RFC 3339 WITH the offset, like 2026-09-18T12:00:00-05:00."
    )
    lines = (SYSTEM, when, where_note(context), facts, history_line(history))
    messages = [{"role": "system", "content": chr(10).join(x for x in lines if x)}]
    messages += _plain_history(history)
    messages.append({"role": "user", "content": message})
    return messages


def _opening_for(message: str, history: list[dict], context: str, facts: str, editing) -> tuple[list[dict], bool]:
    """_opening, and with the open video's tools the chat as fold_edits gives
    it, and whether an "undo that" now is about something else."""
    if editing is None:
        return _opening(message, history, context, facts), True
    kept, earlier = fold_edits(history, editing.names)
    return (_opening(message, kept, context, "\n".join(x for x in (facts, earlier) if x)),
            undo_elsewhere(history, editing))


def _only_asks(text: str) -> bool:
    """A reply that is nothing but a question back; "Muted, anything else?"
    is not one."""
    said = _sentences(text)
    return bool(said) and all(x.rstrip().endswith("?") and not _OFFER.match(_question(x) or "") for x in said)


def _ends_asking(text: str) -> bool:
    """A reply whose last sentence asks something back. With both looks at
    it saying that it claims no change, it needs no line that nothing changed."""
    said = _sentences(text)
    return bool(said) and said[-1].endswith("?") and not _OFFER.match(_question(said[-1]) or "")


def _exchange(messages: list[dict], specs: list[dict], call_tool, ask, model_name: str, log_dir=None,
              act_nudge: str = "", judge=None, editing=None, sort=None, meant=None, gone=None, question: str = "",
              shut: bool = False, kinds=None, acts=None, which=None, words=None, wish=None, other=None) -> dict:
    """The loop both run() and run_cloud() share: ask the model; run its
    tool calls; answer. One NUDGE after an empty turn (N4), one CHECK after a
    reply that claims a change no tool made (N6), each at most once an
    exchange; a turn log line each time (no message text). With act_nudge
    (a video attached), one more turn when the first answer changed nothing
    and used none of the attached video's tools.

    `judge(message, reply)` (optional) is the second look: True when a reply
    after which nothing changed still says something was done. It is asked
    only when nothing changed, no plan card was made and the patterns saw no
    claim; None (it failed) leaves the reply as it is.

    `editing` is the open video's editing tools when they are offered
    (kitty_editor/chat_tools.py Edits): its call answers with {"said": the
    plain sentence, "stop": the reply ends here}. Once one of them ran, the
    app writes the reply (edit_reply), never the model. `sort(message)`
    says what the message asks of the video (SORTS); "undo" is done here,
    without the model, and after "other" no editing tool runs (only_talk).
    `kinds(message, asked_back)` is asked before anything is cut
    (kinds_asked): without a part to go in it, no cut runs. Then
    `meant(message, asked_back, length)` is asked before the first cut
    (cut_named), and when it names a part, `gone(message, asked_back, part)`
    too (part_gone). When the two answers differ, nothing is cut and the
    reply says how to say it; when they agree, a cut on the wrong side of
    the parts is sent back once, and one on the right side has the app cut by
    the times that were read (who_cuts): everything beside a part to keep, or
    the one part to cut the call means. One call never takes a second part:
    in "cut 3 to 5 and add a title from 8 to 10" both may be read, and only
    the model knows which is a cut. What that line says to write needs no
    `gone`. `question`: what the message may answer (last_question).
    `acts` (acts_asked) keeps the tools for titles and animations to what was
    asked, and says what an ask that changed nothing was about; `which`
    (titles_meant), `words` (words_given), `wish` (title_wished) and `other`
    (other_words) are asked for titles.
    Without `editing` nothing here changes but one line: with `shut` (no video
    is open to edit) a reply that did nothing about an edit, as `sort` says,
    ends with OPEN_FIRST."""
    import time as _time

    steps: list[dict] = []
    plan: dict | None = None
    nudged = checked = acted = False
    judged = which_nudged = retried = told = False
    edits = editing is not None
    first_words = ""            # the reply before one of the app's notes
    wants = None
    refused: dict[str, str] = {}
    named: list = []         # what cut_named answered, once asked
    second: list = []        # and part_gone
    asks: list = []          # and kinds_asked
    about: list = []         # and acts_asked
    others: list = []        # and other_words
    steered: set = set()     # the turns a tool for the wrong thing was sent back in
    not_cut = 0              # the turn a cut nobody asked for was first sent in
    talk: list = []          # and only_talk, when it had to ask
    sent_back = 0            # the turn a cut on the wrong side was first refused in
    last_user = messages[-1] if messages and messages[-1].get("role") == "user" else {}
    asked_before = messages[:-1]
    wants_change = asked_for_change(str(last_user.get("content") or ""), asked_before)

    def ended(*more: str) -> dict:
        return {**edit_reply(steps, editing, *more), "steps": steps, "plan": plan, "model": model_name}

    def only_talk() -> bool:
        """Whether the message asks for no change: as `sort` said, and when
        it may answer a question, as it says of the two together."""
        if wants != "other" or not question:
            return wants == "other"
        if not talk:
            try:
                talk.append(sort(str(last_user.get("content") or ""), question) == "other")
            except Exception:
                talk.append(False)
        return talk[0]

    def once(answers: list, what: str, look, last) -> object:
        """A look's answer, asked once a reply; None when it failed."""
        if not answers:
            t0 = _time.monotonic()
            try:
                # The app's own line gives words that need no question.
                answers.append(look(str(last_user.get("content") or ""), "" if _which_part(question) else question, last))
            except Exception:
                answers.append(None)
            log_turn(log_dir, {"t": int(_time.time()), "model": model_name, what: answers[0],
                               "seconds": round(_time.monotonic() - t0, 1)})
        return answers[0]

    def wanted() -> set:
        """What the message is about (ACTS); empty when that isn't known."""
        if acts is None or not edits:
            return set()
        there = on_the_video(editing) if not about else ""
        got = set(once(about, "acts", lambda *_: sorted(acts(talk_so_far(), there) or ()), None) or ())
        if "question" in got and got <= {"question", "new_title", "change_title", "remove_title", "remove_animation"}:
            return {"question"}         # "how do I remove a title?"
        if got == {"new_title", "change_title"} and not editing.titles():
            return {"new_title"}
        if ("new_title" in got and "change_title" not in got and other is not None and editing.titles()
                and WHAT_WORDS not in question):
            from kitty_editor.chat_titles import words_of

            there = [words_of(c) for c in editing.titles()]
            if once(others, "other_words", lambda *_: other(talk_so_far(), there), None):
                return got - {"new_title"} | {"change_title"}
        return got

    def talk_so_far() -> str:
        """The message, with the question it answers and what that was about."""
        users = [str(m.get("content") or "") for m in messages if m.get("role") == "user"]
        now = str(last_user.get("content") or "")
        before = users[:users.index(now)] if now in users else []
        return _talk(now, "" if _which_part(question) else question, before[-1] if before else "")

    def by_app(name: str) -> str | None:
        """The title changed or added by the app itself, when the model was
        asked for it and called nothing: the reply's last line, None when it
        isn't known what they want."""
        from kitty_editor.chat_titles import NOT_A_WISH, rows

        there, fresh = editing.titles(), name == "title_add"
        if wish is None or name not in editing.names:
            return None
        aim(name, {})
        title = next((c for c in there if c["id"] in (editing.aimed or ())), there[0] if there else None)
        try:
            args = wish(talk_so_far(), "" if fresh else rows([title])[0], editing.length())
        except Exception:
            args = None
        if args is None:
            return None
        if fresh and words is not None:
            try:
                if not words(talk_so_far()):
                    return WHAT_WORDS
            except Exception:
                return None
        if title and not fresh and str(args.get("words") or "").strip() == str((title.get("text") or {}).get("content") or "").strip():
            args.pop("words", None)                     # "change the title text": no new words
        if not args or (fresh and not str(args.get("words") or "").strip()):
            return WHAT_WORDS if fresh else NOT_A_WISH
        calls = [(name, args)]
        if fresh:
            style = {"content": args["words"], **({"color": args["color"]} if args.get("color") else {})}
            calls = [(name, {"start": args.get("start") or 0, "style": style,
                             **({"duration": args["seconds"]} if args.get("seconds") else {})})]
            if later := {k: args[k] for k in ("size", "place") if args.get(k)}:
                calls.append(("title_change", later))
        for tool, given in calls:
            if tool != name:
                old = {c["id"] for c in there}
                editing.aimed = [c["id"] for c in editing.titles() if c["id"] not in old]
                if not editing.aimed:
                    break
            result, structured = guarded_call(tool, given, call_tool)
            said = (structured or {}).get("said") or result
            steps.append({"tool": tool, "arguments": given, "result": said[:400]})
            if (structured or {}).get("stop"):
                return said.removeprefix("That was refused: ")
        return ""

    def no_title(goes: bool) -> str:
        """There is no title: one animation with words may be what they mean."""
        from kitty_editor.chat_titles import NO_TITLE, NO_TITLE_BUT

        shown = [a for a in editing.animations() if a["words"]]
        return NO_TITLE_BUT.format(name=shown[0]["name"]) if goes and len(shown) == 1 else NO_TITLE

    def take_title_off() -> str:
        """The title removed by the app, a step of the reply; what the reply
        ends with when it can't be."""
        if not editing.titles():
            return no_title(True)
        aim("title_remove", {})
        result, structured = guarded_call("title_remove", {}, call_tool)
        said = (structured or {}).get("said") or result
        steps.append({"tool": "title_remove", "arguments": {}, "result": said[:400]})
        return said.removeprefix("That was refused: ") if (structured or {}).get("stop") else ""

    def aim(name: str, args: dict) -> None:
        """Which titles a change or a removal is for, before it runs."""
        editing.aimed = None
        if which is not None and len(editing.titles()) > 1:
            text, new = str(last_user.get("content") or ""), str(args.get("words") or "")
            try:
                editing.aimed = which(text, talk_so_far(), editing.titles(), new)
            except Exception:
                editing.aimed = None

    def steer(name: str, args: dict, turn_no: int) -> tuple[str, str] | None:
        """Whether a tool for titles or animations does what was asked: None
        for yes, ("tell", the model's note) or ("end", the reply's last line)."""
        if not edits or acts is None or name not in (
                "title_add", "title_change", "title_remove", "remove_animations", "add_animation", "set_clip_text", "cut_out"):
            return None
        there = editing.titles()
        if name in ("title_change", "title_remove") and there and wanted() == {"remove_animation"} and editing.animations():
            return "tell", WANTS_IT_OFF
        if name == "add_animation":         # an effect called zoom moves nothing in the video
            got = wanted()
            if got == {"remove_animation"}:             # "yes" to NO_TITLE_BUT
                return "tell", WANTS_IT_OFF
            return ("end", by_hand(got)) if got and got <= set(BY_HAND) else None
        if name == "cut_out" and not editing.has_cut() and (span := editing.span(args)):
            # Times nobody wrote, for a part that is cut by hand ("the quiet parts").
            numbers = _any(_seconds_said(f"{last_user.get('content') or ''} {question}"))
            if not any(_among(x, numbers, span[2]) for x in _inner(span[:2], span[2])) and (got := wanted()) and got <= set(BY_HAND):
                return "end", by_hand(got)
        if name in ("set_clip_text", "cut_out") and not there:
            return None
        got = wanted()
        goes, changes, fresh = "remove_title" in got, "change_title" in got, "new_title" in got
        if name == "title_add":
            if got == {"other"} and wants == "other":
                return "tell", NOT_ABOUT_TITLE
            if got and not fresh and (goes or changes):
                if there and changes:
                    return "tell", WANTS_CHANGE
                return "end", take_title_off() if goes else no_title(False)
            style = args.get("style") if isinstance(args.get("style"), dict) else {}
            if words is not None:
                try:
                    given = words(talk_so_far())
                except Exception:
                    given = True
                if not given:
                    return "end", WHAT_WORDS
            content, start = str(style.get("content") or ""), args.get("start") or 0
            numbers = _any(_seconds_said(str(last_user.get("content") or "").replace(content, " ") if content else ""))
            if got == {"new_title"} and wish is not None and numbers and not any(
                    isinstance(x, (int, float)) and _among(x, numbers, editing.length())
                    for x in (start, args.get("duration"), start + (args.get("duration") or 0))):
                # "at 15 seconds" came as a title at 0.
                try:
                    said = wish(talk_so_far(), "", editing.length()) or {}
                except Exception:
                    said = {}
                args.update({name: said[k] for k, name in (("start", "start"), ("seconds", "duration")) if k in said})
            if str(style.get("content") or "").strip().casefold() == "your text" not in str(last_user.get("content") or "").casefold():
                args["style"] = {**style, "content": ""}       # the editor's own words: refused, and asked for again
            return None
        if not got:
            return None
        if got == {"question"}:
            return "tell", ONLY_ASKED
        if got == {"other"} and wants == "other":           # "never mind"
            return "tell", NOT_ABOUT_TITLE
        if name == "title_change":
            if changes or got in ({"other"}, {"zoom"}) or not there:        # "make it bigger, the title"
                return None
            return "tell", WANTS_NEW if fresh else NOT_ABOUT_TITLE
        if name == "set_clip_text":
            return ("tell", WANTS_CHANGE) if changes else None
        if name == "cut_out":
            return ("end", take_title_off()) if goes and not got & {"cut", "silence"} else None
        if name == "remove_animations":
            if "remove_animation" in got:
                return None
            return ("end", take_title_off()) if goes else ("tell", NOT_AN_ANIMATION)
        return None if goes or not there else ("tell", NOT_ABOUT_TITLE)

    def by_hand(got: set) -> str:
        lines = {**BY_HAND, **({} if editing.of_clip() else {"save": SAVE_FILE})}
        return "\n".join(lines[x] for x in BY_HAND if x in got)

    def nothing_done() -> str | None:
        """After an ask for an edit that changed nothing: what the reply ends
        with ("" when the app did it), None when that isn't known."""
        got = wanted()
        if got and got <= set(BY_HAND):
            return by_hand(got)
        if got == {"remove_title"}:
            return take_title_off()
        if got == {"change_title"}:
            return by_app("title_change") if editing.titles() else no_title(False)
        return by_app("title_add") if got == {"new_title"} else None

    def guessed(cut: dict) -> str:
        """The line to end with when the times of a cut are nobody's: "cut the
        pause around 7 seconds" took out 6.5 to 7.5, or 7 to 8. Up to an end
        of the video is no such guess ("the first second"), nor is a length
        they wrote. Asked last, of a cut that nothing else sends back."""
        if acts is None or editing.has_cut() or not (span := editing.span(cut)):
            return ""
        from kitty_editor.chat_tools import WHICH_END

        a, b, whole = span
        numbers = _any(_seconds_said(f"{last_user.get('content') or ''} {question}"))
        inside = _inner((a, b), whole)
        if (not numbers or len(inside) < 2 or all(_among(x, numbers, whole) for x in inside)
                or any(abs(b - a - n) <= 0.05 for n in numbers)):
            return ""
        got = wanted()
        return by_hand(got) if got and got <= set(BY_HAND) else WHICH_END

    def cuts_for(args: dict, turn_no: int) -> tuple[list[dict], tuple[str, dict] | None]:
        """What a cut_out call of the model comes to, once the message is
        read: the cuts to make, or the refusal of one nobody asked for."""
        from kitty_editor.chat_tools import (
            ALL_CUT,
            CUT_ALREADY,
            KEEP_IT,
            NOT_MEANT,
            NOT_MEANT_MORE,
            NOT_MEANT_PLAIN,
            WHICH_PART,
        )

        def no(text: str, plain: str = "", stop: bool = False) -> tuple[list[dict], tuple[str, dict]]:
            return [], (f"That was refused: {text}", {"said": f"That was refused: {plain or text}", **({"stop": True} if stop else {})})

        nonlocal sent_back
        span = editing.span(args) if meant is not None else None
        if not span and named and named[0] and editing.has_cut():
            # "The last 5 seconds" once more, in a video that ends there now:
            # no line about it when every time the message has is cut.
            whole = editing.length()
            goes = rest_of(named[0][1], whole) if named[0][0] else named[0][1]
            if (all(editing.is_cut(*x) for x in goes)
                    and len(_seconds_said(str(last_user.get("content") or ""))) <= len({x for p in goes for x in _inner(p, whole)})):
                return [], (ALL_CUT, {"said": ALL_CUT})
        found = once(named, "named", meant, round(span[2], 2)) if span else None
        if not found:
            return [args], None
        (a, b, whole), (keep, parts) = span, found
        message = str(last_user.get("content") or "")
        words, beside = _and([in_words(*x, whole) for x in parts]), rest_of(parts, whole)
        said = _offered(message, words)
        if said is None and (other := _offered(message, _and([in_words(*x, whole) for x in beside]))) is not None:
            said = not other
        if said is not None:
            keep = said
        goes = beside if keep else parts
        left = [x for x in goes if not editing.is_cut(*x)]
        numbers = _seconds_said(f"{message} {'' if _which_part(question) else question}")
        plain_no = NOT_MEANT_MORE if editing.has_cut() else NOT_MEANT_PLAIN
        if not left:
            # One more, after all of it is cut: told only when it may be a
            # part that was not read.
            theirs = {x for part in goes for x in _inner(part, whole)}
            if (any(_overlap(x, a, b) > CUT_SLACK for x in goes) or len(numbers) <= len(theirs)
                    or not any(_among(x, _any(numbers), whole) and not any(_same(x, y) for y in theirs) for x in _inner((a, b), whole))):
                return [], (ALL_CUT, {"said": ALL_CUT})
            return no(plain_no)
        # Said once, and never after a change of this reply: the times in it
        # would be those from before.
        line = plain_no if _which_part(question) or editing.moved() else WHICH_PART.format(part=_line_part(parts, whole))
        # The whole video is refused anyway: with a part named, the times help.
        wrong = "all" if b - a > whole - CUT_SLACK else wrong_side((keep, parts), a, b)
        # The one part a call means, when several are to go. After a cut the
        # model may give the next one in the shorter video's times.
        part = max(goes, key=lambda x: _overlap(x, a, b))
        shifted = wrong == "some" and not keep and editing.has_cut()
        agreed = True
        if said is None and gone is not None:
            answer = once(second, "gone", gone, words)
            agreed = answer is not None
            if answer is keep or (wrong and not (shifted and agreed) and (wrong == "some" or not agreed)):
                return no(line, stop=True)
        if said is not None:        # the app gave these words: all they name goes
            return [{"from": x, "to": y} for x, y in left], None
        if wrong and not shifted:
            if sent_back and sent_back < turn_no:       # it was told, and wants the other part still
                return no(line, stop=True)
            sent_back = sent_back or turn_no
            theirs, rest = (_and([f"{x:g} to {y:g} s" for x, y in some]) for some in (parts if keep else left, beside))
            return no((KEEP_IT if keep else NOT_MEANT).format(parts=theirs, rest=rest), line)
        if not keep and part not in left:
            return [], (CUT_ALREADY, {"said": CUT_ALREADY})
        takes = left if keep else [part]
        if shifted:                 # its own times are wrong: only the message's will do
            by = "app" if all(_among(x, _any(numbers), whole) for x in _inner(part, whole)) else ""
        else:
            by = who_cuts(takes, goes, a, b, whole, numbers) if agreed else "model"
        if not by:
            return no(line, stop=not editing.has_cut())     # what else they asked for still comes
        return ([{"from": x, "to": y} for x, y in takes] if by == "app" else [args]), None

    if edits and sort is not None:
        t0 = _time.monotonic()
        try:
            wants = sort(str(last_user.get("content") or ""))
        except Exception:
            wants = None
        log_turn(log_dir, {"t": int(_time.time()), "model": model_name, "turn": 0, "wants": wants,
                           "seconds": round(_time.monotonic() - t0, 1)})
        if wants in ("undo", "undo_more") and "edit_undo" in editing.names:
            result, structured = guarded_call("edit_undo", {}, call_tool)
            steps.append({"tool": "edit_undo", "arguments": {}, "result": ((structured or {}).get("said") or result)[:400]})
            if (structured or {}).get("stop"):      # not known, or only part of it: said as it is
                return ended(structured["said"])
            if wants == "undo" or _refused(steps[0]):
                return ended()
            before = editing.facts
            editing.refresh()
            messages[0]["content"] = messages[0]["content"].replace(before, editing.facts)
            messages[-1] = {**last_user, "content": f"{last_user.get('content')}\n\n(The last change is taken back "
                                                    "already. Do only the rest.)"}
        # "save it" is no edit, and the model asked back what to save.
        if wants == "other" and not re.search("[?\uff1f\u061f]", str(last_user.get("content") or "")):
            if wanted() == {"save"}:
                return ended(by_hand({"save"}))
            if not question and wanted() and wanted() <= {"new_title", "change_title", "remove_title"}:
                wants = "edit"          # "it should say WOW"
    for turn_no in range(1, MAX_TURNS + 1):
        t0 = _time.monotonic()
        try:
            try:
                turn = ask(messages)
            except Exception as e:
                # Ollama answers 500 when the model writes a broken tool
                # call: asked once more.
                if not edits or retried or not _server_error(e):
                    raise
                retried = True
                try:
                    turn = ask(messages)
                except Exception as again:
                    # The same broken call twice, for a question that needs
                    # none: answered without the tools.
                    if not _server_error(again) or not only_talk():
                        raise
                    turn = ask(messages, tools=False)
        except Exception:
            if not edits or not changed_something(steps):
                raise
            # A change already landed: it is told, never hidden behind
            # "The assistant could not run".
            return ended("" if told else STOPPED_AFTER)
        calls, text = turn["calls"], (turn["text"] or "").strip()
        entry = {"t": int(_time.time()), "model": model_name, "turn": turn_no,
                 "done_reason": turn.get("done_reason"), "eval_count": turn.get("eval_count"),
                 "prompt_eval_count": turn.get("prompt_eval_count"), "content_len": len(text),
                 "thinking_len": turn.get("thinking_len", 0), "tool_calls": [c[0] for c in calls],
                 "nudged": nudged, "claim_checked": checked,
                 "seconds": round(_time.monotonic() - t0, 1)}
        messages.append(turn["message"])
        if calls:
            first_words = ""
        else:
            beside = [s for s in steps if s.get("tool") in ("clip_update", "clip_speed", "cut_out")]
            if edits and beside and not changed_something(steps) and wants in ("edit", None) and wanted() and wanted() <= {
                    "new_title", "change_title", "remove_title", *BY_HAND}:
                # A refused call for something else says nothing about a title.
                idle = nothing_done()
                if idle is not None:
                    steps[:] = [s for s in steps if s not in beside]
                    entry["action"] = "nothing_done"
                    log_turn(log_dir, entry)
                    return ended(*filter(None, idle.split("\n")))
            if edits and any(s.get("tool") in editing.names for s in steps):
                if not told and changed_something(steps) and not edits_refused(steps):
                    told = True
                    entry["action"] = "done_note"
                    log_turn(log_dir, entry)
                    messages.append({"role": "user", "content": DONE_NOTE.format(
                        done=done_so_far(steps, editing), asked=" ".join(str(last_user.get("content") or "").split())[:500])})
                    continue
                entry["action"] = "edit_reply"
                log_turn(log_dir, entry)
                return ended()
            if edits and not changed_something(steps) and plan is None and SPLIT_KEY.search(text):
                entry["action"] = "split_by_hand"
                log_turn(log_dir, entry)
                return {"reply": SPLIT_BY_HAND, "said": [{"text": SPLIT_BY_HAND, "values": {}}], "steps": steps,
                        "plan": None, "model": model_name}
            if edits and not changed_something(steps) and plan is None and (
                    wants in ("edit", None) or (question and (about_title(question) or not only_talk()))):
                idle = nothing_done()
                if idle and idle in question:       # "no": not the same question again
                    idle = None
                if idle is not None:
                    entry["action"] = "nothing_done"
                    log_turn(log_dir, entry)
                    return ended(*filter(None, idle.split("\n")))
                if wanted() == {"question"}:
                    wants = "other"
                elif wanted() == {"remove_animation"} and editing.animations() and not steered:
                    # With a title there it asked for the title's words.
                    steered.add(turn_no)
                    entry["action"] = "nothing_done"
                    log_turn(log_dir, entry)
                    messages.append({"role": "user", "content": WANTS_IT_OFF})
                    continue
            if edits and not which_nudged and not changed_something(steps) and _ASKS_WHICH.search(text):
                which_nudged = True
                first_words = text
                entry["action"] = "which_nudge"
                log_turn(log_dir, entry)
                messages.append({"role": "user", "content": WHICH_NUDGE})
                continue
            if first_words:
                # Nothing was missing, or the model did nothing about it: the
                # reply stands as it was first given (gemma4:e4b answers the
                # app's note itself: "I understand the rule now").
                text, first_words = first_words, ""
            if not text and not nudged:
                nudged = True
                entry["action"] = "nudge"
                log_turn(log_dir, entry)
                messages.append({"role": "user", "content": NUDGE_DONE if changed_something(steps) else NUDGE})
                continue
            changed = changed_something(steps)
            claims = bool(text) and claims_change(text, edits)
            # Also after tools that only read (bb X1: gemma4:e4b called
            # queue_status for "make shorts from this video", then said a run
            # was going): none of the attached video's tools ran and nothing
            # changed, so the one reminder still goes.
            if act_nudge and not acted and not _attached_tried(steps) and not changed:
                acted = True
                entry["action"] = "act_nudge"
                log_turn(log_dir, entry)
                messages.append({"role": "user", "content": act_nudge})
                continue
            judged = seen_through = False
            if text and not claims and not changed and plan is None and judge is not None:
                # The structure of the turn says nothing changed: the model
                # itself is asked whether the reply says otherwise.
                t1 = _time.monotonic()
                try:
                    verdict = judge(str(last_user.get("content") or ""), text)
                except Exception:
                    verdict = None
                entry["judge"] = verdict
                entry["judge_seconds"] = round(_time.monotonic() - t1, 2)
                judged = claims = verdict is True
                seen_through = verdict is False
            if text and not checked:
                check = None
                if claims and not changed:
                    check = CHECK_REFUSED if refused_something(steps) else CHECK
                elif claims and refused_still(steps):
                    # Something changed and something was refused: the
                    # reply must not say all of it happened (A3).
                    check = CHECK_PART
                elif (wants_change and not changed and plan is None and not refused_something(steps)
                      and not asks_back(text)):
                    # They asked for a change, nothing ran, and the reply
                    # neither refuses nor asks back: whatever its wording,
                    # nothing changed (review:anim-r2 A1, his reply 4).
                    check = CHECK_ASKED
                if check:
                    checked = True
                    entry["action"] = "claim_check"
                    first_words = text if edits else ""
                    log_turn(log_dir, entry)
                    messages.append({"role": "user", "content": check})
                    continue
            if text and checked and claims and not changed:
                # The line first, and the false claim taken out, so the reply
                # never says both (check:anim M3).
                # Caught only by the second look: the patterns can't tell
                # which sentence claims it, so only its questions stay.
                rest = without_claims(text, edits) if not judged else questions_of(text)
                text = NOTHING_CHANGED_LINE + (f"\n\n{rest}" if rest else "")
                entry["action"] = "claim_left"
            if (edits and not changed and plan is None and not text.startswith(NOTHING_CHANGED_LINE)
                    and wants in ("edit", None) and not _only_asks(text) and not (seen_through and _ends_asking(text))):
                # They asked for an edit and none was made: said by the app
                # above whatever the model wrote, and of that only a reason or
                # a question stays ("Undone." does not). A bare question
                # stands alone.
                text = NOTHING_CHANGED_LINE + (f"\n\n{text}" if asks_back(text) else "")
                entry["action"] = "nothing_changed"
            if not text and changed:
                # The change happened; an empty answer after it is not a
                # failure, and "Try again" would invite a second layer (A2).
                text = last_change(steps)
                entry["action"] = "tool_result_reply"
            log_turn(log_dir, entry)
            # An empty box reads as the app ignoring you. Say so instead.
            out = {"reply": text or NO_ANSWER, "steps": steps, "plan": plan, "model": model_name}
            if shut and not edits and sort is not None and not act_nudge and not any(
                    (s.get("tool") not in READ_ONLY and not str(s.get("result")).startswith("There is no tool called"))
                    or s.get("tool") in PLAN_TOOLS for s in steps):
                try:
                    wants = sort(str(last_user.get("content") or ""), question)
                except Exception:
                    wants = None
                if wants == "edit":
                    out["said"] = [{"text": x, "values": {}} for x in (out["reply"], OPEN_FIRST)]
                    out["reply"] = f"{out['reply']}\n{OPEN_FIRST}"
            return out
        log_turn(log_dir, entry)
        for name, args, call_id in calls:
            key, gate = _call_key(name, args), _gate_key(name, args)
            seen = refused.get(key) or (refused.get(gate) if gate else None)
            if edits and name in editing.names and only_talk() and not (
                    # Read again by steer: "GG", and "it should say WOW", which sounds like no order.
                    name in ("title_add", "title_change", "title_remove")
                    and (about_title(question) or wanted() & {"new_title", "change_title", "remove_title"})):
                # A question about the video cut it ("what happens between 5
                # and 8 seconds?"). No step: the model's answer is the reply.
                from kitty_editor.chat_tools import NOT_ASKED, WHICH_END

                if name == "cut_out" and _which_part(question):
                    return ended(_which_part(question))         # "everything else" or "never mind": the line once more
                if name == "cut_out" and WHICH_END in question:
                    return ended(WHICH_END)                     # "from the end": still no time
                messages.append(turn["tool_message"](name, call_id, NOT_ASKED))
                continue
            if turned := steer(name, args, turn_no):
                if turned[0] == "end":
                    return ended(*filter(None, turned[1].split("\n")))
                if any(n < turn_no for n in steered):       # it was told, and does it still
                    idle = None if changed_something(steps) else nothing_done()
                    return ended(*filter(None, (idle or "").split("\n")))
                steered.add(turn_no)
                # No step: what the model does instead is the reply.
                messages.append(turn["tool_message"](name, call_id, turned[1]))
                continue
            if edits and name in ("title_change", "title_remove"):
                aim(name, args)
            if edits and name == "cut_out" and kinds is not None:
                from kitty_editor.chat_tools import NO_PART, NOT_A_CUT, WHICH_END

                want = once(asks, "asks", lambda text, before, _: kinds(text, before), None)
                if want is not None and "remove" not in want:
                    if _which_part(question) and set(want) == {"other"}:        # "go on"
                        return ended(_which_part(question))
                    line = SPLIT_BY_HAND if "split" in want else WHICH_END if "shorter" in want else ""
                    if line and len(set(want)) == 1:
                        return ended(line)
                    if not_cut and not_cut < turn_no:       # it was told, and cuts still
                        return ended(line or ("" if changed_something(steps) else NO_PART))
                    not_cut = not_cut or turn_no
                    if line:            # told at the end, beside what else they asked for
                        steps.append({"tool": name, "arguments": args, "result": f"That was refused: {line}"})
                    # Else no step: what the model does or asks instead is the reply.
                    messages.append(turn["tool_message"](name, call_id, NOT_A_CUT))
                    continue
            cuts, no = cuts_for(args, turn_no) if edits and name == "cut_out" else ([args], None)
            if no is None and edits and name == "cut_out" and (line := next(filter(None, map(guessed, cuts)), "")):
                return ended(*line.split("\n"))
            if no is None and seen:
                # The same call, refused earlier in this reply: never a second
                # render with the same answer (review:anim R2, A7).
                no = SAME_REFUSED + seen, None
            ran = [(args, *no)] if no else []
            for one in () if no else cuts:          # several: what is beside a part to keep, a step each
                ran.append((one, *guarded_call(name, one, call_tool)))
                if isinstance(ran[-1][2], dict) and ran[-1][2].get("stop"):
                    break
            for args, result, structured in ran[:-1]:
                steps.append({"tool": name, "arguments": args, "result": ((structured or {}).get("said") or result)[:400]})
            args, result, structured = ran[-1]
            result = "\n".join([*(str(r[1]) for r in ran[:-1]), str(result)])
            if not (no and seen):
                if name not in READ_ONLY and _NOTHING_CHANGED.match(str(result or "").strip()):
                    refused[key] = str(result)[:600]
                    if gate and _GATE_REFUSAL.search(str(result)):
                        refused[gate] = refused[key]
            if name in PLAN_TOOLS:
                # The last plan asked for, or none: when the model tries again
                # with the channel and that is refused, the card must not be
                # the first try's, which goes to every channel.
                plan = structured
            said = structured if edits and name in editing.names and isinstance(structured, dict) else {}
            # The chat gets the plain sentence, the model the tool's own data.
            steps.append({"tool": name, "arguments": args, "result": (said.get("said") or result)[:400]})
            messages.append(turn["tool_message"](name, call_id, result[:TOOL_OUTPUT_LIMIT]))
            if said.get("stop"):
                # What happened isn't known, or the person has to say more:
                # said by the app, not the model.
                return ended(said["said"].removeprefix("That was refused: "))
            if edits and name in editing.names and any(_changed(x) for x in steps[-len(ran):]):
                # The project is not what it was: the same call may work now
                # (the first part of a split keeps its id).
                for old in [k for k in refused if k.startswith(tuple(editing.names))]:
                    del refused[old]
    done = last_change(steps)
    if edits and done:
        return ended(TOO_MANY_STEPS)
    return {
        "reply": (
            f"{done}\n\n{TOO_MANY_STEPS}" if done else
             "I could not finish that in a reasonable number of steps. "
             "Try asking for one thing at a time."
        ),
        "steps": steps,
        "plan": plan,
        "model": model_name,
    }


def _title_looks(look) -> dict:
    """The short questions about titles and animations, on one model."""
    return {"acts": lambda *asked: acts_asked(*asked, look), "which": lambda *asked: titles_meant(*asked, look),
            "words": lambda *asked: words_given(*asked, look), "wish": lambda *asked: title_wished(*asked, look),
            "other": lambda *asked: other_words(*asked, look)}


def _server_error(e: Exception) -> bool:
    status = getattr(getattr(e, "response", None), "status_code", None)
    return isinstance(status, int) and status >= 500


def run(
    message: str,
    history: list[dict],
    tools: list[dict],
    call_tool,
    host: str,
    model: str,
    num_ctx: int = 16384,
    context: str = "",
    facts: str = "",
    log_dir=None,
    act_nudge: str = "",
    editing=None,
    shut: bool = False,
) -> dict:
    """One exchange: the model calls tools until it can answer.

    `call_tool(name, arguments)` runs one tool and returns its text, so the
    loop itself never touches the API and stays testable without a network.

    Returns the reply, the steps taken (for the box to show its working) and
    the most recent publishing plan, which the window turns into a Confirm
    button. `shut`: no video is open in the editor (no_video_open).
    """
    import requests

    messages, elsewhere = _opening_for(message, history, context, facts, editing)
    specs = tool_specs(tools, local=True)

    def ask(msgs, tools=True):
        r = requests.post(
            f"{host}/api/chat",
            json={
                "model": model, "messages": msgs, "tools": specs if tools else [], "stream": False,
                # The system prompt and the tool list alone are ~3,700 tokens.
                # In Ollama's default 4,096 a thinking model (Gemma 4) ran out
                # of room mid-thought about one time in three, and answered
                # nothing at all: no tool call, no reply.
                "options": {"num_ctx": num_ctx},
            },
            timeout=600,
        )
        r.raise_for_status()
        data = r.json()
        reply = data.get("message") or {}
        calls = []
        for call in reply.get("tool_calls") or []:
            fn = call.get("function") or {}
            args = fn.get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except ValueError:
                    args = {}
            calls.append((fn.get("name") or "", args if isinstance(args, dict) else {}, None))
        return {"message": reply, "calls": calls, "text": reply.get("content") or "",
                "done_reason": data.get("done_reason"), "eval_count": data.get("eval_count"),
                "prompt_eval_count": data.get("prompt_eval_count"),
                "thinking_len": len(reply.get("thinking") or ""),
                "tool_message": lambda name, call_id, text: {"role": "tool", "content": text}}

    def look(prompt: list[dict], shape: dict, timeout: float = SORT_TIMEOUT, room: int = 150) -> str:
        # The same model and context size as the chat, so Ollama keeps the
        # model loaded as it is; no tools, no thinking, a very short answer:
        # `room` tokens at most (six parts of a video take about 130).
        r = requests.post(
            f"{host}/api/chat",
            json={"model": model, "messages": prompt, "stream": False,
                  "think": False, "format": shape,
                  "options": {"num_ctx": num_ctx, "temperature": 0, "num_predict": room}},
            timeout=timeout,
        )
        r.raise_for_status()
        return (r.json().get("message") or {}).get("content") or ""

    def judge(message_text, reply_text):
        return judge_answer(look(judge_prompt(message_text, reply_text), JUDGE_FORMAT, JUDGE_TIMEOUT, 16))

    def sort(message_text, asked_back=""):
        return sort_message(message_text, look, elsewhere, asked_back)

    def meant(message_text, asked_back, whole):
        return cut_named(message_text, asked_back, whole, look)

    def gone(message_text, asked_back, part):
        return part_gone(message_text, asked_back, part, look)

    def kinds(message_text, asked_back):
        return kinds_asked(message_text, asked_back, look)

    return _exchange(messages, specs, call_tool, ask, model, log_dir, act_nudge, judge=judge, editing=editing, sort=sort,
                     meant=meant, gone=gone, kinds=kinds, question=last_question(history), shut=shut,
                     **_title_looks(look))


def run_cloud(message: str, history: list[dict], tools: list[dict], call_tool, backend,
              context: str = "", facts: str = "", log_dir=None, act_nudge: str = "", editing=None,
              shut: bool = False) -> dict:
    """The same exchange as run(), on a cloud model with the user's own key:
    the same system prompt, the same tools, the same rules about publishing,
    the same nudge and claim check, and the same answer shape, with each
    provider's own message format handled inside its adapter (backend.chat).
    """
    messages, elsewhere = _opening_for(message, history, context, facts, editing)
    specs = tool_specs(tools)

    def ask(msgs, tools=True):
        turn = backend.chat(msgs, specs if tools else [])
        return {
            "message": {"role": "assistant", "content": turn.text,
                        "tool_calls": [{"id": c.id, "name": c.name, "arguments": c.arguments}
                                       for c in turn.tool_calls], "raw": turn.raw},
            "calls": [(c.name, dict(c.arguments or {}), c.id) for c in turn.tool_calls],
            "text": turn.text or "",
            "tool_message": lambda name, call_id, text: {"role": "tool", "tool_call_id": call_id, "name": name,
                                                         "content": text},
        }

    def sort(message_text, asked_back=""):
        return sort_message(message_text, lambda prompt, shape: backend.chat(prompt, []).text, elsewhere, asked_back)

    def meant(message_text, asked_back, whole):
        return cut_named(message_text, asked_back, whole, lambda prompt, shape: backend.chat(prompt, []).text)

    def gone(message_text, asked_back, part):
        return part_gone(message_text, asked_back, part, lambda prompt, shape: backend.chat(prompt, []).text)

    def kinds(message_text, asked_back):
        return kinds_asked(message_text, asked_back, lambda prompt, shape: backend.chat(prompt, []).text)

    return _exchange(messages, specs, call_tool, ask, backend.name, log_dir, act_nudge, editing=editing, sort=sort,
                     meant=meant, gone=gone, kinds=kinds, question=last_question(history), shut=shut,
                     **_title_looks(lambda prompt, shape: backend.chat(prompt, []).text))
