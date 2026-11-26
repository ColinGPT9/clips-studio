"""Which phone app Clips Kitty Editor's Phone preview starts on (editor suite,
platform guides).

The editor's preview can show TikTok's, Instagram Reels' or YouTube Shorts'
buttons and text over the picture. Once he picks one there, his pick is kept
in the editor's own settings and wins everywhere. Until he has picked, the
editor starts on the app the clip was made for: the clip's caption style's
safe zone (or its gaming layout's), written on the project as
"kittyPhonePreview", a key older editors keep and ignore.

Nothing here changes the clip, its captions or its render.
"""

import json
import os
from pathlib import Path

KEY = "kittyPhonePreview"
APPS = ("tiktok", "reels", "shorts")
TALL = 9 / 16


def is_tall(width, height) -> bool:
    """A 9:16 picture (1080x1920, 720x1280), the shape the apps show full
    screen."""
    try:
        w, h = float(width), float(height)
    except (TypeError, ValueError):
        return False
    return w > 0 and h > 0 and abs(w / h - TALL) <= 0.005


def hint(raw_style, gaming_settings=None) -> str | None:
    """The app a clip was made for: its caption style's own safe zone when it
    names one app, else its gaming layout's, else the caption style's
    default zone. None when none of them is one app ("off", "all", "none")."""
    style = raw_style if isinstance(raw_style, dict) else {}
    if style.get("safe_zone") in APPS:
        return style["safe_zone"]
    if isinstance(gaming_settings, dict) and gaming_settings.get("safe") in APPS:
        return gaming_settings["safe"]
    from video import caption_presets  # asked here: the package stays standard library at its top

    zone = caption_presets.normalize(raw_style).get("safe_zone")
    return zone if zone in APPS else None


def mark_file(project_dir, app: str | None) -> None:
    """Set (or, with no app, take out) the project's hint in concat.json, on
    a project the editor has just saved and closed (a fresh build: nothing
    else holds it). Nothing else in the file changes."""
    path = Path(project_dir) / "concat.json"
    project = json.loads(path.read_text(encoding="utf-8"))
    if app in APPS:
        if project.get(KEY) == app:
            return
        project[KEY] = app
    elif KEY in project:
        del project[KEY]
    else:
        return
    temp = path.with_name(path.name + ".tmp")
    temp.write_text(json.dumps(project, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temp, path)


def mark_clip(project_dir, raw_style, gaming_settings, canvas: dict) -> None:
    """mark_file with the clip's hint, for a 9:16 project only (another
    shape gets none: the apps' interface is for tall clips). Never raises."""
    tall = is_tall((canvas or {}).get("width"), (canvas or {}).get("height"))
    try:
        mark_file(project_dir, hint(raw_style, gaming_settings) if tall else None)
    except (OSError, ValueError) as e:
        # Only where the preview starts: never worth failing a build over.
        print(f"  Editor project: the phone preview hint was not written ({e})")
