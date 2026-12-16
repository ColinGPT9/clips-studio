"""Issue #321: at 125-150% zoom or in a short window the page got a second scrollbar.

The app shell is ``flex h-screen``; ``<main>`` scrolls by itself, but the sidebar
had no overflow rule, so its nav + Feedback + model switcher + footer spilled past
the viewport and made the whole document scroll. The sidebar must scroll by itself.
"""
import re
from pathlib import Path

APP = Path(__file__).resolve().parent.parent / "ui" / "src" / "renderer" / "src" / "App.tsx"


def _class_of(tag: str) -> list[str]:
    src = APP.read_text(encoding="utf-8")
    m = re.search(r"<" + tag + r"\s+className=\"([^\"]*)\"", src)
    assert m, f"<{tag} className=...> not found in App.tsx"
    return m.group(1).split()


def test_sidebar_scrolls_by_itself_inside_h_screen_shell():
    assert "overflow-y-auto" in _class_of("aside")


def test_main_still_scrolls_by_itself():
    assert "overflow-y-auto" in _class_of("main")
