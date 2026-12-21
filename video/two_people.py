"""Two people: both on screen, one above the other (the "Two people" choice
for regular videos, and the editor's "Two boxes").

Auto shows one person at a time and moves to whoever talks. With Two people
chosen, a clip is tracked exactly as Auto tracks it (video/tracker.py), and
from what the tracker saw at each sample the clip is cut into shots:

- a camera cut always starts one; inside a long one, a stretch both people
  stay on screen is one, and so is the stretch after one of them moved too
  far for their box (a box never moves inside a shot);
- a shot with two people is two crops of the source, each filling half the
  Short: the person on the left on top. Inside one camera shot the same
  person keeps the same box;
- a shot with one person or none, or two too close to tell apart, is framed
  as Auto frames it, so nobody is shown twice.

A clip with no shot of two people IS Auto: analyze() hands back the tracker's
own answer and no record, and it renders as it always did.

The record is saved with the clip (render_opts["two_people"]), and the editor
opens the clip as Two boxes from it, with the same crops
(kitty_editor/reframe.py). split_geometry is MIT-licensed helper code; its
licence text is licences/MIT-reframe-helpers.txt.

Standard library only when imported: the editor's part of the app uses it.
"""

from __future__ import annotations

VERSION = 1
SPLIT_TIGHTNESS = 0.8           # the crop's share of the source's height
MIN_SEPARATION = 0.20           # two people closer than this share of the width are one
OUT_W, OUT_H = 1080, 1920
BOX_H = OUT_H // 2

# Who counts, at one sample: a person whose head is seen (never a pair of
# legs walking past), not a bystander far behind the biggest one there.
MIN_AREA = 0.03                 # of the frame
MIN_AREA_SHARE = 0.2            # of the biggest person's area
# Stretches, in seconds.
LOOK = 2.0                      # two people are "there" when both are seen through most of this long
LOOK_SHARE = 0.7
GONE = 1.0                      # unseen (or side by side) this long, one of them has left
SHORTEST = 2.0                  # two boxes for less than this is a flicker, unless the whole camera shot is that short
SHORT_GAP = 1.5                 # nor does Auto come in for less than this between two of them
# Two people near each other get smaller crops, so neither is seen again in
# the other's box: never under this share of the frame's height, nor too
# small for the person's own head. Two crops that still show mostly the same
# picture (more than ALIKE of it) are no split at all.
CLOSEST = 0.5
HEAD_ROOM = 1.9                 # a crop is at least this many heads tall
ALIKE = 0.65
# How far a person may move inside one box, as shares of the frame: past it
# the shot is cut and the box placed again.
DRIFT_X, DRIFT_Y = 0.28, 0.34
JUMP = 0.05                     # Auto's crop moving this share of the width between two keys: a cut
MIN_SHOT = 0.4                  # s: Auto's cuts closer than this are one
FACE_SAFE = 0.25                # video/cropper.py: a face higher than this gets the 4:5 picture


# ---- the two crops ------------------------------------------------------------------------

def split_geometry(orig_w, orig_h, out_w, out_h, centre, tightness=SPLIT_TIGHTNESS):
    # MIT-licensed helper code; licence text: licences/MIT-reframe-helpers.txt.
    """Crop box (w, h, x, y) framing ``centre`` for one half of the stack.

    Each half is out_w x out_h/2, so the crop is much wider than the 9:16 one
    TRACK uses; on a 16:9 source it is the full height and ~63% of the width.
    """
    half_h = out_h // 2
    half_h -= half_h % 2
    aspect = out_w / float(half_h)

    crop_h = int(round(orig_h * max(0.3, min(tightness, 1.0))))
    crop_w = int(round(crop_h * aspect))
    if crop_w > orig_w:
        crop_w = orig_w
        crop_h = int(round(crop_w / aspect))

    crop_w -= crop_w % 2
    crop_h -= crop_h % 2

    cx, cy = centre[0], centre[1]
    x = int(round(cx - crop_w / 2.0))
    x = max(0, min(x, orig_w - crop_w))

    # Faces sit high in a frame, so centring the crop on the face centre buries
    # the speaker's chin at the bottom edge when the crop is shorter than the
    # source. Bias the box down a little to keep headroom natural.
    y = int(round(cy - crop_h * 0.42))
    y = max(0, min(y, orig_h - crop_h))

    return crop_w, crop_h, x - (x % 2), y - (y % 2), half_h


def box_crop(src_w: int, src_h: int, centre, tightness: float = SPLIT_TIGHTNESS) -> dict:
    """The editor's crop (fractions) of one box framing `centre` (px)."""
    w, h, x, y, _half = split_geometry(src_w, src_h, 1080, 1920, centre, tightness)
    return {"left": round(x / src_w, 6), "top": round(y / src_h, 6),
            "right": round(max(0.0, 1 - (x + w) / src_w), 6), "bottom": round(max(0.0, 1 - (y + h) / src_h), 6)}


def boxes_for(people: list, src_w: int, src_h: int, fallback_x: float | None = None) -> dict:
    """The two boxes' crops for one shot from the people found on its middle
    frame (gaming.detect.people_on, normalized): the two largest, the left
    one on top (screen position is the only stable order). Two closer
    than MIN_SEPARATION of the width count as one (the same pair of
    shoulders twice). With fewer than two: the one person's centre, else
    the auto crop's, else
    the middle, 0.2 of the width either side."""
    def centre(p: dict) -> tuple[float, float]:
        x, y, w, h = (float(v) for v in p["box"])
        head = p.get("head")
        if head:
            return float(head[0]) * src_w, (float(head[1]) + float(head[2])) / 2 * src_h
        return (x + w / 2) * src_w, (y + h / 2) * src_h

    found = sorted((p for p in people or () if isinstance(p, dict) and p.get("box")),
                   key=lambda p: float(p["box"][2]) * float(p["box"][3]), reverse=True)[:2]
    if len(found) == 2 and abs(centre(found[0])[0] - centre(found[1])[0]) < MIN_SEPARATION * src_w:
        found = found[:1]
    if len(found) == 2:
        left, right = sorted((centre(p) for p in found), key=lambda c: c[0])
    else:
        cx, cy = centre(found[0]) if found else (src_w / 2 if fallback_x is None else fallback_x, src_h / 2)
        left, right = (cx - 0.2 * src_w, cy), (cx + 0.2 * src_w, cy)
    return {"picture": box_crop(src_w, src_h, left), "picture2": box_crop(src_w, src_h, right)}


# ---- who is on screen, shot by shot ----------------------------------------------------------

def _people(sample: dict) -> dict:
    """{track id: (centre x, centre y, head top, chin, area)} of the people who
    count at one sample, as shares of the frame."""
    from gaming.detect import _head_of

    w, h = sample["size"]
    found = {}
    for tid, d in sample["seen"].items():
        if d[5] is None:
            continue
        cx, top, chin = _head_of(d)
        found[tid] = (cx / w, (top + chin) / 2 / h, top / h, chin / h, (d[2] - d[0]) * (d[3] - d[1]) / (w * h))
    biggest = max((p[4] for p in found.values()), default=0.0)
    return {tid: p for tid, p in found.items() if p[4] >= max(MIN_AREA, MIN_AREA_SHARE * biggest)}


def _median(values: list) -> float:
    ordered = sorted(values)
    return ordered[len(ordered) // 2]


def _pair_at(seen: list, i: int, end: int, look: int, keep: frozenset) -> tuple | None:
    """The two people to show from sample i on: both seen through most of the
    next `look` samples, far enough apart, and the biggest such pair. A pair
    in `keep` (shown just before) wins over a slightly bigger one."""
    window = seen[i:min(end, i + look)]
    if not window or len(seen[i]) < 2:
        return None
    need = LOOK_SHARE * len(window)
    ids = [tid for tid in seen[i] if sum(tid in s for s in window) >= need]
    best = None
    for n, a in enumerate(ids):
        for b in ids[n + 1:]:
            both = [(s[a], s[b]) for s in window if a in s and b in s]
            if len(both) < need or _median([abs(p[0] - q[0]) for p, q in both]) < MIN_SEPARATION:
                continue
            size = sum(_median([pq[k][4] for pq in both]) ** 0.5 for k in (0, 1))
            size *= 1.0 + 0.25 * len(keep & {a, b})
            if best is None or size > best[0]:
                best = (size, a, b)
    return best[1:] if best else None


def _run(seen: list, i: int, end: int, pair: tuple, gone: int) -> int:
    """One past the last sample the pair can be shown at from sample i with
    boxes that stand still."""
    a, b = pair
    spans = {tid: [1.0, 0.0, 1.0, 0.0] for tid in pair}
    last = i
    for j in range(i, end):
        s = seen[j]
        for tid in pair:
            if tid in s:
                x0, x1, y0, y1 = spans[tid]
                x, y = s[tid][:2]
                x0, x1, y0, y1 = min(x0, x), max(x1, x), min(y0, y), max(y1, y)
                if x1 - x0 > DRIFT_X or y1 - y0 > DRIFT_Y:
                    return j
                spans[tid] = [x0, x1, y0, y1]
        if a in s and b in s and abs(s[a][0] - s[b][0]) >= 0.75 * MIN_SEPARATION:
            last = j
        elif j - last >= gone:
            return last + 1
    return end if end - last <= gone else last + 1


def _middle(values: list) -> float:
    """The middle of where someone was: between the ends of their usual
    places, so a person who moves stays inside the box both ways."""
    ordered = sorted(values)
    n = len(ordered) - 1
    return (ordered[round(0.05 * n)] + ordered[round(0.95 * n)]) / 2


def _moves(values: list) -> float:
    """How far someone goes either side of the middle of where they were."""
    ordered = sorted(values)
    n = len(ordered) - 1
    return (ordered[round(0.95 * n)] - ordered[round(0.05 * n)]) / 2


def _boxes(stretch: dict, src_w: int, src_h: int) -> dict | None:
    """A stretch's two crops, small enough that each person stays out of the
    other's box where they can; None when the two would show mostly the same
    picture."""
    apart = abs(stretch["top"][0] - stretch["bottom"][0])
    wide = BOX_H / OUT_W * 2 * src_w / src_h             # a crop's half width as a share of the frame -> its height
    out = {}
    for box, role in (("top", "picture"), ("bottom", "picture2")):
        x, y, head, chin = stretch[box]
        needs = max(CLOSEST, HEAD_ROOM * (chin - head), (stretch[f"{box}_moves"] + 0.06) * wide)
        tight = max(needs, (apart - 0.05) * wide)
        if tight < SPLIT_TIGHTNESS:
            tight = max(16, int(tight * src_h / 16)) * 16 / src_h        # 9:8 to the pixel, as the box is
        out[role] = box_crop(src_w, src_h, (x * src_w, y * src_h), min(tight, SPLIT_TIGHTNESS))
    a, b = out["picture"], out["picture2"]
    share = 1.0
    for low, high in (("left", "right"), ("top", "bottom")):
        both = min(1 - a[high], 1 - b[high]) - max(a[low], b[low])
        share *= max(0.0, both) / min(1 - a[low] - a[high], 1 - b[low] - b[high])
    return None if share > ALIKE else out


def pairs(samples: list, frames: int, fps: float) -> list[dict]:
    """The stretches of the clip that show two people: [{"start", "end"
    (frames, end not included), "top", "bottom": (centre x, centre y, head
    top, chin)}], shares of the frame, in order and never overlapping."""
    if len(samples) < 2:
        return []
    step = max(1, samples[1]["frame"] - samples[0]["frame"])
    rate = fps / step                                   # samples a second
    look, gone = max(2, round(LOOK * rate)), max(1, round(GONE * rate))
    seen = [_people(s) for s in samples]
    opens = [0] + [n for n, s in enumerate(samples) if n and s.get("cut") is not None] + [len(samples)]
    out: list[dict] = []
    for first, end in zip(opens, opens[1:]):
        if end <= first:
            continue
        shot_a = 0 if first == 0 else int(samples[first]["cut"])
        shot_b = frames if end == len(samples) else int(samples[end]["cut"])
        shortest = min(SHORTEST * fps, 0.75 * (shot_b - shot_a))
        shot: list[dict] = []
        boxes: dict = {}                                # track id -> "top" / "bottom" in this shot
        i = first
        while i < end:
            pair = _pair_at(seen, i, end, look, frozenset(boxes))
            if pair is None:
                i += 1
                continue
            j = max(i + 1, _run(seen, i, end, pair, gone))
            a = shot_a if i == first else samples[i]["frame"]
            b = shot_b if j >= end else samples[j]["frame"]
            if b - a < shortest:
                i += 1
                continue
            where = {tid: [s[tid] for s in seen[i:j] if tid in s] for tid in pair}
            left, right = sorted(pair, key=lambda tid: _median([p[0] for p in where[tid]]))
            if boxes.get(left) == "bottom" and boxes.get(right) == "top":
                left, right = right, left               # the same two people stay in their boxes
            boxes = {left: "top", right: "bottom"}
            shot.append({"start": int(a), "end": int(b), "ids": (left, right), **{
                box: tuple(round(_middle([p[k] for p in where[tid]]), 5) for k in range(4))
                for tid, box in boxes.items()}, **{
                f"{box}_moves": round(_moves([p[0] for p in where[tid]]), 5) for tid, box in boxes.items()}})
            i = j
        # Auto for a moment before, between or after them would only flicker.
        gap = SHORT_GAP * fps
        for n, stretch in enumerate(shot):
            before = shot[n - 1]["end"] if n else shot_a
            if stretch["start"] - before < gap:
                stretch["start"] = before
        if shot and shot_b - shot[-1]["end"] < gap:
            shot[-1]["end"] = shot_b
        out += shot
    return out


def _captions_y(stretches: list, boxes: list) -> float:
    """The middle of the gap between the top person's chin and the bottom
    person's head, over every stretch, as a share of the Short's height; the
    line between the boxes when there is no such gap."""
    def on_box(y: float, crop: dict) -> float:
        return BOX_H * (y - crop["top"]) / (1 - crop["top"] - crop["bottom"])

    chin = max(on_box(s["top"][3], b["picture"]) for s, b in zip(stretches, boxes))
    head = min(BOX_H + on_box(s["bottom"][2], b["picture2"]) for s, b in zip(stretches, boxes))
    middle = (chin + head) / 2 if head > chin else BOX_H
    return round(min(max(middle / OUT_H, 0.42), 0.58), 4)


def placed_by_app(opts: dict | None) -> bool:
    """Whether a clip's captions are between the two boxes because the app
    put them there, not a person: at the record's own place."""
    record, style = (opts or {}).get("two_people"), (opts or {}).get("caption_style")
    return bool(isinstance(record, dict) and isinstance(style, dict) and record.get("captions_y") is not None
                and style.get("y") == record["captions_y"])


def usual_spans(record: dict | None) -> list[tuple[float, float]]:
    """Where in the clip (seconds) captions go to their usual place: the shots
    framed as Auto, where the line between the two boxes would be someone's
    face."""
    if not (record or {}).get("shots"):
        return []
    fps = float(record["fps"])
    return [(a / fps, b / fps) for (a, b), box in zip(record["shots"], record["boxes"]) if box is None]


# ---- a clip ----------------------------------------------------------------------------------

def _x_at(path: list, t: float) -> float:
    from video.cropper import _interpolate

    return _interpolate(path, t)


def _auto(tracking: dict, src_w: int, src_h: int) -> dict:
    """How Auto shows this clip, for the shots without two people: "full"
    (the 9:16 crop), "face" (the 4:5 picture under the apps' top bar) or
    "region" (part of the frame at full width over a blur of itself), as
    video/cropper.py draws them. The webcam split has no place between two
    boxes: the whole frame then, which holds the webcam and what it is on."""
    if tracking["mode"] != "track":
        region = tracking.get("region") if tracking["mode"] == "fit_blur" else None
        x0, y0, x1, y1 = region or (0.0, 0.0, 1.0, 1.0)
        x0, y0 = max(0.0, min(0.85, x0)), max(0.0, min(0.85, y0))
        return {"layout": "region", "crop_w": src_w, "path": [(0.0, 0.5)], "region": [
            round(x0, 4), round(y0, 4), round(max(x0 + 0.15, min(1.0, x1)), 4),
            round(max(y0 + 0.15, min(1.0, y1)), 4)]}
    face_y = tracking.get("face_y")
    face = face_y is not None and face_y < FACE_SAFE
    crop_w = int(src_h * (4 / 5 if face else 9 / 16))
    return {"layout": "face" if face else "full", "crop_w": min(crop_w - crop_w % 2, src_w),
            "path": tracking["path"]}


def _solo(auto: dict, a: int, b: int, fps: float, src_w: int) -> tuple[list, list]:
    """Auto's part of the clip from frame a to b: its shots (cut where its
    crop jumps) and its crop's left edge as keys [frame, px], one at each end
    of the part."""
    path, crop_w = auto["path"], auto["crop_w"]
    inside = [t for t, _x in path if a < t * fps < b - 1]
    keys = [[round(t * fps, 3), round(max(0.0, min(src_w - crop_w, _x_at(path, t) * src_w - crop_w / 2)), 2)]
            for t in (a / fps, *inside, max(a, b - 1) / fps)]
    cuts, last = [], a
    for (_f0, x0), (f1, x1) in zip(keys, keys[1:]):
        at = -int(-f1 // 1)
        if abs(x1 - x0) > JUMP * src_w and at - last >= MIN_SHOT * fps and b - at >= MIN_SHOT * fps:
            cuts.append(at)
            last = at
    edges = [a, *cuts, b]
    # A key that says what its neighbours already do is left out.
    kept = [k for n, k in enumerate(keys) if n in (0, len(keys) - 1)
            or not keys[n - 1][1] == k[1] == keys[n + 1][1]]
    return [[p, q] for p, q in zip(edges, edges[1:])], kept


def record(tracking: dict, samples: list, *, frames: int, fps: float, src_w: int, src_h: int) -> dict | None:
    """The clip's shots, as it is rendered and saved: {"v", "layout", "src",
    "crop_w", "fps", "frames", "keys", "shots" ([first frame, end) each),
    "boxes" (per shot {"picture", "picture2"}: the top and the bottom crop,
    or None: as Auto), "captions_y"} and "region" for that layout. None when
    no shot shows two people."""
    found, crops = [], []
    for stretch in pairs(samples, frames, fps):
        crop = _boxes(stretch, src_w, src_h)
        if crop is not None:
            found.append(stretch)
            crops.append(crop)
    if not found:
        return None
    auto = _auto(tracking, src_w, src_h)
    shots, boxes, keys, at = [], [], [], 0
    for stretch, crop in [*zip(found, crops), ({"start": frames, "end": frames}, None)]:
        if stretch["start"] > at:
            parts, more = _solo(auto, at, stretch["start"], fps, src_w)
            shots += parts
            boxes += [None] * len(parts)
            keys += more
        if crop is not None:
            shots.append([stretch["start"], stretch["end"]])
            boxes.append(crop)
        at = stretch["end"]
    return {"v": VERSION, "layout": auto["layout"], "src": [src_w, src_h], "crop_w": auto["crop_w"], "fps": fps,
            "frames": frames, "keys": keys, "shots": shots, "boxes": boxes, "captions_y": _captions_y(found, crops),
            **({"region": auto["region"]} if "region" in auto else {})}


def analyze(clip_path, *, model_name: str, sample_fps: float, shot_aware: bool, no_subject: str) -> dict:
    """The clip's framing, for video/cropper.render_vertical: Auto's own
    (tracker.compute_tracking), and under "two_people" the record when any
    shot shows two people."""
    import cv2

    from video import tracker
    from video.capture import video_capture

    samples: list = []
    tracking = tracker.compute_tracking(clip_path, model_name=model_name, sample_fps=sample_fps,
                                        shot_aware=shot_aware, no_subject=no_subject, people=samples)
    with video_capture(clip_path) as cap:
        fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
        src_w, src_h = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
    if samples:
        frames = max(frames, samples[-1]["frame"] + 1)
    made = record(tracking, samples, frames=frames, fps=fps, src_w=src_w, src_h=src_h)
    return tracking if made is None else {**tracking, "two_people": made}
