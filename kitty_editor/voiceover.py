"""The voice-over tool's change to an editor project (voice-over design,
section 2): a spoken script put on the timeline as its own voice track, with
captions timed to the words, and one line of it spoken again.

Everything here is a pure function of a project in 3.0's shape
(kitty_editor/doc.py view), run through live.edit (the editor shows the
project: ONE kittyPatch, one undo step) or saved.change (a headless editor),
like the layout, language and animation changes.

What one voice-over puts in:

- each script line's WAV (already copied into the project's own folder:
  data/voice/spoken is emptied after a day) as a new file;
- ONE sound lane at the bottom of the lane stack (kittyRole "voiceover"),
  one piece per line, each line GAP seconds after the one before;
- with captions on, ONE caption lane at the top (kittyRole
  "voiceover_captions") in the look of the clip's own caption lane (its
  first kittyCaptions lane: the clip's caption style and row), else the look
  the route gives (the default caption style). Each caption is a title with
  timed words, heard in its line's sound piece, so Concat keeps it with that
  piece when the person moves, trims or cuts it;
- on every piece, kittyVoice {"take", "line", "part", ...}: the take is the
  voice-over, the line its line. No time link, no look link, no
  kittyCaptions tag: a cut on a gaming clip's main lane never drags the
  voice-over, restyling the clip's captions never restyles these, and
  Translate never takes them for the clip's own (languages.caption_items).

Every time is a whole millisecond, so the editor's ticks (705,600 a
millisecond) add up exactly and two captions that touch never overlap.

Standard library only (kitty_editor/__init__.py).
"""

from __future__ import annotations

import copy
import re
import uuid

from kitty_editor import doc

KEY = "kittyVoice"
ROLE = "kittyRole"
VOICE_LANE = "voiceover"
CAPTION_LANE = "voiceover_captions"
CLIP_CAPTIONS = "kittyCaptions"
GAP_MS = 300                 # between one line and the next
MAX_LINES = 60
LINE_MAX = 5000              # characters a line (POST /voice/speak's limit)
SPLIT_LINE = ("This line's sound was split into pieces on the timeline. Join them again (or delete the extra "
              "pieces), then redo the line. Nothing was changed.")
WORDS_PER_CAPTION = 3        # the clip build's default (captions.words_per_caption)
MIN_CAPTION_MS = 50
_SENTENCE = re.compile(r"[.!?。！？…]['\")\]]*$")


class Problem(ValueError):
    """A voice-over that can't go in as asked, in plain words."""


# ---- the script ------------------------------------------------------------------------------

def plan_lines(script: str) -> list[str]:
    """The script's lines: split on line breaks, each trimmed, blank ones
    dropped. Problem when there is none, more than MAX_LINES, or a line
    over LINE_MAX characters."""
    if not isinstance(script, str):
        raise Problem("Type at least one line first.")
    lines = [" ".join(line.split()) for line in script.splitlines()]
    lines = [line for line in lines if line]
    if not lines:
        raise Problem("Type at least one line first.")
    if len(lines) > MAX_LINES:
        raise Problem(f"A voice-over can have at most {MAX_LINES} lines. Split it into two.")
    for n, line in enumerate(lines, 1):
        if len(line) > LINE_MAX:
            raise Problem(f"Line {n} is too long ({len(line)} characters). Keep each line under {LINE_MAX}.")
    return lines


def ms(seconds) -> int:
    return int(round(float(seconds) * 1000))


def _s(milliseconds: int) -> float:
    return milliseconds / 1000.0


def new_id() -> str:
    return uuid.uuid4().hex


# ---- reading a project -------------------------------------------------------------------------

def _timelines(view: dict) -> list[dict]:
    return [t for t in view.get("timelines") or () if isinstance(t, dict)]


def active(view: dict, timeline: str | None = None) -> dict:
    """The tab shown (or the tab `timeline`, when the project has it)."""
    found = _timelines(view)
    if not found:
        raise Problem("This project has no timeline to put a voice-over on.")
    shown = view.get("activeTimelineId")
    return next((t for t in found if timeline and t.get("id") == timeline),
                next((t for t in found if t.get("id") == shown), found[0]))


def own_tab(view: dict, manifest: dict | None) -> dict:
    """The clip's own tab: never a language tab (kitty_editor/languages.py
    source_timeline), else the tab shown."""
    from kitty_editor import languages

    return languages.source_timeline(view, manifest or {}) or active(view)


def part(clip) -> dict | None:
    value = clip.get(KEY) if isinstance(clip, dict) else None
    return value if isinstance(value, dict) else None


def lines_of(view: dict, timeline: str | None = None) -> list[dict]:
    """The voice-over lines on the shown tab (or on the tab `timeline`), in
    time order: [{"line", "take", "item", "text", "start", "duration",
    "voice", "language", "speed", "engine", "n", "captions"}]."""
    tl = active(view, timeline)
    clips = [c for c in tl.get("clips") or () if isinstance(c, dict)]
    captioned = {part(c).get("line") for c in clips if part(c) and part(c).get("part") == "caption"}
    out = []
    for c in clips:
        p = part(c)
        if not p or p.get("part") != "sound":
            continue
        out.append({"line": p.get("line"), "take": p.get("take"), "item": c.get("id"),
                    "text": p.get("text", ""), "start": round(float(c.get("start") or 0.0), 3),
                    "duration": round(float(c.get("duration") or 0.0), 3), "voice": p.get("voice", ""),
                    "language": p.get("language", ""), "speed": p.get("speed", 1.0),
                    "engine": p.get("engine", ""), "n": p.get("n"), "captions": p.get("line") in captioned})
    out.sort(key=lambda line: (line["start"], str(line["item"])))
    return out


def line_by_item(view: dict, item: str) -> dict | None:
    """The voice-over line a selected piece belongs to (its sound or one of
    its captions), or None."""
    tl = active(view)
    for c in tl.get("clips") or ():
        if isinstance(c, dict) and str(c.get("id")) == str(item) and part(c):
            wanted = part(c).get("line")
            return next((line for line in lines_of(view) if line["line"] == wanted), None)
    return None


def clip_captions(tl: dict, manifest: dict | None = None) -> list[dict]:
    """The clip's own captions on this tab, in time order: those on a lane
    tagged kittyCaptions, else (a project made before the tag, bb:voice-1)
    the ones Translate takes as the clip's own (languages.caption_items:
    the caption record's lines, else the lane with the most text). Never a
    voice-over's."""
    from kitty_editor import languages

    return languages.caption_items(tl, manifest if isinstance(manifest, dict) else {})


def caption_template(tl: dict, manifest: dict | None = None) -> dict | None:
    """The first of the clip's own captions, whose look (font, size, row)
    the voice-over's captions copy."""
    found = clip_captions(tl, manifest)
    return found[0] if found else None


def clip_captions_overlap(tl: dict, start_ms: int, end_ms: int, manifest: dict | None = None) -> bool:
    """Whether the clip's own captions show during start..end (the done
    line then says how to hide one lane)."""
    for c in clip_captions(tl, manifest):
        a = ms(c.get("start") or 0.0)
        b = a + ms(c.get("duration") or 0.0)
        if a < end_ms and start_ms < b:
            return True
    return False


def _busy(tl: dict, lane: str, start_ms: int, end_ms: int, skip=()) -> dict | None:
    """The piece on `lane` that start..end would cover, or None."""
    for c in tl.get("clips") or ():
        if not isinstance(c, dict) or str(c.get("trackId")) != str(lane) or c.get("id") in skip:
            continue
        a = ms(c.get("start") or 0.0)
        b = a + ms(c.get("duration") or 0.0)
        if a < end_ms and start_ms < b:
            return c
    return None


# ---- captions ----------------------------------------------------------------------------------

def groups(words: list[dict], size: int = WORDS_PER_CAPTION) -> list[list[dict]]:
    """Words in captions of at most `size`, a caption ending at a sentence's
    end."""
    size = max(1, int(size or WORDS_PER_CAPTION))
    out: list[list[dict]] = []
    current: list[dict] = []
    for word in words:
        current.append(word)
        if len(current) >= size or _SENTENCE.search(str(word.get("word") or "")):
            out.append(current)
            current = []
    if current:
        out.append(current)
    return out


def _caption_spans(text: str, words: list[dict], length_ms: int, size: int) -> list[dict]:
    """The captions of one line: [{"start", "end" (ms into the line),
    "content", "words" (TimedWords relative to the caption's start)}]."""
    usable = [w for w in words if isinstance(w, dict) and int(w.get("to", 0)) > int(w.get("from", 0))
              and int(w.get("to", 0)) <= len(text)]
    if not usable:
        return [{"start": 0, "end": max(MIN_CAPTION_MS, length_ms), "content": text, "words": []}]
    found = groups(usable, size)
    out = []
    for n, group in enumerate(found):
        a = min(max(0, ms(group[0]["start"])), max(0, length_ms - MIN_CAPTION_MS))
        if out:
            a = max(a, out[-1]["start"] + MIN_CAPTION_MS)
        if out and a + MIN_CAPTION_MS > length_ms:
            out[-1]["group"] = out[-1]["group"] + group      # no room left: with the caption before
            continue
        out.append({"start": a, "group": group})
    for n, cap in enumerate(out):
        nxt = out[n + 1]["start"] if n + 1 < len(out) else length_ms
        cap["end"] = max(cap["start"] + MIN_CAPTION_MS, nxt) if n + 1 == len(out) else nxt
        cap["end"] = min(cap["end"], max(length_ms, cap["start"] + MIN_CAPTION_MS))
        group = cap.pop("group")
        first, last = int(group[0]["from"]), int(group[-1]["to"])
        cap["content"] = text[first:last]
        cap["words"] = [{"start": round(max(0.0, float(w["start"]) - _s(cap["start"])), 3),
                         "end": round(max(0.0, float(w["end"]) - _s(cap["start"])), 3),
                         "from": int(w["from"]) - first, "to": int(w["to"]) - first} for w in group]
        last_end = 0.0
        for w in cap["words"]:
            w["start"] = max(w["start"], last_end)
            w["end"] = max(w["end"], w["start"])
            last_end = w["end"]
    return out


def _title(template: dict | None, look: dict | None, lane: str, audio: str, line_start_ms: int, cap: dict,
           voice: dict, n: int, ids: dict) -> dict:
    start = line_start_ms + cap["start"]
    length = cap["end"] - cap["start"]
    if template is not None:
        title = {k: copy.deepcopy(v) for k, v in template.items()
                 if not k.startswith(doc.KITTY_PREFIX) and k not in (doc.HEARD, doc.SOURCE)}
        title[doc.SOURCE] = template.get("id")
        text = dict(title.get("text") or {})
    else:
        look = look or {}
        title = {"kind": "text", "mediaId": "", "sourceStart": 0.0, "speed": 1.0,
                 "offsetY": float(look.get("offsetY") or 0.0), "offsetX": float(look.get("offsetX") or 0.0)}
        text = dict(look.get("text") or {})
    text.update({"content": cap["content"], "runs": [], "words": cap["words"]})
    title.update({"id": ids["title"](n), "trackId": lane, "kind": "text", "start": _s(start),
                  "duration": _s(length), "name": cap["content"][:40], "text": text,
                  doc.HEARD: {"clip": audio, "from": doc.ticks(_s(cap["start"])),
                              "to": doc.ticks(_s(cap["start"] + length))},
                  KEY: {**voice, "part": "caption"}})
    return title


def _gain(value) -> float:
    """A take's volume as the piece carries it: 0.25-4, 1 when unknown."""
    try:
        gain = float(value)
    except (TypeError, ValueError):
        return 1.0
    return round(min(4.0, max(0.25, gain)), 4) if gain == gain and gain > 0 else 1.0


# ---- making one --------------------------------------------------------------------------------

def make_transform(lines: list[dict], start: float, *, captions: bool = True, look: dict | None = None,
                   words_per_caption: int = WORDS_PER_CAPTION, take: str | None = None, result: dict | None = None,
                   manifest: dict | None = None, on_own_tab: bool = False):
    """transform(view) -> view that puts a voice-over in. `lines`: one per
    script line, in order: {"text", "path" (the WAV in the project's
    folder), "duration" (seconds), "words" ([{"word", "start", "end",
    "from", "to"}], seconds into the line), "voice", "language", "speed",
    "engine", optionally "line" (its id) and "volume" (the piece's
    volume: the take brought to the renders' loudness)}. `look` is used only when the
    clip has no captions of its own: {"text": title look, "offsetY",
    "offsetX"}. `result` (a dict) is filled with what went in: "take",
    "lines" [{"line", "item", "text", "start", "duration"}], "overlap"
    (the clip's own captions show at the same time). `manifest` (the
    project's registry record) finds the clip's own captions in a project
    made before their lane was tagged. `on_own_tab` (a voice-over asked by
    AI Chat or another app): it always goes on the clip's own tab, never on
    a language tab (whose words and dub are another language), and the
    editor is turned to that tab when another one shows, so it is seen
    there; `result` "switched" says so."""
    take = take or new_id()
    prepared = []
    for n, line in enumerate(lines):
        prepared.append({**line, "line": line.get("line") or new_id(), "n": n + 1,
                         "length_ms": max(1, int(float(line["duration"]) * 1000))})   # never past the file's end

    def transform(view: dict) -> dict:
        tl = own_tab(view, manifest) if on_own_tab else active(view)
        switched = on_own_tab and view.get("activeTimelineId") not in (None, tl.get("id"))
        if switched:
            view["activeTimelineId"] = tl.get("id")
        tracks = [t for t in tl.get("tracks") or () if isinstance(t, dict)]
        clips = tl.setdefault("clips", [])
        first = max(0, ms(start))
        total_end = first + sum(p["length_ms"] for p in prepared) + GAP_MS * (len(prepared) - 1)

        voice_lane = next((str(t["id"]) for t in tracks if t.get(ROLE) == VOICE_LANE
                           and _busy(tl, str(t["id"]), first, total_end) is None), None)
        if voice_lane is None:
            voice_lane = f"{doc.NEW}vl{take[:8]}"
            tl.setdefault("tracks", []).insert(0, {"id": voice_lane, ROLE: VOICE_LANE})
        caption_lane = None
        template = caption_template(tl, manifest)
        if captions:
            caption_lane = next((str(t["id"]) for t in tracks if t.get(ROLE) == CAPTION_LANE
                                 and _busy(tl, str(t["id"]), first, total_end) is None), None)
            if caption_lane is None:
                caption_lane = f"{doc.NEW}vc{take[:8]}"
                track = {"id": caption_lane, ROLE: CAPTION_LANE}
                if template is not None:
                    track[doc.SOURCE] = template.get("trackId")
                tl.setdefault("tracks", []).append(track)

        media = view.setdefault("media", [])
        at = first
        done = []
        for p in prepared:
            media_id = f"{doc.NEW}vm{take[:8]}{p['n']}"
            audio_id = f"{doc.NEW}va{take[:8]}{p['n']}"
            path = str(p["path"])
            media.append({"id": media_id, "path": path, "$probe": path, "kind": "audio",
                          "name": path.replace("\\", "/").rsplit("/", 1)[-1], "duration": _s(p["length_ms"]),
                          "hasAudio": True})
            voice = {"take": take, "line": p["line"], "n": p["n"], "voice": str(p.get("voice") or ""),
                     "language": str(p.get("language") or ""), "speed": float(p.get("speed") or 1.0),
                     "engine": str(p.get("engine") or "")}
            gain = _gain(p.get("volume"))
            sound = {"id": audio_id, "trackId": voice_lane, "kind": "audio", "mediaId": media_id,
                     "start": _s(at), "duration": _s(p["length_ms"]), "sourceStart": 0.0, "speed": 1.0,
                     "name": f"Voice-over {p['n']}: {p['text'][:40]}",
                     KEY: {**voice, "part": "sound", "text": p["text"], **({"gain": gain} if gain != 1.0 else {})}}
            if gain != 1.0:
                sound["volume"] = gain
            clips.append(sound)
            if caption_lane is not None:
                spans = _caption_spans(p["text"], p.get("words") or [], p["length_ms"], words_per_caption)
                ids = {"title": lambda k, n=p["n"]: f"{doc.NEW}vt{take[:8]}{n}x{k}"}
                for k, cap in enumerate(spans):
                    clips.append(_title(template, look, caption_lane, audio_id, at, cap, voice, k, ids))
            done.append({"line": p["line"], "item": audio_id, "text": p["text"], "start": _s(at),
                         "duration": _s(p["length_ms"]), "n": p["n"]})
            at += p["length_ms"] + GAP_MS
        if result is not None:
            result.update({"take": take, "lines": done, "voice_lane": voice_lane, "caption_lane": caption_lane,
                           "timeline": tl.get("id"), "switched": bool(switched),
                           "overlap": bool(captions) and clip_captions_overlap(tl, first, total_end, manifest)})
        return view

    return transform


# ---- redoing one line --------------------------------------------------------------------------

def redo_transform(line_id: str, spoken: dict, *, words_per_caption: int = WORDS_PER_CAPTION,
                   result: dict | None = None):
    """transform(view) -> view that speaks one line again: its sound piece
    put back on its own id (same lane, same start: Concat keeps heard
    captions with a piece that keeps its id) with the new take, its captions
    replaced (in the look its old captions had), and only the later lines of
    the SAME voice-over moved by the change in length. A later line that
    would then cover another piece is not moved, nor any after it (`result`
    "stopped": its number). A new take that would cover another piece on
    its lane is a Problem: nothing changes.

    `spoken`: {"text", "path", "duration", "words", "voice", "language",
    "speed", "engine"}."""
    new_ms = max(1, int(float(spoken["duration"]) * 1000))

    def transform(view: dict) -> dict:
        tl = next((t for t in _timelines(view) for c in t.get("clips") or ()
                   if part(c) and part(c).get("line") == line_id and part(c).get("part") == "sound"), None)
        if tl is None:
            raise Problem("That voice-over line is no longer in the project.")
        clips = tl["clips"]
        pieces = [c for t in _timelines(view) for c in t.get("clips") or ()
                  if part(c) and part(c).get("line") == line_id and part(c).get("part") == "sound"]
        if len(pieces) > 1:
            # The line's sound was split on the timeline: a new take in one
            # half would leave the old words playing in the other.
            raise Problem(SPLIT_LINE)
        sound = pieces[0]
        mine = part(sound)
        take = mine.get("take")
        lane = str(sound.get("trackId"))
        start_ms = ms(sound.get("start") or 0.0)
        old_ms = ms(sound.get("duration") or 0.0)
        delta = new_ms - old_ms
        old_captions = sorted((c for c in clips if part(c) and part(c).get("line") == line_id
                               and part(c).get("part") == "caption"), key=lambda c: float(c.get("start") or 0.0))
        caption_lane = str(old_captions[0].get("trackId")) if old_captions else None

        # The later lines of this voice-over, and where they go: as many of
        # them, in order, as can move by the change in length without
        # covering a piece that stays (design review C5).
        later = sorted((c for c in clips if part(c) and part(c).get("take") == take and part(c).get("part") == "sound"
                        and c is not sound and ms(c.get("start") or 0.0) > start_ms),
                       key=lambda c: float(c.get("start") or 0.0))

        def captions_of(c: dict) -> list[dict]:
            line = part(c).get("line")
            return [x for x in clips if part(x) and part(x).get("line") == line and part(x).get("part") == "caption"]

        def span(c: dict, shift: int = 0) -> tuple[int, int]:
            a = ms(c.get("start") or 0.0) + shift
            return a, a + ms(c.get("duration") or 0.0)

        def covers(pieces: list[dict], shift: int, staying: list[dict]) -> bool:
            for c in pieces:
                a, b = span(c, shift)
                for other in staying:
                    if str(other.get("trackId")) != str(c.get("trackId")):
                        continue
                    oa, ob = span(other)
                    if oa < b and a < ob:
                        return True
            return False

        moving: list[dict] = []
        stopped = None
        if delta:
            for count in range(len(later), -1, -1):
                chosen = later[:count]
                moved = [x for c in chosen for x in (c, *captions_of(c))]
                gone = {id(x) for x in moved} | {id(sound)} | {id(x) for x in old_captions}
                staying = [c for c in clips if id(c) not in gone]
                if not covers(moved, delta, staying):
                    moving = [{"clip": c, "caps": captions_of(c)} for c in chosen]
                    if count < len(later):
                        stopped = part(later[count]).get("n") or count + 2
                    break

        # The new take (and its captions) may not run into a piece that stays.
        gone = {id(x) for m in moving for x in (m["clip"], *m["caps"])} | {id(sound)} | {id(x) for x in old_captions}
        staying = [c for c in clips if id(c) not in gone]
        new_sound = {"trackId": lane, "start": _s(start_ms), "duration": _s(new_ms)}
        new_caps = [{"trackId": caption_lane, "start": _s(start_ms), "duration": _s(new_ms)}] if caption_lane else []
        if covers([new_sound, *new_caps], 0, staying):
            raise Problem("The new take is longer and would cover another piece on its lane. Move that piece "
                          "later, then redo the line again.")

        for m in moving:
            for c in [m["clip"], *m["caps"]]:
                c["start"] = _s(ms(c.get("start") or 0.0) + delta)

        media_id = f"{doc.NEW}vr{new_id()[:8]}"
        path = str(spoken["path"])
        view.setdefault("media", []).append({"id": media_id, "path": path, "$probe": path, "kind": "audio",
                                             "name": path.replace("\\", "/").rsplit("/", 1)[-1],
                                             "duration": _s(new_ms), "hasAudio": True})
        # The new take's loudness, keeping any change made by hand to the
        # piece's volume since (its volume over the old take's own gain).
        old_gain = _gain(mine.get("gain"))
        new_gain = _gain(spoken.get("volume"))
        by_hand = float(sound.get("volume") if sound.get("volume") is not None else 1.0) / old_gain
        volume = round(min(4.0, max(0.0, by_hand * new_gain)), 4)
        voice = {**{k: v for k, v in mine.items() if k not in ("part", "text", "gain")},
                 "voice": str(spoken.get("voice") or mine.get("voice") or ""),
                 "language": str(spoken.get("language") or mine.get("language") or ""),
                 "speed": float(spoken.get("speed") or mine.get("speed") or 1.0),
                 "engine": str(spoken.get("engine") or mine.get("engine") or "")}
        sound.update({"mediaId": media_id, "duration": _s(new_ms), "sourceStart": 0.0, "speed": 1.0,
                      "name": f"Voice-over {mine.get('n') or ''}: {spoken['text'][:40]}".replace(" :", ":"),
                      KEY: {**voice, "part": "sound", "text": spoken["text"],
                            **({"gain": new_gain} if new_gain != 1.0 else {})}})
        if volume != 1.0 or sound.get("volume") is not None:
            sound["volume"] = volume
        sound.pop("speedCurve", None)
        sound.pop("keys", None)
        if caption_lane is not None:
            template = copy.deepcopy(old_captions[0])
            tl["clips"] = clips = [c for c in clips if c not in old_captions]
            spans = _caption_spans(spoken["text"], spoken.get("words") or [], new_ms, words_per_caption)
            tag = new_id()[:8]
            ids = {"title": lambda k: f"{doc.NEW}vt{tag}x{k}"}
            for k, cap in enumerate(spans):
                title = _title(template, None, caption_lane, sound["id"], start_ms, cap, voice, k, ids)
                # The old caption's own record is the look (it may have been
                # restyled by hand); never a link to it.
                title.pop(doc.SOURCE, None)
                if template.get(doc.SOURCE):
                    title[doc.SOURCE] = template[doc.SOURCE]
                elif not str(template.get("id", "")).startswith(doc.NEW):
                    title[doc.SOURCE] = template.get("id")
                clips.append(title)
        if result is not None:
            result.update({"line": line_id, "item": sound.get("id"), "start": _s(start_ms), "duration": _s(new_ms),
                           "moved": len(moving), "stopped": stopped, "take": take})
        return view

    return transform
