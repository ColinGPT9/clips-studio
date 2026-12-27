"""Captions that no piece of the video holds, kept in step with a cut or a
speed change AI Chat makes (kitty_editor/chat_tools.py).

The editor keeps a caption with the piece it is heard in. One that lies across
the join of two pieces is heard in none (doc.hear): it stays where it was put,
and may take the place of a caption the editor moves, which is then lost.

So a removal or a speed change of a project that has such captions goes to the
editor as one batch of its own commands: the change itself, and every caption
of the tab at the time its words have afterwards. A project without them gets
the plain command.

Standard library only when imported (kitty_editor/__init__.py).
"""

from __future__ import annotations

from kitty_editor import doc as docs

SECOND = docs.ticks(1)
NEAR = SECOND // 2000   # two times this close are one
ROOM = 4                # ticks, nobody can see them


def exact(clips: list[dict], raw: dict) -> list[dict]:
    """The clips of a tab with "t0" and "t1", their start and end in the
    editor's own ticks: the seconds of the view are rounded, and a caption that
    overlaps the next by a tick is put on another lane."""
    items = raw.get("items") or {}
    return [{**c, "t0": items[c["id"]]["start"], "t1": items[c["id"]]["start"] + items[c["id"]]["len"]}
            for c in clips if c["id"] in items]


def _captions(clips: list[dict]) -> list[dict]:
    return [c for c in clips if c["kind"] == "text" and (c.get(docs.HEARD) or c.get("kittyLookLink"))]


def _column(clips: list[dict], ids: list[str]) -> list[str]:
    """`ids` and the pieces linked to them: inside a batch the editor follows
    no link."""
    links = {c.get("kittyTimeLink") for c in clips if c["id"] in ids} - {None}
    return [*ids, *(c["id"] for c in clips if c.get("kittyTimeLink") in links and c["id"] not in ids)]


def _trim(clip: dict, edge: str, by: int) -> dict:
    return {"op": "trimClip", "clipId": clip["id"], "edge": edge, "delta": by / SECOND}


def _move(clip: dict, to: int) -> dict:
    return {"clipId": clip["id"], "start": to / SECOND}


def _batch(commands: list[dict]) -> dict:
    return {"op": "batch", "commands": commands}


def removed(command: dict, clips: list[dict]) -> dict:
    """`command` (removeClips of the video's pieces, neighbours in time,
    closing up) with the captions beside it. `clips`: the tab's, exact()."""
    gone_ids = command["clipIds"]
    pieces = [c for c in clips if c["id"] in gone_ids]
    a, b = min(c["t0"] for c in pieces), max(c["t1"] for c in pieces)
    captions = [c for c in _captions(clips) if c["t1"] > a + NEAR]
    if all(c.get(docs.HEARD) for c in captions):
        return command
    column = _column(clips, gone_ids)
    trims, gone, moves = [], [], []
    for c in captions:
        start, end, heard = c["t0"], c["t1"], c.get(docs.HEARD)
        if start >= b - NEAR:
            moves.append(_move(c, start - (b - a)))
            continue
        # As the editor does with a caption it holds: it goes with its piece,
        # and one at an edge keeps its part outside.
        if heard:
            keeps = "" if heard["clip"] in column else "head" if start < a - NEAR else "tail"
        elif start < a - NEAR and end > b + NEAR:
            trims.append(_trim(c, "end", a - b))        # a short cut inside one caption
            continue
        else:
            keeps = "head" if start + end < 2 * a else "tail" if start + end > 2 * b else ""
        if keeps == "head":
            trims.append(_trim(c, "end", a - end))
        elif keeps == "tail" and end > b + NEAR:
            trims.append(_trim(c, "start", b - start))
            moves.append(_move(c, a))
        else:
            gone.append(c["id"])
    return _batch([*trims, *([{"op": "removeClips", "clipIds": gone, "ripple": False}] if gone else []),
                   {**command, "clipIds": column}, *([{"op": "moveClips", "moves": moves}] if moves else [])])


def bent(clips: list[dict], piece: dict) -> bool:
    """Whether a caption nothing holds lies on `piece` while that plays at a
    changing speed: where its words go then isn't known."""
    end = piece["start"] + piece["duration"]
    return bool(piece.get("speedCurve")) and any(
        not c.get(docs.HEARD) and c["start"] < end - 0.001 and c["start"] + c["duration"] > piece["start"] + 0.001
        for c in _captions(clips))


def sped(command: dict, clips: list[dict], linkage: bool) -> dict:
    """`command` (setClipSpeed of one of the video's pieces, closing up) with
    the captions beside it. `clips`: the tab's, exact(); `linkage`: the later
    pieces of every lane follow a change of this one's.

    The editor puts a caption its piece holds where it works out the time of the
    words itself, up to a tick beside ours, and of two captions that overlap by
    a tick it keeps one. So a caption nothing holds gets a little room on both
    sides."""
    piece = next(c for c in clips if c["id"] == command["clipId"])
    p0, p1 = piece["t0"], piece["t1"]
    captions = [c for c in _captions(clips) if c["t1"] > p0 + NEAR]
    if all(c.get(docs.HEARD) for c in captions):
        return command
    factor = (piece.get("speed") or 1.0) / float(command["speed"])

    def then(at: int) -> int:
        return at if at <= p0 else at + round((p1 - p0) * (factor - 1)) if at >= p1 else p0 + round((at - p0) * factor)

    room, trims, moves = [], [], []
    for c in captions:
        start, end, heard = c["t0"], c["t1"], c.get(docs.HEARD)
        if heard and start < p1 - NEAR and not (heard["clip"] == piece["id"] and start >= p0 - NEAR and end <= p1 + NEAR):
            continue            # it reaches over a cut: the editor's own to place
        by = then(end) - then(start) - (end - start)
        if by:
            trims.append(_trim(c, "end", by))
        if not heard:
            room.append(_trim(c, "end", -2 * ROOM))      # before it moves: it has to fit where it goes
        moves.append(_move(c, then(start) + (0 if heard else ROOM)))
    # In a batch a lane that follows the main one would move by its own piece too.
    others = [{**command, "clipId": i, "ripple": not linkage} for i in _column(clips, [piece["id"]])[1:]]
    placed = [{"op": "moveClips", "moves": moves}] if moves else []
    if factor > 1:
        return _batch([*room, command, *others, *placed, *trims])
    return _batch([*room, *trims, *others, command, *placed])
