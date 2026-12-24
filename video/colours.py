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
  its scale filter and MARKED after it, or FROM_RGB, which is both.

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
EIGHT_BIT = {"yuv420p", "yuvj420p", "yuv422p", "yuvj422p", "yuv444p", "yuvj444p", "nv12"}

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


def matrix(path) -> str:
    """How this video's numbers become colours in a player: "bt709" or
    "bt601", or what the file says when that is something else ("bt2020nc")."""
    looked = said(path)
    space = looked.get("color_space") or "unknown"
    if space in ("smpte170m", "bt470bg"):
        return "bt601"
    if space not in ("unknown", "unspecified", "reserved"):
        return space
    return "bt709" if int(looked.get("height") or HD_LINES) >= HD_LINES else "bt601"


def mark(path) -> str:
    """The filter that writes on this video what players take it for, or ""
    when it says so itself, or when nothing is known to be right for it (more
    than 8 bits a colour: HDR most of the time). The picture stays as it is."""
    looked = said(path)
    if (looked.get("color_space") or "unknown") not in ("unknown", "unspecified") or looked.get("pix_fmt") not in EIGHT_BIT:
        return ""
    if matrix(path) == "bt709":
        name = {"color_primaries": "bt709", "color_trc": "bt709", "colorspace": "bt709"}
    else:
        name = {"color_primaries": "smpte170m", "color_trc": "smpte170m", "colorspace": "smpte170m"}
    return "setparams=" + ":".join(f"{k}={v}" for k, v in name.items())


def marked(path, *filters: str) -> str:
    """A filter chain for this video: its mark, when it needs one, then `filters`. Empty ones are left out."""
    return ",".join(f for f in (mark(path), *filters) if f)


def still(path, *filters: str) -> str:
    """The filter chain that takes a JPEG from this video in the colours a player shows."""
    return marked(path, *filters, _JPEG)


def said(path) -> dict:
    """What the file says about its picture: pix_fmt, height, color_space,
    color_range. {} for one that can't be read, and for a link or None."""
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
            [ffprobe(), "-v", "error", "-select_streams", "v:0",
             "-show_entries", "stream=pix_fmt,height,color_space,color_range", "-of", "json", path],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60, **flags)
        return (json.loads(done.stdout or "{}").get("streams") or [{}])[0]
    except (OSError, ValueError, subprocess.SubprocessError):
        return {}
