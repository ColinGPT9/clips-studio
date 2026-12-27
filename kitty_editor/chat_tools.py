"""AI Chat's edits on the project open on the Editor page, made with the
editor's own MCP server (Concat's, as it is).

    the model -> a tool call -> the editor's program run as an MCP server
    (`--mcp window`: its tools, its descriptions, its answers) -> the Relay
    here, which stands where that server expects the window -> the live
    bridge (kitty_editor/live.py) -> the editor's window

Names, descriptions and parameters come from the live tools/list, and the
server makes each edit. Clips Kitty only starts it, chooses which tools AI
Chat offers (NAMES) and which settings of clip_update (SOUND), fills in the
project's path (the model never sees or writes it) and says what happened: the
model gets a short answer to each call, and the person the app's own account
of the project before and after (Window.lines), never the model's. "Undo that"
is done by the app too: the model is not offered edit_undo.

One tool is the app's own: cut_out (CUT_TOOL), a stretch in seconds. The app
makes the editor's clips_split and clips_remove calls for it (Edits.cut_out):
a small model that split and removed by itself took out the wrong part about
one time in three. Its times always mean the video as it was when the person
asked, and it is made whole or not at all. While the video has a title there
are two more, title_change and title_remove (kitty_editor/chat_titles.py), made
with the editor's edit_apply and clips_remove, one undo step each.

The Relay listens on 127.0.0.1 with a token made for one message and given
only to that one process, takes one connection and answers four calls. So
nothing is listed, no other program can connect because of it, and the "Let
AI apps edit the open project" switch is neither needed nor touched. The
engine still never holds the editor's own token (decision ED26).

Every edit is made against the revision of the last document the model was
given: a change the person makes meanwhile is a refusal, never a cut at old
times. Each edit is one undo step in the editor.

Standard library only when imported (kitty_editor/__init__.py).
"""

from __future__ import annotations

import copy
import hashlib
import hmac
import json
import os
import re
import secrets
import socket
import threading
import time
from pathlib import Path

from kitty_editor import automation, chat_captions, chat_titles, live, ops, registry
from kitty_editor import doc as docs
from kitty_editor.sections import MAIN_ROLES, ROLE, VOICE_ROLES

# The tools AI Chat offers, in this order: those gemma4:e4b gets right. One
# the editor no longer has is simply not offered; CUT needs SPLIT and REMOVE.
SPLIT, REMOVE, SPEED, UPDATE, UNDO = "clips_split", "clips_remove", "clip_speed", "clip_update", "edit_undo"
TITLE = "title_add"
CHANGE, TAKE_OFF, APPLY = chat_titles.CHANGE, chat_titles.TAKE_OFF, "edit_apply"
CUT = "cut_out"
NAMES = (CUT, UPDATE, SPEED, TITLE)
# The settings of clip_update it offers. The editor stores an effect name that
# doesn't exist, and gemma4:e4b makes them up ("black_and_white").
SOUND = ("volume", "muted")
VOLUME_TOP = 4.0                # 400%: the editor itself takes any number
SPEEDS = (0.0625, 16.0)         # clip_speed's own range; the editor moves others into it silently
READ = "timeline_read"          # asked by code, once a message; never offered
CUT_OPS = ("splitClips", "removeClips", "setClipSpeed")
# The commands those tools send: the relay passes on nothing else.
OPS = (*CUT_OPS, "updateClip", "addTextClip")

# The shortest piece the editor makes (concat-doc MIN_LEN, 1/60 s): a cut this
# close to a join is made at the join.
TOUCH = 1 / 60 + 0.0005
BACK_TRIES = 4                  # a step taken back is tried again this often,
BACK_WAIT = 0.5                 # this many seconds apart: a drag or a Save ends
CUT_TOOL = {
    "name": CUT,
    "description": (
        "Cuts one stretch out of the open video: what lies between from and to goes, the rest stays and closes up. "
        "Both are seconds of the whole video as it was when the person asked, also after another cut. Leave out from "
        "to cut from the start; leave out to to cut to the end. For the last 5 seconds send only from -5: a time below 0 "
        "counts from the end. For two stretches call it twice. To keep only 10 to 15 "
        "call it twice: once with to 10, once with from 15."),
    "inputSchema": {"type": "object", "properties": {
        "from": {"type": "number", "description": "Where the stretch that goes starts, in seconds."},
        "to": {"type": "number", "description": "Where the stretch that goes ends, in seconds."}}, "required": []}}

CALL_S = 90.0                   # one tool call, its changes and reads included
AUTH_LIMIT = 4096               # the longest first line the relay reads
LINE_LIMIT = 4 * 1024 * 1024
FACTS_LIMIT = 3000              # a longer timeline is not given whole
IDS_LIMIT = 40                  # more pieces than this are not named one by one
TITLE_S = 4.0                   # how long the editor makes a title given no length

CHANGED = "The project was changed meanwhile, so nothing more was changed. Ask again."
GONE = "The project isn't open in the editor any more, so nothing was changed."
UNSURE = "The editor didn't answer in time. Look at the project before you ask again."
HAND_UNDO = "The project was changed since. Press Ctrl+Z in the editor."
NO_UNDO = "There is nothing more from AI Chat to take back. Press Ctrl+Z in the editor to go further back."
WHOLE = "That would leave nothing of the video, so it wasn't cut."
# "Keep only 4 to 9" came as 4 to 9, 0 to 4 and 9 to the end: which of them was
# meant isn't known, so none stays and the model is told how to ask.
NOTHING_LEFT = ("Together these cuts would leave nothing of the video, so all of them were taken back. To keep only a part, "
                "cut what is before it and what is after it, never the part itself.")
NOTHING_LEFT_PLAIN = "Together the cuts would have left nothing of the video, so none was made."
HALF_BACK = "The cuts were taken back only in part. Press Ctrl+Z in the editor until the video is as it was."
# The parts the message names, read by themselves, say the cut is the wrong one.
NOT_MEANT = "They asked for {parts} to go, and this cut is another part. Cut {parts}."
KEEP_IT = "They want to keep {parts}. Cut only the rest: {rest}."
NOT_MEANT_PLAIN = 'It wasn\'t clear which part should go, so it wasn\'t cut. Say it with times, like "cut 4 to 9 seconds".'
# After a part of the same reply was cut: "it wasn't cut" read as if nothing was.
NOT_MEANT_MORE = "Another part wasn't cut, because it wasn't clear which one was meant. Ask for that one by itself, with times."
# For the model and the steps, once every part the message names is cut.
ALL_CUT = "Nothing to change: every part that was named is cut out already."
# Two looks at the message don't agree on that part: the person says it, in
# words that are read right without this line. Asked "should it go, or
# everything else?", they answered "everything else", and gemma4:e4b took that
# for the part to go as often as not.
WHICH_PART = 'That cut wasn\'t made yet. Say "cut {part}" or "keep only {part}".'
# For the model, when the message only asks or tells something.
NOT_ASKED = "Not done: they did not ask to change the video. Answer them in plain words and call no editing tool."
# A cut sent for another kind of ask ("speed up the last 5 seconds", "cut it at
# 10 seconds"): for the model, and what the person reads.
NOT_A_CUT = ("Not cut: they did not ask for a part to go, so never cut for this. The other editing tools change a whole piece, "
             "not a stretch of it: if they named a stretch, change nothing and tell them that can't be done from here. Else "
             "make the change they asked for.")
NO_PART = ('Nothing was cut: the message doesn\'t say that a part should go. To cut one, say it with times, like "cut 4 to 9 '
           'seconds". Speed and sound change for the whole video or a whole piece of it, not for a stretch.')
WHICH_END = 'Which part should go? Say it with times, like "cut the last 5 seconds" or "cut 4 to 9 seconds".'
NOT_SECONDS = "from and to are seconds, as plain numbers."
NOT_SECONDS_PLAIN = "The times to cut weren't clear, so nothing was cut."
TOO_LONG = "The video is only {end} s long, so nothing was cut."
BACKWARDS = "A stretch can't end at {b} s when it starts at {a} s, so it wasn't cut."
CUT_PAST_END = "The video ends at {end} s, so nothing was cut from {a} s."
TOO_SHORT = "From {a} to {b} s is shorter than one picture of the video, so it wasn't cut."
HOLE = ("The video has an empty stretch between its pieces from {a} to {b} s, so AI Chat can't cut there. You can do it by "
        "hand in the editor.")
# With the answer to a cut, for the model.
CUT_TIMES = "still those from before the cut"
CUT_ALREADY = "Nothing to change: that stretch is cut out already."
NOT_CUT_WHOLE = "Nothing was cut. {why}"
BENT = ("The speed wasn't changed: the video plays at a changing speed there, and some captions would no longer fit it. You "
        "can do it by hand in the editor.")
NO_PIECE = "The piece to change wasn't found, so that change wasn't made."
NOT_TAKEN = "The editor didn't take that change."
NOT_SOUND = ("AI Chat can't change that setting, only the volume and the sound on or off. The editor's own panel has the "
             "rest.")
NOT_VOLUME = "The volume can be from 0 to 400%."
NOT_SPEED = "The speed can be from 0.0625x to 16x."
SAME = "Nothing to change: it is already so."
TITLE_DONE = "Nothing to change: that is done already."
TITLE_SAME = "Nothing to change: the title is like that already."
PIECE_GONE = "Nothing to change: that piece is cut out."
NO_PICTURE = "There is no video on this timeline to cut."
UNREAD = "The change went in, but the editor didn't say how the project looks now. Look at it before you ask again."
# What a step says in the chat instead of the tool's own data.
SAID = "The change is in the editor."
SAID_BY = {CUT: "The stretch was cut out.", SPEED: "The speed was changed.",
           TITLE: "The title was added.", CHANGE: "The title was changed.", TAKE_OFF: "The title was removed."}
SAID_UNDO = "It was taken back in the editor."

# What the model is told while the tools are offered (tuned on gemma4:e4b).
LINE_WHOLE = ('"It", "this" and "the video" mean the whole video open in the editor, listed above: never ask which '
              "clip or part. Its pieces are {ids}; the editing tools take those ids, never the clip's number.")
LINE_EACH = " For its {what}, call the tool once for each of {ids}, all at once."
LINE_TITLE = "A title: its words go in style.content, and it starts at 0 unless they say when. Never ask when or how long."
LINE_CUT = '"Cut 10 to 15" means that stretch goes and the rest stays.'
LINE_SPLIT = ('Only splitting the video ("split it at 10") can\'t be done from here. Tell them: put the playhead there and '
              "press Ctrl+B in the editor.")
LINE_ASK = ('If they don\'t say what to change ("make it better"), ask one short question and change nothing.')
LINE_NO_SPEED = ("Changing this video's speed{sound} can't be done from here: it has too many pieces. They can do it by hand "
                 "in the editor. If they ask for that, tell them so in one sentence and change nothing.")
NOT_CUT = "Nothing was cut: the video has {what} that would no longer fit the picture. {how}"
NOT_SPED = "The speed wasn't changed: the video has {what} that would no longer fit the picture. {how}"
# How to get on: with nothing but titles in the way, and with anything else.
TITLE_FIRST = 'Say "{ask}", or cut first and add titles after.'
TITLE_SLOWS = 'Say "{ask}", or change the speed first and add titles after.'
BY_HAND = "You can do it by hand in the editor."
HOOK_TOO_LONG = "The title at the start would then last longer than the video. Make the title shorter or remove it first."
PAST_END = "The video ends at {end:g} s, so a title can't start at {start:g} s."
NO_WORDS = "The title has no words. Send them as style.content."
NO_WORDS_PLAIN = "The title had no words, so it wasn't added."
# What the person reads: the project before and after, never the model's word.
# The window says these in its own language (assistantChat.ts editSaid).
CUT_OUT = "Cut out {what} s."
SPLIT_AT = "Split at {what} s. Nothing was removed."
LENGTH = "The video is now {now} s long. It was {was} s."
SPEED_ALL = "The speed is now {to}x for the whole video."
SPEED_SOME = "The speed is now {to}x for {some} of the video's {all} pieces."
VOLUME_ALL = "The volume is now {to}% for the whole video."
VOLUME_WAS = "The volume is now {to}% for the whole video. It was {was}%."
VOLUME_SOME = "The volume is now {to}% for {some} of the video's {all} pieces."
MUTE_ALL = {True: "The video's sound is now off.", False: "The video's sound is now on."}
MUTE_SOME = {True: "The sound is now off for {some} of the video's {all} pieces.",
             False: "The sound is now on for {some} of the video's {all} pieces."}
SOUND_OF = "The sound was changed of: {what}."
TITLED = 'Added the title "{words}" from {start} to {end} s.'
WAS_SPEED = "The speed was already {to}x, so it wasn't changed."
WAS_VOLUME = "The volume was already {to}%, so it wasn't changed."
WAS_MUTED = {True: "The sound was already off.", False: "The sound was already on."}
MOVED_IN = "It runs from {start:g} to {end:g} s, so the video doesn't get longer."
OTHER_CLIP = ("They named another clip. Cuts, speed, volume and titles work only on the video open in the editor{open}. "
              "If they ask for one of those, say so, and that they can open the other clip in the editor first.")
BUSY = ("AI Chat is still working on another message for the video open in the editor. If they ask for a cut, speed, "
        "volume or a title, tell them to ask again in a moment.")


class No(Exception):
    """An edit that was not made; the message is the plain sentence. `plain`
    is the person's when the model's names pieces or says what to do next."""

    def __init__(self, message: str, plain: str = ""):
        super().__init__(message)
        self.plain = plain or message


class Stop(No):
    """What happened isn't known (or can't be read): the reply ends here."""


# ---- reading the project -------------------------------------------------------------------------

def mark(raw: dict | None) -> str:
    """A hash of what the project holds: not of what the window shows of it,
    nor of its id counter (an undo leaves that where it was)."""
    kept = {k: v for k, v in (raw or {}).items() if k not in ("view", "mint")}
    return hashlib.sha256(json.dumps(kept, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _tab(view: dict) -> dict:
    """The timeline showing, or an empty one."""
    return next((t for t in view.get("timelines") or () if t["id"] == view.get("activeTimelineId")),
                {"id": "", "tracks": [], "clips": []})


def _end(clip: dict) -> float:
    return clip["start"] + clip["duration"]


def main_pieces(view: dict) -> list[dict]:
    """The video's own pieces on the tab showing, in time order: those on
    Clips Kitty's main lane, else on the lane with the most picture."""
    tab = _tab(view)
    pictures = [c for c in tab["clips"] if c["kind"] in ("video", "image") and not c.get("kittyAnimation")]
    if not pictures:
        return []
    lane = next((t["id"] for t in tab["tracks"] if t.get(ROLE) in MAIN_ROLES
                 and any(c["trackId"] == t["id"] for c in pictures)), None)
    if lane is None:
        lengths: dict[str, float] = {}
        for c in pictures:
            lengths[c["trackId"]] = lengths.get(c["trackId"], 0.0) + c["duration"]
        lane = max(lengths, key=lambda k: lengths[k])
    return sorted((c for c in pictures if c["trackId"] == lane), key=lambda c: c["start"])


def _hook_title(clip: dict) -> bool:
    return clip["kind"] == "text" and clip["start"] < 0.05


def loose(view: dict) -> list[dict]:
    """What a cut would leave behind on the tab showing, by hand too: every
    piece but the picture's column (the main pieces and those linked to them),
    its captions, and a title that starts with the video and ends before it."""
    pieces = main_pieces(view)
    if not pieces:
        return []
    ours = {c["id"] for c in pieces}
    links = {c.get("kittyTimeLink") for c in pieces} - {None}
    end = max(_end(c) for c in pieces)
    return [c for c in _tab(view)["clips"]
            if not (c["id"] in ours or c.get("kittyTimeLink") in links or c.get(docs.HEARD) or c.get("kittyLookLink")
                    or (_hook_title(c) and _end(c) < end - 0.05))]


def _named(clips: list[dict], view: dict, languages=()) -> str:
    """"an animation and a title": what the loose pieces are. `languages`
    are the project's language tabs: a sound of its own there is the dub."""
    voice = {t["id"] for t in _tab(view)["tracks"] if t.get(ROLE) in VOICE_ROLES}
    found = []
    for c in clips:
        what = ("an animation" if c.get("kittyAnimation") else
                "a voice-over" if c.get("kittyVoice") or c["trackId"] in voice else
                "a dub" if c["kind"] == "audio" and view.get("activeTimelineId") in languages else
                "a separate sound" if c["kind"] == "audio" else
                "a title or text" if c["kind"] == "text" else "another layer")
        if what not in found:
            found.append(what)
    return found[0] if len(found) == 1 else ", ".join(found[:-1]) + " and " + found[-1]


def shown_to_model(raw: dict) -> dict:
    """The document the editor's MCP server reads its summary from: the tab
    showing, without the captions and with one piece for each linked column,
    no file paths (a media file's name only) and none of Clips Kitty's own
    keys. Only what is read is smaller; the project is not touched."""
    out = copy.deepcopy(raw)
    tab = docs.showing(raw)
    lanes = {k: v for k, v in (raw.get("lanes") or {}).items() if v.get("sequence") == tab}
    kept = {k: v for k, v in (out.get("items") or {}).items()
            if v.get("lane") in lanes and not v.get("kittyLookLink") and not v.get(docs.HEARD)}

    def on_main(item: dict) -> bool:
        return lanes[item["lane"]].get(ROLE) in MAIN_ROLES

    said = {i.get("kittyTimeLink") for i in kept.values() if on_main(i)} - {None}
    items = {}
    for iid, item in kept.items():
        link = item.get("kittyTimeLink")
        if link and not on_main(item):
            if link in said:
                continue
            said.add(link)
        items[iid] = item
    out["items"] = items
    used = {((i.get("content") or {}).get("media") or {}).get("media") for i in items.values()
            if isinstance(i.get("content"), dict)}
    out["media"] = {k: {**v, "path": os.path.basename(str(v.get("path") or "").replace("\\", "/"))}
                    for k, v in (out.get("media") or {}).items() if k in used}
    return _without_kitty(out)


def _without_kitty(value):
    if isinstance(value, dict):
        return {k: _without_kitty(v) for k, v in value.items() if not str(k).startswith("kitty")}
    if isinstance(value, list):
        return [_without_kitty(v) for v in value]
    return value


# ---- the project on screen, for one message ------------------------------------------------------

class Window:
    """The open project as one chat message edits it, over the live bridge.

    `rev`, `raw` and `view` are the last document the model was given. `trail`
    holds a hash of the project before each step of this reply that still
    stands: its length is how many times Ctrl+Z takes the reply back."""

    def __init__(self, bridge, data_dir, project_id: str, memory: dict):
        self.bridge, self.data_dir, self.project_id, self.memory = bridge, data_dir, project_id, memory
        self.path = live.project_dir(data_dir, project_id)
        self.roots = live.roots_of(data_dir, project_id)
        manifest = registry.load(data_dir, project_id) or {}
        self.languages = frozenset(manifest.get("languages") or ())
        self.of_clip = manifest.get("kind", "clip") == "clip"
        self.trail: list[str] = []
        self.undone = False
        self.changed_by_hand = False
        self.why = self.plain = ""      # the last refusal: the model's words, the person's
        self.stopped = ""       # set once the project's state isn't known
        self.landed = ""        # said instead of the tool's answer
        self.note = ""          # said beside it: what the app made different
        self.same = False       # the last edit changed nothing
        self.taken_back = False
        self.ran: set[str] = set()      # the tools that changed the project
        self.elsewhere = False  # one of the app's own tools changed something else
        self._pin(self._read())
        self._start_over()

    def _start_over(self) -> None:
        """What `lines` tells begins here: the message, or an undo in it."""
        self.first = self.view
        self.landed_ops: list[tuple[dict, str | None]] = []
        self.same_ops: list[dict] = []
        self.cuts: list[tuple[float, float]] = []       # in the times of `first`
        self.splits: list[float] = []
        # Each cut (start, end, 0) and speed change (start, end, factor) of
        # this reply, in the times the video had then.
        self.bends: list[tuple[float, float, float]] = []
        self.root: dict[str, str] = {}          # a piece a cut made -> the one the model knows
        self.uncut: tuple | None = None         # how this reply stood before its first cut
        self.title_asks: set[str] = set()       # the settings of titles this reply changed
        self.title_done: set[tuple[str, str]] = set()   # (title, setting) it changed
        self.titles_same: list[str] = []        # the words of a title that was as asked already
        self.titling: frozenset = frozenset()   # the titles the app is changing right now

    def _read(self):
        snap = self.bridge.read(self.project_id, self.path)
        if snap.raw is None or snap.document is None:
            raise live.Refused("failed")
        return snap

    def _pin(self, snap) -> None:
        self.rev, self.raw, self.view = snap.rev, snap.raw, snap.document

    # ---- what the relay asks

    def answer(self, method: str, params: dict) -> dict:
        """One call of the editor's MCP server, answered as the window
        would. Raises No with the plain sentence."""
        if method not in ("project.get", "edit.apply", "edit.undo"):
            raise No("AI Chat can't do that in the editor.")
        if not registry.same_path(params.get("path"), self.path):
            raise No("That is not the project open in the editor.")
        created = None
        if method != "project.get":
            if self.stopped:
                raise Stop(self.stopped)
            created = self.apply(params.get("command")) if method == "edit.apply" else self.undo()
        shown = shown_to_model(self.raw)
        frame = (((self.raw.get("sequences") or {}).get(docs.showing(self.raw)) or {}).get("frame")) or {}
        rate = frame.get("rate") if isinstance(frame.get("rate"), dict) else {"num": 30, "den": 1}
        out = {"settings": {"name": "", "width": frame.get("width"), "height": frame.get("height"),
                            "rateNum": rate.get("num"), "rateDen": rate.get("den")},
               "project": shown, "canUndo": bool(self.trail), "canRedo": False}
        if created:
            out["createdId"] = created
        return out

    def apply(self, command) -> str | None:
        command = self._checked(command)
        before, was, was_rev = mark(self.raw), self.view, self.rev
        try:
            done = self.bridge.apply(self.project_id, self.path, self._with_captions(command), rev=self.rev)
            rev, created = done.rev_after, done.created_id
        except live.NotShown:
            raise No(GONE) from None
        except live.Refused as e:
            if e.code != "timeout":
                raise No(self._refusal(e)) from None
            # It may still have gone in: never called refused.
            snap = self._look()
            if snap is None or snap.rev != self.rev + 1 or not went_in(command, self.view, snap.document):
                self.stopped = UNSURE
                raise Stop(UNSURE) from None
            rev, created = snap.rev, None
        self._after(rev)
        # The editor makes no undo step for a change that changes nothing:
        # counting one would take back the person's own last change.
        self.same = rev == was_rev or (not self.stopped and mark(self.raw) == before)
        if self.same:
            self.same_ops.append(command)
        else:
            self.trail.append(before)
            self._note(command, created, was)
        return created

    def _note(self, command: dict, created: str | None, was: dict) -> None:
        """What a step of ours did, for `lines`."""
        op = command["op"]
        self.landed_ops.append((command, created))
        if self.titling:
            return
        if op == "setClipSpeed":
            old, new = ({c["id"]: c for c in main_pieces(v)}.get(command["clipId"]) for v in (was, self.view))
            if old and new and old["duration"] > 0:
                self.bends.append((old["start"], _end(old), new["duration"] / old["duration"]))
        elif op == "splitClips":
            self.splits.append(self._then(float(command["time"]), True))
            known = {c["id"] for c in main_pieces(was)}
            parent = command["clipIds"][0]
            for c in main_pieces(self.view):
                if c["id"] not in known:
                    self.root[c["id"]] = self.root.get(parent, parent)
        elif op == "removeClips":
            gone = [c for c in main_pieces(was) if c["id"] in command["clipIds"]]
            a, b = min(c["start"] for c in gone), max(_end(c) for c in gone)
            merged: list[tuple[float, float]] = []
            for x, y in sorted([*self.cuts, (self._then(a, False), self._then(b, True))]):
                if merged and x <= merged[-1][1] + 0.01:
                    merged[-1] = (merged[-1][0], max(y, merged[-1][1]))
                else:
                    merged.append((x, y))
            self.cuts = merged
            self.bends.append((a, b, 0.0))

    def _then(self, at: float, end: bool) -> float:
        """A time on the video as it is, in the times it had when the person
        asked. `end`: of a stretch that ends there, so what was cut out right
        at that time is not in it."""
        for a, b, factor in reversed(self.bends):
            if factor:
                stop = a + (b - a) * factor
                at = at if at <= a else at + b - stop if at >= stop else a + (at - a) / factor
            elif a < at - 0.005 or (not end and a <= at + 0.005):
                at += b - a
        return at

    def _now(self, at: float) -> float:
        """A time the person asked in, on the video as it is now."""
        for a, b, factor in self.bends:
            at = at if at <= a else at + (b - a) * (factor - 1) if at >= b else a + (at - a) * factor
        return at

    def now_ids(self, clip_id) -> list[str]:
        """The pieces a piece the model knows is now: a cut inside it left
        two, and one at its start gave the rest a new id. None when all of it
        is cut out; an id that is none of the video's pieces stays."""
        now = [c["id"] for c in main_pieces(self.view) if self.root.get(c["id"], c["id"]) == clip_id]
        return now if now or clip_id in {c["id"] for c in main_pieces(self.first)} else [clip_id]

    # ---- a stretch to cut out

    def stretch(self, start, end) -> tuple[float, float] | None:
        """The stretch the model named, on the video as it is now, with
        everything that would refuse it checked before anything is changed;
        None when it is cut out already."""
        pieces = main_pieces(self.view)
        if not pieces:
            raise No(NO_PICTURE)
        whole = max(_end(c) for c in main_pieces(self.first))
        a, b = _between(start, end, whole)
        if a < 0 or b < 0:
            raise No(TOO_LONG.format(end=_n(whole)))
        if a >= whole - 0.001:
            raise No(CUT_PAST_END.format(end=_n(whole), a=_n(a)))
        if b <= a:
            raise No(BACKWARDS.format(a=_n(a), b=_n(b)))
        b = min(b, whole)
        edges = [x for c in pieces for x in (c["start"], _end(c))]

        def at(asked: float) -> float:
            """At a join, when the editor could make no piece that short."""
            now = self._now(asked)
            near = min(edges, key=lambda x: abs(x - now))
            return near if abs(near - now) < TOUCH else now

        rate = (((self.raw.get("sequences") or {}).get(docs.showing(self.raw)) or {}).get("frame") or {}).get("rate")
        rate = rate if isinstance(rate, dict) and rate.get("num") else {"num": 60, "den": 1}
        a_now, b_now = at(a), at(b)
        if b_now - a_now < max(TOUCH, (rate.get("den") or 1) / rate["num"] - 0.0005):
            if any(x <= a + TOUCH and b <= y + TOUCH for x, y in self.cuts):
                return None
            raise No(TOO_SHORT.format(a=_n(a, 3), b=_n(b, 3)))
        inside = [c for c in pieces if _end(c) > a_now + 0.001 and c["start"] < b_now - 0.001]
        filled_s = sum(min(_end(c), b_now) - max(c["start"], a_now) for c in inside)
        if filled_s < b_now - a_now - 0.01:
            raise No(HOLE.format(a=_n(a), b=_n(b)))
        if len(inside) == len(pieces) and a_now <= min(edges) + 0.001 and b_now >= max(edges) - 0.001:
            if self.uncut is not None:
                self._cuts_back()
            raise No(WHOLE)
        self._fits(max(edges) - (b_now - a_now))
        return a_now, b_now

    def over(self, at: float) -> str | None:
        """The piece that plays on across `at`."""
        return next((c["id"] for c in main_pieces(self.view) if c["start"] + 0.001 < at < _end(c) - 0.001), None)

    def inside(self, a: float, b: float) -> list[str]:
        return [c["id"] for c in main_pieces(self.view) if c["start"] >= a - 0.001 and _end(c) <= b + 0.001]

    def _cuts_back(self) -> None:
        """Every cut of this reply taken back, with what came after the first."""
        to, landed, same, splits, bends, root = self.uncut
        rev = self.rev
        while len(self.trail) > to:
            rev, why, _ = self._step_back(rev, self.trail[-1])
            if why is not None:
                self._after(rev)
                self._start_over()
                self.stopped = HALF_BACK
                raise Stop(HALF_BACK)
            self.trail.pop()
        self._after(rev)
        self.landed_ops, self.same_ops, self.splits, self.bends, self.root = landed, same, splits, bends, root
        self.cuts, self.uncut = [], None
        raise No(NOTHING_LEFT, NOTHING_LEFT_PLAIN)

    def standing(self) -> tuple:
        """What `_cuts_back` goes back to."""
        return (len(self.trail), list(self.landed_ops), list(self.same_ops), list(self.splits), list(self.bends),
                dict(self.root))

    def take_back(self, to: int) -> None:
        """The steps of this reply after the first `to`, all of them splits:
        a cut that could not be finished. What refused it may refuse this too
        (an open window, a drag), so it is tried again for a moment."""
        rev, left = self.rev, BACK_TRIES
        while len(self.trail) > to and not self.stopped:
            rev, why, code = self._step_back(rev, self.trail[-1])
            if why is None:
                self.trail.pop(), self.landed_ops.pop(), self.splits.pop()
                self._after(rev)
                continue
            left -= 1
            if left < 1 or code not in (*live.WINDOW_REFUSALS, "busy"):
                return
            time.sleep(BACK_WAIT)

    def lines(self) -> list[dict]:
        """What this reply did to the project, as {"text", "values"}: read
        from the project itself, so a half-done ask is told as half done."""
        out: list[dict] = []

        def say(text: str, **values) -> None:
            line = {"text": text, "values": {k: str(v) for k, v in values.items()}}
            if line not in out:
                out.append(line)

        def of(done: list, every: str, part: str, **values) -> None:
            if done and len(done) == len(pieces):
                say(every, **values)
            elif done:
                say(part, some=len(done), all=len(pieces), **values)

        pieces, before = main_pieces(self.view), main_pieces(self.first)
        ours = {c["id"] for c in pieces} | {c["id"] for c in before}
        ops_done = [c for c, _ in self.landed_ops]
        if self.taken_back:
            say(SAID_UNDO)
        if self.cuts:
            say(CUT_OUT, what=", ".join(f"{_n(a)}-{_n(b)}" for a, b in self.cuts))
        # Only what a cut that failed could not take back.
        left = [t for t in self.splits if not any(a - 0.02 <= t <= b + 0.02 for a, b in self.cuts)]
        if left:
            say(SPLIT_AT, what=", ".join(_n(t) for t in left))
        now, was = (max((_end(c) for c in some), default=0.0) for some in (pieces, before))
        for to in dict.fromkeys(float(c["speed"]) for c in ops_done if c["op"] == "setClipSpeed"):
            of([c for c in pieces if abs(c["speed"] - to) < 0.005], SPEED_ALL, SPEED_SOME, to=_n(to))
        if abs(now - was) > 0.02:
            say(LENGTH, now=_n(now, 1), was=_n(was, 1))
        patches = [(c["clipId"] in ours, c.get("patch") or {}) for c in ops_done if c["op"] == "updateClip"]
        for to in dict.fromkeys(float(p["volume"]) for mine, p in patches if mine and p.get("volume") is not None):
            old = {_n(c["volume"] * 100, 0) for c in before}
            done = [c for c in pieces if abs(c["volume"] - to) < 0.005]
            if len(done) == len(pieces) and len(old) == 1 and old != {_n(to * 100, 0)}:
                say(VOLUME_WAS, to=_n(to * 100, 0), was=old.pop())
            else:
                of(done, VOLUME_ALL, VOLUME_SOME, to=_n(to * 100, 0))
        for to in dict.fromkeys(bool(p["muted"]) for mine, p in patches if mine and p.get("muted") is not None):
            of([c for c in pieces if bool(c.get("muted")) is to], MUTE_ALL[to], MUTE_SOME[to])
        touched = {c["clipId"] for c in ops_done if c["op"] == "updateClip"} - ours
        if touched:
            others = [c for c in _tab(self.view)["clips"] if c["id"] in touched]
            if others:
                say(SOUND_OF, what=_named(others, self.view, self.languages))
        texts = {c["id"]: c for c in _tab(self.view)["clips"]}
        old = {c["id"] for c in _tab(self.first)["clips"]}
        for command, created in (x for x in self.landed_ops if x[0]["op"] == "addTextClip"):
            words = str((command.get("style") or {}).get("content") or "")
            clip = texts.get(created) or next((c for i, c in texts.items() if i not in old and c["kind"] == "text"
                                               and (c.get("text") or {}).get("content") == words), None)
            if clip is not None:
                old.add(clip["id"])
                say(TITLED, words=str(clip["text"]["content"]), start=_n(clip["start"], 1), end=_n(_end(clip), 1))
        gone_or_new = set().union(*(chat_titles.ids_in(c) for c in ops_done if c["op"] in ("batch", "removeClips")))
        for text, values in chat_titles.lines(self.titles(self.first), self.titles(), gone_or_new, self.title_asks):
            say(text, **values)
        for words in self.titles_same:
            if not gone_or_new:
                say(chat_titles.ALREADY, words=words)
        # What was already so, unless the same setting was changed elsewhere.
        for command in self.same_ops:
            patch = command.get("patch") or {}
            if command["op"] == "setClipSpeed" and not any(c["op"] == "setClipSpeed" for c in ops_done):
                say(WAS_SPEED, to=_n(float(command["speed"])))
            if patch.get("volume") is not None and not any(p.get("volume") is not None for _, p in patches):
                say(WAS_VOLUME, to=_n(patch["volume"] * 100, 0))
            if patch.get("muted") is not None and not any(p.get("muted") is not None for _, p in patches):
                say(WAS_MUTED[bool(patch["muted"])])
        return out

    def _after(self, rev: int) -> None:
        """The project after a step of ours, for the model. When someone
        changed it in between, the revision stays the step's own, so the next
        edit is refused."""
        snap = self._look()
        if snap is None:
            self.rev = rev
            self.stopped = self.landed = UNREAD
            return
        self.changed_by_hand = self.changed_by_hand or snap.rev != rev
        self._pin(snap)
        self.rev = rev

    def _look(self):
        try:
            return self._read()
        except (live.Refused, live.NotShown):
            return None

    def _refusal(self, e: live.Refused) -> str:
        if e.code == "conflict":
            self.changed_by_hand = True
            return CHANGED
        return live.window_sentence(e, self.data_dir, self.project_id)

    # ---- the checks before a change

    def _checked(self, command) -> dict:
        try:
            ops.check(command, kind="chat", roots=self.roots)
        except (ops.NotAllowed, ops.BadPath) as e:
            raise No(live.MESSAGES[e.code]) from None
        op, command = command["op"], dict(command)
        if self.titling:
            return self._title_command(command)
        if op not in OPS:
            raise No(live.MESSAGES["not_allowed"])
        if op == "updateClip":
            self.sound_only(command.get("patch"))
        if op == "setClipSpeed" and not _within(command.get("speed"), *SPEEDS):
            raise No(NOT_SPEED)
        if op == "addTextClip" and not command.get("trackId"):
            command["above"] = True             # over the picture, as a title is
        if op == "addTextClip":
            style = command.get("style")
            if not str((style.get("content") if isinstance(style, dict) else "") or "").strip():
                raise No(NO_WORDS, NO_WORDS_PLAIN)      # the editor would write "Your text"
            self._inside(command)
        named = [str(i) for i in command.get("clipIds") or ([command["clipId"]] if command.get("clipId") else [])]
        pieces = main_pieces(self.view)
        known = set(shown_to_model(self.raw).get("items") or {})
        for one in named:
            if one not in known:
                ids = ", ".join(c["id"] for c in pieces[:IDS_LIMIT])
                raise No(f"There is no piece {one}. The video's pieces are {ids}." if ids else NO_PICTURE,
                         NO_PIECE if ids else "")
        if op in CUT_OPS:
            ours = [c for c in pieces if c["id"] in named]
            if not ours or len(ours) < len(named):
                raise No(NO_PICTURE)
            if op != "splitClips":
                # The video's pieces always close up, whatever the model sent:
                # no black between them.
                command["ripple"] = True
            self._cut(op, command, ours, pieces)
        return command

    def _title_command(self, command: dict) -> dict:
        """The app's own change to the titles it named, and nothing else."""
        parts = command["commands"] if command["op"] == "batch" else [command]
        fits = all(c["op"] in chat_titles.TITLE_OPS and (c["op"] != "updateClip" or set(c.get("patch") or {}) == {"text"})
                   and chat_titles.ids_in(c) for c in parts)
        if not fits or not chat_titles.ids_in(command) <= self.titling:
            raise No(live.MESSAGES["not_allowed"])
        return command

    def titles(self, view: dict | None = None) -> list[dict]:
        return chat_titles.titles(_tab(view or self.view))

    def _with_captions(self, command: dict) -> dict:
        """What is sent for `command`: with the captions the editor would
        leave behind (kitty_editor/chat_captions.py)."""
        op, tab = command["op"], _tab(self.view)
        if op not in ("removeClips", "setClipSpeed") or self.titling:
            return command
        clips = chat_captions.exact(tab["clips"], self.raw)
        if op == "removeClips":
            sent = chat_captions.removed(command, clips)
        else:
            # The editor's own rule (concat-doc place.rs): the bottom lane
            # takes the others along unless that is switched off.
            sequence = (self.raw.get("sequences") or {}).get(tab["id"]) or {}
            lane = next(c["trackId"] for c in clips if c["id"] == command["clipId"])
            sent = chat_captions.sped(command, clips, bool(sequence.get("linkage", True)) and tab["tracks"][0]["id"] == lane)
        if sent is not command:
            ops.check(sent, kind="chat", roots=self.roots)
        return sent

    @staticmethod
    def sound_only(patch) -> None:
        """Only the volume and the mute, within what makes sense."""
        given = {k: v for k, v in patch.items() if v is not None} if isinstance(patch, dict) else {}
        if not given or set(given) - set(SOUND):
            raise No(NOT_SOUND)
        if "volume" in given and not _within(given["volume"], 0.0, VOLUME_TOP):
            raise No(NOT_VOLUME)

    def _inside(self, command: dict) -> None:
        """A title never makes the video longer: one that would run past the
        end is made shorter, or moved back when it starts right at the end."""
        pieces = main_pieces(self.view)
        start, length = command.get("start"), command.get("duration")
        length = TITLE_S if length is None else length
        if not pieces or not all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in (start, length)):
            return              # the editor says what is wrong with it
        end = max(_end(c) for c in pieces)
        if start > end + 0.05:
            raise No(PAST_END.format(end=round(end, 2), start=round(start, 2)))
        if start + length <= end + 0.001:
            return
        if end - start < 1.0:
            start = max(0.0, end - length)
        command["start"], command["duration"] = start, end - start
        self.note = MOVED_IN.format(start=round(start, 2), end=round(end, 2))

    def _cut(self, op: str, command: dict, ours: list, pieces: list) -> None:
        """A split, a remove or a speed change of the video, on the document
        as it is now: a title or an animation added earlier in the same reply
        counts too."""
        new_end = max(_end(c) for c in pieces)
        if op == "removeClips":
            if len(ours) == len(pieces):
                raise No(WHOLE)
            new_end -= sum(c["duration"] for c in ours)
        elif op == "setClipSpeed":
            new_end += sum(c["duration"] * ((c.get("speed") or 1.0) / command["speed"] - 1.0) for c in ours)
        self._fits(new_end, op == "setClipSpeed")
        if op == "setClipSpeed" and chat_captions.bent(_tab(self.view)["clips"], ours[0]):
            raise No(BENT)

    def _fits(self, new_end: float, speed: bool = False) -> None:
        """Whether everything but the pieces follows a cut or a speed change
        that makes the video end at `new_end`."""
        left = loose(self.view)
        if left:
            titles = self.titles()
            what, how = _named(left, self.view, self.languages), BY_HAND
            if all(any(c["id"] == t["id"] for t in titles) for c in left):
                what = "a title" if len(left) == 1 else "titles"
                how = (TITLE_SLOWS if speed else TITLE_FIRST).format(
                    ask="remove the title" if len(titles) == 1 else "remove all titles" if len(left) > 1
                    else f"remove the {chat_titles.words_of(left[0])} title")
            raise No((NOT_SPED if speed else NOT_CUT).format(what=what, how=how))
        if any(_hook_title(c) and not c.get(docs.HEARD) and not c.get("kittyLookLink") and _end(c) > new_end + 0.05
               for c in _tab(self.view)["clips"]):
            raise No(HOOK_TOO_LONG)

    # ---- undo

    def undo(self) -> None:
        """AI Chat's "undo that": this reply's own steps when it made any,
        else those of its last reply that changed this project, and only
        while the project is just as that reply left it. Once a reply."""
        if self.undone:
            raise No(NO_UNDO)
        ours = bool(self.trail)
        trail = list(self.trail)
        if not ours:
            last = self.memory.get(self.project_id)
            if last is None:
                raise No(NO_UNDO)
            # The revision starts again with each start of the editor, so the
            # project itself is compared too.
            if (last["rev"], last["mark"]) != (self.rev, mark(self.raw)):
                raise No(HAND_UNDO)
            trail = list(last["trail"])
        self.undone = True
        total, rev, why = len(trail), self.rev, None
        while trail and why is None:
            rev, why, _ = self._step_back(rev, trail[-1])
            if why is None:
                trail.pop()
        back = total - len(trail)
        if ours:
            self.trail = trail
        elif back:
            self.memory.pop(self.project_id, None)
        if back:
            self._after(rev)
            self._start_over()
        if why is None:
            self.taken_back = True
            return
        if not back:
            raise why
        # Some of it: said as it is.
        self.landed = f"{back} of {total} steps were taken back. {why}"

    def _step_back(self, rev: int, before: str) -> tuple[int, No | None, str]:
        """The editor's own undo of one step, to the project hashed `before`:
        (the revision after it, why it wasn't made, the refusal's code)."""
        try:
            return self.bridge.undo(self.project_id, self.path, rev=rev).rev_after, None, ""
        except live.NotShown:
            return rev, No(GONE), "gone"
        except live.Refused as e:
            if e.code != "timeout":
                sentence = self._refusal(e)
                return rev, No(HAND_UNDO if e.code == "conflict" else sentence), e.code
            snap = self._look()
            if snap is None or snap.rev == rev or mark(snap.raw) != before:
                self.stopped = UNSURE
                return rev, Stop(UNSURE), e.code
            return snap.rev, None, ""

    # ---- the app's own tools in the same reply

    def own_tool_ran(self, worked: bool, name: str = "") -> None:
        """One of the app's own tools (an animation, a voice-over) ran in this
        reply. Its one change is a step of the reply, and the project is read
        again; with anything else changed too, or the video's pieces not as
        the model knows them, the old revision stays and the next edit is
        refused."""
        if self.stopped or not worked:
            return
        snap = self._look()
        if snap is not None and snap.rev == self.rev:
            self.elsewhere = True       # not on this project
        if snap is None or snap.rev != self.rev + 1 or mark(snap.raw) == mark(self.raw):
            return

        def places(view):
            return [(c["id"], c["start"], c["duration"], c["sourceStart"], c["speed"]) for c in main_pieces(view)]

        if places(snap.document) == places(self.view):
            self.trail.append(mark(self.raw))
            self.ran.add(name)
            self._pin(snap)

    def remember(self) -> None:
        if self.trail and not self.stopped:
            self.memory[self.project_id] = {
                "rev": self.rev, "mark": mark(self.raw), "trail": list(self.trail), "ran": set(self.ran)}
        elif self.elsewhere:
            # The last thing AI Chat did was not on this project: "undo that"
            # must not reach back to an older edit here.
            self.memory.pop(self.project_id, None)


def _n(value: float, digits: int = 2) -> str:
    return f"{round(value, digits):g}"


def _seconds(value, default: float) -> float:
    """A time the model gave; `default` when it left it out."""
    if value is None or value == "":
        return default
    try:
        at = float("nan") if isinstance(value, bool) else float(value)
    except (TypeError, ValueError):
        at = float("nan")
    if not abs(at) < 1e7:
        raise No(NOT_SECONDS, NOT_SECONDS_PLAIN)
    return at


def _between(start, end, whole: float) -> tuple[float, float]:
    """The two times of a cut, from the start of a video `whole` s long. The
    last 5 seconds may come as -5 (gemma4:e4b wrote the sum itself, "21.9 -
    5", into its call, which Ollama then could not read), to 0 or left out."""
    a, b = _seconds(start, 0.0), _seconds(end, whole)
    if a < 0 and b == 0:
        b = whole
    return (a + whole if a < 0 else a), (b + whole if b < 0 else b)


def _within(value, low: float, high: float) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and low <= value <= high


def filled(line: dict) -> str:
    """One of `lines` in English."""
    return re.sub(r"\{(\w+)\}", lambda m: line["values"].get(m.group(1), m.group(0)), line["text"])


def went_in(command: dict, before: dict, after: dict) -> bool:
    """Whether the project shows what `command` asked for: read after a
    change that wasn't answered in time."""
    was = {c["id"]: c for c in _tab(before)["clips"]}
    now = {c["id"]: c for c in _tab(after)["clips"]}
    op, one = command["op"], now.get(command.get("clipId"))
    if op == "splitClips":
        at = float(command.get("time") or 0.0)
        return len(now) > len(was) and any(i in now and abs(_end(now[i]) - at) < 0.05 and _end(was[i]) > at + 0.001
                                           for i in command.get("clipIds") or () if i in was)
    if op == "removeClips":
        return all(i in was and i not in now for i in command.get("clipIds") or ())
    if op == "setClipSpeed":
        return one is not None and abs(one["speed"] - float(command.get("speed") or 0.0)) < 0.001
    if op == "addTextClip":
        words = (command.get("style") or {}).get("content")
        return any(i not in was and c["kind"] == "text" and (words is None or (c.get("text") or {}).get("content") == words)
                   for i, c in now.items())
    if op == "batch":           # a change to titles
        return all(went_in(c, before, after) for c in command.get("commands") or ())
    if op == "moveClips":
        return all(m["clipId"] in now and abs(now[m["clipId"]]["start"] - m["start"]) < 0.02 for m in command["moves"])
    if op == "trimClip":
        return one is not None and abs(one["duration"] - was[one["id"]]["duration"] - command["delta"]) < 0.02
    if op == "setClipTransform":
        return one is not None and abs(one["offsetY"] - command["offsetY"]) < 0.001
    if op == "updateClip" and isinstance((command.get("patch") or {}).get("text"), dict):
        text = command["patch"]["text"]
        return one is not None and all((one.get("text") or {}).get(k) == text.get(k) for k in ("content", "color", "fontSize"))
    if op == "updateClip":
        patch = {k: v for k, v in (command.get("patch") or {}).items() if v is not None}
        plain = {k: v for k, v in patch.items() if isinstance(v, (bool, int, float))}
        return one is not None and bool(plain) and len(plain) == len(patch) and all(
            abs(float(one.get(k) or 0.0) - float(v)) < 0.001 for k, v in plain.items())
    return False


# ---- the relay -----------------------------------------------------------------------------------

class Relay:
    """What the editor's MCP server connects to in place of the window: one
    JSON line a call. The first connection that shows the token is the only
    one; the listener closes with it."""

    def __init__(self, window: Window):
        self.window, self.token = window, secrets.token_hex(32)
        self._lock = threading.Lock()
        self._taken: socket.socket | None = None
        self._closed = False
        self._listener = socket.create_server(("127.0.0.1", 0))
        self.address = f"127.0.0.1:{self._listener.getsockname()[1]}"
        threading.Thread(target=self._accept, name="ai-chat-relay", daemon=True).start()

    def _accept(self) -> None:
        while True:
            try:
                conn, _ = self._listener.accept()
            except OSError:
                return              # closed
            threading.Thread(target=self._serve, args=(conn,), name="ai-chat-relay-call", daemon=True).start()

    def _serve(self, conn: socket.socket) -> None:
        with conn:
            try:
                conn.settimeout(3.0)
                lines = conn.makefile("rb")
                if not self._let_in(conn, lines.readline(AUTH_LIMIT)):
                    return
                conn.settimeout(None)
                while line := lines.readline(LINE_LIMIT):
                    conn.sendall(self._reply(line))
            except (OSError, ValueError):
                return

    def _let_in(self, conn: socket.socket, line: bytes) -> bool:
        try:
            asked = json.loads(line)
            token = str((asked.get("params") or {}).get("token") or "")
            right = asked.get("method") == "auth" and hmac.compare_digest(token.encode(), self.token.encode())
        except (ValueError, AttributeError):
            return False
        with self._lock:
            if not right or self._taken is not None or self._closed:
                return False
            self._taken = conn
        self._stop_listening()
        conn.sendall((json.dumps({"jsonrpc": "2.0", "id": asked.get("id"), "result": {}}) + "\n").encode())
        return True

    def _reply(self, line: bytes) -> bytes:
        """Always an answer: the MCP server sends an edit again when its
        connection drops."""
        out: dict = {"jsonrpc": "2.0", "id": None}
        try:
            asked = json.loads(line)
            out["id"] = asked.get("id")
            out["result"] = self.window.answer(str(asked.get("method") or ""), asked.get("params") or {})
        except Exception as e:
            out.pop("result", None)
            if not isinstance(e, No):
                print(f"  AI Chat's edit failed: {type(e).__name__}: {e}")
                e = No(live.MESSAGES["failed"])
            self.window.why, self.window.plain = str(e), e.plain
            out["error"] = {"code": -32000, "message": str(e), "data": {"code": "failed"}}
        return (json.dumps(out) + "\n").encode()

    def _stop_listening(self) -> None:
        # shutdown first: on some systems a close alone leaves accept waiting.
        for close in (lambda: self._listener.shutdown(socket.SHUT_RDWR), self._listener.close):
            try:
                close()
            except OSError:
                pass

    def close(self) -> None:
        with self._lock:
            self._closed = True
            conn = self._taken
        self._stop_listening()
        if conn is not None:
            try:
                conn.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass


# ---- one message ---------------------------------------------------------------------------------

def child_env(relay: Relay) -> dict:
    """The MCP process's environment: the relay's address and token, and
    none of Clips Kitty's own names (the bridge secret among them) but the
    folder of the editor's large files, when they moved with the data
    folder. Always both: with neither, the editor would look for the listing
    outside AI apps use."""
    from core import paths

    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("CLIPS_KITTY_", "CONCAT_"))}
    return paths.editor_env({**env, "CONCAT_API_ADDRESS": relay.address, "CONCAT_API_TOKEN": relay.token})


def without_path(tool: dict) -> dict | None:
    """A tool as the model gets it: as the editor describes it, without the
    project's path. None when it takes no path (then nothing is offered)."""
    schema = copy.deepcopy(tool.get("inputSchema") or {})
    props = schema.get("properties") or {}
    if "path" not in props:
        return None
    props.pop("path")
    schema["required"] = [r for r in schema.get("required") or () if r != "path"]
    return {"name": tool["name"], "description": str(tool.get("description") or ""), "inputSchema": schema}


def only_sound(schema: dict) -> None:
    """clip_update's own schema with the settings AI Chat offers."""
    patch = (schema.get("properties") or {}).get("patch") or {}
    if isinstance(patch.get("properties"), dict):
        patch["properties"] = {k: v for k, v in patch["properties"].items() if k in SOUND}


class Edits:
    """The editing tools for one message: the MCP process, its relay, what
    is offered and what the model is told. `close()` ends all of it."""

    def __init__(self, exe: str, window: Window, log_path: Path):
        self.window = window
        self.names: frozenset = frozenset()
        self.tools: list[dict] = []
        self.facts = ""
        self.aimed: list[str] | None = None     # the titles the message means, once the app knows (server/agent.py)
        self._session = None
        self._relay = Relay(window)
        try:
            self._session = automation.Session(exe, [], log_path, CALL_S, argv=automation.window_command(exe),
                                               env=child_env(self._relay))
            self._session.initialize()
            self._listed = self._session.tools()
            self._offer(self._listed)
        except BaseException:
            self._end()
            raise

    def _offer(self, listed: list[dict]) -> None:
        have = {t["name"]: t for t in listed}
        if READ not in have:
            raise automation.EditorError("The editor has no way to read the timeline.")
        timeline = self._session.tool(READ, path=self.window.path).get("timeline")
        if not isinstance(timeline, dict) or not isinstance(timeline.get("clips"), list):
            raise automation.EditorError("The timeline could not be read.")
        view = self.window.view
        ids = [c["id"] for c in main_pieces(view)]
        if not set(ids) <= {c.get("id") for c in timeline["clips"] if isinstance(c, dict)}:
            raise automation.EditorError("The timeline was not read as the project has it.")
        names = [n for n in NAMES if n in have or (n == CUT and ids and SPLIT in have and REMOVE in have)]
        told = json.dumps({"duration": timeline.get("duration"), "clips": timeline["clips"]},
                          separators=(",", ":"), ensure_ascii=False)
        many = len(told) > FACTS_LIMIT
        if many:
            told = json.dumps({"duration": timeline.get("duration")})
            if len(ids) > IDS_LIMIT:
                names = [n for n in names if n != UPDATE]
        if many or not ids:
            names = [n for n in names if n != SPEED]
        tools = [copy.deepcopy(CUT_TOOL) if n == CUT else without_path(have[n]) for n in names]
        if not tools or None in tools:
            raise automation.EditorError("The editor's tools take no project path.")
        for tool in tools:
            if tool["name"] == UPDATE:
                only_sound(tool["inputSchema"])
        titles = self.window.titles() if REMOVE in have and APPLY in have else []
        if titles:
            tools += [copy.deepcopy(chat_titles.CHANGE_TOOL), copy.deepcopy(chat_titles.REMOVE_TOOL)]
        # edit_undo is run by the app, never offered to the model. The two for
        # titles are known without a title too: one may be added in this reply.
        self.tools, self.names = tools, frozenset([
            *names, *([UNDO] if UNDO in have else []), *([CHANGE, TAKE_OFF] if REMOVE in have and APPLY in have else [])])
        lines = ["The open video in the editor now, from timeline_read (times in seconds): " + told]
        if ids and len(ids) <= IDS_LIMIT:
            each = " and ".join(ids)
            what = " or ".join(x for x in ("speed" if SPEED in names and UPDATE not in names else "",
                                           "speed, volume" if SPEED in names and UPDATE in names else
                                           "volume" if UPDATE in names else "",
                                           "mute (muted true)" if UPDATE in names else "") if x)
            lines.append(LINE_WHOLE.format(ids=each) + (LINE_EACH.format(what=what, ids=each) if what else ""))
        if CUT in names:
            lines += [LINE_CUT, LINE_SPLIT]
        if TITLE in names:
            lines.append(LINE_TITLE.replace("A title:", "One more title:", 1) if titles else LINE_TITLE)
        if titles:
            lines.append(chat_titles.LINE_TITLES.format(titles=chat_titles.told(titles)))
        if many and ids:
            lines.append(LINE_NO_SPEED.format(sound="" if UPDATE in names else ", volume or sound"))
        lines.append(LINE_ASK)
        self.facts = "\n".join(lines)

    def refresh(self) -> None:
        """What the model is told, read again (after an undo in the reply)."""
        self._offer(self._listed)

    def lines(self) -> list[dict]:
        return self.window.lines()

    def last_ran(self) -> set:
        """The tools AI Chat last changed this project with, while that can
        still be taken back."""
        return (self.window.memory.get(self.window.project_id) or {}).get("ran") or set()

    def call(self, name: str, arguments: dict) -> tuple[str, dict]:
        """One of the offered tools, or edit_undo for the app: a short answer
        for the model, and {"said"} (the plain sentence for the chat's steps)
        with "stop" when the reply must end there. The project's path is
        always the open one's. The editor's own answer holds the whole
        timeline: one for each of 20 pieces pushed the ask itself out of a
        small model's memory."""
        window = self.window
        if name not in self.names:
            text = f"There is no tool called {name}."
            return text, {"said": text}
        window.why = window.plain = window.landed = window.note = ""
        window.same = False
        given = {k: v for k, v in (arguments or {}).items() if k != "path"}
        if name == UPDATE and "patch" in given:
            # Before the editor's own check of the arguments, whose words are
            # about their shape ("unknown field").
            try:
                window.sound_only(given["patch"])
            except No as e:
                return f"That was refused: {e}", {"said": f"That was refused: {e.plain}"}
        if name == TITLE and isinstance(given.get("style"), dict) and given["style"].get("color"):
            # The editor takes no colour by name, and then adds nothing.
            style = dict(given["style"])
            try:
                style["color"] = chat_titles.color(style["color"])
            except chat_titles.CantChange:
                del style["color"]
            given["style"] = style
        if name == CUT:
            return self.cut_out(given)
        if name in (CHANGE, TAKE_OFF):
            return self.change_title(name, given)
        try:
            # A piece the model knows from before a cut is every piece it is now.
            each = window.now_ids(given["clipId"]) if name in (UPDATE, SPEED) and "clipId" in given else [None]
            if name == UPDATE and any(c["id"] in each for c in self.titles()):
                # A title has no sound: "make the title red and mute it" muted the title.
                each = [c["id"] for c in main_pieces(window.view)]
            if not each:
                return PIECE_GONE, {"said": PIECE_GONE}
            changed = False
            for one in each:
                self._session.tool(name, path=window.path, **(given if one is None else {**given, "clipId": one}))
                changed = changed or not window.same
            window.same = not changed
        except automation.EditorError as e:
            if window.stopped:
                # Not known, or in but not readable: never "refused".
                return window.stopped, {"said": window.stopped, "stop": True}
            if self._session.ended():
                # It went away in the middle of a call.
                window.stopped = UNSURE
                return UNSURE, {"said": UNSURE, "stop": True}
            return ("That was refused: " + (window.why or _plain(str(e), name)),
                    {"said": "That was refused: " + (window.plain or NOT_TAKEN)})
        if window.landed:
            return window.landed, {"said": window.landed, "stop": True}
        if window.same:
            return SAME, {"said": SAME}
        if name != UNDO:
            window.ran.add(name)
        said = " ".join(x for x in (SAID_UNDO if name == UNDO else SAID_BY.get(name, SAID), window.note) if x)
        return json.dumps({"done": said}, separators=(",", ":"), ensure_ascii=False), {"said": said}

    def span(self, given: dict) -> tuple[float, float, float] | None:
        """The stretch a cut_out call names, and the video's length, as the
        person sees it; None for times that are refused anyway."""
        pieces = main_pieces(self.window.first)
        whole = max((_end(c) for c in pieces), default=0.0)
        try:
            a, b = _between((given or {}).get("from"), (given or {}).get("to"), whole)
        except No:
            return None
        return (a, min(b, whole), whole) if 0 <= a < min(b, whole) else None

    def length(self) -> float:
        """How long the video was when the person asked."""
        return max((_end(c) for c in main_pieces(self.window.first)), default=0.0)

    def of_clip(self) -> bool:
        """Whether the project is a clip's (its button is Save, not Export)."""
        return self.window.of_clip

    def moved(self) -> bool:
        """Whether this reply has cut the video or changed its speed: the times
        the person sees are other ones now."""
        return bool(self.window.bends)

    def has_cut(self) -> bool:
        """Whether this reply has cut something out."""
        return bool(self.window.cuts)

    def is_cut(self, start: float, end: float) -> bool:
        """Whether this reply has cut out all of that stretch, in the times
        the person asked in."""
        return any(a <= start + 0.05 and end <= b + 0.05 for a, b in self.window.cuts)

    def cut_out(self, given: dict) -> tuple[str, dict]:
        """The app's own cutting tool: a split at each end of the stretch
        (none where a piece begins or ends already), then its pieces are
        removed and the rest closes up. When a step fails, the ones before it
        are taken back. The answer names no new time: the times of the next
        cut are the old ones too."""
        window = self.window
        steps = len(window.trail)
        try:
            found = window.stretch(given.get("from"), given.get("to"))
            if window.stopped:
                raise Stop(window.stopped)
        except Stop as e:
            return str(e), {"said": str(e), "stop": True}
        except No as e:
            return f"That was refused: {e}", {"said": f"That was refused: {e.plain}"}
        if found is None:
            return CUT_ALREADY, {"said": CUT_ALREADY}
        a, b = found
        uncut = window.standing()
        try:
            for at in (a, b):
                piece = window.over(at)
                if piece is not None:
                    self._session.tool(SPLIT, path=window.path, clipIds=[piece], time=at)
            if window.over(a) or window.over(b):
                raise automation.EditorError(NOT_TAKEN)
            self._session.tool(REMOVE, path=window.path, clipIds=window.inside(a, b), ripple=True)
        except automation.EditorError:
            if not window.stopped and self._session.ended():
                window.stopped = UNSURE
            why = window.plain or NOT_TAKEN
            if not window.stopped:
                window.take_back(steps)
            if window.stopped:
                return window.stopped, {"said": window.stopped, "stop": True}
            said = "That was refused: " + NOT_CUT_WHOLE.format(why=why)
            return said, {"said": said}
        if window.landed:
            return window.landed, {"said": window.landed, "stop": True}
        window.ran.add(CUT)
        window.uncut = window.uncut or uncut
        asked = self.span(given)
        done = {"done": f"{_n(asked[0])} to {_n(asked[1])} s is cut out.", "times": CUT_TIMES}
        return json.dumps(done, separators=(",", ":"), ensure_ascii=False), {"said": SAID_BY[CUT]}

    def titles(self) -> list[dict]:
        """The titles the video has now ([] when they can't be changed from here)."""
        return self.window.titles() if CHANGE in self.names else []

    def animations(self) -> list[dict]:
        """The animations on the open video: {"name", "words"}, its own words
        when it shows any."""
        out = []
        for c in _tab(self.window.view)["clips"]:
            if c.get("kittyAnimation"):
                out.append({"name": str(c.get("name") or "").removeprefix("Animation: ") or "animation",
                            "words": _animation_words(self.window.data_dir, c["kittyAnimation"])})
        return out

    def change_title(self, name: str, given: dict) -> tuple[str, dict]:
        """The app's own tools for titles: `aimed` says which are meant, else
        it is the only one there is, else the person is asked. One undo step."""
        window = self.window

        def no(text: str, stop: bool = False) -> tuple[str, dict]:
            return f"That was refused: {text}", {"said": f"That was refused: {text}", **({"stop": True} if stop else {})}

        there = window.titles()
        if not there:
            return no(chat_titles.NO_TITLE, stop=True)
        meant = [c for c in there if c["id"] in (self.aimed or ())]
        if not meant:
            if len(there) > 1:
                ask = chat_titles.WHICH_GOES if name == TAKE_OFF else chat_titles.WHICH_CHANGE
                return no(ask.format(titles=chat_titles.named(there)), stop=True)
            meant = there
        asked: dict = {}
        try:
            if name == CHANGE:
                asked = chat_titles.wishes(given)
                other = str(given.get("title") or "").strip()
                if not asked and other and not chat_titles.by_words(there, other):
                    asked = {"words": other}        # "make it say HELLO" came as title HELLO
                if not asked:
                    return no(chat_titles.NOT_A_WISH)
                # Once a reply for each setting: "2 seconds longer" and "bigger"
                # were done again after the look back.
                asked = {k: v for k, v in asked.items() if not all((c["id"], k) in window.title_done for c in meant)}
                if not asked:
                    return TITLE_DONE, {"said": TITLE_DONE}
                tab = docs.showing(window.raw)
                frame = ((window.raw.get("sequences") or {}).get(tab) or {}).get("frame") or {}
                end = max((_end(c) for c in main_pieces(window.view)), default=max(_end(c) for c in meant))
                parts = [x for c in meant for x in chat_titles.commands(
                    c, ((window.raw["items"][c["id"]].get("content") or {}).get("title") or {}), asked, frame, end)]
                if not parts:
                    window.titles_same += [chat_titles.words_of(c) for c in meant]
                    return TITLE_SAME, {"said": TITLE_SAME}
        except chat_titles.CantChange as e:
            return no(str(e))
        window.titling = frozenset(c["id"] for c in meant)
        window.title_asks |= set(asked)
        try:
            if name == TAKE_OFF:
                self._session.tool(REMOVE, path=window.path, clipIds=[c["id"] for c in meant], ripple=False)
            else:
                self._session.tool(APPLY, path=window.path, command={"op": "batch", "commands": parts})
        except automation.EditorError:
            if not window.stopped and self._session.ended():
                window.stopped = UNSURE
            if window.stopped:
                return window.stopped, {"said": window.stopped, "stop": True}
            return no(window.plain or NOT_TAKEN)
        finally:
            window.titling = frozenset()
        if window.landed:
            return window.landed, {"said": window.landed, "stop": True}
        window.ran.add(name)
        window.title_done |= {(c["id"], k) for c in meant for k in asked}
        return json.dumps({"done": SAID_BY[name]}), {"said": SAID_BY[name]}

    def steps(self) -> int:
        """How many times Ctrl+Z takes this reply back; 0 when it doesn't
        (nothing changed, or something else was changed after it)."""
        return 0 if self.window.stopped or self.window.changed_by_hand else len(self.window.trail)

    def _end(self) -> None:
        if self._session is not None:
            self._session.kill()
        self._relay.close()

    def close(self) -> None:
        self.window.remember()
        self._end()


def _animation_words(data_dir, file: str) -> str:
    """The words an animation shows, from the record beside its file."""
    try:
        from kitty_editor.animations import animations_dir
        from video import hyperframes as hf

        record = hf.read_record(animations_dir(data_dir), file) or {}
        values = record.get("variables") or {}
        # A catalog block gives its variables no role; a colour or an address is no words.
        shown = [str(values.get(v["id"]) or "") for v in (hf.known_variables(record.get("effect") or "") or ())
                 if v.get("role") in (None, "content") and v.get("type") == "string"]
        return " ".join(" ".join(x for x in shown if re.search(r"[^\W\d_]", x) and not re.match(r"#|\w+:|\w+\(", x)).split())[:60]
    except Exception:
        return ""


def _plain(error: str, name: str) -> str:
    """The editor's own words for a call it didn't take (a missing or wrong
    argument), without the tool's name in front."""
    text = error.removeprefix(f"{name}: ")
    try:
        import ast

        got = ast.literal_eval(text)
        if isinstance(got, dict):
            inner = got.get("error") if isinstance(got.get("error"), dict) else got
            text = str(inner.get("message") or text)
    except (ValueError, SyntaxError):
        pass
    return text.strip()[:300]


class Desk:
    """One per engine: which project a message is editing now, and what AI
    Chat's last changing reply did to each project (for "undo that")."""

    def __init__(self):
        self._lock = threading.Lock()
        self._busy: set[str] = set()
        self.memory: dict[str, dict] = {}

    def open(self, bridge, data_dir, project_id: str, exe: str | None, log_path) -> tuple[Edits | None, str]:
        """The editing tools for a message about the project the editor shows,
        or (None, what the model is told instead). Anything that fails means
        no tools: the chat goes on without them."""
        if not exe or not live.shown(bridge, project_id):
            return None, ""
        with self._lock:
            if project_id in self._busy:
                return None, BUSY
            self._busy.add(project_id)
        try:
            edits = Edits(exe, Window(bridge, data_dir, project_id, self.memory), Path(log_path))
        except Exception as e:
            print(f"  AI Chat has no editing tools for this message: {type(e).__name__}: {e}")
            self._free(project_id)
            return None, ""
        ended = edits.close

        def close() -> None:
            try:
                ended()
            finally:
                self._free(project_id)

        edits.close = close
        return edits, ""

    def _free(self, project_id: str) -> None:
        with self._lock:
            self._busy.discard(project_id)
