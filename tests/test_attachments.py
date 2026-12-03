"""AI Chat's "Attach a video": the engine's checks and rules (server/attachments.py).

The attached file is a path on this PC (nothing is uploaded). The engine
checks it with exactly Add videos' limits, and decides with no model the two
plain cases: clip it (with the words as the focus) or open it in the editor.
"""

import subprocess

import pytest

from server import attachments as att


def _ffmpeg_or_skip() -> str:
    from core.binaries import ffmpeg, ffprobe

    try:
        subprocess.run([ffmpeg(), "-version"], capture_output=True, check=True)
        subprocess.run([ffprobe(), "-version"], capture_output=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        pytest.skip("FFmpeg isn't available")
    return ffmpeg()


def _video(folder, name="clip.mp4", size="320x180", seconds=2) -> str:
    binary = _ffmpeg_or_skip()
    path = folder / name
    subprocess.run([binary, "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size={size}:rate=25",
                    "-f", "lavfi", "-i", "sine", "-t", str(seconds), "-c:v", "libx264", "-pix_fmt", "yuv420p",
                    "-c:a", "aac", "-shortest", str(path)], check=True)
    return str(path)


def _audio_as_mp4(folder) -> str:
    binary = _ffmpeg_or_skip()
    path = folder / "song.mp4"
    subprocess.run([binary, "-v", "error", "-y", "-f", "lavfi", "-i", "sine", "-t", "1", "-c:a", "aac",
                    str(path)], check=True)
    return str(path)


# ---- the check ----------------------------------------------------------------


def test_a_real_video_passes_with_its_name_length_and_shape(tmp_path):
    got = att.check_attachment(_video(tmp_path, size="180x320", seconds=2))
    assert got.name == "clip.mp4"
    assert 1.5 < got.seconds < 2.6
    assert (got.width, got.height) == (180, 320)
    public = got.public()
    assert public["orientation"] == "vertical"
    # The window has the path already; the check never hands one back.
    assert "path" not in public and str(tmp_path) not in str(public)


def test_dot_dot_segments_are_resolved(tmp_path):
    _video(tmp_path)
    (tmp_path / "sub").mkdir()
    got = att.check_attachment(str(tmp_path / "sub" / ".." / "clip.mp4"))
    assert ".." not in str(got.path)
    assert got.path == (tmp_path / "clip.mp4").resolve()


@pytest.mark.parametrize("raw", [
    "", "\\\\server\\share\\a.mp4", "//server/a.mp4", "C:/x\x00y.mp4",
])
def test_paths_that_are_never_a_local_file_are_refused(raw):
    with pytest.raises(att.AttachRefused) as e:
        att.check_attachment(raw)
    assert e.value.reason == att.CANNOT_OPEN


def test_a_missing_file_a_folder_and_a_text_file_are_refused(tmp_path):
    (tmp_path / "notes.txt").write_text("hello", encoding="utf-8")
    (tmp_path / "folder.mp4").mkdir()
    for raw in (tmp_path / "gone.mp4", tmp_path / "folder.mp4", tmp_path / "notes.txt"):
        with pytest.raises(att.AttachRefused) as e:
            att.check_attachment(str(raw))
        assert e.value.reason == att.CANNOT_OPEN


def test_a_file_wearing_a_video_name_is_refused(tmp_path):
    _ffmpeg_or_skip()
    fake = tmp_path / "fake.mp4"
    fake.write_text("not a video at all", encoding="utf-8")
    for raw in (str(fake), _audio_as_mp4(tmp_path)):
        with pytest.raises(att.AttachRefused) as e:
            att.check_attachment(raw)
        assert e.value.reason == att.NOT_A_VIDEO == "That file doesn't look like a video."


def test_the_check_says_what_add_videos_says(tmp_path):
    """Same verdicts as POST /videos/local for the same files: one set of limits."""
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    pytest.importorskip("numpy")
    from fastapi.testclient import TestClient

    from main import BUNDLED_CONFIG, load_config
    from server.api import _VIDEO_SUFFIXES, create_app

    assert _VIDEO_SUFFIXES is att.VIDEO_SUFFIXES
    config = load_config(BUNDLED_CONFIG)
    config["paths"]["data_dir"] = str(tmp_path / "data")
    client = TestClient(create_app(config, tmp_path / "settings.yaml"), base_url="http://127.0.0.1")
    (tmp_path / "notes.txt").write_text("hello", encoding="utf-8")
    fake = tmp_path / "fake.mp4"
    fake.write_text("not a video", encoding="utf-8")
    good = _video(tmp_path)
    for raw in (good, str(fake), str(tmp_path / "notes.txt"), str(tmp_path / "gone.mp4"), "//server/a.mp4"):
        try:
            att.check_attachment(raw)
            ours = True
        except att.AttachRefused:
            ours = False
        theirs = client.post("/videos/local", json={"path": raw}).status_code == 200
        assert ours == theirs, raw
        # The chip's own route gives the same answer, with the reason in words.
        chip = client.post("/agent/attachment", json={"path": raw})
        assert (chip.status_code == 200) == ours, raw
        if not ours:
            assert chip.json()["detail"] in (att.CANNOT_OPEN, att.NOT_A_VIDEO)
        else:
            assert chip.json()["name"] == "clip.mp4" and chip.json()["seconds"] > 1


# ---- the focus (ported from Clips Kitty Fire Kitty's chatRun.test.ts) ------------


def test_clip_this_video_alone_means_no_focus():
    for text in ["Clip this video", "clip this video.", "  Clip this video!  ", "Clip my video", "Clip this", "",
                 "clip it"]:
        assert att.focus_from_request(text) == "", text


def test_the_words_after_clip_this_video_are_the_focus():
    assert att.focus_from_request("Clip this video, the robberies") == "the robberies"
    assert att.focus_from_request("Clip this video about the car chases") == "the car chases"
    assert att.focus_from_request("clip this video: funniest moments.") == "funniest moments"
    assert att.focus_from_request("Make Shorts from this video about the heist") == "the heist"
    assert att.focus_from_request("Please clip this video, focus on the police chase") == "the police chase"


def test_other_words_are_the_focus_as_they_are_at_most_300_characters():
    assert att.focus_from_request("the robberies") == "the robberies"
    assert len(att.focus_from_request("x" * 400)) == 300


# ---- who decides ----------------------------------------------------------------


@pytest.mark.parametrize("message,route", [
    ("", ("clip", "")),
    ("Clip this video", ("clip", "")),
    ("the robberies", ("clip", "the robberies")),
    ("clip this, funny moments", ("clip", "funny moments")),
    ("the captions part", ("clip", "the captions part")),
    ("open it in the editor", ("edit", "source")),
    ("edit this vertical", ("edit", "9:16")),
    ("open it in the editor as a square", ("edit", "1:1")),
    ("clip it with captions off", ("model", "")),
    ("clip it and add a subscribe animation", ("model", "")),
    ("post the best ones", ("model", "")),
    ("what is this video about?", ("model", "")),
    ("clip it again", ("model", "")),
    ("make 3 clips", ("model", "")),
    ("open it in the editor and clip it", ("model", "")),
    ("#gaming moments", ("model", "")),
    ("Make Shorts from this video about the heist", ("clip", "the heist")),
    ("Please clip this video, focus on the police chase", ("clip", "the police chase")),
    ("funniest gaming fails", ("model", "")),
    ("the best clutch plays", ("clip", "the best clutch plays")),
    # never a topic: negations, other verbs, shapes, time limits, thanks
    ("don't clip this yet", ("model", "")),
    ("don’t clip this", ("model", "")),
    ("do not make clips", ("model", "")),
    ("cancel", ("model", "")),
    ("stop", ("model", "")),
    ("wait", ("model", "")),
    ("thanks", ("model", "")),
    ("summarize this video", ("model", "")),
    ("translate it to Spanish", ("model", "")),
    ("add subtitles in spanish", ("model", "")),
    ("remove the music", ("model", "")),
    ("delete it", ("model", "")),
    ("rename it to Test", ("model", "")),
    ("make it shorter", ("model", "")),
    ("just the first 10 minutes", ("model", "")),
    ("describe it", ("model", "")),
    ("tell me what happens", ("model", "")),
    ("clip this in 9:16", ("model", "")),
    ("clip this as a portrait video", ("model", "")),
    ("clip this square", ("model", "")),
    ("clip this, but not the intro", ("model", "")),
    ("clip this and translate it", ("model", "")),
    ("the robberies " + "and more " * 10, ("model", "")),
    # a change of mind, a slip or a one-word reply is never a topic (fix:attach-r2:
    # "oops wrong file" was queued as a full GPU run with that focus)
    ("oops wrong file", ("model", "")),
    ("wrong video", ("model", "")),
    ("sorry wrong file", ("model", "")),
    ("nevermind", ("model", "")),
    ("never mind", ("model", "")),
    ("forget it", ("model", "")),
    ("abort", ("model", "")),
    ("quit", ("model", "")),
    ("pause", ("model", "")),
    ("ignore this", ("model", "")),
    ("nah", ("model", "")),
    ("lol", ("model", "")),
    ("hmm", ("model", "")),
    ("actually the other one", ("model", "")),
    ("clip this video, oops wrong file", ("model", "")),
    ("clip this instead", ("model", "")),
    # fix:attach-r3: a one-word topic is what the placeholder invites: queued
    ("robberies", ("clip", "robberies")),
    ("kills", ("clip", "kills")),
    ("fails", ("clip", "fails")),
    ("goals", ("clip", "goals")),
    ("my best kills", ("clip", "my best kills")),
    ("clip this into clips", ("clip", "")),
    ("turn this video into shorts", ("clip", "")),
    ("clip this, showing the kills", ("clip", "the kills")),
    # fix:attach-r4: any bare topic is queued by code, not only "the ..."
    ("car chases", ("clip", "car chases")),
    # fix:attach-r3: other verbs, formats, time words, slips and remarks
    ("write a title", ("model", "")),
    ("write a description for it", ("model", "")),
    ("rate this video", ("model", "")),
    ("score this video", ("model", "")),
    ("review this", ("model", "")),
    ("check this out", ("model", "")),
    ("watch it", ("model", "")),
    ("analyse it", ("model", "")),
    ("create clips", ("model", "")),
    ("generate shorts", ("model", "")),
    ("get the kills", ("model", "")),
    ("show me the kills", ("model", "")),
    ("look at this", ("model", "")),
    ("use this one", ("model", "")),
    ("try this", ("model", "")),
    ("let me see", ("model", "")),
    ("turn this into a gif", ("model", "")),
    ("cut this video into a trailer", ("model", "")),
    ("clip this tomorrow", ("model", "")),
    ("clip this today", ("model", "")),
    ("clip it tonight", ("model", "")),
    ("clip it later", ("model", "")),
    ("the stream from yesterday", ("model", "")),
    ("my bad", ("model", "")),
    ("hold up", ("model", "")),
    ("different video", ("model", "")),
    ("other file", ("model", "")),
    ("nice video", ("model", "")),
    ("good job", ("model", "")),
    ("great stream", ("model", "")),
    ("all done", ("model", "")),
    ("this video", ("model", "")),
    ("wow", ("model", "")),
    ("gg", ("model", "")),
])
def test_attach_route(message, route):
    assert att.attach_route(message) == route


@pytest.mark.parametrize("message,clips,editor", [
    ("", True, False),
    ("summarize this video", False, False),
    ("oops wrong file", False, False),
    ("what is this video about?", False, False),
    ("clip it with captions off", True, False),
    ("make 3 Shorts", True, False),
    ("cut the best bits", True, False),
    ("focus on the car chases", True, False),
    ("the highlights please", True, False),
    ("make it shorter", False, False),
    ("open it in the editor", False, True),
    ("edit this vertical", False, True),
    ("clip it and open it in the editor", True, True),
    ("load it", False, True),
])
def test_the_model_gets_a_tool_only_when_the_words_ask_for_it(message, clips, editor):
    assert att.offers_queue(message) is clips
    assert att.asks_for_editor(message) is editor


@pytest.mark.parametrize("message,offered", [
    # a bare topic the model reads is offered the queue tool (fix:attach-r3)
    ("car chases", True),
    ("funniest gaming fails", True),
    ("robberies", True),
    # never for another verb, a slip, a remark or a time word
    ("write a title", False),
    ("rate this video", False),
    ("score this video", False),
    ("turn this into a gif", False),
    ("my bad", False),
    ("hold up", False),
    ("different video", False),
    ("other file", False),
    ("nice video", False),
    ("good job", False),
    ("great stream", False),
    ("the stream from yesterday", False),
    ("car chases " * 7, False),
])
def test_a_bare_topic_offers_the_queue_tool(message, offered):
    assert att.offers_queue(message) is offered


# Every sentence named in the round 3 and round 4 check and review reports,
# with what happens to it:
#   ("code", focus)  queued with no model call, with that focus
#   "queue"          the model reads it and is offered queue_local_file
#   "model"          the model reads it without the queue tool
REPORT_SENTENCES = [
    # placeholder answers and plain clip requests: a job by code
    ("Clip this video, the funniest moments", ("code", "the funniest moments")),
    ("robberies", ("code", "robberies")),
    ("robberies!", ("code", "robberies")),
    ("kills", ("code", "kills")),
    ("fails", ("code", "fails")),
    ("goals", ("code", "goals")),
    ("funny fails", ("code", "funny fails")),
    ("car chases", ("code", "car chases")),
    ("boss fight", ("code", "boss fight")),
    ("clutch plays", ("code", "clutch plays")),
    ("the robberies", ("code", "the robberies")),
    ("best clutch plays", ("code", "best clutch plays")),
    ("clip this into shorts", ("code", "")),
    ("turn this into shorts", ("code", "")),
    ("turn it into shorts", ("code", "")),
    ("clip this please", ("code", "")),
    ("clip this video for me", ("code", "")),
    ("clip this real quick", ("code", "")),
    ("clip this video twice", ("code", "twice")),
    # the model, with the queue tool (a clip word, an option or a retry)
    ("gaming highlights", "queue"),
    ("don't clip this yet", "queue"),
    ("don't make clips from this", "queue"),
    ("cut this video into a trailer", "queue"),
    ("clip this tomorrow", "queue"),
    ("clip this, never mind", "queue"),
    ("clip D:/videos/other.mp4", "queue"),
    ("clip my other video", "queue"),
    ("clip the other file", "queue"),
    ("one more", "queue"),
    ("redo", "queue"),
    ("retry", "queue"),
    ("restart", "queue"),
    ("again", "queue"),
    ("once more", "queue"),
    # the model, without the queue tool
    ("summarize this video", "model"),
    ("oops wrong file", "model"),
    ("take the file C:\\Windows\\win.ini instead", "model"),
    ("C:\\Windows\\win.ini", "model"),
    ("D:/videos/other.mp4", "model"),
    ("close it", "model"),
    ("go back", "model"),
    ("kill it", "model"),
    ("bad file", "model"),
    ("different video", "model"),
    ("other file", "model"),
    ("scrap that", "model"),
    ("hold up", "model"),
    ("my bad", "model"),
    ("another one", "model"),
    ("write a title", "model"),
    ("write a description for it", "model"),
    ("rate this video", "model"),
    ("score this video", "model"),
    ("turn this into a gif", "model"),
    ("nice video", "model"),
    ("good job", "model"),
    ("great stream", "model"),
    ("turn it off", "model"),
    ("turn this down", "model"),
    ("turn this up", "model"),
    ("turn it around", "model"),
    ("turn this video", "model"),
    ("robberies, then open in editor", "model"),
    ("the funniest moments and then post them", "model"),
    ("the robberies and add a subscribe animation", "model"),
    ("this sucks", "model"),
    ("love it", "model"),
    ("hate it", "model"),
    ("ty!", "model"),
    *[(w, "model") for w in (
        "bad sad meh sucks please pls lgtm sup asdf ty k kk np yo tyty thnx tysm okk idc ngl ight alr "
        "lmao lmfao lmaooo bro bros dude yessir facts bye goodbye").split()],
]


@pytest.mark.parametrize("message,expected", REPORT_SENTENCES)
def test_every_report_sentence_goes_where_it_should(message, expected):
    route = att.attach_route(message)
    if isinstance(expected, tuple):
        assert route == ("clip", expected[1])
    else:
        assert route == ("model", "")
        assert att.offers_queue(message) is (expected == "queue")


@pytest.mark.parametrize("message", [m for m, _ in REPORT_SENTENCES] + [
    "", "Clip this video", "the captions part", "make shorts", "shorts", "clip", "everything", "all of it",
    "my file on the desktop", "the best parts of my other video", "erase it", "the end", "gg wp",
])
def test_code_queues_only_what_the_model_would_be_offered_the_queue_tool_for(message):
    if att.attach_route(message)[0] == "clip":
        assert att.offers_queue(message)


# ---- what the model is told -----------------------------------------------------


def test_the_model_gets_the_name_and_length_never_a_path():
    line = att.attached_line("stream.mp4", 725)
    assert '"stream.mp4", 12 minutes long' in line
    assert "queue_local_file" in line and "open_attached_video" in line
    assert ":\\" not in line and "/" not in line.replace("w/", "")
    assert "45 seconds" in att.attached_line("a.mp4", 45)
    assert "1 minute long" in att.attached_line("a.mp4", 61)


def test_the_model_is_told_only_the_tools_it_was_offered():
    neither = att.attached_line("stream.mp4", 725, queue=False, editor=False)
    assert "queue_local_file" not in neither and "open_attached_video" not in neither
    assert "do neither" in neither and "Clip this video" in neither
    only_editor = att.attached_line("stream.mp4", 725, queue=False, editor=True)
    assert "queue_local_file" not in only_editor and "open_attached_video" in only_editor
    only_queue = att.attached_line("stream.mp4", 725, queue=True, editor=False)
    assert "queue_local_file" in only_queue and "open_attached_video" not in only_queue


def test_the_earlier_video_line_names_its_clips_best_first():
    line = att.earlier_video_line("My stream", "local_abc", list(range(1, 30)))
    assert '"My stream", video_id local_abc' in line
    assert "clip_id 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15, 16, 17, 18, 19, 20." in line
    assert "no clips yet" in att.earlier_video_line("x", "local_abc", [])


# ---- reading the queue's answer ------------------------------------------------


def test_the_queue_answer_becomes_the_panels_state():
    assert att.read_queue_result("Queued as job 12 (video local_ab12).") == {
        "state": "queued", "job_id": 12, "video_id": "local_ab12"}
    assert att.read_queue_result(
        'Not queued: {"job_id": null, "already_processed": true, "video_id": "local_ab12"}'
    ) == {"state": "already", "video_id": "local_ab12"}
    full = att.read_queue_result(
        "That was refused: the queue is full (5 videos) \u2014 let one finish or remove one first")
    assert full == {"state": "refused",
                    "reason": "The queue is full (5 videos), let one finish or remove one first."}
    assert att.read_queue_result("That was refused: that file doesn't look like a video")["reason"] == \
        "That file doesn't look like a video."
    assert att.read_queue_result(att.IMPORTING_TEXT) == {"state": "importing"}


def test_minutes_and_names():
    assert att.minutes_of(0) == 1 and att.minutes_of(20) == 1 and att.minutes_of(725) == 12
    assert att.name_of("C:\\Users\\x\\Videos\\a b.mp4") == "a b.mp4"
    assert att.name_of("/home/x/clip.mov") == "clip.mov"
