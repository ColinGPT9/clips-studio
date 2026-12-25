"""A video's colours, the same in the clip as in the stream it came from.

A video file holds brightness and colour numbers, not red, green and blue, and
there are two recipes for turning one into the other: BT.709 for HD and BT.601
for small pictures. A file can say which one it uses. When it doesn't, players,
browsers and YouTube go by its size: BT.709 from 720 lines up.

FFmpeg doesn't. Asked to turn red, green and blue pictures into video it uses
BT.601 whatever the size and doesn't say so, and it draws captions that way
too. So clips came out with reds and skin a little too orange, and a green
caption word too dark.

Two rules keep them right, and every step that writes a video follows them:

- A video that doesn't say what it uses is marked first with what players take
  it for (`mark`). That changes the label, never the picture.
- A step that turns pictures into video says which recipe it uses: TO_VIDEO in
  its scale filter and MARKED after it, or FROM_RGB, which is both. A step that
  works on a video's own pictures goes back to that video's recipe: `back`, and
  `kept` for a look.

Captions need one line more, in their own file: ASS_COLOURS. And a picture taken
from a video is written with `still`: a JPEG is always read as BT.601, whatever
the video was.
"""

import json
import os
import subprocess
from functools import lru_cache
from pathlib import Path

HD_LINES = 720          # from this height players take an unmarked video for BT.709
HDR_LIGHT = {"smpte2084", "arib-std-b67"}     # PQ and HLG

# Options for the scale filter that turns RGB pictures into video.
TO_VIDEO = "out_color_matrix=bt709:out_range=tv"
# The label. A scale filter sets only a part of it.
MARKED = "setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709"
# RGB pictures, or video, as the pictures of an HD clip. Pictures that are that already go through untouched.
FROM_RGB = f"scale={TO_VIDEO},format=yuv420p,{MARKED}"
# The line of an ASS file's [Script Info] that makes FFmpeg draw its colours in the video's own recipe.
# Without it they are drawn in BT.601, over any video.
ASS_COLOURS = "YCbCr Matrix: None"
# A picture for a JPEG, which every program reads as BT.601 in the full range.
_JPEG = "scale=out_color_matrix=bt601:out_range=pc,format=yuvj420p"
# The names ffprobe and FFmpeg's setparams filter both use. Another one would stop the command.
_NAMES = {"color_primaries": {"bt709", "smpte170m", "bt2020"},
          "color_trc": {"bt709", "smpte170m", "bt2020-10", "bt2020-12"} | HDR_LIGHT,
          "colorspace": {"bt709", "smpte170m", "bt470bg", "fcc", "smpte240m", "bt2020nc"}}


def matrix(path) -> str:
    """How this video's numbers become colours in a player: "bt709" or
    "bt601", or what the file says when that is something else ("bt2020nc").
    One that names what FFmpeg's scale filter can't write (ICtCp, YCgCo, RGB on
    a video that isn't) goes the way of one that says nothing."""
    looked = said(path)
    space = looked.get("pictures") or looked.get("color_space") or "unknown"       # FFmpeg goes by the pictures
    if space in ("smpte170m", "bt470bg"):
        return "bt601"
    if space in ("bt709", "bt2020nc", "fcc", "smpte240m"):
        return space
    if space == "bt2020c" or looked.get("color_transfer") in HDR_LIGHT or looked.get("color_primaries") == "bt2020":
        return "bt2020nc"
    return "bt709" if int(looked.get("height") or HD_LINES) >= HD_LINES else "bt601"


def mark(path) -> str:
    """The filter that writes on this video what players take it for, or ""
    when it says so itself or holds red, green and blue. One that says it is
    HDR and only leaves out the recipe keeps its HDR. The picture stays as it is.

    Some files name the recipe in their index only, where players find it, and
    the pictures FFmpeg gets out of them say nothing. The file's own words are
    written on those, and when no first picture could be read: a cut without
    encoding can begin with ones that are only there for the next.

    Its own format is named too. With a look on red, green and blue right after
    the label, FFmpeg turned the pictures into those before it, by BT.601."""
    looked = said(path)
    if not str(looked.get("pix_fmt") or "").startswith(("yuv", "nv", "p0")):
        return ""
    if (looked.get("color_space") or "unknown") not in ("unknown", "unspecified"):
        own = {"color_primaries": looked.get("color_primaries"), "color_trc": looked.get("color_transfer"),
               "colorspace": looked["color_space"]}
        name = {k: v for k, v in own.items() if v in _NAMES[k]}
        if looked.get("pictures") or "colorspace" not in name:
            return ""
    elif matrix(path) == "bt2020nc":
        name = {"colorspace": "bt2020nc"}
    elif matrix(path) == "bt709":
        name = {"color_primaries": "bt709", "color_trc": "bt709", "colorspace": "bt709"}
    else:
        name = {"color_primaries": "smpte170m", "color_trc": "smpte170m", "colorspace": "smpte170m"}
    return f"format={looked['pix_fmt']},setparams=" + ":".join(f"{k}={v}" for k, v in name.items())


def marked(path, *filters: str) -> str:
    """A filter chain for this video: its mark, when it needs one, then `filters`. Empty ones are left out."""
    return ",".join(f for f in (mark(path), *filters) if f)


def back(path) -> str:
    """The step that makes this video's pictures video again, after a filter
    that works on red, green and blue: FROM_RGB. An HDR video goes back to its
    own recipe and keeps its label, since its light isn't changed: called
    BT.709, its pictures were shown pale and washed out."""
    if matrix(path) != "bt2020nc":
        return FROM_RGB
    looked = said(path)
    label = {"range": "tv", "color_primaries": looked.get("color_primaries"), "color_trc": looked.get("color_transfer"),
             "colorspace": "bt2020nc"}
    label = ":".join(f"{k}={v}" for k, v in label.items() if v and v not in ("unknown", "unspecified", "reserved"))
    return f"scale=out_color_matrix=bt2020nc:out_range=tv,format=yuv420p,setparams={label}"


def kept(path, look: str) -> str:
    """A look (video/filters.py combined_chain) for a step that lays it on this
    video's own pictures. Without this it is one for pictures that are BT.709
    already, as in a crop that follows somebody.

    A video with more than 8 bits is brought to 8 first, as the clip is in the
    end: with more, FFmpeg's colorlevels made whole pictures white (Golden Hour,
    Dreamy) or black (Fade)."""
    if FROM_RGB not in look:
        return look
    deep = str(said(path).get("pix_fmt") or "").endswith(("le", "be"))
    return ("format=yuv420p," if deep else "") + look.replace(FROM_RGB, back(path))


def still(path, *filters: str) -> str:
    """The filter chain that takes a JPEG from this video in the colours a player shows."""
    return marked(path, *filters, _JPEG)


def said(path) -> dict:
    """What the file says about its picture: pix_fmt, height, color_space,
    color_range, color_transfer, color_primaries. And `pictures`, the color_space its first picture says
    itself ("" for nothing; left out when none could be read). {} for one that can't be read, and for a
    link or None."""
    try:
        path = Path(path)
        s = os.stat(path)
    except (OSError, TypeError, ValueError):
        return {}
    return _probe(str(path.resolve()), s.st_size, s.st_mtime_ns)


@lru_cache(maxsize=64)
def _probe(path: str, _size: int, _changed: int) -> dict:
    from core.binaries import ffprobe

    flags = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {}
    try:
        done = subprocess.run(
            [ffprobe(), "-v", "error", "-select_streams", "v:0", "-read_intervals", "%+#1",
             "-show_entries", "stream=pix_fmt,height,color_space,color_range,color_transfer,color_primaries:frame=color_space",
             "-of", "json", path],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, **flags)
        found = json.loads(done.stdout or "{}")
        first = {"pictures": found["frames"][0].get("color_space") or ""} if found.get("frames") else {}
        return {**(found.get("streams") or [{}])[0], **first}
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}
