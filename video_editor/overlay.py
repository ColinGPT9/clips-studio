"""Hook text overlay: viral curiosity title in the top safe zone of a clip.

Three selectable styles:
  - viral_pop   (default): Clean floating heavy typography (BorderStyle=1) with
                thick black outline, deep shadow, balanced 2-line wrap, 2-color
                keyword highlighting (gold/red), and snappy 0.2s entrance pop.
  - tiktok_card: Native rounded white sticker pill (18px radius, soft shadow,
                #0F172A text + red/amber highlights) composited as RGBA PNG.
  - glass_pill : Modern dark frosted pill (18px radius, subtle 1.5px light
                hairline border, white + gold/red text) composited as RGBA PNG.
"""

import re
from pathlib import Path

HOOK_STYLES = ("viral_pop", "tiktok_card", "glass_pill")
DEFAULT_HOOK_STYLE = "viral_pop"
DEFAULT_HOOK_FONT = "Segoe UI Black"

_RED_WORDS = frozenset({
    "LOST", "CRASHED", "CAUGHT", "BANNED", "EXPOSED", "BROKE", "BUSTED",
    "STOLEN", "GONE", "DEAD", "WRECKED", "FAILED", "TRAP", "KILLED",
    "ARRESTED", "RUINED", "SCAM", "DIES", "DIE", "WRONG", "RAGE",
})
_GOLD_WORDS = frozenset({
    "INSANE", "WINNING", "WON", "WIN", "FIRST", "FREE", "SECRET", "HUGE",
    "RECORD", "MILLION", "IMPOSSIBLE", "FASTEST", "REAL", "JACKPOT",
    "GLITCH", "CRAZY", "WILD", "STARS", "HEIST", "LINE", "NEED", "RICH",
    "CLUTCH", "LEGENDARY",
})

_WINDOWS_FONT_FILES = {
    "Segoe UI Black": Path("C:/Windows/Fonts/seguibl.ttf"),
    "Arial Black": Path("C:/Windows/Fonts/ariblk.ttf"),
    "Impact": Path("C:/Windows/Fonts/impact.ttf"),
    "Arial": Path("C:/Windows/Fonts/arialbd.ttf"),
    "Nirmala UI": Path("C:/Windows/Fonts/NirmalaB.ttf"),
    "Yu Gothic UI": Path("C:/Windows/Fonts/YuGothB.ttc"),
    "Malgun Gothic": Path("C:/Windows/Fonts/malgunbd.ttf"),
    "Microsoft YaHei": Path("C:/Windows/Fonts/msyhbd.ttc"),
    "Leelawadee UI": Path("C:/Windows/Fonts/LeelUIb.ttf"),
}


def normalize_hook_style(raw: object) -> str:
    s = str(raw or "").strip().lower()
    return s if s in HOOK_STYLES else DEFAULT_HOOK_STYLE


def classify_hook_tokens(text: str) -> list[tuple[str, str]]:
    """Return [(token, tone)] with tone in {'base', 'gold', 'red'}, capped at
    at most 2 high-stakes tokens per hook banner for clean visual hierarchy."""
    clean = re.sub(r"[\\{}]", "", str(text or "")).strip().upper()
    words = [w for w in clean.split() if w]
    if not words:
        return []

    scored: list[tuple[int, int, str]] = []
    for idx, tok in enumerate(words):
        bare = re.sub(r"^[^\w$]+|[^\w%]+$", "", tok)
        if not bare:
            continue
        if bare in _RED_WORDS:
            scored.append((3, idx, "red"))
        elif "$" in bare or re.search(r"\d", bare):
            scored.append((2, idx, "gold"))
        elif bare in _GOLD_WORDS:
            scored.append((1, idx, "gold"))

    # Keep top 2 highest-priority tokens (danger red & numbers/currency first).
    scored.sort(key=lambda item: (-item[0], item[1]))
    chosen = {idx: tone for _prio, idx, tone in scored[:2]}
    return [(tok, chosen.get(idx, "base")) for idx, tok in enumerate(words)]


def split_hook_lines(tokens: list[tuple[str, str]], max_line_chars: int = 18) -> list[list[tuple[str, str]]]:
    """Balance tokens across 1 or 2 centered lines so banners stay compact."""
    if not tokens:
        return []
    full_len = sum(len(t) for t, _ in tokens) + len(tokens) - 1
    if len(tokens) <= 2 or full_len <= max_line_chars:
        return [tokens]

    best_split = max(1, len(tokens) // 2)
    best_diff = 10**9
    for i in range(1, len(tokens)):
        l1 = sum(len(t) for t, _ in tokens[:i]) + (i - 1)
        l2 = sum(len(t) for t, _ in tokens[i:]) + (len(tokens) - i - 1)
        diff = abs(l1 - l2)
        if diff < best_diff:
            best_diff = diff
            best_split = i
    return [tokens[:best_split], tokens[best_split:]]


def _ass_time(seconds: float) -> str:
    h = int(seconds // 3600)
    m = int(seconds % 3600 // 60)
    s = seconds % 60
    return f"{h}:{m:02d}:{s:05.2f}"


def _hook_style(canvas: tuple[int, int], font: str = DEFAULT_HOOK_FONT) -> str:
    """viral_pop ASS style: clean floating heavy typography with thick black
    outline and deep shadow (no rectangular BorderStyle=3 box)."""
    s = canvas[1] / 1920
    size = max(24, round(58 * s))
    outline = max(3, round(7 * s))
    shadow = max(2, round(5 * s))
    margin_lr = max(36, round(88 * s))
    margin_v = max(24, round(92 * s))
    return (
        f"Style: Hook,{font},{size},&H00FFFFFF,&H00FFFFFF,&H00000000,"
        f"&H90000000,-1,0,0,0,100,100,0,0,1,{outline},{shadow},8,{margin_lr},{margin_lr},{margin_v},1"
    )


def _ass_colored_lines(tokens: list[tuple[str, str]]) -> str:
    lines = split_hook_lines(tokens)
    tone_ass = {
        "base": r"{\c&HFFFFFF&}",
        "gold": r"{\c&H00E6FF&}",
        "red": r"{\c&H303BFF&}",
    }
    rendered_lines: list[str] = []
    for line in lines:
        parts = [f"{tone_ass[tone]}{tok}" for tok, tone in line]
        rendered_lines.append(" ".join(parts) + r"{\c&HFFFFFF&}")
    return r"\N".join(rendered_lines)


def _hook_event(text: str, seconds: float, canvas: tuple[int, int] = (1080, 1920)) -> str:
    tokens = classify_hook_tokens(text)
    body = _ass_colored_lines(tokens)
    pop = r"{\blur1.2\fscx86\fscy86\t(0,120,\fscx103\fscy103)\t(120,200,\fscx100\fscy100)}"
    return f"Dialogue: 1,{_ass_time(0)},{_ass_time(seconds)},Hook,,0,0,0,,{pop}{body}"


def _resolve_ttf_font(font_name: str | None = None) -> Path | None:
    order = []
    if font_name and font_name in _WINDOWS_FONT_FILES:
        order.append(_WINDOWS_FONT_FILES[font_name])
    order.extend([
        _WINDOWS_FONT_FILES["Segoe UI Black"],
        _WINDOWS_FONT_FILES["Arial Black"],
        _WINDOWS_FONT_FILES["Impact"],
        _WINDOWS_FONT_FILES["Arial"],
    ])
    for p in order:
        if p.is_file():
            return p
    return None


def render_hook_pill_png(
    hook: dict,
    target_png: Path,
    canvas: tuple[int, int] = (1080, 1920),
    font: str | None = None,
) -> Path:
    """Render a crisp rounded sticker (`tiktok_card` or `glass_pill`) with
    2-color keyword highlights and soft drop shadow into an RGBA PNG."""
    from PIL import Image, ImageDraw, ImageFilter, ImageFont

    style_name = normalize_hook_style(hook.get("style"))
    s = canvas[1] / 1920
    ttf = _resolve_ttf_font(font)
    font_size = max(18, round(46 * s))
    pil_font = ImageFont.truetype(str(ttf), font_size) if ttf else ImageFont.load_default()

    tokens = classify_hook_tokens(hook.get("text", ""))
    lines = split_hook_lines(tokens, max_line_chars=18)
    if not lines:
        lines = [[("WATCH THIS CLIP", "base")]]

    dummy = Image.new("RGBA", (10, 10))
    d = ImageDraw.Draw(dummy)
    space_w = round(d.textlength(" ", font=pil_font))
    line_gap = max(4, round(10 * s))
    ascent, descent = pil_font.getmetrics() if hasattr(pil_font, "getmetrics") else (font_size, round(font_size * 0.25))
    line_h = ascent + round(descent * 0.65)

    line_widths: list[int] = []
    for line in lines:
        w = sum(round(d.textlength(tok, font=pil_font)) for tok, _ in line) + max(0, len(line) - 1) * space_w
        line_widths.append(w)

    text_w = max(line_widths)
    text_h = len(lines) * line_h + max(0, len(lines) - 1) * line_gap
    pad_x = max(14, round(34 * s))
    pad_y = max(10, round(22 * s))
    shadow_pad = max(10, round(24 * s))
    shadow_dy = max(2, round(6 * s))
    radius = max(8, round(18 * s))

    pill_w = min(canvas[0] - round(80 * s), text_w + 2 * pad_x)
    pill_h = text_h + 2 * pad_y
    img_w = pill_w + 2 * shadow_pad
    img_h = pill_h + 2 * shadow_pad + shadow_dy

    if style_name == "tiktok_card":
        bg_rgba = (255, 255, 255, 250)
        border_rgba = None
        palette = {
            "base": (15, 23, 42, 255),      # #0F172A slate-900
            "red": (255, 59, 48, 255),      # #FF3B30 alert red
            "gold": (217, 119, 6, 255),     # #D97706 crisp amber-gold on white
        }
        shadow_alpha = 95
    else:
        bg_rgba = (10, 14, 22, 212)       # rgba(10,14,22,0.83)
        border_rgba = (255, 255, 255, 58) # subtle 1.5px hairline border
        palette = {
            "base": (255, 255, 255, 255),   # #FFFFFF
            "red": (255, 59, 48, 255),      # #FF3B30
            "gold": (255, 230, 0, 255),     # #FFE600
        }
        shadow_alpha = 125

    shadow_layer = Image.new("RGBA", (img_w, img_h), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shadow_layer)
    sd.rounded_rectangle(
        [shadow_pad, shadow_pad + shadow_dy, shadow_pad + pill_w, shadow_pad + shadow_dy + pill_h],
        radius=radius,
        fill=(0, 0, 0, shadow_alpha),
    )
    shadow_layer = shadow_layer.filter(ImageFilter.GaussianBlur(radius=max(3, round(10 * s))))

    pill_layer = Image.new("RGBA", (img_w, img_h), (0, 0, 0, 0))
    pd = ImageDraw.Draw(pill_layer)
    box = [shadow_pad, shadow_pad, shadow_pad + pill_w, shadow_pad + pill_h]
    pd.rounded_rectangle(
        box,
        radius=radius,
        fill=bg_rgba,
        outline=border_rgba,
        width=max(1, round(1.5 * s)) if border_rgba else 0,
    )

    cur_y = shadow_pad + pad_y - round(descent * 0.15)
    for line, lw in zip(lines, line_widths):
        cur_x = shadow_pad + (pill_w - lw) // 2
        for i, (tok, tone) in enumerate(line):
            pd.text((cur_x, cur_y), tok, font=pil_font, fill=palette[tone])
            cur_x += round(d.textlength(tok, font=pil_font)) + (space_w if i < len(line) - 1 else 0)
        cur_y += line_h + line_gap

    out = Image.alpha_composite(shadow_layer, pill_layer)
    target_png.parent.mkdir(parents=True, exist_ok=True)
    out.save(target_png, format="PNG")
    return target_png


_MINIMAL_HEADER = """\
[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
{style}

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def ensure_hook(
    ass_path: Path | None,
    target: Path,
    hook: dict,
    canvas: tuple[int, int] = (1080, 1920),
    font: str = DEFAULT_HOOK_FONT,
) -> Path | None:
    """Merge the hook title into the clip's ASS file for `viral_pop` style.
    For `tiktok_card` / `glass_pill` sticker styles (rendered as PNGs in
    `watermark.finalize_media`), leaves the ASS unchanged."""
    if normalize_hook_style(hook.get("style")) != "viral_pop":
        return ass_path
    text, seconds = hook["text"], float(hook["seconds"])
    style = _hook_style(canvas, font)
    event = _hook_event(text, seconds, canvas=canvas)
    if ass_path is not None and ass_path.exists():
        content = ass_path.read_text(encoding="utf-8")
        content = content.replace("\n[Events]", f"\n{style}\n\n[Events]", 1)
        content = content.rstrip("\n") + "\n" + event + "\n"
        ass_path.write_text(content, encoding="utf-8")
        return ass_path
    target.write_text(
        _MINIMAL_HEADER.format(w=canvas[0], h=canvas[1], style=style)
        + event
        + "\n",
        encoding="utf-8",
    )
    return target
