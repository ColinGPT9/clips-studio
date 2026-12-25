"""The Watermark box on the Dashboard, in a channel's settings and in a waiting
video's (ui/src/renderer/src/lib/branding.ts, components/WatermarkCard.tsx).

A new install has no branding profile, and the place to make one only opened
once a video had a watermark, which takes a profile: the box could never be
ticked. In a channel's settings it could, said "Saved" and kept nothing.

The TypeScript runs under Node, as tests/test_ui_steps.py runs the plugins'.
What lives in the components is checked in their source.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
UI = ROOT / "ui" / "src" / "renderer" / "src"
ONE, TWO = {"id": 1, "name": "One", "config": {}}, {"id": 2, "name": "Two", "config": {}}


def _source(name: str) -> str:
    return (UI / name).read_text(encoding="utf-8")


def _run(tmp_path, body: str, stored=None):
    """Run `body` with lib/branding.ts as `m`, in a page that has `stored` in
    its localStorage; returns what it prints as JSON."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node isn't available")
    module = tmp_path / "branding.ts"
    module.write_text(_source("lib/branding.ts"), encoding="utf-8")
    script = (
        f"const kept = new Map(Object.entries({json.dumps(stored or {})}));"
        "globalThis.localStorage = { getItem: (k) => kept.get(k) ?? null, setItem: (k, v) => void kept.set(k, String(v)),"
        " removeItem: (k) => void kept.delete(k) };"
        f"const m = await import({json.dumps(module.as_uri())});"
        f"console.log(JSON.stringify((() => {{ {body} }})()));"
    )
    r = subprocess.run([node, "--experimental-strip-types", "--no-warnings", "--input-type=module", "-e", script],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0 and "strip-types" in r.stderr:
        pytest.skip("this Node can't run TypeScript directly")
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_the_profile_is_the_wanted_one_else_the_first_there_is(tmp_path):
    got = _run(tmp_path, f"""
        const both = {json.dumps([ONE, TWO])}
        return [m.pickBranding(both, 2, 1), m.pickBranding(both, 9, 2), m.pickBranding(both, null, undefined),
                m.pickBranding(both), m.pickBranding([], 1)]
    """)
    assert [one and one["id"] for one in got] == [2, 2, 1, 1, None]


def test_a_video_that_wants_a_watermark_gets_the_profile_as_soon_as_there_is_one(tmp_path):
    """0 stands for: ticked, and there is no profile yet."""
    got = _run(tmp_path, """
        return [m.withBranding({ captions: true, watermark_profile_id: 0 }, 5),
                m.withBranding({ watermark_profile_id: 3 }, 5),
                m.withBranding({ watermark_profile_id: 3 }, null),
                m.withBranding({ captions: true }, 5), m.withBranding({ watermark_profile_id: null }, 5)]
    """)
    assert got == [{"captions": True, "watermark_profile_id": 5}, {"watermark_profile_id": 5}, {"watermark_profile_id": 0},
                   {"captions": True}, {"watermark_profile_id": None}]


def test_a_deleted_profile_is_not_remembered(tmp_path):
    got = _run(tmp_path, """
        const was = m.watermarkSelection()
        m.setWatermarkProfile(null)
        const gone = m.watermarkSelection()
        m.setWatermarkProfile(7)
        return [was, gone, m.watermarkSelection()]
    """, {"watermark-enabled": "true", "watermark-profile-id": "4"})
    assert [one["profileId"] for one in got] == [4, None, 7]


def test_the_dashboards_box_opens_the_place_to_make_a_profile():
    form = _source("components/queue/AddVideos.tsx")
    assert "needsProfile" not in form and "Create a branding profile below first" not in form
    ticked = re.search(r"key === 'watermark'\) \{(.*?)\n    \}", form, re.S).group(1)
    assert "next.watermark_profile_id = profileId ?? 0" in ticked
    # ticked without a profile: the editor is open, and the video waits for it
    assert "const wantsWatermark = slots.some((s) => s.options.watermark_profile_id != null)" in form
    assert "const brandingMissing = ready.some((s) => s.options.watermark_profile_id === 0)" in form
    assert "const held = settingsBad || brandingMissing" in form
    assert "disabled={busy || ready.length === 0 || held}" in form
    assert "onKeyDown={(e) => e.key === 'Enter' && !busy && !held && generate()}" in form
    assert "{wantsWatermark && <BrandingEditor onActive={applyBranding} />}" in form


def test_the_editor_tells_which_profile_is_active_and_a_silent_engine_changes_nothing():
    card = _source("components/WatermarkCard.tsx")
    load = re.search(r"const load = async .*?\n  \}\n", card, re.S).group(0)
    # an engine that doesn't answer isn't an empty list: no video may lose its watermark over it
    assert ".catch(() => null)" in load and "if (!list) return false" in load
    assert "if (!(await load()) && open) timer = setTimeout(() => void ask(), 5000)" in card
    assert "onActive(null)" in load
    assert card.count("setWatermarkProfile(") == 2 and "localStorage" not in card


def test_a_channels_box_keeps_its_own_profile_and_is_off_without_any():
    panel = _source("components/queue/QueueItemSettings.tsx")
    saved = re.search(r"if \(watermark && branding\) patch\.watermark_profile_id = branding\n\s*else clear\.push\('watermark_profile_id'\)", panel)
    assert saved
    assert "pickBranding(brandings, ownBranding, watermarkSelection().profileId)" in panel
    box = re.search(r"toggle\(\s*'Watermark',(.*?)\n        \)\}", panel, re.S).group(1)
    assert "branding === null" in box and "Create a branding profile first" in box
