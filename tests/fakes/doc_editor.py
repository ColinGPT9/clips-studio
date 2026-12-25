"""A stand-in for Clips Kitty Editor's headless automation on the project
model of Concat 0.2.13 and later, for tests: projects saved as
project.concat (kitty_editor/doc.py), an earlier project (Clips Kitty 3.0's
concat.json) converted on its first open the way Concat's importer and the
fork's import hook do it, and the fork's kittyPatch (version 2) applied all
or nothing, with the heard rule (a caption heard in a clip that is taken
away goes with it).

Used in-process by the tests (DocEditor, also as an open_session stand-in)
and by tests/fakes/fake_kitty_editor.py over MCP. Standard library and
kitty_editor.doc only; nothing here is shipped.
"""

from __future__ import annotations

import copy
import json
import os
from pathlib import Path

from kitty_editor import doc

LOCK = "concat.lock"


class Refused(ValueError):
    """What the editor answers with an error."""


def key(path) -> str:
    return os.path.normcase(os.path.abspath(str(path)))


# ---- the earlier project's import (Concat's importer + the fork's hook) -------------------------

def _earlier_shape(old: dict) -> dict:
    """An earlier concat.json in 3.0's shape: {"media", "timelines",
    "activeTimelineId"} (a file with one flat timeline, as the tests'
    stand-in wrote it, becomes one tab)."""
    if isinstance(old.get("timelines"), list) and old["timelines"]:
        return old
    tracks = [t if isinstance(t, dict) else {"id": t} for t in old.get("tracks") or ()]
    clips = []
    for c in old.get("clips") or ():
        c = dict(c)
        c.setdefault("trackId", c.pop("track", None))
        if "media" in c and "mediaId" not in c:
            c["mediaId"] = c.pop("media")
        if isinstance(c.get("text"), str):
            c["text"] = {"content": c["text"], **(c.pop("style", None) or {})}
        clips.append(c)
    tab = str(old.get("activeTimelineId") or "TL1")
    return {"media": old.get("media") or [], "activeTimelineId": tab,
            "timelines": [{"id": tab, "name": "Timeline 1", "video": old.get("video"), "tracks": tracks,
                           "clips": clips}], **{k: v for k, v in old.items() if k.startswith("kitty")}}


def _frame(video) -> dict:
    video = video if isinstance(video, dict) else {}
    num = video.get("rateNum") or round(float(video.get("fps") or 30))
    den = video.get("rateDen") or 1
    return {"width": int(video.get("width") or 1080), "height": int(video.get("height") or 1920),
            "rate": {"num": int(num), "den": int(den)}}


def import_earlier(old: dict, keep_ids: bool = False) -> dict:
    """An earlier project as a document: new ids, lanes in the tracks'
    order, every clip through kitty_editor.doc's record (the importer's own
    mapping, checked against the real importer), Clips Kitty's keys at the
    top level of their records and each sequence stamped with kittyWas.
    `keep_ids`: every id stays as the earlier file had it (a test's own
    project, written as if converted)."""
    old = _earlier_shape(old)
    n = [0]

    def mint(prefix: str) -> str:
        n[0] += 1
        return f"{prefix}{n[0]}"

    document: dict = {"concat-project": 1, "mint": {}, "view": {}, "media": {}, "sequences": {}, "lanes": {},
                      "items": {}}
    media_ids = {}
    kinds = {}
    for m in old.get("media") or ():
        mid = str(m.get("id")) if keep_ids else mint("m")
        media_ids[str(m.get("id"))] = mid
        record = {"path": str(m.get("path") or ""), "name": str(m.get("name") or Path(str(m.get("path"))).name),
                  "length": doc.ticks(m.get("duration") or 0.0) or 1, "has_sound": bool(m.get("hasAudio", True))}
        if m.get("kind") == "image":
            record["kind"] = "image"
        if m.get("kind") != "audio":
            record["size"] = {"width": int(m.get("width") or 1920), "height": int(m.get("height") or 1080)}
        document["media"][mid] = record
        kinds[mid] = m.get("kind") or "video"
    tabs = []
    for tl in old["timelines"]:
        sid = str(tl.get("id")) if keep_ids else mint("tl")
        tabs.append((str(tl.get("id")), sid))
        document["sequences"][sid] = {"name": str(tl.get("name") or "Timeline 1"), "frame": _frame(tl.get("video")),
                                      doc.WAS: str(tl.get("id"))}
        order = None
        lane_ids = {}
        tracks = list(tl.get("tracks") or ())
        known = {str(t.get("id")) for t in tracks}
        clips = [c if c.get("trackId") is not None else {**c, "trackId": "T0"} for c in tl.get("clips") or ()]
        for clip in clips:      # a lane a clip names, missing from the file's list (a test's short file)
            if str(clip["trackId"]) not in known:
                known.add(str(clip["trackId"]))
                tracks.append({"id": clip["trackId"]})
        for track in tracks:
            lid = str(track.get("id")) if keep_ids else mint("t")
            order = doc.order_between(order, None)
            lane = {"sequence": sid, "order": order}
            for k in ("visible", "muted", "locked"):
                if k in track:
                    lane[k] = track[k]
            lane.update({k: v for k, v in track.items() if k.startswith("kitty")})
            document["lanes"][lid] = lane
            lane_ids[str(track.get("id"))] = lid
        for clip in clips:
            c = dict(clip)
            c["trackId"] = lane_ids.get(str(c.get("trackId")))
            if c["trackId"] is None:
                continue
            if c.get("kind") != "text":
                c["mediaId"] = media_ids.get(str(c.get("mediaId")), c.get("mediaId"))
            record = doc.record_item(c, None, None, kinds, lambda prefix: mint(prefix))
            document["items"][str(c.get("id")) if keep_ids else mint("c")] = record
    shown = dict(tabs).get(str(old.get("activeTimelineId")), tabs[0][1] if tabs else None)
    document["view"] = {"showing": shown, "tabs": [s for _o, s in tabs]}
    document.update({k: v for k, v in old.items() if k.startswith("kitty")})
    document["mint"] = {"0": n[0]}
    return document


# ---- kittyPatch v2 ----------------------------------------------------------------------------

def _resolve(value, refs: dict):
    if isinstance(value, str) and value in refs:
        return refs[value]
    return value


def apply_patch(document: dict, command: dict, mint, refs: dict | None = None) -> dict:
    """The patch on a copy, then the copy returned (all or nothing: any
    error raises Refused and the document is as it was). `refs`, when
    given, gets each `new:` ref's id. Order: media,
    removals (items, lanes, sequences), puts (sequences, lanes, items),
    tabs, showing, the project's hints; then the heard rule."""
    if command.get("op") != doc.PATCH or set(command) - {"op", "document", *doc.DOC_KEYS}:
        raise Refused("That is not a change this editor takes.")
    d = copy.deepcopy(document)
    refs = {} if refs is None else refs
    taken = {i for table in doc.DOC_KEYS for i in d[table]}
    minter = mint

    def mint(prefix: str) -> str:       # never an id the document has (the editor's own count)
        while True:
            made = minter(prefix)
            if made not in taken:
                taken.add(made)
                return made

    for table, prefix in (("media", "m"), ("sequences", "tl"), ("lanes", "t"), ("items", "c")):
        for rid in (command.get(table) or {}).get("put") or {}:
            if rid.startswith(doc.NEW):
                refs[rid] = mint(prefix)
            elif rid not in d[table]:
                raise Refused(f"There is no {rid} to change.")
    for rid, record in ((command.get("media") or {}).get("put") or {}).items():
        path = record.get("$probe")
        if not isinstance(path, str) or not os.path.isfile(path):
            raise Refused("That file can't be read.")
        record = {"path": path, "name": os.path.basename(path), "length": doc.ticks(4.0), "has_sound": True}
        if not path.lower().endswith((".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac", ".opus")):
            record["size"] = {"width": 1920, "height": 1080}
        d["media"][refs[rid]] = record
    for table in ("items", "lanes", "sequences"):
        for rid in (command.get(table) or {}).get("remove") or ():
            if rid not in d[table]:
                raise Refused(f"There is no {rid} to take away.")
            del d[table][rid]
    for mid in (command.get("media") or {}).get("remove") or ():
        d["media"].pop(mid, None)
    for table in ("sequences", "lanes", "items"):
        for rid, record in ((command.get(table) or {}).get("put") or {}).items():
            record = copy.deepcopy(record)
            if table == "lanes":
                record["sequence"] = _resolve(record.get("sequence"), refs)
            if table == "items":
                record["lane"] = _resolve(record.get("lane"), refs)
                for part in ("effects", "filters", "masks"):
                    for entry in record.get(part) or ():
                        if isinstance(entry, dict) and str(entry.get("id", "")).startswith(doc.NEW):
                            raise Refused("An effect or a mask needs its own id.")
                content = record.get("content") or {}
                if "media" in content:
                    content["media"]["media"] = _resolve(content["media"].get("media"), refs)
                if isinstance(record.get("heard"), dict):
                    record["heard"]["clip"] = _resolve(record["heard"].get("clip"), refs)
            d[table][_resolve(rid, refs)] = record
    seq = command.get("sequences") or {}
    if "tabs" in seq:
        d["view"]["tabs"] = [_resolve(t, refs) for t in seq["tabs"]]
    if "showing" in seq:
        d["view"]["showing"] = _resolve(seq["showing"], refs)
    for hint, value in (command.get("document") or {}).items():
        if value is None:
            d.pop(hint, None)
        else:
            d[hint] = value
    check(d)
    heard_rule(d)
    return d


def nested(record: dict) -> list[str]:
    """The ids inside a record: its effects, transition, masks and markers."""
    cut = record.get("cut_in") or {}
    rows = [*(record.get("effects") or ()), *(record.get("filters") or ()), *(record.get("masks") or ()),
            *(record.get("markers") or ()), cut.get("effect") or {},
            (record.get("content") or {}).get("transition") or {}]
    return [r["id"] for r in rows if r.get("id")]


def check(d: dict) -> None:
    """The model's rules the stand-in keeps: every lane in a sequence,
    every item on a lane and playing a file in the bin, tabs naming
    sequences."""
    for lid, lane in d["lanes"].items():
        if lane.get("sequence") not in d["sequences"]:
            raise Refused(f"Lane {lid} is in no sequence.")
        doc.order_between(None, str(lane.get("order")))      # a key
    for iid, item in d["items"].items():
        if item.get("lane") not in d["lanes"]:
            raise Refused(f"Piece {iid} is on no lane.")
        media = (item.get("content") or {}).get("media")
        if media is not None and media.get("media") not in d["media"]:
            raise Refused(f"Piece {iid} plays a file that is not in the bin.")
        if int(item.get("len") or 0) <= 0:
            raise Refused(f"Piece {iid} has no length.")
    tabs = d["view"].get("tabs") or []
    if any(t not in d["sequences"] for t in tabs):
        raise Refused("A tab names no sequence.")
    holder: dict[str, str] = {}
    for rid, record in (*d["sequences"].items(), *d["items"].items()):
        for inner in nested(record):
            if inner in holder:
                raise Refused(f"item {rid}: {inner} is held by {holder[inner]} too")
            holder[inner] = rid


def heard_rule(d: dict) -> None:
    """concat-doc commands/heard.rs: a caption heard in a clip that is gone
    goes in the same step."""
    for iid in [i for i, item in d["items"].items()
                if isinstance(item.get("heard"), dict) and item["heard"].get("clip") not in d["items"]]:
        del d["items"][iid]


# ---- the editor -------------------------------------------------------------------------------

class DocEditor:
    """A headless editor: tool(name, **arguments) as automation.Session's.
    Also an open_session stand-in: DocEditor()(exe, home, roots) gives it
    back, and it is its own context manager. `fail`: a tool's name that
    errors; `held`: every project_open is refused."""

    def __init__(self, fail: str | None = None, held: bool = False, media_seconds: float = 4.0):
        self.fail, self.held, self.media_seconds = fail, held, media_seconds
        self.calls: list[str] = []
        self.commands: list[dict] = []
        self.open: dict[str, dict] = {}
        self.n = 900
        self.roots: list = []

    # open_session(exe, home, roots) and the context manager
    def __call__(self, exe, home, roots):
        self.roots = list(roots)
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        for path in list(self.open):
            Path(path, LOCK).unlink(missing_ok=True)
        self.open.clear()
        return False

    def mint(self, prefix: str) -> str:
        self.n += 1
        return f"{prefix}{self.n}"

    def tool(self, name, **a):
        from kitty_editor import automation

        self.calls.append(name)
        if name == self.fail:
            raise automation.EditorError(f"{name} was made to fail.")
        try:
            return self._tool(name, a)
        except Refused as e:
            raise automation.EditorError(f"{name}: {e}") from e

    def _tool(self, name, a):
        if name == "project_open":
            home = Path(a["path"])
            if self.held or (home / LOCK).exists():
                raise Refused("That project is open somewhere else.")
            document = self.load(home)
            (home / LOCK).write_text("fake", encoding="utf-8")
            self.open[key(home)] = {"path": str(home), "doc": document}
            return {}
        p = self.open.get(key(a.get("path")))
        if p is None:
            raise Refused("That project is not open.")
        if name == "project_save":
            self.write(p)
            return {}
        if name == "project_close":
            if a.get("save"):
                self.write(p)
            Path(p["path"], LOCK).unlink(missing_ok=True)
            del self.open[key(p["path"])]
            return {}
        if name == "edit_apply":
            command = a.get("command") or {}
            self.commands.append(copy.deepcopy(command))
            if command.get("op") == "selectTimeline":
                p["doc"]["view"]["showing"] = command["timelineId"]
                return {}
            if command.get("op") == doc.PATCH:
                p["doc"] = apply_patch(p["doc"], command, self.mint)
                return {}
            raise Refused(f"The stand-in has no edit called {command.get('op')}.")
        if name in ("timeline_read", "project_get"):
            return {"document": p["doc"]}
        raise Refused(f"The stand-in has no tool called {name}.")

    def load(self, home: Path) -> dict:
        """The saved document; an earlier project converted on the way
        (concat.earlier.json kept, concat.json down to the name and frame,
        project.concat written), as Concat does on open."""
        if (home / doc.FILE).is_file():
            return doc.parse((home / doc.FILE).read_text(encoding="utf-8"))
        try:
            old = json.loads((home / doc.MANIFEST).read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise Refused("That project can't be read.") from e
        if not doc.is_earlier(old):
            raise Refused("That folder holds no project.")
        document = import_earlier(old)
        if not (home / doc.EARLIER).exists():
            (home / doc.EARLIER).write_text(json.dumps(old), encoding="utf-8")
        save(home, document, name=str(old.get("name") or home.name))
        return document

    def write(self, p: dict) -> None:
        save(Path(p["path"]), p["doc"])


def save(home: Path, document: dict, name: str | None = None) -> None:
    home = Path(home)
    (home / doc.FILE).write_text(doc.dump(document), encoding="utf-8")
    manifest = doc.read_manifest(home) or {}
    if name is not None or doc.is_earlier(manifest) or not manifest:
        shown = doc.showing(document)
        frame = (document["sequences"].get(shown) or {}).get("frame") if shown else None
        (home / doc.MANIFEST).write_text(json.dumps({"concat": "0.2.14-fake", "name": name or manifest.get("name")
                                                     or home.name, "video": frame or {}}), encoding="utf-8")


def view_of(project_dir) -> dict:
    """A project folder in 3.0's shape, for a test to look at."""
    document = doc.load(project_dir)
    assert document is not None, f"no project.concat in {project_dir}"
    return doc.view(document)


def old_shape(project_dir) -> dict:
    """A project folder in the shape the tests' stand-in wrote before the
    Concat update ({"video", "media", "tracks", "clips"}, the active tab),
    so a test's checks read as they did."""
    document = doc.load(project_dir)
    assert document is not None, f"no project.concat in {project_dir}"
    view = doc.view(document)
    tl = next(t for t in view["timelines"] if t["id"] == view["activeTimelineId"])
    frame = document["sequences"][tl["id"]]["frame"]
    clips = []
    for c in sorted(tl["clips"], key=lambda c: (c["start"], c["id"])):
        c = dict(c)
        c["track"], c["media"] = c["trackId"], c.get("mediaId")
        if c.get("kind") == "text":
            text = dict(c.get("text") or {})
            c["text"] = text.pop("content", "")
            c["style"] = text
        framing = document["items"][c["id"]].get("fakeFraming")
        if framing is not None:
            c["framing"] = framing
        for field, default in (("fadeIn", 0.0), ("fadeOut", 0.0), ("muted", False)):
            if c.get(field, default) == default:
                c.pop(field, None)
        clips.append(c)
    return {**{k: v for k, v in view.items() if k.startswith(doc.KITTY_PREFIX)},
            "activeTimelineId": tl["id"], "name": (doc.read_manifest(project_dir) or {}).get("name"),
            "video": {"width": frame["width"], "height": frame["height"], "rateNum": frame["rate"]["num"],
                      "rateDen": frame["rate"]["den"]},
            "media": view["media"], "tracks": [t["id"] for t in tl["tracks"]], "clips": clips}


def write_project(folder, old: dict) -> None:
    """A test's project in 3.0's shape saved as a converted project
    (project.concat, the same ids), as if the editor had converted it."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    save(folder, import_earlier(old, keep_ids=True), name=str(old.get("name") or folder.name))
