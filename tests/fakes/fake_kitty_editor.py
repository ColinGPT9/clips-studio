"""A stand-in for Clips Kitty Editor's automation, for tests.

Run as `python fake_kitty_editor.py` it speaks what the editor speaks when
started with `--mcp headless`: MCP (JSON-RPC 2.0, one message a line) on
standard input and output, with the tools kitty_editor/build.py uses. It
keeps each project as the editor's own document (tests/fakes/doc_editor.py:
project.concat, an earlier project converted on open, the fork's kittyPatch)
and makes each tool's change on it in 3.0's shape (kitty_editor/doc.py
view), with the same arithmetic the editor does for a cut, a removal that
closes the lane up, a speed change and a trim:

    <project folder>/project.concat   the document
    <project folder>/concat.json      its name and frame
    <project folder>/concat.lock      while the project is open

Like the editor, it only writes inside the folders CONCAT_MCP_ROOTS names.

Environment, for tests:
    FAKE_KITTY_EDITOR_SECONDS   the length it reports for a video or sound file (default 30)
    FAKE_KITTY_EDITOR_FAIL      a tool's name: that tool answers with an error

Standard library and the app's kitty_editor.doc only; nothing here is shipped.
"""

import copy
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from doc_editor import LOCK, DocEditor, apply_patch, key, save

from kitty_editor import doc

STILLS = (".png", ".jpg", ".jpeg", ".webp", ".bmp")
MIN = 1 / 60

editor = DocEditor()


def allowed(path) -> bool:
    roots = [r for r in os.environ.get("CONCAT_MCP_ROOTS", "").split(os.pathsep) if r]
    here = key(path)
    return any(here == key(r) or here.startswith(key(r).rstrip("\\/") + os.sep) for r in roots)


def active(view: dict) -> dict:
    return next(t for t in view["timelines"] if t["id"] == view["activeTimelineId"])


def summary(p: dict, created=None) -> dict:
    view = doc.view(p["doc"])
    tl = active(view)
    shown = []
    for c in sorted(tl["clips"], key=lambda c: (c["start"], c["id"])):
        item = {k: v for k, v in c.items() if v is not None}
        item["track"], item["media"] = c["trackId"], c.get("mediaId")
        if c.get("kind") == "text":
            item["text"] = (c.get("text") or {}).get("content", "")
        framing = p["doc"]["items"][c["id"]].get("fakeFraming")
        if framing is not None:
            item["framing"] = framing
        item["end"] = round(c["start"] + c["duration"], 6)
        shown.append(item)
    frame = p["doc"]["sequences"][tl["id"]]["frame"]
    out = {
        "canUndo": True, "canRedo": False, "media": list(view["media"]),
        "project": {"name": p["name"], "width": frame["width"], "height": frame["height"],
                    "fps": frame["rate"]["num"] / frame["rate"]["den"]},
        "timeline": {"id": tl["id"], "name": tl["name"], "clips": shown,
                     "duration": max((c["end"] for c in shown), default=0.0),
                     "tracks": [{"id": t["id"], "index": i}                  # top down, as the engine
                                for i, t in enumerate(reversed(tl["tracks"]))]},
    }
    if created is not None:
        out["createdId"] = created
    return out


def change(p: dict, edit):
    """edit(view) on the project's 3.0-shaped view, made as one kittyPatch;
    the id the editor gave to the `new:` ref edit returns (or None)."""
    before = doc.view(p["doc"])
    after = copy.deepcopy(before)
    ref = edit(after)
    command = doc.patch(p["doc"], before, after)
    refs: dict = {}
    p["doc"] = apply_patch(p["doc"], command, editor.mint, refs)
    return refs.get(ref, ref)


def project(args) -> dict:
    p = editor.open.get(key(args["path"]))
    if p is None:
        raise ValueError("That project is not open.")
    return p


def clip_of(view, clip_id) -> dict | None:
    return next((c for c in active(view)["clips"] if c["id"] == clip_id), None)


def later(view, clip, by: float) -> None:
    """Every clip after this one on its lane moves by `by` seconds."""
    for other in active(view)["clips"]:
        if other is not clip and other["trackId"] == clip["trackId"] and other["start"] >= clip["start"] - 1e-9:
            other["start"] = round(other["start"] + by, 6)


def new_document(video: dict) -> dict:
    lanes, order = {}, None
    for n in range(1, 5):       # named as 3.0's first four lanes, which the tests know
        order = doc.order_between(order, None)
        lanes[f"T{n}"] = {"sequence": "tl1", "order": order}
    return {"concat-project": 1, "mint": {"0": 4}, "view": {"showing": "tl1", "tabs": ["tl1"]}, "media": {},
            "sequences": {"tl1": {"name": "Timeline 1", "frame": {
                "width": int(video["width"]), "height": int(video["height"]),
                "rate": {"num": int(video.get("rateNum") or 30), "den": int(video.get("rateDen") or 1)}}}},
            "lanes": lanes, "items": {}}


def _speed(clip) -> float:
    return float(clip.get("speed") or 1.0)


def tool(name: str, args: dict):
    if os.environ.get("FAKE_KITTY_EDITOR_FAIL") == name:
        raise ValueError(f"{name} was made to fail.")
    if name == "concat_version":
        return {"concat": "0.2.14-fake", "mcp": {"mode": "headless"}}
    if name == "project_create":
        location = Path(args["location"])
        if not allowed(location):
            raise ValueError("That folder is outside the folders this may write in.")
        if not location.is_dir():
            raise ValueError("That folder does not exist.")
        home = location / args["name"]
        if (home / doc.MANIFEST).exists():
            raise ValueError("That folder already holds a project.")
        home.mkdir()
        (home / LOCK).write_text("fake", encoding="utf-8")
        video = args.get("video") or {"width": 1920, "height": 1080, "rateNum": 30, "rateDen": 1}
        p = {"path": str(home), "name": args["name"], "doc": new_document(video)}
        editor.open[key(home)] = p
        save(home, p["doc"], name=args["name"])
        return summary(p)
    if name == "project_open":
        if not allowed(args["path"]):
            raise ValueError("That folder is outside the folders this may write in.")
        try:
            editor.tool("project_open", path=args["path"])
        except Exception as e:      # automation.EditorError
            raise ValueError(str(e).split(": ", 1)[-1]) from e
        p = editor.open[key(args["path"])]
        p["name"] = (doc.read_manifest(args["path"]) or {}).get("name") or Path(args["path"]).name
        return summary(p)
    p = project(args)
    if name in ("timeline_read", "project_get"):
        return summary(p)
    if name in ("project_save", "project_close"):
        editor.tool(name, **args)
        return {}
    if name == "media_import":
        file = args["file"]
        if not os.path.isfile(file):
            raise ValueError("That file does not exist.")
        if not allowed(file):
            raise ValueError("That file is outside the folders this may read.")
        known = next((mid for mid, m in p["doc"]["media"].items() if key(m["path"]) == key(file)), None)
        if known is not None:
            return summary(p)
        still = file.lower().endswith(STILLS)
        mid = editor.mint("m")
        seconds = 5.0 if still else float(os.environ.get("FAKE_KITTY_EDITOR_SECONDS", "30"))
        record = {"path": file.replace("\\", "/"), "name": os.path.basename(file), "has_sound": not still,
                  "length": doc.ticks(seconds)}
        frame = next(iter(p["doc"]["sequences"].values()))["frame"]
        record["size"] = {"width": 400, "height": 200} if still else {"width": frame["width"],
                                                                      "height": frame["height"]}
        if still:
            record["kind"] = "image"
        p["doc"]["media"][mid] = record
        return summary(p, mid)
    if name == "track_add":
        def add_lane(view):
            tracks = active(view)["tracks"]
            tracks.insert(0 if args.get("bottom") else len(tracks), {"id": "new:t1"})
            return "new:t1"

        return summary(p, change(p, add_lane))
    if name == "clip_add":
        media = p["doc"]["media"].get(args["mediaId"])
        if media is None or args["trackId"] not in p["doc"]["lanes"]:
            raise ValueError("No such media or lane.")

        def add_clip(view):
            active(view)["clips"].append({
                "id": "new:c1", "kind": "image" if media.get("kind") == "image" else "video",
                "mediaId": args["mediaId"], "name": media["name"], "trackId": args["trackId"],
                "start": max(0.0, float(args["start"])), "duration": doc.seconds(media["length"]),
                "sourceStart": 0.0, "speed": 1.0})
            return "new:c1"

        return summary(p, change(p, add_clip))
    if name == "clips_split":
        t = float(args["time"])

        def split(view):
            made = None
            for n, clip in enumerate([c for c in active(view)["clips"] if c["id"] in args["clipIds"]], start=1):
                if clip["start"] + MIN < t < clip["start"] + clip["duration"] - MIN:
                    head = t - clip["start"]
                    made = f"new:c{n}"
                    tail = doc.copy_of(clip, made)
                    tail.update(start=round(t, 6), duration=round(clip["duration"] - head, 6),
                                sourceStart=round(clip["sourceStart"] + head * _speed(clip), 6))
                    tail.pop("keys", None)
                    clip["duration"] = round(head, 6)
                    active(view)["clips"].append(tail)
            return made

        return summary(p, change(p, split))
    if name == "clips_remove":
        def remove(view):
            tl = active(view)
            for clip in sorted((c for c in tl["clips"] if c["id"] in args["clipIds"]), key=lambda c: -c["start"]):
                tl["clips"].remove(clip)
                if args.get("ripple"):
                    later(view, clip, -clip["duration"])

        change(p, remove)
        return summary(p)
    if name == "captions_add":
        def captions(view):
            tl = active(view)
            tl["tracks"].append({"id": "new:t0"})
            made = None
            for n, line in enumerate(args["captions"], start=1):
                made = f"new:c{n}"
                tl["clips"].append({"id": made, "kind": "text", "trackId": "new:t0", "name": line["text"],
                                    "text": {**(args.get("style") or {}), "content": line["text"]},
                                    "start": float(line["start"]), "duration": round(line["end"] - line["start"], 6),
                                    "offsetY": args.get("offsetY", 0.35)})
            return "new:t0"         # the editor's createdId: the caption lane

        return summary(p, change(p, captions))
    if name == "title_add":
        style = args.get("style") or {}

        def title(view):
            tl = active(view)
            lane = args.get("trackId")
            if lane is None or lane not in {t["id"] for t in tl["tracks"]}:
                lane = "new:t0"
                tl["tracks"].append({"id": lane})
            tl["clips"].append({"id": "new:c1", "kind": "text", "trackId": lane, "name": style.get("content", ""),
                                "text": dict(style), "start": float(args["start"]),
                                "duration": float(args.get("duration") or 4.0),
                                "offsetY": args.get("offsetY") or 0.0})
            return "new:c1"

        return summary(p, change(p, title))
    if name == "edit_apply":
        command = args.get("command") or {}
        if command.get("op") in (doc.PATCH, "selectTimeline"):
            editor.tool("edit_apply", **args)
            return summary(p)

        def transform(view):
            for one in command.get("commands") or () if command.get("op") == "batch" else (command,):
                if one.get("op") != "setClipTransform":
                    raise ValueError(f"The stand-in has no edit called {one.get('op')}.")
                clip = clip_of(view, one.get("clipId"))
                for field in ("scale", "offsetX", "offsetY", "rotation"):
                    if clip is not None and one.get(field) is not None:
                        clip[field] = one[field]

        change(p, transform)
        return summary(p)
    if clip_of(doc.view(p["doc"]), args.get("clipId")) is None:
        return summary(p)                   # the editor leaves an unknown clip alone
    if name == "clip_frame":
        p["doc"]["items"][args["clipId"]]["fakeFraming"] = args["framing"]
        return summary(p)

    def one_clip(view):
        clip = clip_of(view, args.get("clipId"))
        if name == "clip_update":
            for field, value in (args.get("patch") or {}).items():
                clip[field] = value
        elif name == "clip_transform":
            for field in ("scale", "offsetX", "offsetY", "rotation"):
                if args.get(field) is not None:
                    clip[field] = args[field]
        elif name == "clip_speed":
            new = min(16.0, max(0.0625, float(args["speed"])))
            length = round(clip["duration"] * _speed(clip) / new, 6)
            if args.get("ripple"):
                later(view, clip, length - clip["duration"])
            clip["duration"], clip["speed"] = length, new
        elif name == "clip_trim":
            delta = float(args["delta"])
            if args["edge"] == "end":
                clip["duration"] = round(max(MIN, clip["duration"] + delta), 6)
            else:
                clip["duration"] = round(max(MIN, clip["duration"] - delta), 6)
                clip["sourceStart"] = round(clip["sourceStart"] + delta * _speed(clip), 6)
                if not args.get("ripple"):
                    clip["start"] = round(clip["start"] + delta, 6)
        else:
            raise ValueError(f"The stand-in has no tool called {name}.")

    change(p, one_clip)
    return summary(p)


def main() -> int:
    if "--version" in sys.argv:
        print("clips-kitty-editor 0.0.0-fake")
        return 0
    for line in sys.stdin:
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if "id" not in message:
            continue                        # a notification
        method, params = message.get("method"), message.get("params") or {}
        if method == "initialize":
            result = {"protocolVersion": params.get("protocolVersion"), "capabilities": {"tools": {}},
                      "serverInfo": {"name": "fake-kitty-editor", "version": "0"}}
        elif method == "tools/call":
            try:
                answer = tool(params.get("name"), params.get("arguments") or {})
                result = {"structuredContent": answer, "content": [{"type": "text", "text": json.dumps(answer)}]}
            except Exception as e:
                result = {"isError": True, "content": [{"type": "text", "text": str(e)}]}
        else:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": message["id"],
                                         "error": {"code": -32601, "message": "no such method"}}) + "\n")
            sys.stdout.flush()
            continue
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}) + "\n")
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
