"""A campaign's clip says "Ad" on its first seconds and keeps its video's colours: the label and the colours meet in the
same FFmpeg step, in a vertical clip and in a long video."""

import shutil

import pytest
from test_colours import LAYOUTS, SECONDS, _cut, _off, _shown, media, on_the_cpu, tools  # noqa: F401

from video_editor import ad_label


@pytest.mark.parametrize("source,layout", [("hd", "crop"), ("hd", "whole picture"), ("small_silent", "crop")])
def test_a_campaigns_clip_keeps_its_colours(tools, media, on_the_cpu, tmp_path, source, layout):  # noqa: F811
    pytest.importorskip("cv2")
    import numpy as np

    from video import cropper

    words = tmp_path / "captions.ass"
    shutil.copy(media["captions"], words)
    words = ad_label.ensure_ad(words, tmp_path / "ad.ass", (1080, 1920), [ad_label.HOOK, (1480, 1700)])
    out = cropper.render_vertical(_cut(media[source], tmp_path / "cut.mp4"), LAYOUTS[layout], tmp_path / "clip.mp4", ass_path=words)
    shown, space = _shown(tools, out, 0.5, 0.75)
    assert space == "bt709" and _off(shown) <= 4
    # The label itself is there, on its dark box, and the captions keep the colour that was picked.
    left, _ = _shown(tools, out, (ad_label.LEFT + ad_label.WIDTH / 2) / 1080, (ad_label.PLACES[0] + ad_label.HEIGHT / 2) / 1920)
    beside, _ = _shown(tools, out, 0.5, (ad_label.PLACES[0] + ad_label.HEIGHT / 2) / 1920)
    assert np.abs(left[3] - beside[3]).max() > 20
    white, _ = _shown(tools, out, 210 / 1080, 1580 / 1920)
    assert np.abs(np.median(white, 0) - 255).max() <= 3


def test_a_long_campaign_video_keeps_its_colours(tools, media, on_the_cpu, tmp_path):  # noqa: F811
    from longform.assemble import assemble

    for source, space in (("hd", "bt709"), ("small_silent", "smpte170m")):
        out = assemble(media[source], [(0.0, SECONDS)], tmp_path / f"{source}.mp4", "video", config={"clips": {"ad_label": True}})
        shown, said = _shown(tools, out, 0.5, 0.75)
        assert said == space and _off(shown) <= 4
