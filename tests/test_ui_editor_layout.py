"""The Layout picker on the Editor page (editor suite step KG): source checks.

- "Layout…" sits in the strip before "Publish", shown for a clip project
  with a layout to pick ("Other languages" moved into the editor, step
  "langs");
- a gaming clip gets the existing GamingLayoutEditor (its 12 layouts and
  "Remember for this creator"); any other clip the small FramingPicker
  (Auto, Letterbox, Center), each option with a tooltip;
- both hold the editor's cover while open, every string goes through t(),
  no em dash;
- the rebuild follows the language tabs' flow: the job, the editor closed,
  apply (409 retried), the editor shown again.
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_ui_i18n_editor import untranslated

ROOT = Path(__file__).resolve().parent.parent
UI = ROOT / "ui" / "src" / "renderer" / "src"
PAGE = UI / "pages" / "Editor.tsx"
PICKER = UI / "components" / "editor" / "FramingPicker.tsx"
LIB = UI / "lib" / "editor.ts"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_the_layout_button_sits_before_publish_for_a_clip_with_a_layout():
    page = _read(PAGE)
    assert page.index("{t('Layout…')}") < page.index("{t('Publish')}")
    assert "{t('Other languages…')}" not in page
    assert "const layout = shownProject?.layout ?? null" in page and "{layout && (" in page
    assert "import GamingLayoutEditor from '../components/GamingLayoutEditor'" in page
    assert "import FramingPicker from '../components/editor/FramingPicker'" in page
    assert "useEditorCover(layoutOpen)" in page


def test_a_gaming_clip_gets_the_gaming_layout_editor_with_remember():
    page = _read(PAGE)
    block = page[page.index("<GamingLayoutEditor"):]
    block = block[:block.index("/>")]
    assert 'context="clip"' in block and "source={{ clipId: shownProject.clip.id }}" in block
    assert "settings={layout.gaming}" in block and "onDone=" in block
    assert "api.saveCreatorGamingLayout(clipId, body.gaming)" in page


def test_the_framing_picker_offers_auto_letterbox_and_center_with_tooltips():
    picker = _read(PICKER)
    for value, label in (("track", "Auto (AI)"), ("letterbox", "Letterbox"), ("center", "Center"),
                         ("two_boxes", "Two boxes")):
        assert re.search(rf"value: '{value}',\s*label: '{re.escape(label)}',\s*tip: '", picker), value
    assert "title={t(o.tip)}" in picker and "{t(o.label)}" in picker
    assert not untranslated(picker)


def test_auto_says_the_sides_show_and_two_boxes_says_each_one_slides():
    # Editor suite step RF: the sides the crop hides are shown faded and each shot slides.
    picker = _read(PICKER)
    assert "Select a shot in the editor to see what is outside the frame, and drag it left or right." in picker
    assert "Two crops of the video, one above the other. Slide each one left or right in the editor." in picker
    api = (UI / "lib" / "api.ts").read_text(encoding="utf-8")
    assert "export type EditorFraming = 'track' | 'letterbox' | 'center' | 'two_boxes'" in api


def test_no_english_without_t_and_no_em_dash():
    for path in (PAGE, PICKER, LIB):
        assert "—" not in _read(path), path
    for path in (PAGE, PICKER):
        assert not untranslated(_read(path)), path


def test_the_rebuild_follows_the_language_tabs_flow():
    lib = _read(LIB)
    body = lib[lib.index("export async function changeLayout"):]
    # The close, apply and reopen half is shared with the animations (HF-L).
    helper = lib[lib.index("async function closeApplyReopen"):lib.index("function animationsErrorText")]
    body = body + helper
    for step in ("editorApi.layout(projectId, body)", "await bridge?.close()", "editorApi.applyLayout(projectId)",
                 "e.status === 409 && attempt < 10", "await ensureEditorShown()",
                 "t('Changing the layout. You can keep editing.')",
                 "t('The editor reopens with the new layout in a moment.')"):
        assert step in body, step


def test_the_guides_do_not_call_the_layout_or_remember_missing():
    gaming = _read(ROOT / "docs" / "GAMING.md")
    guide = _read(ROOT / "docs" / "editor-suite" / "USER-GUIDE.md")
    editor = _read(UI / "components" / "GamingLayoutEditor.tsx")
    assert "canRemember = true," in editor and "Remember for this creator’s next videos" in editor
    assert "is not in the app right now" not in gaming and "coming gaming update" not in gaming.replace("\n  ", " ")
    assert "**Layout…** at the top of the Editor page" in gaming
    missing = guide[guide.index("### Not in the editor yet"):]
    assert "Remember for this creator" not in missing
    assert "Remember for this creator's next videos" in guide[:guide.index("### Not in the editor yet")]
