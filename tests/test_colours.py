"""A clip keeps the colours of the video it was cut from (video/colours.py).

The first tests need nothing but the engine. The others send a made-up video
of flat colours through the real steps, on the CPU, and read every colour
back the way a player shows it: before this, an HD clip's bright green came
out 31 of 255 too dark and a green caption word 28.
"""

import json
import subprocess
from pathlib import Path

import pytest

from video import colours, filters

COLOURS = [(255, 255, 255), (32, 32, 32), (241, 194, 125), (141, 85, 36), (220, 40, 40), (40, 180, 60), (83, 252, 24),
           (30, 60, 200), (145, 70, 255), (255, 215, 0)]
RATE, HOLD = 10, 4                  # each colour is shown for 0.4 s
SECONDS = len(COLOURS) * HOLD / RATE
DRAWN = [(255, 255, 255), (255, 215, 0), (0, 230, 118)]     # caption colours


def _says(monkeypatch, **stream) -> None:
    monkeypatch.setattr(colours, "said", lambda _path: stream)


# ---- what is written on a video ----------------------------------------------------------------

@pytest.mark.parametrize("stream,matrix", [
    ({"color_space": "bt709", "height": 360}, "bt709"),
    ({"color_space": "smpte170m", "height": 1080}, "bt601"),
    ({"color_space": "bt470bg", "height": 1080}, "bt601"),
    ({"color_space": "bt2020nc", "height": 2160}, "bt2020nc"),
    ({"height": 720}, "bt709"),                       # says nothing: players go by its size
    ({"color_space": "unknown", "height": 719}, "bt601"),
    ({"color_transfer": "smpte2084", "height": 1080}, "bt2020nc"),        # HDR that only leaves out the recipe
    ({}, "bt709"),                                    # can't be read: a clip, most likely
    ({"color_space": "bt2020c", "height": 2160}, "bt2020nc"),             # what FFmpeg can't write: the nearest it can
    ({"color_space": "ictcp", "color_transfer": "smpte2084", "height": 2160}, "bt2020nc"),
    ({"color_space": "gbr", "height": 1080}, "bt709"),
    ({"color_space": "ycgco", "height": 480}, "bt601"),
    ({"color_space": "bt709", "pictures": "smpte170m", "height": 1080}, "bt601"),       # its index and its pictures differ
    ({"color_space": "smpte170m", "pictures": "", "height": 1080}, "bt601"),
])
def test_which_colours_a_player_takes_a_video_for(monkeypatch, stream, matrix):
    _says(monkeypatch, **stream)
    assert colours.matrix("a.mp4") == matrix


def test_only_a_video_that_says_nothing_is_marked(monkeypatch):
    for said in ({"pix_fmt": "yuv420p", "height": 1080, "color_space": "bt709", "pictures": "bt709"},
                 {"pix_fmt": "yuv420p", "height": 480, "color_space": "smpte170m", "pictures": "smpte170m"},
                 {"pix_fmt": "gbrp", "height": 1080},             # red, green and blue: no recipe
                 {}):
        _says(monkeypatch, **said)
        assert colours.mark("a.mp4") == ""
        assert colours.marked("a.mp4", "", "scale=2:2") == "scale=2:2"
    _says(monkeypatch, pix_fmt="yuv420p", height=1080)
    hd = "format=yuv420p,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709"
    assert colours.mark("a.mp4") == hd and colours.marked("a.mp4", "", "scale=2:2") == f"{hd},scale=2:2"
    _says(monkeypatch, pix_fmt="yuvj420p", height=480)
    assert colours.mark("a.mp4") == "format=yuvj420p,setparams=color_primaries=smpte170m:color_trc=smpte170m:colorspace=smpte170m"
    _says(monkeypatch, pix_fmt="yuv420p10le", height=1080)       # more than 8 bits: players go by the size too
    assert colours.mark("a.mp4") == hd.replace("yuv420p", "yuv420p10le")
    _says(monkeypatch, pix_fmt="yuv420p10le", height=1080, color_transfer="arib-std-b67")
    assert colours.mark("a.mp4") == "format=yuv420p10le,setparams=colorspace=bt2020nc"      # and HDR stays HDR


def test_what_only_the_index_says_is_written_on_the_pictures(monkeypatch):
    says = {"pix_fmt": "yuv420p", "height": 480, "color_space": "bt709", "color_primaries": "bt709",
            "color_transfer": "bt709"}
    _says(monkeypatch, **says, pictures="bt709")
    assert colours.mark("a.mp4") == ""
    for nothing in ({"pictures": ""}, {}):          # it says nothing, or no first picture could be read
        _says(monkeypatch, **says, **nothing)
        assert colours.mark("a.mp4") == "format=yuv420p,setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709"
    _says(monkeypatch, pix_fmt="yuv420p10le", height=2160, color_space="bt2020nc", color_primaries="bt2020",
          color_transfer="smpte2084", pictures="")
    assert colours.mark("a.mp4") == ("format=yuv420p10le,"
                                     "setparams=color_primaries=bt2020:color_trc=smpte2084:colorspace=bt2020nc")
    # ffprobe's word for this curve isn't setparams', which would stop the command
    _says(monkeypatch, pix_fmt="yuv420p", height=576, color_space="bt470bg", color_transfer="gamma28", pictures="")
    assert colours.mark("a.mp4") == "format=yuv420p,setparams=colorspace=bt470bg"
    _says(monkeypatch, pix_fmt="yuv420p", height=1080, color_space="gbr", pictures="")
    assert colours.mark("a.mp4") == ""


def test_the_way_back_to_video_is_the_videos_own(monkeypatch):
    warm = filters.combined_chain("warm", None)
    for said in ({}, {"color_space": "bt709"}, {"color_space": "smpte170m"}, {"height": 480}, {"color_space": "gbr"}):
        _says(monkeypatch, **said)
        assert colours.back("a.mp4") == colours.FROM_RGB and colours.kept("a.mp4", warm) == warm
    _says(monkeypatch, color_space="bt2020nc", color_transfer="arib-std-b67", color_primaries="bt2020")
    assert colours.back("a.mp4") == ("scale=out_color_matrix=bt2020nc:out_range=tv,format=yuv420p,"
                                     "setparams=range=tv:color_primaries=bt2020:color_trc=arib-std-b67:colorspace=bt2020nc")
    assert colours.kept("a.mp4", f"hflip,{warm}") == f"hflip,{filters.PRESETS['warm']},{colours.back('a.mp4')}"
    _says(monkeypatch, pix_fmt="yuv420p10le", height=1080)
    assert colours.kept("a.mp4", warm) == f"format=yuv420p,{warm}"
    assert colours.kept("a.mp4", "") == "" and colours.kept("a.mp4", "hflip") == "hflip"


def test_a_link_or_a_missing_file_says_nothing(tmp_path):
    for path in (None, "https://example.com/v.mp4?a=1", tmp_path / "gone.mp4"):
        assert colours.said(path) == {} and colours.mark(path) == ""


def test_a_look_ends_with_the_step_back_to_the_clips_colours():
    """Many looks work on red, green and blue, and FFmpeg would go back to video with BT.601."""
    assert filters.combined_chain("none", None) == ""
    for name, look in filters.PRESETS.items():
        assert filters.combined_chain(name, None) == (f"{look},{colours.FROM_RGB}" if look else "")


def test_every_caption_file_says_how_its_colours_are_meant(tmp_path):
    from core.models import ClipCandidate, Segment
    from video.captions import build_captions
    from video_editor.overlay import ensure_hook
    from video_editor.watermark import _minimal_ass

    made = build_captions([Segment(start=0.0, end=2.0, text="Hello there")], ClipCandidate(start=0, end=2, score=0),
                          tmp_path / "c.ass")
    for text in (Path(made).read_text(encoding="utf-8-sig"), _minimal_ass("Style: X", "Dialogue: X", (1080, 1920)),
                 Path(ensure_hook(None, tmp_path / "h.ass", {"text": "Wait for it", "seconds": 2})).read_text(encoding="utf-8-sig")):
        head = text.split("[V4+ Styles]")[0]
        assert head.startswith("[Script Info]") and f"\n{colours.ASS_COLOURS}\n" in head


# ---- real videos ----------------------------------------------------------------------------------

@pytest.fixture(scope="module")
def tools():
    pytest.importorskip("numpy")
    from core.binaries import ffmpeg, ffprobe

    try:
        if "libx264" not in subprocess.run([ffmpeg(), "-hide_banner", "-encoders"], capture_output=True, text=True).stdout:
            pytest.skip("FFmpeg has no libx264")
        subprocess.run([ffprobe(), "-version"], capture_output=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("FFmpeg isn't available")
    return ffmpeg(), ffprobe()


@pytest.fixture(scope="module")
def media(tools, tmp_path_factory):
    """The flat colours as HD video that says so, HD that says nothing, small video that says nothing, HD with 10 bits
    that says nothing, HDR, and HD that says so in its index only."""
    import numpy as np

    folder = tmp_path_factory.mktemp("colours")
    pictures = b"".join(np.full((18, 32, 3), c, np.uint8).tobytes() * HOLD for c in COLOURS)
    made = {}
    says_nothing = ("unknown",) * 3
    for name, size, matrix, tags, pixels in (
            ("hd", "1280:720", "bt709", ("bt709",) * 3, "yuv420p"), ("hd_silent", "1280:720", "bt709", says_nothing, "yuv420p"),
            ("small_silent", "640:360", "bt601", says_nothing, "yuv420p"),
            ("deep_silent", "1280:720", "bt709", says_nothing, "yuv420p10le"),
            ("hdr", "1280:720", "bt2020nc", ("bt2020", "arib-std-b67", "bt2020nc"), "yuv420p10le")):
        made[name] = folder / f"{name}.mp4"
        subprocess.run([tools[0], "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", "32x18", "-r", str(RATE),
                        "-i", "pipe:0", "-f", "lavfi", "-i", f"sine=440:duration={SECONDS}", "-vf",
                        f"scale={size}:flags=neighbor+accurate_rnd+full_chroma_int:out_color_matrix={matrix}:out_range=tv,"
                        f"format={pixels},setparams=color_primaries={tags[0]}:color_trc={tags[1]}:colorspace={tags[2]}",
                        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "10", "-c:a", "aac", "-shortest",
                        str(made[name])], input=pictures, check=True)
    made["index_only"] = folder / "index_only.mp4"
    subprocess.run([tools[0], "-v", "error", "-y", "-i", str(made["hd_silent"]), "-c", "copy", "-bsf:v",
                    "h264_metadata=colour_primaries=2:transfer_characteristics=2:matrix_coefficients=2",
                    "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", str(made["index_only"])],
                   check=True)
    captions = folder / "drawn.ass"
    shapes = "\n".join(
        f"Dialogue: 0,0:00:00.00,0:01:00.00,D,,0,0,0,,{{\\an7\\pos({90 + 300 * i},1500)\\bord0\\shad0\\p1"
        f"\\1c&H{b:02X}{g:02X}{r:02X}&}}m 0 0 l 240 0 240 160 0 160{{\\p0}}" for i, (r, g, b) in enumerate(DRAWN))
    captions.write_text(
        f"[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\n{colours.ASS_COLOURS}\n\n[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, "
        "MarginV, Encoding\nStyle: D,Arial,40,&H00FFFFFF,&H00FFFFFF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,"
        "0,1\n\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
        f"{shapes}\n", encoding="utf-8")
    made["captions"] = captions
    return made


@pytest.fixture()
def on_the_cpu():
    from video import encoding

    with encoding.cpu_encoder_args(["-c:v", "libx264", "-preset", "ultrafast", "-crf", "12"]):
        yield


def _shown(tools, video: Path, x: float, y: float):
    """The colour of every picture around this point (shares of the width and height), as a player shows it, and
    what the file says about its colours."""
    import numpy as np

    said = json.loads(subprocess.run([tools[1], "-v", "error", "-select_streams", "v:0", "-show_entries",
                                      "stream=height,color_space", "-of", "json", str(video)],
                                     capture_output=True, text=True, check=True).stdout)["streams"][0]
    space = said.get("color_space", "unknown")
    matrix = {"bt709": "bt709", "smpte170m": "bt601", "bt2020nc": "bt2020nc"}.get(space, "bt709" if said["height"] >= 720 else "bt601")
    raw = subprocess.run([tools[0], "-v", "error", "-nostdin", "-i", str(video), "-map", "0:v:0", "-vf",
                          f"crop=32:32:iw*{x}-16:ih*{y}-16,scale=16:16:in_color_matrix={matrix}:in_range=tv:"
                          "flags=accurate_rnd+full_chroma_int+bicubic", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                         capture_output=True, check=True).stdout
    return np.frombuffer(raw, np.uint8).reshape(-1, 256, 3).astype(float).mean(1), space


def _off(shown) -> float:
    """How far the pictures' colours are from the ones the video was made of, at worst."""
    import numpy as np

    rate = len(shown) / SECONDS
    middles = [shown[int((i + 0.6) * HOLD / RATE * rate)] for i in range(len(COLOURS))]
    return float(np.abs(np.array(middles) - np.array(COLOURS)).max())


def _cut(source: Path, out: Path) -> Path:
    from core.models import ClipCandidate
    from video.cutter import cut_clip

    return cut_clip(source, ClipCandidate(start=0.0, end=SECONDS, score=0), out)


LAYOUTS = {
    "crop": {"mode": "track", "path": [(0.0, 0.5)]},
    "over a blur": {"mode": "track", "path": [(0.0, 0.5)], "face_y": 0.1},
    "between bands": {"mode": "track", "path": [(0.0, 0.5)], "band_top": 0.115, "band_bottom": 0.1},
    "whole picture": {"mode": "fit_blur", "region": (0.0, 0.0, 1.0, 1.0)},
}


@pytest.mark.parametrize("source,layout", [
    *(("hd", name) for name in LAYOUTS), ("hd_silent", "crop"), ("small_silent", "crop"), ("small_silent", "whole picture"),
    ("index_only", "crop"), ("index_only", "whole picture")])
def test_a_clip_has_its_videos_colours_and_the_captions_theirs(tools, media, on_the_cpu, tmp_path, source, layout):
    pytest.importorskip("cv2")
    import numpy as np

    from video import cropper

    clip = _cut(media[source], tmp_path / "cut.mp4")
    out = cropper.render_vertical(clip, LAYOUTS[layout], tmp_path / "clip.mp4", ass_path=media["captions"])
    shown, space = _shown(tools, out, 0.5, 0.5)
    assert _off(shown) <= 4
    # And it says which colours it uses: the ones of HD, or the small video's own where its pictures went through as they were.
    assert space == ("smpte170m" if (source, layout) == ("small_silent", "whole picture") else "bt709")
    for i, colour in enumerate(DRAWN):
        drawn, _ = _shown(tools, out, (90 + 300 * i + 120) / 1080, 1580 / 1920)
        assert np.abs(np.median(drawn, 0) - colour).max() <= 3, colour


def test_a_look_never_changes_the_picture_format(media, on_the_cpu, tmp_path):
    """Warm works on red, green and blue. In a landscape or gaming clip its pictures went on as 4:4:4 video, which
    many phones can't play."""
    from core.models import ClipCandidate
    from video.cutter import cut_clip

    warm = cut_clip(media["hd"], ClipCandidate(start=0.0, end=0.5, score=0), tmp_path / "warm.mp4",
                    vf_extra=filters.combined_chain("warm", None), final=True)
    said = colours.said(warm)
    assert (said["pix_fmt"], said["color_space"], said["color_range"]) == ("yuv420p", "bt709", "tv")


# Next to no change, one on red, green and blue and one on video: the colours can be compared with the source's.
FAINT = {"temperature": 0.034}, {"saturation": 1.01}


@pytest.mark.parametrize("adjust", FAINT, ids=("on pictures", "on video"))
@pytest.mark.parametrize("layout", ["wide", "whole picture", "split", "gaming"])
def test_a_look_leaves_an_hdr_video_hdr(tools, media, on_the_cpu, tmp_path, layout, adjust):
    """Called BT.709 with its light as it was, a skin colour of 255, 140, 67 was shown as 237, 194, 120."""
    look = filters.combined_chain("none", adjust)
    if layout == "wide":
        from core.models import ClipCandidate
        from video.cutter import cut_clip

        out = cut_clip(media["hdr"], ClipCandidate(start=0.0, end=SECONDS, score=0), tmp_path / "wide.mp4", vf_extra=look,
                       final=True)
    else:
        pytest.importorskip("cv2")
        clip = _cut(media["hdr"], tmp_path / "cut.mp4")
        if layout == "gaming":
            from gaming import compose
            from gaming.layout import OUT_H, OUT_W, Element, Plan

            screen = Element("game", src=(438, 0, 404, 720), dest=(0, 0, OUT_W, OUT_H))
            out = compose.render(clip, tmp_path / "clip.mp4", Plan("fullscreen", (screen,)), vf_extra=look)
        else:
            from video import cropper

            how = LAYOUTS[layout] if layout in LAYOUTS else {"mode": "split", "webcam_box": (0.0, 0.0, 0.3, 0.3)}
            out = cropper.render_vertical(clip, how, tmp_path / "clip.mp4", vf_extra=look)
    said = colours.said(out)
    assert (said["pix_fmt"], said["color_space"], said["color_transfer"], said["color_primaries"], said["color_range"]) == (
        "yuv420p", "bt2020nc", "arib-std-b67", "bt2020", "tv")
    shown, _ = _shown(tools, out, 0.5, 0.5)
    assert _off(shown) <= 8


@pytest.mark.parametrize("layout", ["whole picture", "split"])
def test_a_10_bit_video_becomes_a_clip_every_encoder_takes(tools, media, on_the_cpu, tmp_path, layout):
    """Handed on with 10 bits, NVIDIA's encoder got RGB pictures for the first of these and refused the second."""
    pytest.importorskip("cv2")
    from video import cropper

    how = LAYOUTS[layout] if layout in LAYOUTS else {"mode": "split", "webcam_box": (0.0, 0.0, 0.3, 0.3)}
    out = cropper.render_vertical(_cut(media["hdr"], tmp_path / "cut.mp4"), how, tmp_path / "clip.mp4")
    shown, space = _shown(tools, out, 0.5, 0.5)
    assert (space, colours.said(out)["pix_fmt"]) == ("bt2020nc", "yuv420p") and _off(shown) <= 4


@pytest.mark.parametrize("source", ["hd_silent", "deep_silent", "small_silent"])
@pytest.mark.parametrize("adjust", FAINT, ids=("on pictures", "on video"))
def test_a_look_on_a_video_that_says_nothing_keeps_its_colours(tools, media, on_the_cpu, tmp_path, adjust, source):
    pytest.importorskip("cv2")
    from core.models import ClipCandidate
    from video import cropper
    from video.cutter import cut_clip

    look = filters.combined_chain("none", adjust)
    wide = cut_clip(media[source], ClipCandidate(start=0.0, end=SECONDS, score=0), tmp_path / "wide.mp4", vf_extra=look,
                    final=True)
    crop = cropper.render_vertical(_cut(media[source], tmp_path / "cut.mp4"), LAYOUTS["crop"], tmp_path / "crop.mp4",
                                   vf_extra=look)
    for out in (wide, crop):
        shown, space = _shown(tools, out, 0.5, 0.5)
        assert space == "bt709" and colours.said(out)["pix_fmt"] == "yuv420p" and _off(shown) <= 8


@pytest.mark.parametrize("source,codec,plain", [
    ("hd", ["prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le"], 1),
    ("hd", ["prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le"], 2),
    ("hd", ["qtrle"], 1), ("hdr", ["prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le"], 1)])
def test_a_plain_animation_never_makes_the_clip_rgb(tools, media, tmp_path, source, codec, plain):
    """NVIDIA's and AMD's encoders take RGB pictures too, and FFmpeg chose those for them: the file said RGB in the
    full range and held BT.601 numbers. Their choice of formats is asked for here, so no card is needed."""
    from video import hyperframes

    nothing = tmp_path / "nothing.mov"
    subprocess.run([tools[0], "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"color=black@0.0:s=1280x720:r={RATE}:d={SECONDS},format=argb", "-c:v", *codec, str(nothing)], check=True)
    out = tmp_path / "over.mkv"
    graph = hyperframes.overlay_graph([0.0] * plain, colours.mark(media[source]), colours.back(media[source]))
    subprocess.run([tools[0], "-v", "error", "-y", "-i", str(media[source]), *(["-i", str(nothing)] * plain),
                    "-filter_complex", f"{graph};[vout]format=yuv420p|nv12|yuv444p|bgr0|rgb0|bgra|rgba|argb|gbrp[seen]",
                    "-map", "[seen]", "-c:v", "ffv1", str(out)], check=True)
    shown, space = _shown(tools, out, 0.5, 0.5)
    said = colours.said(out)
    assert (said["pix_fmt"], said["color_range"]) == ("yuv420p", "tv")
    assert space == ("bt2020nc" if source == "hdr" else "bt709") and _off(shown) <= 5


def test_a_blended_animation_leaves_an_hdr_clip_hdr(tools, media, on_the_cpu, tmp_path):
    from video import hyperframes

    clip = tmp_path / "clip.mp4"
    clip.write_bytes(media["hdr"].read_bytes())
    subprocess.run([tools[0], "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"color=black@0.0:s=1280x720:r={RATE}:d={SECONDS},format=argb", "-c:v", "qtrle",
                    str(tmp_path / "nothing.mov")], check=True)
    assert hyperframes.apply_overlays(clip, [{"file": "nothing.mov", "start": 0, "blend": "screen"}], tmp_path) == 1
    shown, space = _shown(tools, clip, 0.5, 0.5)
    assert (space, colours.said(clip)["pix_fmt"]) == ("bt2020nc", "yuv420p") and _off(shown) <= 5


@pytest.mark.parametrize("name", ["golden", "fade", "dreamy"])
def test_a_look_with_levels_is_the_same_on_10_bits(tools, media, on_the_cpu, tmp_path, name):
    """FFmpeg's colorlevels made the whole picture white or black with more than 8 bits."""
    import numpy as np

    from core.models import ClipCandidate
    from video.cutter import cut_clip

    seen = [_shown(tools, cut_clip(media[source], ClipCandidate(start=0.0, end=SECONDS, score=0), tmp_path / f"{source}.mp4",
                                   vf_extra=filters.combined_chain(name, None), final=True), 0.5, 0.5)[0]
            for source in ("hd", "deep_silent", "hdr")]
    middles = [int((i + 0.6) * HOLD) for i in range(len(COLOURS))]
    for other in seen[1:]:
        assert np.abs(other[middles] - seen[0][middles]).max() <= 10


def test_frames_from_opencv_get_the_videos_colours(media):
    """The spare way to read a clip, when FFmpeg stops partway. OpenCV reads
    every video as BT.601. If this fails after an update, OpenCV has learned
    to read HD, and cropper._opencv_colours has to go."""
    np = pytest.importorskip("numpy")
    cv2 = pytest.importorskip("cv2")
    from video import cropper

    def frames(path):
        cap = cv2.VideoCapture(str(path))
        read = []
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            read.append(frame)
        cap.release()
        return read

    def seen(frame) -> list:
        h, w = frame.shape[:2]
        return frame[h // 2 - 8:h // 2 + 8, w // 2 - 8:w // 2 + 8, ::-1].reshape(-1, 3).mean(0)

    for name in ("hd", "hd_silent", "small_silent"):
        read = frames(media[name])
        if len(read) < len(COLOURS) * HOLD:
            pytest.skip("this OpenCV can't read the video")
        put_right = cropper._opencv_colours(media[name])
        for i, colour in enumerate(COLOURS):
            if colour in ((83, 252, 24), (145, 70, 255), (255, 215, 0)):
                continue                 # past what BT.601 can hold: OpenCV has already cut them off
            frame = read[i * HOLD + 2]
            assert np.abs(seen(put_right(frame)) - colour).max() <= 5, (name, colour)


def test_a_picture_taken_from_a_video_has_its_colours(media, tmp_path):
    """Thumbnails and the frames shown while setting up a layout: a JPEG is read as BT.601, whatever the video was."""
    np = pytest.importorskip("numpy")
    cv2 = pytest.importorskip("cv2")
    from sources import preview_frames

    for name in ("hd", "hd_silent", "small_silent"):
        for i in (4, 5, 6):
            path = preview_frames.frame(tmp_path / name, (i + 0.5) / len(COLOURS), path=media[name])
            picture = cv2.imread(str(path))
            h, w = picture.shape[:2]
            got = picture[h // 2 - 8:h // 2 + 8, w // 2 - 8:w // 2 + 8, ::-1].reshape(-1, 3).mean(0)
            assert np.abs(got - COLOURS[i]).max() <= 5, (name, COLOURS[i])


def test_a_long_video_made_from_a_small_one_keeps_its_colours(tools, media, on_the_cpu, tmp_path):
    """Longform makes it 1080p: without a word on its colours a player would take it for HD ones."""
    from longform.assemble import assemble

    out = assemble(media["small_silent"], [(0.0, SECONDS)], tmp_path / "long.mp4", "video")
    shown, space = _shown(tools, out, 0.5, 0.5)
    assert space == "smpte170m" and _off(shown) <= 4


def test_a_logo_and_a_blended_animation_leave_the_colours_alone(tools, media, on_the_cpu, tmp_path):
    cv2 = pytest.importorskip("cv2")
    import numpy as np

    from video import hyperframes
    from video_editor import watermark

    clip = tmp_path / "clip.mp4"
    clip.write_bytes(media["hd"].read_bytes())
    (tmp_path / "assets").mkdir()
    cv2.imwrite(str(tmp_path / "assets" / "logo.png"), np.full((64, 64, 4), (118, 230, 0, 255), np.uint8))   # BGRA
    watermark.apply_image(clip, {"image_asset": "logo.png", "opacity": 1.0, "scale": 0.2, "position": "custom",
                                 "x": 0.5, "y": 0.2}, (1280, 720), tmp_path / "assets")
    logo, _ = _shown(tools, clip, 0.5, 0.2)
    assert np.abs(np.median(logo, 0) - (0, 230, 118)).max() <= 4
    # A blend mode works on red, green and blue pictures: nothing drawn, nothing changed.
    nothing = tmp_path / "nothing.mov"
    subprocess.run([tools[0], "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"color=black@0.0:s=1280x720:r={RATE}:d={SECONDS},format=argb", "-c:v", "qtrle", str(nothing)], check=True)
    for source in (clip, media["hd_silent"]):
        out = tmp_path / f"{source.stem}-over.mp4"
        subprocess.run([tools[0], "-v", "error", "-y", "-i", str(source), "-i", str(nothing), "-filter_complex",
                        hyperframes.overlay_graph([{"start": 0, "blend": "screen"}], colours.mark(source)),
                        "-map", "[vout]", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "12", str(out)], check=True)
        shown, space = _shown(tools, out, 0.5, 0.6)
        assert space == "bt709" and _off(shown) <= 5
