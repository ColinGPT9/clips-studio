"""Pages of small pictures from a recording, each with its time above it.

    py -3.11 contact_sheet.py VIDEO [--every 15] [--from SECONDS] [--to SECONDS]
                              [--region "0,0,1,0.12"] [--wide 316] [--out work/all]

It writes OUT-01.jpg, OUT-02.jpg and so on, about 1600 pixels wide and at most 1200 high. --region keeps one
part of the picture: left, top, width and height, from 0 to 1, as the SDK's `frame` takes it. --wide is
how wide each small picture gets. Python's standard library and FFmpeg, nothing else.
"""

from __future__ import annotations

import argparse
import json
import math
import shutil
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

PAGE_WIDE, PAGE_HIGH = 1600, 1200
GAP, BAR, DOT = 4, 20, 3  # pixels between pictures, height of the line with the time, size of a digit's dot
DIGITS = {"0": "75557", "1": "26227", "2": "71747", "3": "71717", "4": "55711", "5": "74717", "6": "74757",
          "7": "71111", "8": "75757", "9": "75717", ":": "02020", ".": "00002"}  # five rows of three dots, as bits


def clock(t: float) -> str:
    """13:51, 1:02:03, or 13:51.5 between two whole seconds."""
    tenths = round(t * 10)
    seconds, tenth = divmod(tenths, 10)
    minutes, second = divmod(seconds, 60)
    hours, minute = divmod(minutes, 60)
    text = f"{hours}:{minute:02d}:{second:02d}" if hours else f"{minute}:{second:02d}"
    return f"{text}.{tenth}" if tenth else text


def label(text: str, wide: int) -> bytes:
    """`text` in yellow on black, `wide` pixels wide and BAR high."""
    out = bytearray(wide * BAR * 3)
    for n, sign in enumerate(text):
        for y in range(5 * DOT):
            for x in range(3 * DOT):
                across = 2 + n * 4 * DOT + x
                if across < wide and int(DIGITS[sign][y // DOT]) & 4 >> x // DOT:
                    at = ((y + 2) * wide + across) * 3
                    out[at:at + 3] = b"\xff\xff\x00"
    return bytes(out)


def region(text: str) -> tuple[float, ...]:
    try:
        x, y, w, h = values = tuple(float(v) for v in text.replace(",", " ").split())
    except ValueError:
        raise argparse.ArgumentTypeError("a region is four numbers: left, top, width, height") from None
    if min(values) < 0 or min(w, h) <= 0 or x + w > 1.0001 or y + h > 1.0001:
        raise argparse.ArgumentTypeError("a region's numbers go from 0 to 1 and stay inside the picture")
    return values


def probe(video: Path) -> tuple[int, int, float]:
    """The picture's width and height, turned as it is shown, and the video's length."""
    done = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-of", "json", "-show_entries",
                           "format=duration:stream=width,height:stream_side_data=rotation", str(video)],
                          capture_output=True, text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL)
    try:
        data = json.loads(done.stdout)
        stream = data["streams"][0]
        wide, high, length = stream["width"], stream["height"], float(data["format"]["duration"])
    except (ValueError, KeyError, IndexError):
        sys.exit(f"FFprobe can't read {video}: {done.stderr.strip() or 'no picture or no length in it'}")
    turn = next((side["rotation"] for side in stream.get("side_data_list", []) if "rotation" in side), 0)
    return (high, wide, length) if round(float(turn)) % 180 else (wide, high, length)


def picture(video: Path, t: float, crop: str, wide: int, high: int) -> bytes:
    """The picture at `t` seconds as RGB, or grey when there is none (right at the end of a video)."""
    done = subprocess.run(["ffmpeg", "-v", "error", "-nostdin", "-ss", f"{t:.3f}", "-i", str(video), "-frames:v", "1",
                           "-an", "-vf", f"{crop}scale={wide}:{high}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                          capture_output=True)
    return done.stdout if len(done.stdout) == wide * high * 3 else b"\x60" * (wide * high * 3)


def page(pictures: list[tuple[float, bytes]], columns: int, wide: int, high: int) -> tuple[int, int, bytes]:
    """The pictures side by side in rows, each under its time: (width, height, RGB)."""
    full = columns * (wide + GAP)
    out = bytearray()
    for n in range(0, len(pictures), columns):
        row = [label(clock(t), wide) + rgb for t, rgb in pictures[n:n + columns]]
        for y in range(BAR + high):
            line = b"".join(cell[y * wide * 3:(y + 1) * wide * 3] + bytes(GAP * 3) for cell in row)
            out += line.ljust(full * 3, b"\0")
    return full, len(out) // (full * 3), bytes(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pages of small pictures from a recording, each with its time.")
    parser.add_argument("video", type=Path)
    parser.add_argument("--every", type=float, default=15, help="seconds between two pictures (15)")
    parser.add_argument("--from", dest="start", type=float, default=0, help="first second (0)")
    parser.add_argument("--to", dest="end", type=float, help="last second (the end of the video)")
    parser.add_argument("--region", type=region, default=(0, 0, 1, 1), help='"left,top,width,height", from 0 to 1')
    parser.add_argument("--wide", type=int, default=316, help="how wide each picture gets, in pixels (316)")
    parser.add_argument("--out", type=Path, default=Path("sheet"), help="the pages' name without -01.jpg (sheet)")
    args = parser.parse_args(argv)
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        sys.exit("FFmpeg and FFprobe have to be on PATH")
    if not args.video.is_file():
        sys.exit(f"there is no file {args.video}")
    if args.every <= 0 or args.start < 0 or not 40 <= args.wide <= PAGE_WIDE - GAP:
        sys.exit(f"--every has to be over 0, --from not under 0, and --wide from 40 to {PAGE_WIDE - GAP}")
    folder = args.out.resolve().parent
    if any((parent / "clipskitty.yaml").is_file() for parent in (folder, *folder.parents)):
        sys.exit("--out is inside a plugin's folder, and Clips Kitty copies everything there: choose another folder")

    video_wide, video_high, length = probe(args.video)
    end = length if args.end is None else min(args.end, length)
    x, y, w, h = args.region
    crop = f"crop={max(2, round(video_wide * w))}:{max(2, round(video_high * h))}:{round(video_wide * x)}:{round(video_high * y)}:exact=1,"
    wide, high = args.wide, max(2, round(args.wide * video_high * h / (video_wide * w)))
    times = [args.start + n * args.every for n in range(math.floor((end - args.start) / args.every + 1e-6) + 1)]
    times = [t for t in times if t < length]
    if not times:
        sys.exit(f"nothing to show: the video is {clock(length)} long")
    columns = PAGE_WIDE // (wide + GAP)
    each = columns * max(1, PAGE_HIGH // (BAR + high))
    folder.mkdir(parents=True, exist_ok=True)
    for n in range(0, len(times), each):
        some = times[n:n + each]
        with ThreadPoolExecutor(3) as pool:
            pictures = list(pool.map(lambda t: picture(args.video, t, crop, wide, high), some))
        full, tall, rgb = page(list(zip(some, pictures)), min(columns, len(some)), wide, high)
        name = folder / f"{args.out.name}-{n // each + 1:02d}.jpg"
        done = subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{full}x{tall}",
                               "-i", "-", "-frames:v", "1", "-q:v", "3", str(name)], input=rgb, capture_output=True)
        if done.returncode:
            sys.exit(f"FFmpeg can't write {name}: {done.stderr.decode('utf-8', 'replace').strip()}")
        print(f"{name}: {clock(some[0])} to {clock(some[-1])}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
