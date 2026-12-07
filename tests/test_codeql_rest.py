"""The CodeQL fixes outside the path guards (fix:codeql-rest): the regexes
that read a person's words run in linear time on a long hostile text, the
composition text check reads HTML as a browser does, and logged values stay
on one line."""
import time

from server import agent
from transcription import cloud
from video import hyperframes as hf
from voice.base import VoiceError


def _quick(fn, *args):
    start = time.monotonic()
    got = fn(*args)
    assert time.monotonic() - start < 1, fn.__name__
    return got


def test_clip_numbers_and_parts_read_a_long_run_of_spaces_at_once():
    assert _quick(agent.clips_named, "clip 3" + " " * 200_000 + "y") == {3}
    assert _quick(agent.clips_named, "clip 3" + " ," * 100_000) == {3}
    assert _quick(agent._message_parts, "make it" + " " * 200_000 + "x") == ["make it" + " " * 200_000 + "x"]
    assert _quick(agent.asked_for_change, "make the rain" + " " * 200_000 + "and") in (True, False)


def test_clip_numbers_and_parts_read_as_before():
    assert agent.clips_named("clips 3, 4 and #5 or 6 & 7") == {3, 4, 5, 6, 7}
    assert agent.clips_named("clip 3 and 4a") == {3}
    assert agent.clips_named("clip 3 at 6 seconds") == {3}
    assert agent._message_parts("make it bigger \nthen move it") == ["make it bigger", "move it"]
    assert agent._message_parts("make it bigger\nthen move it") == ["make it bigger", "then move it"]
    assert agent._message_parts("rain, and snow  but  wind. ok") == ["rain", "snow", "wind", "ok"]


def test_a_title_with_many_suffixes_is_read_at_once():
    items = [{"name": "light-leak"}, {"name": "snow"}]
    assert _quick(hf.by_title, "light leak" + " block" * 100_000 + " x", items) is None
    assert hf.by_title("Light leak overlay effect", items) == items[0]


def test_text_check_reads_end_tags_as_a_browser_does():
    assert hf.has_text("<div>Hi</div>")
    assert not hf.has_text("<html><head><title>T</title></head><body><div></div></body></html>")
    assert not hf.has_text("<SCRIPT>var a = '>x<'</SCRIPT >")
    assert not hf.has_text("<style>p{}</style ><!-- a --><p> </p>")
    assert hf.has_text("<!-- x --><p>&nbsp;</p>")


def test_logged_values_stay_on_one_line():
    for fn in (hf._loggable, cloud._loggable):
        assert fn("rain\r\nFAKE entry\nx\ry\x1b[0m") == "rain FAKE entry x y [0m"
        assert fn("Snow") == "Snow"


def test_a_voice_error_carries_its_plain_words():
    e = VoiceError("Open Voicebox first.", "not_running")
    assert (e.plain, e.code, str(e)) == ("Open Voicebox first.", "not_running", "Open Voicebox first.")
