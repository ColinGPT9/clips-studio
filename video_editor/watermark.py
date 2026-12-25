"""Watermark & branding: burn a logo and/or text into a rendered clip.

Two mechanisms, matching how the rest of the app burns overlays:
  * TEXT  -> an ASS event (like captions and the hook title). It folds into
    the clip's existing subtitle burn at zero extra cost, scales to the
    canvas, and supports outline/shadow via libass. Works on every render
    path that burns an ASS file.
  * IMAGE -> a logo overlaid via FFmpeg (transparent PNG, aspect preserved,
    never stretched). Runs as one extra pass ONLY when an image is set;
    text-only branding costs nothing.

Config schema (stored in a branding profile or a clip's render_opts.watermark):
  {
    "type": "image" | "text" | "both",
    "text": "@YourChannel", "font": "Montserrat", "font_size": 42,
    "color": "#FFFFFF", "opacity": 0.85,
    "position": "bottom_right",   # + top_left/top_right/bottom_left/center
    "padding": 0.04,              # fraction of the SHORTER edge
    "scale": 0.18,               # image width as a fraction of the frame width
    "rotation": 0, "shadow": true,
    "image_asset": "<hash>.png"  # filename under the branding assets dir
  }

"font" is one of the editor's own families (GET /fonts, video/fonts.py), new
profiles get Montserrat (the editor's Bold caption font); a profile saved
with a Windows font keeps it, and one with no font burns in Arial.

Positions are computed against the OUTPUT frame (1080x1920 or 1920x1080), so
one config scales correctly for both vertical Shorts and horizontal video.
"""

import math
import subprocess
from pathlib import Path

from core.binaries import ffmpeg
from core.paths import discard, safe_name
from video import fonts
from video.colours import ASS_COLOURS, matrix
from video.encoding import final_movflags, video_encoder_args

# ASS numpad alignment per named position (7 8 9 / 4 5 6 / 1 2 3).
_ALIGN = {
    "top_left": 7, "top_right": 9,
    "bottom_left": 1, "bottom_right": 3,
    "center": 5,
}
# overlay x:y expressions per position, `P` = padding px, W/H = frame, w/h = logo.
_OVERLAY_XY = {
    "top_left": ("{p}", "{p}"),
    "top_right": ("W-w-{p}", "{p}"),
    "bottom_left": ("{p}", "H-h-{p}"),
    "bottom_right": ("W-w-{p}", "H-h-{p}"),
    "center": ("(W-w)/2", "(H-h)/2"),
}

# "moving" (TikTok-style anti-crop): the watermark stays at one side edge-
# centre, drifting in a small circle, then TELEPORTS to the other side —
# never top/bottom (platform UI covers those).
#
# It used to slide across the frame, which dragged the logo straight through
# the middle of the shot and over the subject's face. Teleporting keeps the
# anti-crop property — the mark occupies both sides over time, so no single
# crop removes it — without ever entering the picture's centre. The little
# orbit is what catches the eye, replacing the movement the slide provided.
MOVE_DWELL = 3.4        # seconds at a side = one full revolution
CIRCLE_FRAC = 0.022     # orbit radius as a fraction of the short frame edge
CIRCLE_STEPS = 16       # segments approximating the circle in ASS (text mode)


def has_text(cfg: dict) -> bool:
    return cfg.get("type") in ("text", "both") and bool(str(cfg.get("text", "")).strip())


def has_image(cfg: dict, asset_dir: Path) -> bool:
    if cfg.get("type") not in ("image", "both"):
        return False
    name = safe_name(str(cfg.get("image_asset") or ""))
    return bool(name) and _asset_in(asset_dir, name) is not None


def _ass_color(hex_rgb: str) -> str:
    h = str(hex_rgb).lstrip("#")
    if len(h) != 6:
        return "&H00FFFFFF"
    r, g, b = h[0:2], h[2:4], h[4:6]
    return f"&H00{b}{g}{r}".upper()


def _text_style(cfg: dict, canvas: tuple[int, int]) -> str:
    """A watermark ASS style, scaled to the canvas height."""
    s = canvas[1] / 1920
    font = str(cfg.get("font", "Arial"))
    # One of the editor's own families (video/fonts.py): burned with its
    # heaviest upright file, by the name libass knows that file by, sized so
    # its em is font_size (as the editor and the preview draw it). The files
    # are staged for the burn by video/fonts.py subtitles_filter, which reads
    # this style's font. A Windows font (Arial, Arial Black, Impact...) or no
    # font at all burns exactly as it always did. If this copy of the app
    # has lost or damaged the family's files, the watermark burns in Arial.
    face = fonts.watermark_face(font)
    if face is not None and not fonts.usable(face["family"]):
        print(f"      The watermark font {font} is missing or damaged in this copy of the app, "
              f"so the watermark uses Arial")
        face, font = None, "Arial"
    scale = float(face.get("ass_scale") or 1.0) if face is not None else 1.0
    bold = -1 if face is not None and fonts.needs_bold(face) else 0
    if face is not None:
        font = face["family"]
    size = max(12, round(int(cfg.get("font_size", 42)) * s * scale))
    color = _ass_color(cfg.get("color", "#FFFFFF"))
    align = _ALIGN.get(cfg.get("position", "bottom_right"), 3)
    # alpha in ASS is inverted (00 opaque, FF transparent) and prefixes colour.
    alpha = max(0, min(255, round((1 - float(cfg.get("opacity", 0.85))) * 255)))
    primary = f"&H{alpha:02X}{color[4:]}"  # splice alpha onto the BBGGRR colour
    outline = 2 if cfg.get("shadow", True) else 1
    shadow = 2 if cfg.get("shadow", True) else 0
    margin = round(float(cfg.get("padding", 0.04)) * min(canvas))
    angle = -float(cfg.get("rotation", 0) or 0)  # ASS angle is counter-clockwise
    return (
        f"Style: Watermark,{font},{size},{primary},{primary},&H00000000,&H7F000000,"
        f"{bold},0,0,0,100,100,0,{angle},1,{outline},{shadow},{align},"
        f"{margin},{margin},{margin},1"
    )


def _minimal_ass(style: str, event: str, canvas: tuple[int, int]) -> str:
    return (
        "[Script Info]\nScriptType: v4.00+\n"
        f"PlayResX: {canvas[0]}\nPlayResY: {canvas[1]}\nWrapStyle: 0\n{ASS_COLOURS}\n\n"
        "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, "
        "SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, "
        "StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, "
        "Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"{style}\n\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, "
        "MarginR, MarginV, Effect, Text\n" + event + "\n"
    )


def _ass_t(seconds: float) -> str:
    h = int(seconds // 3600)
    m = int(seconds % 3600 // 60)
    s = seconds % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def _text_events(text: str, cfg: dict, duration: float, canvas: tuple[int, int]) -> str:
    """One whole-clip event, or hops between the side edge-centres ('moving'),
    or a fixed dragged point ('custom' with x,y as frame fractions)."""
    pos = cfg.get("position")
    if pos == "custom":
        cx = round(max(0.0, min(1.0, float(cfg.get("x", 0.5)))) * canvas[0])
        cy = round(max(0.0, min(1.0, float(cfg.get("y", 0.5)))) * canvas[1])
        return f"Dialogue: 2,0:00:00.00,9:59:59.99,Watermark,,0,0,0,,{{\\an5\\pos({cx},{cy})}}{text}"
    if pos != "moving":
        # Layer 2 so branding sits above captions; 9:59:59 = "whole clip".
        return f"Dialogue: 2,0:00:00.00,9:59:59.99,Watermark,,0,0,0,,{text}"
    # Orbit a small circle at one side edge-centre, then teleport to the
    # other. ASS has no expression language, so the circle is walked as a
    # ring of short \move segments; at CIRCLE_STEPS a revolution the corners
    # are invisible. Teleporting is simply the next event starting at the
    # other side with nothing tweening between the two.
    dur = max(MOVE_DWELL, duration or 60.0)
    cw, ch = canvas
    radius = max(2, round(min(cw, ch) * CIRCLE_FRAC))
    rx, lx, my = round(cw * 0.82), round(cw * 0.18), round(ch * 0.5)
    step = MOVE_DWELL / CIRCLE_STEPS

    def point(cx: int, k: int) -> tuple[int, int]:
        a = 2 * math.pi * (k % CIRCLE_STEPS) / CIRCLE_STEPS
        return round(cx + radius * math.cos(a)), round(my + radius * math.sin(a))

    events, t, side = [], 0.0, 0
    while t < dur:
        cx = rx if side % 2 == 0 else lx
        for k in range(CIRCLE_STEPS):
            if t >= dur:
                break
            end = min(t + step, dur)
            x1, y1 = point(cx, k)
            x2, y2 = point(cx, k + 1)
            tag = f"{{\\an5\\move({x1},{y1},{x2},{y2})}}"
            events.append(f"Dialogue: 2,{_ass_t(t)},{_ass_t(end)},Watermark,,0,0,0,,{tag}{text}")
            t = end
        side += 1
    return "\n".join(events)


def ensure_text(
    ass_path: Path | None,
    target: Path,
    cfg: dict,
    canvas: tuple[int, int],
    duration: float = 0.0,
) -> Path:
    """Merge the watermark text into the clip's ASS file (or write a
    standalone one). Static by default; 'moving' position hops it around the
    edges (TikTok-style, anti-crop). Returns the ASS file to burn."""
    text = str(cfg["text"]).replace("\\", "").replace("{", "").replace("}", "").strip()
    style = _text_style(cfg, canvas)
    event = _text_events(text, cfg, duration, canvas)
    if ass_path is not None and ass_path.exists():
        content = ass_path.read_text(encoding="utf-8")
        content = content.replace("\n[Events]", f"\n{style}\n\n[Events]", 1)
        content = content.rstrip("\n") + "\n" + event + "\n"
        ass_path.write_text(content, encoding="utf-8")
        return ass_path
    target.write_text(_minimal_ass(style, event, canvas), encoding="utf-8")
    return target


def _asset_in(asset_dir: Path, name: str) -> Path | None:
    """The asset file itself, found by listing the folder rather than by
    joining a string onto it. None when nothing in there is called that."""
    try:
        for entry in asset_dir.iterdir():
            if entry.name == name and entry.is_file():
                return entry
    except OSError:  # folder missing: no assets, same answer
        return None
    return None


def apply_image(video_path: Path, cfg: dict, canvas: tuple[int, int], asset_dir: Path) -> None:
    """Overlay the logo onto the video IN PLACE (transparent PNG, aspect kept,
    positioned + scaled + faded per the config). One extra encode; runs only
    when an image watermark is set."""
    # The asset name comes from a saved branding profile, which is user
    # supplied JSON — not from the upload endpoint, which generates a content
    # hash. Nothing checked it, so "../../../<anything>" resolved happily and
    # was then handed to FFmpeg as an input file. Two checks: the name must be
    # a plain filename, and the result must still land inside the asset folder.
    name = safe_name(str(cfg.get("image_asset") or ""))
    if not name:
        raise ValueError(f"invalid branding asset name: {cfg.get('image_asset')!r}")
    # Take the path from the FOLDER rather than building it from the name.
    # Same file, same resulting command, but the value now originates in a
    # directory listing instead of in stored config — so it can only ever be
    # something that genuinely sits in the assets folder. The name check
    # above still runs first; this is the structural half of it.
    logo = _asset_in(asset_dir, name)
    if logo is None:
        raise ValueError(f"branding asset not found in the assets folder: {name!r}")
    w, h = canvas
    pad = round(float(cfg.get("padding", 0.04)) * min(w, h))
    logo_w = max(16, round(float(cfg.get("scale", 0.18)) * w))
    opacity = max(0.0, min(1.0, float(cfg.get("opacity", 0.85))))
    if cfg.get("position") == "custom":
        # Dragged point: x,y are frame fractions for the logo's CENTRE.
        fx = max(0.0, min(1.0, float(cfg.get("x", 0.5))))
        fy = max(0.0, min(1.0, float(cfg.get("y", 0.5))))
        xexpr, yexpr = f"W*{fx:.4f}-w/2", f"H*{fy:.4f}-h/2"
    elif cfg.get("position") == "moving":
        # Orbit a small circle at one side, then TELEPORT to the other. The
        # side is a step function of t — nothing interpolates between them,
        # so the logo never crosses the middle of the shot.
        radius = max(2, round(min(w, h) * CIRCLE_FRAC))
        inset = pad + radius            # keep the whole orbit inside the pad
        rx, lx = f"(W-w-{inset})", f"{inset}"
        d = MOVE_DWELL
        side = f"if(lt(mod(t,{2 * d:g}),{d:g}),{rx},{lx})"   # which edge, now
        ang = f"(2*PI*t/{d:g})"                              # one turn per stay
        xexpr = f"{side}+{radius}*cos({ang})"
        yexpr = f"(H-h)/2+{radius}*sin({ang})"
    else:
        xexpr, yexpr = _OVERLAY_XY.get(cfg.get("position", "bottom_right"), _OVERLAY_XY["bottom_right"])
        xexpr, yexpr = xexpr.format(p=pad), yexpr.format(p=pad)

    logo_chain = f"[1:v]scale={logo_w}:-1:flags=lanczos,format=rgba,colorchannelmixer=aa={opacity:.3f}"
    rot = float(cfg.get("rotation", 0) or 0)
    if abs(rot) > 0.1:
        logo_chain += f",rotate={rot}*PI/180:ow=rotw({rot}*PI/180):oh=roth({rot}*PI/180):c=none"
    # Commas inside the overlay x/y EXPRESSION (mod/if/…) must be escaped so
    # the filtergraph parser doesn't read them as filter separators.
    xe, ye = xexpr.replace(",", "\\,"), yexpr.replace(",", "\\,")
    # The logo in the clip's own colours: FFmpeg would turn its red, green and
    # blue into video with another recipe than the clip's (video/colours.py).
    logo_chain += f",scale=out_color_matrix={matrix(video_path)}:out_range=tv,format=yuva420p"
    graph = f"{logo_chain}[wm];[0:v][wm]overlay={xe}:{ye}"

    tmp = video_path.with_suffix(".wm.mp4")
    cmd = [
        ffmpeg(), "-y",
        "-i", str(video_path.resolve()),
        "-i", str(logo.resolve()),
        "-filter_complex", graph,
        "-map", "0:a?",   # keep audio untouched
        *video_encoder_args(),
        "-c:a", "copy",
        # It replaces the clip: its first frame at 0 with or without the edit list.
        *final_movflags(),
        str(tmp.resolve()),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        discard(tmp)
        raise RuntimeError(f"watermark overlay failed:\n{result.stderr[-1500:]}")
    # The clip is often open in the editor's player: Windows refuses a rename
    # over it (WinError 5, #137) but allows writing into it.
    from video.outro import _replace_with_retry

    placed = _replace_with_retry(tmp, video_path, label="Watermark")
    discard(tmp)
    if not placed:
        raise RuntimeError(f"watermark: {video_path.name} is open elsewhere and could not be written")
