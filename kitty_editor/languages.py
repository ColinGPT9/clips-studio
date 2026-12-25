"""Other languages as tabs of the clip's editor project (step KF, part A).

"Other languages..." on the Editor page makes one timeline tab per language
in the SAME editor project: a copy of the clip's own tab with its captions
translated in place (the editor's own font, size, colour and place) and,
when dubbing is on, the spoken translation on a lane of its own. The person
edits it live in the editor and exports it with the editor's Export.

Two steps, because the editor window holds the project while it is shown:

- prepare (the engine's `editor_languages` job, while the person keeps
  editing): reads the project as saved, translates the caption titles of
  the clip's own tab, speaks them when asked, and writes what it made to
  <project home>/languages/pending.json;
- apply (POST /editor/projects/{id}/languages/apply, with the editor's
  window closed for a few seconds): copies the clip's tab as it is NOW once
  per language, puts the translated words on the copies' caption titles,
  and adds the voice lane through a headless editor.

Standard library only when imported (kitty_editor/__init__.py).
"""

from __future__ import annotations

import copy
import itertools
import json
import os
import re
from pathlib import Path

from kitty_editor import registry

PENDING = "pending.json"
# The clip's own sound under a dubbed voice: multilingual/dub.py DUCK, the
# level dubbing has always used. The person changes it on the clip.
UNDER_VOICE = 0.12
NO_CAPTIONS = "This project has no captions to translate."
NOT_APPLIED = "The language tabs could not be added. Your project is as it was."
HELD = "The editor still has this project open."


# A tab's name from the editor: plain text, no control characters and no
# direction marks (U+2066-U+2069: the editor adds those where it shows one).
_NOT_PLAIN = re.compile("[\u0000-\u001f\u007f-\u009f\u2066-\u2069]")
TAB_NAME_MAX = 80


def valid_tab_name(name) -> bool:
    """Whether `name` can be a language tab's name: 1-80 characters of plain text."""
    return (isinstance(name, str) and bool(name.strip()) and len(name) <= TAB_NAME_MAX
            and not _NOT_PLAIN.search(name))


def tab_name(code: str, name=None) -> str:
    """A language tab's name: the one the editor showed, else "English
    (Own)", once when the two are the same."""
    if valid_tab_name(name):
        return name.strip()
    from multilingual.languages import LANGUAGES

    english, own, _ = LANGUAGES.get(code, (code, "", ""))
    return english if not own or own == english else f"{english} ({own})"


class Held(RuntimeError):
    """Another program (the editor's window) has the project open."""


class Failed(RuntimeError):
    """The tabs could not be added; the project is as it was."""


# A voice-over's own keys (kitty_editor/voiceover.py): the line on each of
# its items, and the roles of its two lanes.
VOICE_KEY = "kittyVoice"
VOICE_ROLES = ("voiceover", "voiceover_captions")


def folder(data_dir, project_id: str) -> Path:
    return registry.folder(data_dir, project_id) / "languages"


def read_project(manifest: dict) -> dict:
    """The saved project in 3.0's shape (kitty_editor/doc.py view).
    ValueError when it can't be read (or is not converted yet)."""
    from kitty_editor import saved

    project = saved.read(Path(str(manifest.get("project_dir") or "")))
    if not isinstance(project, dict):
        raise ValueError("not a project")
    return project


def _timelines(project: dict) -> list[dict]:
    return [t for t in project.get("timelines") or () if isinstance(t, dict)]


def source_timeline(project: dict, manifest: dict) -> dict | None:
    """The clip's own tab: the one recorded when the project was made, else
    the first that is not a language tab."""
    tabs = _timelines(project)
    wanted = manifest.get("source_timeline")
    for timeline in tabs:
        if wanted and timeline.get("id") == wanted:
            return timeline
    languages = manifest.get("languages") or {}
    return next((t for t in tabs if t.get("id") not in languages), None)


def _words(item: dict):
    text = item.get("text")
    return text.get("content") if isinstance(text, dict) else text


def voiceover_part(item: dict) -> bool:
    """A piece of a voice-over (its sound or its captions): never one of
    the clip's own captions (design review C1)."""
    return isinstance(item, dict) and isinstance(item.get(VOICE_KEY), dict)


def caption_items(timeline: dict, manifest: dict) -> list[dict]:
    """The caption titles of a tab, in time order: every text item on the
    lane(s) holding the clip's captions. The lanes are those a fresh build
    tagged as caption lanes (sections.CAPTION_LANE: every speaker's, never
    the hook's or the watermark's); else those of the text items matching
    the project's caption record (intake.edited_captions' rule: both ends
    within 0.05 s); else the lane with the most text items when it has two
    or more (a 3.0 project). A voice-over's captions (their own lane, each
    with kittyVoice) are never the clip's own, in any of the three."""
    voice_lanes = {str(t.get("id")) for t in timeline.get("tracks") or ()
                   if isinstance(t, dict) and t.get("kittyRole") in VOICE_ROLES}
    texts = [c for c in timeline.get("clips") or () if isinstance(c, dict) and c.get("kind") == "text"
             and isinstance(_words(c), str) and not voiceover_part(c)
             and str(c.get("trackId")) not in voice_lanes]
    record = (manifest.get("captions") or {}).get("follow") if isinstance(manifest.get("captions"), dict) else None
    lanes: set[str] = {str(t.get("id")) for t in timeline.get("tracks") or ()
                       if isinstance(t, dict) and t.get("kittyCaptions")}
    try:
        for line in () if lanes else (record or {}).get("lines") or ():
            start, end = float(line["start"]), float(line["end"])
            for item in texts:
                a = float(item.get("start") or 0.0)
                if abs(a - start) < 0.05 and abs(a + float(item.get("duration") or 0.0) - end) < 0.05:
                    lanes.add(str(item.get("trackId")))
    except (KeyError, TypeError, ValueError):
        lanes = set()
    if not lanes:
        counts: dict[str, int] = {}
        for item in texts:
            counts[str(item.get("trackId"))] = counts.get(str(item.get("trackId")), 0) + 1
        best = max(counts.items(), key=lambda kv: kv[1], default=(None, 0))
        if best[1] >= 2:
            lanes = {best[0]}
    return sorted((c for c in texts if str(c.get("trackId")) in lanes), key=lambda c: float(c.get("start") or 0.0))


def tabs(data_dir, project_id: str) -> dict:
    """The languages this project has a tab for (each tab still in the
    saved project), and those made but not yet added. One that could not be
    added isn't among those: the person can make it again."""
    manifest = registry.load(data_dir, project_id)
    characters = 0
    try:
        project = read_project(manifest)
        present = {t.get("id") for t in _timelines(project)}
        # About how many characters one language's dub speaks: the clip's
        # own captions (the editor says it beside Make when a paid voice
        # speaks the dub).
        own = source_timeline(project, manifest)
        characters = sum(len(_words(c) or "") for c in caption_items(own, manifest)) if own else 0
    except (OSError, ValueError, TypeError):
        present = set()
    have = [{"timeline": tab, "language": code} for tab, code in (manifest.get("languages") or {}).items()
            if tab in present]
    pending = _read_pending(data_dir, project_id)
    waiting = {} if (pending or {}).get("failed") else (pending or {}).get("languages") or {}
    return {"tabs": have, "pending": sorted(waiting), "characters": characters}


def _read_pending(data_dir, project_id: str) -> dict | None:
    try:
        found = json.loads((folder(data_dir, project_id) / PENDING).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) and isinstance(found.get("languages"), dict) else None


def has_pending(data_dir, project_id: str) -> bool:
    return bool((_read_pending(data_dir, project_id) or {}).get("languages"))


def _write_json(path: Path, value) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temp, path)


def prepare(data_dir, project_id: str, languages, *, translate, speak=None, progress=None, names=None) -> dict:
    """Translate (and speak) the clip tab's caption titles for each
    language and keep the result in languages/pending.json.

    `translate(lines, code)` gives the lines with their text translated
    (multilingual.translate.translate_lines); `speak(lines, code, out)` writes
    the spoken lines to `out` and returns it, or None (no dub). The lines are
    [{"start", "end", "text"}] on the tab's own clock. `names` is each new
    tab's name as the editor showed it (kept for apply). Raises ValueError with
    a sentence for the person when there is nothing to do."""
    manifest = registry.load(data_dir, project_id)
    project = read_project(manifest)
    timeline = source_timeline(project, manifest)
    if timeline is None:
        raise ValueError("This project has no timeline to copy.")
    items = caption_items(timeline, manifest)
    if not items and speak is None:
        raise ValueError(NO_CAPTIONS)
    lines = [{"start": float(c.get("start") or 0.0),
              "end": float(c.get("start") or 0.0) + float(c.get("duration") or 0.0),
              "text": " ".join(str(_words(c)).split())} for c in items]
    home = folder(data_dir, project_id)
    home.mkdir(parents=True, exist_ok=True)
    pending = _read_pending(data_dir, project_id) or {"languages": {}}
    pending["source"] = timeline.get("id")
    pending.pop("failed", None)
    codes = list(languages)
    for n, code in enumerate(codes):
        if progress:
            progress(f"Translating into {code}", n, len(codes))
        texts, said = {}, None
        if lines:
            done = translate(lines, code)
            for item, line in zip(items, done):
                texts[str(item["id"])] = str(line.get("text") or "")
        if speak is not None and lines:
            out = home / f"{code}-voice.m4a"
            made = speak([{**line, "text": texts.get(str(item["id"]), line["text"])}
                          for item, line in zip(items, lines)], code, out)
            said = str(made) if made else None
        pending["languages"][code] = {"texts": texts, "voice": said,
                                      "name": tab_name(code, (names or {}).get(code))}
    _write_json(home / PENDING, pending)
    return {"languages": codes}


_NUMBER = re.compile(r"(\d+)$")


def _highest(project: dict) -> int:
    """The highest number any id in the file ends with: the editor's one
    counter is raised past every id when it loads a project (IdMint)."""
    top = 0

    def see(value) -> None:
        nonlocal top
        found = _NUMBER.search(str(value or ""))
        if found:
            top = max(top, int(found.group(1)))

    for item in project.get("media") or ():
        if isinstance(item, dict):
            see(item.get("id"))
    for timeline in _timelines(project):
        see(timeline.get("id"))
        for track in timeline.get("tracks") or ():
            if isinstance(track, dict):
                see(track.get("id"))
        for clip in timeline.get("clips") or ():
            if isinstance(clip, dict):
                see(clip.get("id"))
    return top


def _music_media(project: dict, home: Path) -> set[str]:
    """The media ids of the music Clips Kitty put in (media/music.*)."""
    out = set()
    for item in project.get("media") or ():
        try:
            path = Path(str(item.get("path") or ""))
            if path.stem.lower() == "music" and registry.same_path(path.parent, home / "media"):
                out.add(str(item["id"]))
        except (AttributeError, KeyError, TypeError, OSError):
            continue
    return out


def _tab_for(source: dict, code: str, texts: dict, mint, music: set[str], ducked: bool, name=None) -> dict:
    from kitty_editor import doc
    from video.caption_presets import font_for_language

    tab = copy.deepcopy(source)
    # Each copy remembers the record it came from: what Clips Kitty does not
    # know of it (word looks, effects' keys) is kept (doc.patch).
    tab[doc.SOURCE] = source.get("id")
    tab["id"] = mint("tl")
    tab["name"] = tab_name(code, name)
    # The voice-over (its sound lane and its caption lane) stays on the
    # clip's own tab: a language tab has its own dub, and the voice-over's
    # words are not translated, so it would speak and show the original
    # language over the dub.
    voice_lanes = {t.get("id") for t in tab.get("tracks") or ()
                   if isinstance(t, dict) and t.get("kittyRole") in VOICE_ROLES}
    tab["tracks"] = [t for t in tab.get("tracks") or () if not (isinstance(t, dict) and t.get("id") in voice_lanes)]
    tab["clips"] = [c for c in tab.get("clips") or ()
                    if not (isinstance(c, dict) and (voiceover_part(c) or c.get("trackId") in voice_lanes))]
    # The copy keeps its lanes' caption look (doc.patch copies it from
    # SOURCE), so the editor's Captions panel lists the translated captions
    # on the language tab (ux:voice-2: it said "No captions yet" there).
    # Not for a language written in another font (its captions get theirs
    # below; the lane's look would bring the old font back on a restyle).
    families = {str((c.get("text") or {}).get("fontFamily") or "Hanken Grotesk") for c in tab.get("clips") or ()
                if isinstance(c, dict) and c.get("kind") == "text" and isinstance(c.get("text"), dict)}
    same_font = all(font_for_language(family, code) == family for family in families)
    lanes = {}
    for track in tab.get("tracks") or ():
        if isinstance(track, dict):
            if same_font:
                track[doc.SOURCE] = track.get(doc.SOURCE) or track.get("id")
            lanes[track.get("id")] = track["id"] = mint("t")
    copies: dict[str, str] = {}
    for clip in tab.get("clips") or ():
        if not isinstance(clip, dict):
            continue
        old = str(clip.get("id"))
        clip[doc.SOURCE] = clip.get(doc.SOURCE) or old
        clip["id"] = copies[old] = mint("c")
        clip["trackId"] = lanes.get(clip.get("trackId"), clip.get("trackId"))
        words = texts.get(old)
        if clip.get("kind") == "text" and isinstance(words, str) and words.strip():
            text = clip.get("text")
            if isinstance(text, dict):
                text["content"] = words
                family = str(text.get("fontFamily") or "Hanken Grotesk")
                text["fontFamily"] = font_for_language(family, code)
            else:
                clip["text"] = words
            clip["name"] = words.splitlines()[0][:40] or clip.get("name")
        elif ducked and clip.get("kind") in ("video", "audio") and str(clip.get("mediaId")) not in music:
            clip["volume"] = round(float(clip.get("volume", 1.0) or 0.0) * UNDER_VOICE, 4)
    for clip in tab.get("clips") or ():
        heard = clip.get(doc.HEARD) if isinstance(clip, dict) else None
        if isinstance(heard, dict) and str(heard.get("clip")) in copies:
            # Heard in the copy of its piece (doc.patch hears it there again).
            clip[doc.HEARD] = {**heard, "clip": copies[str(heard["clip"])]}
    return tab


def apply(data_dir, project_id: str, *, exe: str, open_session=None) -> dict:
    """_apply under the project's lock: one writer of its file at a time
    (the animations, the layout, the language tabs, an export taken in)."""
    with registry.project_lock(project_id):
        return _apply(data_dir, project_id, exe=exe, open_session=open_session)


def _sound_seconds(path) -> float:
    """A voice file's length in seconds (ffprobe); 0.0 when it can't be told."""
    import subprocess

    from core.binaries import ffprobe

    try:
        done = subprocess.run([ffprobe(), "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)],
                              capture_output=True, text=True, timeout=30,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return max(0.0, round(float((json.loads(done.stdout or "{}").get("format") or {}).get("duration") or 0), 3))
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        return 0.0


def _apply(data_dir, project_id: str, *, exe: str, open_session=None) -> dict:
    """Add the pending language tabs to the saved project, as one change
    made through a headless editor (kitty_editor/saved.py): the tabs, their
    lanes and pieces, and each dubbed tab's voice on a lane of its own at
    the bottom. Held when the editor (or any other program) has the project
    open: nothing changes. Failed when anything goes wrong on the way: the
    editor takes all of it or none, and pending.json is kept for the next
    try."""
    from kitty_editor import doc, saved

    pending = _read_pending(data_dir, project_id)
    if not pending or not pending.get("languages"):
        return {"added": []}
    manifest = registry.load(data_dir, project_id)
    home = registry.folder(data_dir, project_id)
    added: list[tuple[str, str, str | None]] = []       # (tab ref, code, voice file)
    seen: dict = {}

    def change(project: dict) -> dict:
        added.clear()
        source = source_timeline(project, manifest)
        if source is None:
            raise ValueError("no timeline to copy")
        seen["source"] = source.get("id")
        seen["before"] = [t.get("id") for t in _timelines(project)]
        numbers = itertools.count(1)

        def mint(prefix: str) -> str:
            return f"{doc.NEW}{prefix}{next(numbers)}"

        known = manifest.get("languages") or {}
        present = {t.get("id") for t in _timelines(project)}
        music = _music_media(project, home)
        for code, made in pending["languages"].items():
            if any(c == code and tab in present for tab, c in known.items()):
                continue            # it has a tab already
            voice = made.get("voice") if isinstance(made, dict) else None
            voice = voice if voice and Path(voice).is_file() else None
            tab = _tab_for(source, code, (made or {}).get("texts") or {}, mint, music, ducked=voice is not None,
                           name=made.get("name") if isinstance(made, dict) else None)
            if voice:
                target = str(Path(voice).resolve())
                media, lane = mint("m"), mint("t")
                project.setdefault("media", []).append({"id": media, "path": target, "$probe": target,
                                                        "kind": "audio"})
                tab.setdefault("tracks", []).insert(0, {"id": lane})
                tab.setdefault("clips", []).append({
                    "id": mint("c"), "kind": "audio", "mediaId": media, "trackId": lane, "start": 0.0,
                    "duration": max(0.05, _sound_seconds(target)), "sourceStart": 0.0, "speed": 1.0,
                    "name": Path(target).name})
            project["timelines"].append(tab)
            added.append((tab["id"], code, voice))
        if added:
            project["activeTimelineId"] = added[0][0]
        return project

    roots = [folder(data_dir, project_id)] + [Path(v).parent for v in
                                              ((m or {}).get("voice") for m in pending["languages"].values()
                                               if isinstance(m, dict)) if v]
    try:
        saved.change(data_dir, project_id, change, exe=exe, kind="languages", roots=roots,
                     open_session=open_session)
        made: dict[str, str] = {}
        if added:
            document = saved.read_document(Path(str(registry.load(data_dir, project_id).get("project_dir") or "")))
            if document is None:
                raise ValueError("the project can't be read after the change")
            before = set(seen.get("before") or ())
            new_tabs = [t for t in doc.tabs(document) if t not in before]
            if len(new_tabs) != len(added):
                raise ValueError("the editor did not add every tab")
            made = {ref: real for (ref, _c, _v), real in zip(added, new_tabs)}

        def note(m: dict) -> None:
            m.setdefault("languages", {}).update({made[ref]: code for ref, code, _ in added})
            m.setdefault("source_timeline", seen.get("source"))

        registry.update(data_dir, project_id, note)
    except saved.Held as e:
        raise Held(HELD) from e
    except Exception as e:
        print(f"  Editor project {project_id}: the language tabs could not be added: {e}")
        _write_json(folder(data_dir, project_id) / PENDING, {**pending, "failed": True})
        raise Failed(NOT_APPLIED) from e
    try:
        (folder(data_dir, project_id) / PENDING).unlink()
    except OSError:
        pass
    return {"added": [{"timeline": made[tab], "language": code, "voice": bool(voice)} for tab, code, voice in added]}


def language_of_tab(manifest: dict, timeline) -> str | None:
    """The language code of a language tab, None for any other."""
    if not timeline:
        return None
    return (manifest.get("languages") or {}).get(str(timeline))
