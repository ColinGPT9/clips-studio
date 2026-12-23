"""The word "Ad" on the first seconds of a clip made for a paid campaign.

One more event in the clip's caption file, like the hook title and a text
watermark (video_editor/overlay.py, watermark.py), so it costs no extra pass.
It stands at the left edge, in the first place that is clear of the hook, the
captions and the webcam. A gaming layout decides where the webcam goes while
it renders, after this file is written: it calls `keep_clear` then.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path

TEXT = "Ad"
SECONDS = 5.0
# On a frame 1920 high; every other frame has the same shares.
LEFT = 48
HEIGHT = 60
WIDTH = 84
HOOK = (180, 520)
PLACES = (560, 1180)
_SIZE, _PAD_X, _PAD_Y = 40, 15, 9
# No place kept anything clear of: tried down the frame, inside what the
# apps leave free of their own buttons and text.
_ANYWHERE = range(240, 1500, 20)

_EVENT = re.compile(r"^Dialogue: 2,[^\n]*,Ad,,0,0,0,,\{\\an7\\pos\((\d+),(\d+)\)\}[^\n]*$", re.M)
_BUSY = re.compile(r"^Comment: 0,[^\n]*,Ad,,0,0,0,,busy ([\d -]*)$", re.M)


def busy_rows(caption_style: dict | None, canvas: tuple[int, int], *, language: str = "en") -> list[tuple[int, int]]:
    """The rows (of 1920) the hook and the captions may use. The captions'
    also while they are off: a translated copy burns its own there later."""
    from video.caption_presets import resolve

    look, share = resolve(caption_style, canvas, language), 1920 / canvas[1]
    middle, half = look["y"] * share, max(80, 1.25 * look["em"] * share)     # two lines of them
    return [HOOK, (round(middle - half), round(middle + half))]


def place(busy: Iterable[tuple[int, int]], panels: Iterable[tuple] = (), canvas: tuple[int, int] = (1080, 1920)) -> int:
    """The top of the label, on a frame 1920 high. `panels` are the webcams'
    places on the frame, (x, y, width, height) in its own pixels."""
    share = 1920 / canvas[1]
    rows = list(busy)
    # A small webcam at the right edge is not in the way.
    cams = [(y * share, (y + h) * share) for x, y, w, h in panels if x * share < LEFT + WIDTH + 12 and (x + w) * share > LEFT]
    clear = [round(foot + 24) for _top, foot in cams]
    for top in (PLACES[0], *clear, PLACES[1], *_ANYWHERE):
        if 0 <= top <= 1920 - HEIGHT - 60 and all(top + HEIGHT <= a or top >= b for a, b in (*rows, *cams)):
            return top
    return PLACES[1]


def _event(top: int, canvas: tuple[int, int]) -> str:
    s = canvas[1] / 1920
    return (f"Dialogue: 2,0:00:00.00,0:00:{SECONDS:05.2f},Ad,,0,0,0,,"
            f"{{\\an7\\pos({round((LEFT + _PAD_X) * s)},{round((top + _PAD_Y) * s)})}}{TEXT}")


def ensure_ad(ass_path: Path | None, target: Path, canvas: tuple[int, int], busy: Iterable[tuple[int, int]]) -> Path:
    """Put the label into the clip's caption file, or into one of its own at
    `target`. Returns the file to burn."""
    from video_editor.watermark import _minimal_ass

    s, busy = canvas[1] / 1920, [(int(a), int(b)) for a, b in busy]
    style = (f"Style: Ad,Arial,{round(_SIZE * s)},&H00FFFFFF,&H00FFFFFF,&H38000000,&H38000000,-1,0,0,0,100,100,0,0,3,"
             f"{max(4, round(11 * s))},0,7,0,0,0,1")
    events = (f"Comment: 0,0:00:00.00,0:00:{SECONDS:05.2f},Ad,,0,0,0,,busy {' '.join(f'{a}-{b}' for a, b in busy)}\n"
              + _event(place(busy, canvas=canvas), canvas))
    if ass_path is not None and ass_path.exists():
        content = ass_path.read_text(encoding="utf-8").replace("\n[Events]", f"\n{style}\n\n[Events]", 1)
        ass_path.write_text(content.rstrip("\n") + "\n" + events + "\n", encoding="utf-8")
        return ass_path
    target.write_text(_minimal_ass(style, events, canvas), encoding="utf-8")
    return target


def keep_clear(ass_path: Path, panels: Iterable[tuple], canvas: tuple[int, int] = (1080, 1920)) -> None:
    """Move the label out of the way of the webcams, once their places are known."""
    content = ass_path.read_text(encoding="utf-8")
    busy = _BUSY.search(content)
    if busy is None:
        return
    rows = [tuple(map(int, pair.split("-"))) for pair in busy.group(1).split()]
    event = _event(place(rows, panels, canvas), canvas)
    ass_path.write_text(_EVENT.sub(lambda _: event, content), encoding="utf-8")


def placed(ass_path: Path, canvas: tuple[int, int]) -> int:
    """Where the label stands in a caption file: its top, of 1920."""
    found = _EVENT.search(ass_path.read_text(encoding="utf-8"))
    return round(int(found.group(2)) * 1920 / canvas[1]) - _PAD_Y if found else PLACES[0]
