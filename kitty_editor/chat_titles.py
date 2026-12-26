"""The titles of the open video, for AI Chat's edits (kitty_editor/
chat_tools.py): what the video has, and one change to them as the editor's
own commands. The model only says what is wanted (CHANGE_TOOL, REMOVE_TOOL);
which piece that is and what is sent for it is worked out here, on the
title's own style, so what nobody asked for stays as it is.

Standard library only when imported (kitty_editor/__init__.py).
"""

from __future__ import annotations

import copy
import math
import re

from kitty_editor import doc as docs

CHANGE, TAKE_OFF = "title_change", "title_remove"
CHANGE_TOOL = {
    "name": CHANGE,
    "description": (
        "Changes a title that is in the video already: its words, colour, size, place, or when and how long it shows. "
        "Send only what they asked for and leave out the rest."),
    "inputSchema": {"type": "object", "properties": {
        "title": {"type": "string", "description": "The words the title has now. Only needed when there are several."},
        "words": {"type": "string", "description": "The new words, only when they gave new ones."},
        "color": {"type": "string", "description": "The new colour, like red or #ff8800."},
        "size": {"type": "string", "enum": ["bigger", "much bigger", "smaller", "much smaller"]},
        "place": {"type": "string", "enum": ["top", "middle", "bottom"]},
        "start": {"type": "number", "description": "The second of the video it should start at."},
        "seconds": {"type": "number", "description": "How many seconds it should show."}}, "required": []}}
REMOVE_TOOL = {
    "name": TAKE_OFF,
    "description": "Takes a title off the video. Only for a title: never for an animation, the captions or a part of the video.",
    "inputSchema": {"type": "object", "properties": {
        "title": {"type": "string", "description": "The words of the title. Only needed when there are several."}},
        "required": []}}
WISHES = ("words", "color", "size", "place", "start", "seconds")
# The commands a change to a title is made of.
TITLE_OPS = ("updateClip", "setClipTransform", "moveClips", "trimClip", "removeClips")

COLORS = {"white": "#ffffff", "black": "#000000", "red": "#ff0000", "green": "#00ff00", "blue": "#0000ff",
          "yellow": "#ffff00", "orange": "#ff8800", "purple": "#800080", "pink": "#ff69b4", "cyan": "#00ffff",
          "grey": "#808080", "brown": "#8b4513", "gold": "#ffd700", "turquoise": "#40e0d0", "magenta": "#ff00ff"}
SPELT = {"gray": "grey", "violet": "purple", "aqua": "cyan"}
NAMED = {value: name for name, value in COLORS.items()}
STEPS = {"bigger": 1.35, "much bigger": 2.0, "smaller": 1 / 1.35, "much smaller": 0.5}
SIZE_LOW, SIZE_TOP = 0.015, 0.4         # of the frame's height
MARGIN = 0.1                            # of the frame's height, above a title at the top and under one at the bottom

LINE_TITLES = ("Titles in the video now: {titles}. title_change changes one of them, title_remove takes one off. Its words "
               "stay as they are unless they gave new ones: never ask for words to change its look, place or time. title_add is "
               "only for one more title.")
WHICH_CHANGE = "Which title should change: {titles}?"
WHICH_GOES = "Which title should go: {titles}?"
NO_TITLE = "There is no title in this video."
NO_TITLE_BUT = 'There is no title in this video. Should the animation "{name}" go instead?'
NOT_A_WISH = ("AI Chat can change a title's words, colour, size, place and time. For the rest, click the title in the editor "
              "and use its panel.")
NOT_A_COLOR = "That colour wasn't clear, so the title wasn't changed. Say a colour like red, or a code like #ff8800."
BY_ITSELF = "This title moves by itself, so its place wasn't changed. You can do it by hand in the editor."
OWN_LOOK = "This title has a look AI Chat can't change. Click it in the editor and use its panel."
NOT_A_TIME = "The time for the title wasn't clear, so it wasn't changed."
# What the person reads, from the project before and after.
REMOVED = 'The title "{words}" was removed.'
SAYS = 'The title "{was}" says "{words}" now.'
COLORED = 'The title "{words}" is {color} now.'
SIZED = {True: 'The title "{words}" is bigger now.', False: 'The title "{words}" is smaller now.'}
PLACED = {"top": 'The title "{words}" is at the top now.', "middle": 'The title "{words}" is in the middle now.',
          "bottom": 'The title "{words}" is at the bottom now.'}
TIMED = 'The title "{words}" shows from {start} to {end} s now.'
ALREADY = 'The title "{words}" is like that already.'


class CantChange(ValueError):
    """A change that isn't made; the message is the plain sentence."""


def titles(tab: dict) -> list[dict]:
    """The titles on a tab (of docs.view), in time order: text that has no
    caption's mark. The lane says nothing: the editor puts a title on the
    captions' lane where that has room."""
    return sorted((c for c in tab["clips"] if c["kind"] == "text" and not c.get(docs.HEARD) and not c.get("kittyLookLink")
                   and not c.get("kittyAnimation") and not c.get("kittyVoice")), key=lambda c: (c["start"], c["id"]))


def words_of(clip: dict) -> str:
    said = " ".join(str((clip.get("text") or {}).get("content") or "").split())
    return said if len(said) <= 60 else said[:57].rstrip() + "..."


def color_of(clip: dict) -> str:
    value = str((clip.get("text") or {}).get("color") or "").lower()
    return NAMED.get(value[:7], value[:7])


def place_of(clip: dict) -> str:
    return "top" if clip["offsetY"] < -0.12 else "bottom" if clip["offsetY"] > 0.12 else "middle"


def _n(value: float) -> str:
    return f"{round(value, 1):g}"


def told(clips: list[dict]) -> str:
    """The titles in one line, for the model."""
    return "; ".join(f'"{words_of(c)}" from {_n(c["start"])} to {_n(c["start"] + c["duration"])} s, {color_of(c)}, '
                     f'{place_of(c)}' for c in clips)


def rows(clips: list[dict]) -> list[str]:
    """One line a title, to ask which of them is meant."""
    return [f'"{words_of(c)}", {color_of(c)}, from {_n(c["start"])} to {_n(c["start"] + c["duration"])} s' for c in clips]


def named(clips: list[dict]) -> str:
    """The titles for a question back: "LETS GO" or "GG", with the time when
    two say the same, and the colour when they stand at the same time too."""
    said = [(words_of(c), _n(c["start"])) for c in clips]
    out = [f'"{w}"' + (f" at {at} s" if sum(w == x for x, _ in said) > 1 else "")
           + (f", {color_of(c)}" if said.count((w, at)) > 1 else "") for (w, at), c in zip(said, clips)]
    return " or ".join(filter(None, (", ".join(out[:-1]), out[-1])))


def by_words(clips: list[dict], message: str, new: str = "") -> list[dict]:
    """The titles whose own words stand in the message; `new` are words a
    title should get, which name none."""
    left = " ".join(str(message or "").casefold().split())
    fresh = " ".join(str(new or "").casefold().split())
    if fresh:
        left = left.replace(fresh, " ", 1)
    found = []
    for c in sorted(clips, key=lambda c: -len(words_of(c))):
        own = re.escape(" ".join(str(c["text"].get("content") or "").casefold().split()))
        if own and re.search(rf"(?<!\w){own}(?!\w)", left):
            found.append(c)
            if sum(words_of(x).casefold() == words_of(c).casefold() for x in clips) == 1:
                left = re.sub(rf"(?<!\w){own}(?!\w)", " ", left)        # "GG WP" is not "GG" too
    return [c for c in clips if c in found]


def color(value) -> str:
    """#rrggbb for a colour's name or code."""
    text = " ".join(str(value or "").lower().split())
    text = SPELT.get(text, text)
    if text in COLORS:
        return COLORS[text]
    if re.fullmatch(r"#[0-9a-f]{3}", text):
        text = "#" + "".join(2 * x for x in text[1:])
    if not re.fullmatch(r"#[0-9a-f]{6}", text):
        raise CantChange(NOT_A_COLOR)
    return text


def height(text: dict, frame: dict, scale: float = 1.0) -> float:
    """About how high the words stand, as a share of the frame's height: the
    editor breaks them at the frame's width."""
    size = float(text["fontSize"]) * scale
    across = (frame.get("width") or 1080) / max(1, frame.get("height") or 1920)
    room = max(1.0, 0.95 * across / max(0.001, size * 0.57))        # letters to a line
    lines = 0
    for row in str(text.get("content") or "").splitlines() or [""]:
        used, lines = 0.0, lines + 1
        for word in row.split():
            if used and used + 1 + len(word) > room:
                used, lines = 0.0, lines + 1
            used += len(word) + (1 if used else 0)
    return size * (0.1 + 1.2 * lines)


def number(value, low: float = 0.0) -> float:
    try:
        at = math.nan if isinstance(value, bool) else float(value)
    except (TypeError, ValueError):
        at = math.nan
    if not low <= at < 1e7:
        raise CantChange(NOT_A_TIME)
    return at


def wishes(given: dict) -> dict:
    """What a title_change call asks for, without what it left empty."""
    return {k: v for k, v in (given or {}).items() if k in WISHES and v is not None and str(v).strip()}


def commands(clip: dict, own: dict, asked: dict, frame: dict, end: float) -> list[dict]:
    """The editor's commands for what `asked` (wishes) wants of a title; none
    when it is so already. `own` is its style as the project keeps it, `end`
    where the video ends."""
    out: list[dict] = []
    cid, text = clip["id"], copy.deepcopy(clip["text"])
    if "words" in asked:
        fresh = str(asked["words"]).strip()
        if fresh != text["content"]:
            text["content"] = fresh
            text.pop("runs", None)          # the looks of single letters of the old words
    if "color" in asked:
        text["color"] = color(asked["color"])
        for run in text.get("runs") or ():
            run.pop("color", None)
    if "size" in asked:
        step = STEPS.get(" ".join(str(asked["size"]).lower().split()))
        if step is None:
            raise CantChange(NOT_A_WISH)
        text["fontSize"] = round(min(SIZE_TOP, max(SIZE_LOW, text["fontSize"] * step)), 4)
    if text != clip["text"]:
        # The whole style is sent, so one with more in it than is read here
        # would lose that.
        if set(own) - {new for _, new, _ in docs.TITLE} - {"runs"}:
            raise CantChange(OWN_LOOK)
        out.append({"op": "updateClip", "clipId": cid, "patch": {"text": text}})
    if "place" in asked:
        place = str(asked["place"]).strip().lower()
        if place not in PLACED:
            raise CantChange(NOT_A_WISH)
        if any(k.get("property") == "offsetY" for k in clip.get("keys") or ()):
            raise CantChange(BY_ITSELF)
        off = max(0.0, 0.5 - MARGIN - height(text, frame, clip["scale"]) / 2)
        to = {"top": -off, "middle": 0.0, "bottom": off}[place]
        if abs(to - clip["offsetY"]) > 0.005:
            out.append({"op": "setClipTransform", "clipId": cid, "offsetY": round(to, 4)})
    if "start" in asked or "seconds" in asked:
        start = number(asked["start"]) if "start" in asked else clip["start"]
        length = number(asked["seconds"], 0.1) if "seconds" in asked else clip["duration"]
        if start > end + 0.05:
            raise CantChange(f"The video ends at {end:g} s, so a title can't start at {start:g} s.")
        if start + length > end:            # a title never makes the video longer
            if end - start < 1.0:
                start = max(0.0, end - length)
            length = end - start
        if abs(start - clip["start"]) > 0.005:
            out.append({"op": "moveClips", "moves": [{"clipId": cid, "start": start}]})
        if abs(length - clip["duration"]) > 0.005:
            out.append({"op": "trimClip", "clipId": cid, "edge": "end", "delta": length - clip["duration"], "ripple": False})
    return out


def ids_in(command: dict) -> set[str]:
    """The pieces a command (or every command of a batch) names."""
    if command.get("op") == "batch":
        return set().union(*(ids_in(c) for c in command.get("commands") or ()))
    return {str(i) for i in (*(command.get("clipIds") or ()), *((command["clipId"],) if command.get("clipId") else ()),
                             *(m.get("clipId") for m in command.get("moves") or ()))}


def lines(before: list[dict], now: list[dict], touched: set[str], asked: set[str]) -> list[tuple[str, dict]]:
    """What became of the titles this reply changed or took off, as (text,
    values): `asked` are the settings it changed."""
    out: list[tuple[str, dict]] = []
    after = {c["id"]: c for c in now}
    for old in (c for c in before if c["id"] in touched):
        new, was = after.get(old["id"]), words_of(old)
        if new is None:
            out.append((REMOVED, {"words": was}))
            continue
        words = words_of(new)
        if old["text"]["content"] != new["text"]["content"]:
            out.append((SAYS, {"was": was, "words": words}))
        if color_of(old) != color_of(new):
            out.append((COLORED, {"words": words, "color": color_of(new)}))
        if old["text"]["fontSize"] != new["text"]["fontSize"]:
            out.append((SIZED[new["text"]["fontSize"] > old["text"]["fontSize"]], {"words": words}))
        if abs(old["offsetY"] - new["offsetY"]) > 0.004 and "place" in asked:
            out.append((PLACED[place_of(new)], {"words": words}))
        if (abs(old["start"] - new["start"]) > 0.02 or abs(old["duration"] - new["duration"]) > 0.02) and asked & {
                "start", "seconds"}:
            out.append((TIMED, {"words": words, "start": _n(new["start"]), "end": _n(new["start"] + new["duration"])}))
    return out
