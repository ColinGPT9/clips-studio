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

    "text": "@YourChannel", "font": "Arial", "font_size": 42,

    "color": "#FFFFFF", "opacity": 0.85,

    "position": "bottom_right",   # + top_left/top_right/bottom_left/center

    "padding": 0.04,              # fraction of the SHORTER edge

    "scale": 0.18,               # image width as a fraction of the frame width

    "rotation": 0, "shadow": true,

    "image_asset": "<hash>.png"  # filename under the branding assets dir

  }



Positions are computed against the OUTPUT frame (1080x1920 or 1920x1080), so

one config scales correctly for both vertical Shorts and horizontal video.

"""



import math

import subprocess

from pathlib import Path



from core.binaries import ffmpeg

from core.paths import discard, safe_name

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



# Named safe-zone presets. Any config specifying position == "<preset_name>"

# expands cleanly into explicit normalized coordinates before burning/overlaying.

WATERMARK_PRESETS: dict[str, dict] = {

    "safe_top_center": {

        "position": "custom",

        "x": 0.50,

        "y": 0.16,

        "opacity": 0.45,

        "scale": 0.24,

    },

    "split_seam_center": {

        "position": "custom",

        "x": 0.50,

        "y": 0.355,

        "opacity": 0.55,

        "scale": 0.22,

    },

}



CAMPAIGN_OVERLAY_SLOTS: dict[str, dict] = {

    "bottom_blur_shelf": {"x": 0.50, "y": 0.75, "scale": 0.45},

    "top_left_safe": {"x": 0.22, "y": 0.44, "scale": 0.26},

    "bottom_left_safe": {"x": 0.24, "y": 0.75, "scale": 0.35},

}





def resolve_config(cfg: dict, layout: str | None = None) -> dict:

    """Expand named presets into explicit coordinates, shifting safe_top_center

    onto the split seam (y=0.355) when layout is split or split_fit."""

    if not isinstance(cfg, dict):

        return {}

    pos = cfg.get("position")

    if pos == "safe_top_center" and layout in ("split", "split_fit"):

        return {**cfg, **WATERMARK_PRESETS["split_seam_center"]}

    if isinstance(pos, str) and pos in WATERMARK_PRESETS:

        return {**cfg, **WATERMARK_PRESETS[pos]}

    return cfg





def resolve_overlay_rects(

    campaign_overlay: dict | None,

    *,

    watermark_cfg: dict | None = None,

    layout: str | None = None,

    caption_y: float | None = None,

    divider: float = 0.32,

    has_hook: bool = True,

) -> list[str]:

    """Return human-readable collision warnings if a campaign overlay overlaps

    key safe regions (hook, facecam, watermark, captions, or platform UI)."""

    if not isinstance(campaign_overlay, dict):

        return []

    slot = campaign_overlay.get("slot")

    slot_defaults = CAMPAIGN_OVERLAY_SLOTS.get(slot) if isinstance(slot, str) else None

    cx = float(campaign_overlay.get("x", slot_defaults["x"] if slot_defaults else 0.50))

    cy = float(campaign_overlay.get("y", slot_defaults["y"] if slot_defaults else 0.75))

    sw = float(campaign_overlay.get("scale", slot_defaults["scale"] if slot_defaults else 0.45))

    sh = max(0.05, sw * 0.28)

    co_rect = (cx - sw / 2, cy - sh / 2, cx + sw / 2, cy + sh / 2)



    def _overlaps(a: tuple[float, float, float, float], b: tuple[float, float, float, float]) -> bool:

        return a[0] < b[2] and a[2] > b[0] and a[1] < b[3] and a[3] > b[1]



    warnings: list[str] = []

    if co_rect[2] > 0.80:

        warnings.append("Overlaps right-side TikTok/Shorts action buttons (x > 0.80)")

    if co_rect[3] > 0.82:

        warnings.append("Overlaps bottom platform caption/audio UI (y > 0.82)")

    if has_hook and _overlaps(co_rect, (0.10, 0.02, 0.90, 0.12)):

        warnings.append("Overlaps top curiosity hook pill")

    if layout in ("split", "split_fit") and _overlaps(co_rect, (0.0, 0.0, 1.0, min(0.55, max(0.15, divider)))):

        warnings.append("Overlaps top streamer facecam region")

    if caption_y is not None and _overlaps(co_rect, (0.08, caption_y - 0.055, 0.92, caption_y + 0.055)):

        warnings.append("Overlaps active captions band")



    resolved_wm = resolve_config(watermark_cfg or {}, layout=layout)

    if resolved_wm and (resolved_wm.get("type") in ("image", "both", "text") or resolved_wm.get("image_asset")):

        w_scale = float(resolved_wm.get("scale", 0.22))

        w_h = max(0.04, w_scale * 0.22)

        if resolved_wm.get("position") == "custom":

            wx = float(resolved_wm.get("x", 0.50))

            wy = float(resolved_wm.get("y", 0.355 if layout in ("split", "split_fit") else 0.16))

        else:

            pos = str(resolved_wm.get("position") or "bottom_right")

            wx = 0.12 if "left" in pos else 0.88 if "right" in pos else 0.50

            wy = 0.08 if "top" in pos else 0.90 if "bottom" in pos else 0.50

        if _overlaps(co_rect, (wx - w_scale / 2, wy - w_h / 2, wx + w_scale / 2, wy + w_h / 2)):

            warnings.append("Overlaps @WANTEDFEED watermark")

    return warnings





def has_text(cfg: dict, layout: str | None = None) -> bool:

    cfg = resolve_config(cfg, layout=layout)

    return cfg.get("type") in ("text", "both") and bool(str(cfg.get("text", "")).strip())





def has_image(cfg: dict, asset_dir: Path, layout: str | None = None) -> bool:

    cfg = resolve_config(cfg, layout=layout)

    co = cfg.get("campaign_overlay")

    if isinstance(co, dict) and co.get("path") and Path(str(co["path"])).is_file():

        return True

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

    size = max(12, round(int(cfg.get("font_size", 42)) * s))

    color = _ass_color(cfg.get("color", "#FFFFFF"))

    align = _ALIGN.get(cfg.get("position", "bottom_right"), 3)

    # alpha in ASS is inverted (00 opaque, FF transparent) and prefixes colour.

    alpha = max(0, min(255, round((1 - float(cfg.get("opacity", 0.85))) * 255)))

    primary = f"&H{alpha:02X}{color[4:]}"  # splice alpha onto the BBGGRR colour

    outline = 2 if cfg.get("shadow", True) else 1

    shadow = 2 if cfg.get("shadow", True) else 0

    margin = round(float(cfg.get("padding", 0.04)) * min(canvas))

    font = str(cfg.get("font", "Arial"))

    angle = -float(cfg.get("rotation", 0) or 0)  # ASS angle is counter-clockwise

    return (

        f"Style: Watermark,{font},{size},{primary},{primary},&H00000000,&H7F000000,"

        f"0,0,0,0,100,100,0,{angle},1,{outline},{shadow},{align},"

        f"{margin},{margin},{margin},1"

    )





def _minimal_ass(style: str, event: str, canvas: tuple[int, int]) -> str:

    return (

        "[Script Info]\nScriptType: v4.00+\n"

        f"PlayResX: {canvas[0]}\nPlayResY: {canvas[1]}\nWrapStyle: 0\n\n"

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

    layout: str | None = None,

) -> Path:

    """Merge the watermark text into the clip's ASS file (or write a

    standalone one). Static by default; 'moving' position hops it around the

    edges (TikTok-style, anti-crop). Returns the ASS file to burn."""

    cfg = resolve_config(cfg, layout=layout)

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





def _campaign_overlay_path(co: dict | None, campaign_asset_dir: Path | None = None) -> Path | None:

    if not isinstance(co, dict):

        return None

    if co.get("asset") and campaign_asset_dir is not None:

        name = safe_name(str(co["asset"]))

        if name:

            found = _asset_in(campaign_asset_dir, name)

            if found is not None:

                return found

    if co.get("path"):

        p = Path(str(co["path"]))

        if p.is_file():

            return p

    return None





def _campaign_audio_path(cm: dict | None, campaign_asset_dir: Path | None = None) -> Path | None:

    if not isinstance(cm, dict):

        return None

    if cm.get("asset") and campaign_asset_dir is not None:

        name = safe_name(str(cm["asset"]))

        if name:

            found = _asset_in(campaign_asset_dir, name)

            if found is not None:

                return found

    if cm.get("path"):

        p = Path(str(cm["path"]))

        if p.is_file():

            return p

    return None





def _probe_media(video_path: Path) -> tuple[float, bool]:

    """Return (duration_s, has_audio) for a rendered clip via ffprobe."""

    from core.binaries import ffprobe



    r = subprocess.run(

        [

            ffprobe(), "-v", "error",

            "-show_entries", "format=duration:stream=codec_type",

            "-of", "default=nw=1",

            str(video_path.resolve()),

        ],

        capture_output=True, text=True,

    )

    dur = 0.0

    has_audio = False

    for line in r.stdout.splitlines():

        k, _, v = line.partition("=")

        k, v = k.strip(), v.strip()

        if k == "duration":

            try:

                dur = max(dur, float(v))

            except ValueError:

                pass

        elif k == "codec_type" and v == "audio":

            has_audio = True

    return dur, has_audio





def has_campaign_overlay(co: dict | None, campaign_asset_dir: Path | None = None) -> bool:

    return _campaign_overlay_path(co, campaign_asset_dir) is not None





def _build_campaign_overlay_chain(co: dict, campaign_path: Path, in_idx: int, canvas_w: int) -> tuple[str, bool]:

    is_video = campaign_path.suffix.lower() in (".mp4", ".mov", ".webm", ".mkv", ".avi")

    co_scale = max(0.05, min(1.0, float(co.get("scale", 0.45))))

    co_w = max(16, round(co_scale * canvas_w))

    co_op = max(0.0, min(1.0, float(co.get("opacity", 1.0))))

    c_filters = [f"scale={co_w}:-1:flags=lanczos", "format=rgba"]



    key_mode = co.get("key_mode")

    if key_mode not in ("none", "chromakey", "colorkey"):

        key_mode = "chromakey" if co.get("chromakey") else "none"

    if key_mode in ("chromakey", "colorkey"):

        raw_col = str(co.get("key_color") or co.get("chromakey") or ("0x000000" if key_mode == "colorkey" else "0x00FF00")).strip()

        ck_hex = "0x" + raw_col.lstrip("#").removeprefix("0x").removeprefix("0X")

        sim = max(0.01, min(0.80, float(co.get("similarity", 0.22))))

        blend = max(0.0, min(0.50, float(co.get("blend", 0.12))))

        c_filters.append(f"{key_mode}={ck_hex}:{sim:.2f}:{blend:.2f}")

        if key_mode == "chromakey" and co.get("despill", True):

            c_filters.append("despill=green")

    if co_op < 0.999:

        c_filters.append(f"colorchannelmixer=aa={co_op:.3f}")

    return f"[{in_idx}:v]" + ",".join(c_filters) + "[camp]", is_video





def finalize_media(

    video_path: Path,

    cfg: dict | None,

    canvas: tuple[int, int],

    asset_dir: Path,

    layout: str | None = None,

    *,

    hook_overlay: dict | None = None,

    campaign_overlay: dict | None = None,

    campaign_music: dict | None = None,

    campaign_asset_dir: Path | None = None,

    final_duration: float | None = None,

) -> None:

    """Single post-render finalize pass: applies optional hook sticker PNG,
    logo watermark, campaign overlay, and post-loudnorm campaign music + volume."""

    resolved_cfg = resolve_config(cfg or {}, layout=layout)

    w, h = canvas



    hook_path: Path | None = None

    if isinstance(hook_overlay, dict) and hook_overlay.get("path"):

        hp = Path(str(hook_overlay["path"]))

        if hp.is_file():

            hook_path = hp



    logo: Path | None = None

    if resolved_cfg.get("type") in ("image", "both") and resolved_cfg.get("image_asset"):

        name = safe_name(str(resolved_cfg.get("image_asset") or ""))

        if not name:

            raise ValueError(f"invalid branding asset name: {resolved_cfg.get('image_asset')!r}")

        logo = _asset_in(asset_dir, name)



    co_cfg = campaign_overlay if isinstance(campaign_overlay, dict) else resolved_cfg.get("campaign_overlay")

    campaign_path = _campaign_overlay_path(co_cfg, campaign_asset_dir)

    if (

        logo is None

        and resolved_cfg.get("type") in ("image", "both")

        and resolved_cfg.get("image_asset")

        and campaign_path is None

    ):

        raise ValueError(f"branding asset not found in the assets folder: {resolved_cfg.get('image_asset')!r}")



    cm_cfg = campaign_music if isinstance(campaign_music, dict) else {}

    music_path = _campaign_audio_path(cm_cfg, campaign_asset_dir)

    orig_vol = max(0.0, min(2.0, float(cm_cfg.get("orig_volume", 1.0)))) if cm_cfg else 1.0

    strip_orig = bool(cm_cfg.get("strip_original_music", False)) if cm_cfg else False

    audio_dirty = music_path is not None or abs(orig_vol - 1.0) >= 0.01



    if logo is None and campaign_path is None and hook_path is None and not audio_dirty and not strip_orig:

        return



    # Guardrail: when Demucs stripping is requested alongside campaign_music,

    # strip original in-game music BEFORE mixing/ducking the campaign track.

    if strip_orig:

        from analysis.safety import strip_music_demucs



        strip_music_demucs(video_path)



    if logo is None and campaign_path is None and hook_path is None and not audio_dirty:

        return



    probed_dur, has_orig_audio = _probe_media(video_path)

    dur = max(0.25, float(final_duration or probed_dur or 30.0))



    inputs = ["-i", str(video_path.resolve())]

    chains: list[str] = []

    cur_v = "[0:v]"

    next_in = 1

    needs_video_encode = logo is not None or campaign_path is not None or hook_path is not None

    if hook_path is not None and hook_overlay is not None:

        inputs += ["-i", str(hook_path.resolve())]

        hk_secs = max(0.5, float(hook_overlay.get("seconds", 3.0)))

        hk_y = round(h * max(0.0, min(0.85, float(hook_overlay.get("y", 0.036)))))

        out_lbl = "[vhk]" if (logo is not None or campaign_path is not None) else "[vout]"

        chains.append(

            f"[{next_in}:v]format=rgba[hk];"

            f"{cur_v}[hk]overlay=(W-w)/2:{hk_y}:enable='between(t,0,{hk_secs:.3f})'{out_lbl}"

        )

        cur_v = out_lbl

        next_in += 1



    if logo is not None:

        inputs += ["-i", str(logo.resolve())]

        pad = round(float(resolved_cfg.get("padding", 0.04)) * min(w, h))

        logo_w = max(16, round(float(resolved_cfg.get("scale", 0.18)) * w))

        opacity = max(0.0, min(1.0, float(resolved_cfg.get("opacity", 0.85))))

        if resolved_cfg.get("position") == "custom":

            fx = max(0.0, min(1.0, float(resolved_cfg.get("x", 0.5))))

            fy = max(0.0, min(1.0, float(resolved_cfg.get("y", 0.5))))

            xexpr, yexpr = f"W*{fx:.4f}-w/2", f"H*{fy:.4f}-h/2"

        elif resolved_cfg.get("position") == "moving":

            radius = max(2, round(min(w, h) * CIRCLE_FRAC))

            inset = pad + radius

            rx, lx = f"(W-w-{inset})", f"{inset}"

            d = MOVE_DWELL

            side = f"if(lt(mod(t,{2 * d:g}),{d:g}),{rx},{lx})"

            ang = f"(2*PI*t/{d:g})"

            xexpr = f"{side}+{radius}*cos({ang})"

            yexpr = f"(H-h)/2+{radius}*sin({ang})"

        else:

            xexpr, yexpr = _OVERLAY_XY.get(resolved_cfg.get("position", "bottom_right"), _OVERLAY_XY["bottom_right"])

            xexpr, yexpr = xexpr.format(p=pad), yexpr.format(p=pad)



        logo_chain = f"[{next_in}:v]scale={logo_w}:-1:flags=lanczos,format=rgba,colorchannelmixer=aa={opacity:.3f}"

        rot = float(resolved_cfg.get("rotation", 0) or 0)

        if abs(rot) > 0.1:

            logo_chain += f",rotate={rot}*PI/180:ow=rotw({rot}*PI/180):oh=roth({rot}*PI/180):c=none"

        xe, ye = xexpr.replace(",", "\\\\,"), yexpr.replace(",", "\\\\,")

        out_lbl = "[vwm]" if campaign_path is not None else "[vout]"

        chains.append(f"{logo_chain}[wm];{cur_v}[wm]overlay={xe}:{ye}{out_lbl}")

        cur_v = out_lbl

        next_in += 1



    if campaign_path is not None and co_cfg is not None:

        is_video = campaign_path.suffix.lower() in (".mp4", ".mov", ".webm", ".mkv", ".avi")

        if is_video:

            inputs += ["-stream_loop", "-1"]

        inputs += ["-i", str(campaign_path.resolve())]

        co_chain, _ = _build_campaign_overlay_chain(co_cfg, campaign_path, next_in, w)

        co_x = max(0.0, min(1.0, float(co_cfg.get("x", 0.50))))

        co_y = max(0.0, min(1.0, float(co_cfg.get("y", 0.75))))

        shortest_opt = ":shortest=1" if is_video else ""

        chains.append(f"{co_chain};{cur_v}[camp]overlay=W*{co_x:.4f}-w/2:H*{co_y:.4f}-h/2{shortest_opt}[vout]")

        cur_v = "[vout]"

        next_in += 1



    audio_map = "0:a?"

    needs_audio_encode = False

    if audio_dirty:

        needs_audio_encode = True

        if music_path is not None:

            start_off = max(0.0, float(cm_cfg.get("start_offset", 0.0)))

            inputs += ["-stream_loop", "-1"]

            if start_off > 0.01:

                inputs += ["-ss", f"{start_off:.2f}"]

            inputs += ["-i", str(music_path.resolve())]

            mus_in = next_in

            next_in += 1

            m_vol = max(0.0, min(1.0, float(cm_cfg.get("music_volume", 0.15))))

            chains.append(f"[{mus_in}:a]atrim=0:{dur:.3f},asetpts=PTS-STARTPTS,volume={m_vol:.3f}[mus]")

            if not has_orig_audio or orig_vol <= 0.01:

                from video.encoding import LOUDNORM



                chains.append(f"[mus]{LOUDNORM}[aout]")

            else:

                chains.append(f"[0:a]volume={orig_vol:.3f}[avoice]")

                if cm_cfg.get("duck", True):

                    chains.append("[avoice]asplit=2[av1][av2]")

                    chains.append("[mus][av2]sidechaincompress=threshold=0.02:ratio=12:attack=15:release=400[musd]")

                    chains.append("[av1][musd]amix=inputs=2:duration=first:normalize=0[aout]")

                else:

                    chains.append("[avoice][mus]amix=inputs=2:duration=first:normalize=0[aout]")

            audio_map = "[aout]"

        elif has_orig_audio:

            chains.append(f"[0:a]volume={orig_vol:.3f}[aout]")

            audio_map = "[aout]"

        else:

            needs_audio_encode = False



    tmp = video_path.with_suffix(".wm.mp4")

    cmd = [ffmpeg(), "-y", *inputs]

    if chains:

        cmd += ["-filter_complex", ";".join(chains)]

    cmd += ["-map", cur_v if needs_video_encode else "0:v", "-map", audio_map]

    cmd += video_encoder_args() if needs_video_encode else ["-c:v", "copy"]

    cmd += ["-c:a", "aac", "-b:a", "128k"] if needs_audio_encode else ["-c:a", "copy"]

    cmd += [*final_movflags(), str(tmp.resolve())]



    result = subprocess.run(cmd, capture_output=True, text=True)

    if result.returncode != 0:

        discard(tmp)

        raise RuntimeError(f"finalize pass failed:\n{result.stderr[-1500:]}")

    from video.outro import _replace_with_retry



    placed = _replace_with_retry(tmp, video_path, label="Finalize")

    discard(tmp)

    if not placed:

        raise RuntimeError(f"finalize: {video_path.name} is open elsewhere and could not be written")





def apply_image(

    video_path: Path,

    cfg: dict,

    canvas: tuple[int, int],

    asset_dir: Path,

    layout: str | None = None,

) -> None:

    """Overlay the logo and/or optional campaign overlay onto the video IN PLACE."""

    finalize_media(video_path, cfg, canvas, asset_dir, layout=layout)

