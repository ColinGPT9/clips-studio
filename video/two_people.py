"""Two people: both on screen, one above the other (the "Two people" choice
for regular videos, and the editor's "Two boxes").

Auto shows one person at a time and moves to whoever talks. With Two people
chosen, a clip is tracked exactly as Auto tracks it (video/tracker.py), and
from what the tracker saw at each sample the clip is cut into shots:

- a camera cut always starts one; inside a long one, a stretch two boxes can
  show both people in is one (a box never moves inside a shot), and the next
  starts where they no longer can: one of them left, or the people or the
  camera moved too far;
- a shot with two people is two crops of the source, each filling half the
  Short: the person on the left on top. Inside one camera shot the same
  person keeps the same box;
- nobody is shown twice. Each crop keeps its own person's face and leaves the
  other's out: it slides away from them, then gets smaller. Where that can't
  be done, and in a shot with one person or none, the shot is framed as Auto
  frames it.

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
GONE = 1.0                      # unseen this long, one of them has left
SHORTEST = 2.0                  # two boxes for less than this is a flicker, unless the whole camera shot is that short
SHORT_GAP = 1.5                 # nor does Auto come in for less than this between two of them
# A crop is never under this share of the frame's height, nor too small for
# its person's own head: at least this many heads tall.
CLOSEST = 0.4
HEAD_ROOM = 1.9
OFF_CENTRE = 0.2                # a person is at most this share of the crop's width from its middle
HEAD_WIDE = 0.9                 # a head's width, of the tracker's head height
# A face counts as seen in the other's box once the middle of it is (the eyes
# and the nose): these shares of its width and height.
SEEN_WIDE, SEEN_TALL = 0.25, 0.2
# Its own person may be cut by a box in at most this share of a stretch (a
# lean, a turn).
CUT_SHARE = 0.08
JUMP = 0.05                     # Auto's crop moving this share of the width between two keys: a cut
MIN_SHOT = 0.4                  # s: Auto's cuts closer than this are one, and a camera shot shorter is Auto's
CAPTION_HALF = 0.035            # half a caption's height with some air, of the Short's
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


def _spread(values: list) -> tuple[float, float]:
    """Between where they usually are: the odd sample out at either end left out."""
    ordered = sorted(values)
    n = len(ordered) - 1
    return ordered[round(0.05 * n)], ordered[round(0.95 * n)]


def _crop(own: list, other: list, src_w: int, src_h: int) -> dict:
    """The crop that shows `own` (one person's samples) without `other`'s
    face, as large as it can be: slid away from them first, then smaller."""
    half = HEAD_WIDE / 2 * src_h / src_w                    # a head's half width, for its height
    mirrored = _median([p[0] for p in own]) > _median([p[0] for p in other])

    def across(p: tuple) -> float:                          # as if the other one were on the right
        return 1 - p[0] if mirrored else p[0]
    head = _median([p[3] - p[2] for p in own])
    low, _ = _spread([across(p) - half * (p[3] - p[2]) for p in own])
    _, high = _spread([across(p) + half * (p[3] - p[2]) for p in own])
    top, _ = _spread([p[2] for p in own])
    _, chin = _spread([p[3] for p in own])
    limit, _ = _spread([across(p) - half * (p[3] - p[2]) for p in other])
    middle, air = (low + high) / 2, 0.3 * half * head
    wide = OUT_W / BOX_H * src_h / src_w                    # a crop's width as a share of the frame, for its height
    most = min(SPLIT_TIGHTNESS, 1 / wide)
    least = min(most, max(CLOSEST, HEAD_ROOM * head, chin - top + 0.5 * head, (high - low + 2 * air) / wide))
    tall = most
    while True:
        last = tall <= least + 1e-9
        inner = high + air if last else max(high + air, middle + (0.5 - OFF_CENTRE) * tall * wide)
        right = max(min(middle + tall * wide / 2, max(limit, inner)), tall * wide)
        right = min(right, 1.0)
        if last or right <= limit:
            break
        tall = max(least, tall - 0.04)
    x = right - tall * wide / 2
    if tall < most:
        tall = max(16, int(tall * src_h / 16)) * 16 / src_h          # 9:8 to the pixel, as the box is
    return box_crop(src_w, src_h, ((1 - x if mirrored else x) * src_w, (top + chin) / 2 * src_h), tall)


def _seen_in(p: tuple, crop: dict, half: float, wide: float = 1.0, tall: float = 1.0) -> bool:
    """Whether a person's face is in a crop, or as much of it as the frame
    has: the middle `wide` of its width and `tall` of its height."""
    reach, lift = half * (p[3] - p[2]) * wide, (p[3] - p[2]) * (1 - tall) / 2
    return (crop["left"] <= max(p[0] - reach, 0.0) + 0.004 and 1 - crop["right"] >= min(p[0] + reach, 1.0) - 0.004
            and crop["top"] <= max(p[2] + lift, 0.0) + 0.02 and 1 - crop["bottom"] >= min(p[3] - lift, 1.0) - 0.01)


def _nobody_twice(sample: dict, boxes: dict, half: float) -> bool:
    return not any(all(_seen_in(p, boxes[role], half, SEEN_WIDE, SEEN_TALL) for role in ("picture", "picture2"))
                   for p in sample.values())


def _own_cut(sample: dict, boxes: dict, ids: tuple, half: float) -> bool:
    return any(tid in sample and not _seen_in(sample[tid], boxes[role], half)
               for tid, role in zip(ids, ("picture", "picture2")))


def _fit(stretch: list, ids: tuple, src_w: int, src_h: int) -> dict | None:
    """The two crops (`ids`: the top person, the bottom one) that stand still
    through a stretch, or None when somebody would be seen twice in it or one
    of the two be cut by their own box."""
    where = [[s[tid] for s in stretch if tid in s] for tid in ids]
    if not all(where):
        return None
    half = HEAD_WIDE / 2 * src_h / src_w
    boxes = {"picture": _crop(where[0], where[1], src_w, src_h), "picture2": _crop(where[1], where[0], src_w, src_h)}
    if not all(_nobody_twice(s, boxes, half) for s in stretch):
        return None
    cut = sum(_own_cut(s, boxes, ids, half) for s in stretch)
    return boxes if cut <= CUT_SHARE * len(stretch) else None


def _run(seen: list, i: int, end: int, ids: tuple, look: int, gone: int, src: tuple) -> tuple[int, dict] | None:
    """How far two boxes that stand still can show the pair from sample i on:
    (one past the last sample, the boxes)."""
    half = HEAD_WIDE / 2 * src[1] / src[0]
    j = min(end, i + look)
    boxes = _fit(seen[i:j], ids, *src)
    if boxes is None:
        return None
    last = max(n for n in range(i, j) if all(tid in seen[n] for tid in ids))
    while j < end:
        s = seen[j]
        if not _nobody_twice(s, boxes, half) or _own_cut(s, boxes, ids, half):
            again = _fit(seen[i:j + 1], ids, *src)
            if again is None:
                break
            boxes = again
        if all(tid in s for tid in ids):
            last = j
        elif j - last >= gone:
            j = last + 1
            break
        j += 1
    return j, _fit(seen[i:j], ids, *src) or boxes


def pairs(samples: list, frames: int, fps: float) -> list[dict]:
    """The stretches of the clip that show two people, in order and never
    overlapping: [{"start", "end" (frames, end not included), "ids" (the top
    person's track, the bottom one's), "boxes": {"picture", "picture2"} (the
    top and the bottom crop)}]."""
    if len(samples) < 2:
        return []
    src = samples[0]["size"]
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
        if shot_b - shot_a < MIN_SHOT * fps:
            continue
        shortest = min(SHORTEST * fps, 0.75 * (shot_b - shot_a))

        def at(n: int, first=first, end=end, shot_a=shot_a, shot_b=shot_b) -> int:
            return shot_a if n <= first else shot_b if n >= end else int(samples[n]["frame"])
        shot: list[dict] = []
        kept: dict = {}                                 # track id -> its place in this shot, 0 on top
        i = first
        while i < end:
            pair = _pair_at(seen, i, end, look, frozenset(kept))
            ran = None
            if pair is not None:
                window = seen[i:min(end, i + look)]
                ids = tuple(sorted(pair, key=lambda tid: _median([s[tid][0] for s in window if tid in s])))
                if (kept.get(ids[0]), kept.get(ids[1])) == (1, 0):
                    ids = ids[::-1]                     # the same two people stay in their boxes
                ran = _run(seen, i, end, ids, look, gone, src)
            if ran is None or at(ran[0]) - at(i) < shortest:
                i += 1
                continue
            kept = {ids[0]: 0, ids[1]: 1}
            shot.append({"from": i, "to": ran[0], "ids": ids, "boxes": ran[1]})
            i = ran[0]
        out += [{"start": at(s["from"]), "end": at(s["to"]), "ids": s["ids"], "boxes": s["boxes"]}
                for s in _settled(shot, seen, first, end, at, SHORT_GAP * fps, shortest, src)]
    return out


def _settled(shot: list, seen: list, first: int, end: int, at, gap: float, shortest: float, src: tuple) -> list:
    """A camera shot's stretches without Auto coming in for a moment before,
    between or after them: the stretch beside so short a gap takes it in when
    its boxes hold there too, else gives way until Auto has long enough."""
    half = HEAD_WIDE / 2 * src[1] / src[0]

    def holds(stretch: dict, a: int, b: int) -> bool:
        part = seen[a:b]
        return (all(_nobody_twice(s, stretch["boxes"], half) for s in part)
                and sum(_own_cut(s, stretch["boxes"], stretch["ids"], half) for s in part) <= CUT_SHARE * len(part))
    out: list[dict] = []
    for stretch in shot:
        before = out[-1]["to"] if out else first
        if before < stretch["from"] and at(stretch["from"]) - at(before) < gap:
            if holds(stretch, before, stretch["from"]):
                stretch["from"] = before
            elif out and holds(out[-1], before, stretch["from"]):
                out[-1]["to"] = stretch["from"]
            else:
                while stretch["from"] < stretch["to"] and at(stretch["from"]) - at(before) < gap:
                    stretch["from"] += 1
        if at(stretch["to"]) - at(stretch["from"]) >= shortest:
            out.append(stretch)
    if out and out[-1]["to"] < end and at(end) - at(out[-1]["to"]) < gap:
        if holds(out[-1], out[-1]["to"], end):
            out[-1]["to"] = end
        else:
            while out[-1]["to"] > out[-1]["from"] and at(end) - at(out[-1]["to"]) < gap:
                out[-1]["to"] -= 1
            if at(out[-1]["to"]) - at(out[-1]["from"]) < shortest:
                out.pop()
    return out


def _captions_y(samples: list, stretches: list, src_w: int, src_h: int) -> float:
    """The caption line's place, as a share of the Short's height: around the
    line between the boxes, where it covers the fewest faces through the
    shots that show both, and as far from the chin above and the head below
    as it can be."""
    half = HEAD_WIDE / 2 * src_h / src_w
    faces: list[list] = []                              # per sample, each face's top and chin on the Short
    for stretch in stretches:
        for sample in samples:
            if not stretch["start"] <= sample["frame"] < stretch["end"]:
                continue
            here = []
            for n, role in enumerate(("picture", "picture2")):
                crop = stretch["boxes"][role]
                tall = 1 - crop["top"] - crop["bottom"]
                here += [tuple((n + min(max((y - crop["top"]) / tall, 0.0), 1.0)) / 2 for y in p[2:4]) for p in _people(sample).values()
                         if crop["left"] < p[0] + half * (p[3] - p[2]) and p[0] - half * (p[3] - p[2]) < 1 - crop["right"]]
            faces.append(here)

    def covered(y: float) -> tuple:
        clear = [min((max(top - y, y - chin) for top, chin in here), default=1.0) for here in faces]
        return sum(c < CAPTION_HALF for c in clear), -min(_spread(clear)[0], 0.1) if clear else 0.0, abs(y - 0.5)
    return min((n / 200 for n in range(84, 117)), key=covered)


def usual_spans(record: dict | None) -> list[tuple[float, float]]:
    """Where in the clip (seconds) captions go to their usual place: the shots
    framed as Auto, where the line between the two boxes would be someone's
    face. Each edge is half a frame early, so a caption changes place with
    the picture."""
    if not (record or {}).get("shots"):
        return []
    fps = float(record["fps"])
    return [(max(0.0, a - 0.5) / fps, (b - 0.5) / fps) for (a, b), box in zip(record["shots"], record["boxes"]) if box is None]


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
    or None: as Auto), "captions_y", "auto" ({"keys", "shots"}: the whole clip
    as Auto shows it, for the editor's Auto)} and "region" for that layout.
    None when no shot shows two people."""
    auto = _auto(tracking, src_w, src_h)
    if auto["crop_w"] >= src_w and "region" not in auto:
        return None                     # a tall picture: Auto shows all of its width, so both people already
    found = pairs(samples, frames, fps)
    if not found:
        return None
    shots, boxes, keys, at = [], [], [], 0
    for stretch in [*found, {"start": frames, "end": frames, "boxes": None}]:
        if stretch["start"] > at:
            parts, more = _solo(auto, at, stretch["start"], fps, src_w)
            shots += parts
            boxes += [None] * len(parts)
            keys += more
        if stretch["boxes"] is not None:
            shots.append([stretch["start"], stretch["end"]])
            boxes.append(stretch["boxes"])
        at = stretch["end"]
    auto_shots, auto_keys = _solo(auto, 0, frames, fps, src_w)
    return {"v": VERSION, "auto": {"keys": auto_keys, "shots": auto_shots}, "layout": auto["layout"], "src": [src_w, src_h], "crop_w": auto["crop_w"], "fps": fps,
            "frames": frames, "keys": keys, "shots": shots, "boxes": boxes, "captions_y": _captions_y(samples, found, src_w, src_h),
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
