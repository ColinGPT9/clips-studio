"""The list of videos to add, after a send. Sending takes a few seconds, and a
video added meanwhile was lost without a word, its settings with it. So was a
link typed before "Process again" was pressed for another one."""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
RENDERER = ROOT / "ui" / "src" / "renderer" / "src"

LINK = {"key": "a", "url": " https://youtu.be/one ", "path": None}
FILE = {"key": "b", "url": "", "path": "C:\\v\\two.mp4", "title": "two"}
LATER = {"key": "c", "url": "", "path": "C:\\v\\three.mp4", "options": {"gaming": True}}
EMPTY = {"key": "d", "url": "  ", "path": None}


def _after(cases: list) -> list:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node isn't available")
    script = (f"const m = await import({json.dumps((RENDERER / 'lib' / 'sentList.ts').as_uri())});"
              f"const cases = {json.dumps(cases)};"
              "console.log(JSON.stringify(cases.map(([rows, sent, refused]) =>"
              " m.afterSending(rows, sent, new Map(Object.entries(refused))))));")
    r = subprocess.run([node, "--experimental-strip-types", "--no-warnings", "--input-type=module", "-e", script],
                       capture_output=True, text=True, encoding="utf-8", timeout=120)
    if r.returncode != 0 and "strip-types" in r.stderr:
        pytest.skip("this Node can't run TypeScript directly")
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_what_went_in_goes_and_everything_else_stays():
    other = {**LINK, "url": "https://youtu.be/another"}
    cases = [
        ([LINK, FILE, EMPTY], [LINK, FILE], {}, []),                                   # all of it went in
        ([LINK, FILE], [LINK, FILE], {"https://youtu.be/one": "Not a video link"},     # one was refused
         [{**LINK, "error": "Not a video link"}]),
        ([LINK, FILE], [LINK, FILE], {FILE["path"]: "Already clipped"}, [{**FILE, "error": "Already clipped"}]),
        ([LINK, LATER, EMPTY], [LINK], {}, [LATER]),                                   # added while it was sent
        ([other], [LINK], {}, [other]),                                                # another link in the same row
        ([{**FILE, "error": "Already clipped"}, LINK, LATER], [FILE], {}, [LINK, LATER]),   # "Process again"
        ([LINK], [], {}, [LINK]),
    ]
    got = _after([list(c[:3]) for c in cases])
    for (*_, want), one in zip(cases, got, strict=True):
        assert one == want


def test_the_form_clears_the_list_as_it_is_by_then():
    """The row has no React test harness, so this is read in its source, as
    tests/test_ui_steps.py does."""
    source = (RENDERER / "components" / "queue" / "AddVideos.tsx").read_text(encoding="utf-8")
    send = source[source.index("const generate = async ("):source.index("onAdded?.()")]
    assert "setSlots((now) =>" in send and "afterSending(now, list, failures)" in send
    assert send.count("setSlots(") == 1
    # The form can be gone by then (another page, or the Queue page once the
    # first video is in): the saved list is what the person has typed so far.
    assert "saveDraft(afterSending(storedDraft(), list, failures))" in send


def test_a_watched_channel_or_folder_says_that_the_remembered_layout_is_used():
    source = (RENDERER / "components" / "queue" / "QueueItemSettings.tsx").read_text(encoding="utf-8")
    shown = source[source.index("{channel && gaming && ("):]
    assert "Uses the layout remembered for this creator, when there is one." in shown[:700]
