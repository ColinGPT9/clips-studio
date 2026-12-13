"""A clip never ends on the first sound of the next word (#249).

Every render runs END_PAD (0.4 s) past a clip's end, because Whisper's word
ends run early. When the next word, often the next speaker's, starts inside
that pad, the clip ended on its first sound. The pad now stops WORD_GAP
before that word (render_opts["stop_by"], core/pipeline.py _word_stop). The
last word keeps up to MIN_PAD of tail, but a next word starting inside it stops
the clip ONSET_GAP before that word, never before the clip's own end.
"""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("numpy")        # core/pipeline.py imports analysis/fusion.py

from core import pipeline
from core.models import ClipCandidate, Segment

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "render_opts"


def _clip(start=100.0, end=110.0):
    return SimpleNamespace(start=start, end=end)


def _seg(start, end, words=None):
    return Segment(start=start, end=end, text="", words=words)


def _words(*starts):
    return [{"start": s, "end": s + 0.2, "word": "w"} for s in starts]


def test_a_next_word_right_at_the_end_plays_none_of_its_sound():
    segments = [_seg(105.0, 110.0, _words(105.0, 109.5)), _seg(110.02, 112.0, _words(110.02, 110.5))]
    assert pipeline._word_stop(_clip(), segments) == 10.0
    # Running speech, the next word starting at the very end: the clip's own end.
    segments = [_seg(105.0, 112.0, [{"start": 109.5, "end": 110.0, "word": "w"},
                                    {"start": 110.0, "end": 110.4, "word": "next"}])]
    assert pipeline._word_stop(_clip(), segments) == 10.0
    # Never before the clip's own end, even for a word Whisper starts just before it.
    segments = [_seg(105.0, 112.0, _words(105.0)), _seg(109.996, 112.0, _words(109.996))]
    assert pipeline._word_stop(_clip(), segments) == 10.0


def test_a_next_word_inside_the_least_pad_keeps_the_onset_gap():
    # Seen in a gym test clip: the next sentence's "I" 0.02 s after the end
    # played 0.12 s under the old 0.15 s floor.
    clip = _clip(11.48, 43.91)
    segments = [_seg(40.0, 43.91, _words(43.5)), _seg(43.93, 45.0, _words(43.93))]
    assert pipeline._word_stop(clip, segments) == pytest.approx(32.43)
    # 0.1 s after the end: the tail runs to 0.02 s before it.
    segments = [_seg(105.0, 110.0, _words(105.0)), _seg(110.1, 112.0, _words(110.1))]
    assert pipeline._word_stop(_clip(), segments) == pytest.approx(10.08)
    # Every stop keeps at least ONSET_GAP before the next word, and the stop
    # only grows as the word moves away.
    last = None
    for hundredths in range(0, 50):
        nxt = 110.0 + hundredths / 100
        stop = pipeline._word_stop(_clip(), [_seg(nxt, 112.0, _words(nxt))])
        stop = 10.4 if stop is None else stop
        assert stop >= 10.0
        assert stop == 10.0 or 100.0 + stop <= nxt - pipeline.ONSET_GAP + 1e-6
        assert last is None or stop >= last - 1e-9
        last = stop


def test_the_clips_own_last_word_with_no_length_is_not_the_next_word():
    """Whisper often gives a segment's last word no length at the segment's
    end ("sir." at 593.96-593.96): its sound runs past the end, the case the
    pad is for, so the pad stays."""
    last = {"start": 110.0, "end": 110.0, "word": "sir."}
    segments = [_seg(105.0, 110.0, [{"start": 109.5, "end": 109.9, "word": "Yes,"}, last])]
    assert pipeline._word_stop(_clip(), segments) is None
    # Followed closely by a real next word: that word is the one that counts.
    segments.append(_seg(110.3, 112.0, _words(110.3)))
    assert pipeline._word_stop(_clip(), segments) == pytest.approx(10.2)
    # A segment without word timings that ends right at the end is the clip's too.
    assert pipeline._word_stop(_clip(), [_seg(110.0, 110.0)]) is None


def test_a_next_word_inside_the_pad_shortens_it_to_a_gap_before_the_word():
    segments = [_seg(105.0, 110.0, _words(105.0)), _seg(110.3, 112.0, _words(110.3))]
    assert pipeline._word_stop(_clip(), segments) == pytest.approx(10.2)


def test_a_next_word_past_the_pad_changes_nothing():
    segments = [_seg(105.0, 110.0, _words(105.0)), _seg(110.6, 112.0, _words(110.6))]
    assert pipeline._word_stop(_clip(), segments) is None
    # Exactly where the pad would end anyway: nothing to save either.
    segments = [_seg(105.0, 110.0, _words(105.0)), _seg(110.5, 112.0, _words(110.5))]
    assert pipeline._word_stop(_clip(), segments) is None


def test_no_next_word_keeps_the_pad():
    assert pipeline._word_stop(_clip(), [_seg(105.0, 110.0, _words(105.0, 109.0))]) is None
    assert pipeline._word_stop(_clip(), []) is None


def test_a_segment_without_word_timings_counts_by_its_start():
    segments = [_seg(105.0, 110.0), _seg(110.3, 112.0)]
    assert pipeline._word_stop(_clip(), segments) == pytest.approx(10.2)


def test_a_word_over_the_end_is_not_the_next_word():
    # "over" starts before the end and runs past it: already cut by the end.
    segments = [_seg(105.0, 111.0, _words(105.0, 109.9, 110.25))]
    assert pipeline._word_stop(_clip(), segments) == pytest.approx(10.15)


def test_the_stop_is_floored_to_a_hundredth_like_a_sport_stop():
    segments = [_seg(110.257, 112.0, _words(110.257))]
    assert pipeline._word_stop(_clip(), segments) == 10.15


def test_the_render_cuts_where_the_stop_says(tmp_path, monkeypatch):
    """_render_files honours it as it does a sport's stop: a stop at the end
    is the least pad, never the whole one back."""
    cut: list = []
    monkeypatch.setattr(pipeline, "cut_clip",
                        lambda _s, c, output, **_k: cut.append(round(c.end, 2)) or Path(output).write_bytes(b"cut"))
    config = {"clips": {"captions": False, "outro": False, "vertical": False}, "paths": {"data_dir": str(tmp_path)}}
    for next_word in (110.02, 110.3, 111.0):
        segments = [_seg(105.0, 110.0, _words(105.0)), _seg(next_word, 112.0, _words(next_word))]
        candidate = ClipCandidate(start=100.0, end=110.0, score=80)
        stop = pipeline._word_stop(candidate, segments)
        pipeline._render_files(tmp_path / "source.mp4", candidate, segments, tmp_path / "clips", config,
                               {"stop_by": stop} if stop is not None else None)
    assert cut == [110.0, 110.2, 110.4]


def test_the_snapshot_case_is_what_the_rule_gives_for_the_shared_transcript():
    shared = json.loads((FIXTURES / "_shared.json").read_text(encoding="utf-8"))
    case = json.loads((FIXTURES / "next_word_stop.json").read_text(encoding="utf-8"))
    segments = [Segment(**s) for s in shared["segments"]]
    assert pipeline._word_stop(ClipCandidate(**shared["candidate"]), segments) == case["render_opts"]["stop_by"]


def test_the_editor_cut_matches_the_render(tmp_path):
    from core.pipeline import END_PAD
    from kitty_editor import fastbase

    row = {"start_s": 100.0, "end_s": 110.0}
    segments = [_seg(110.3, 112.0, _words(110.3))]
    stop = pipeline._word_stop(_clip(), segments)
    assert fastbase.window(row, {"stop_by": stop}, {"clips": {}}) == (100.0, pytest.approx(10.2))
    assert fastbase.window(row, {}, {"clips": {}}) == (100.0, pytest.approx(10.0 + END_PAD))


def _rerender(db, tmp_path, monkeypatch, render_opts: dict, segments: list, edits: list) -> list:
    from server.jobs import Worker

    db.conn.execute("INSERT INTO videos (video_id, title, status, created_at, updated_at) "
                    "VALUES ('v1', 't', 'done', '2026-01-01', '2026-01-01')")
    db.conn.execute("INSERT INTO clips (video_id, start_s, end_s, score, scores, render_opts, created_at) "
                    "VALUES ('v1', 100.0, 110.0, 90, '{}', ?, '2026-01-01')", (json.dumps(render_opts),))
    db.conn.commit()
    clip_id = db.conn.execute("SELECT id FROM clips").fetchone()["id"]
    (tmp_path / "downloads").mkdir()
    (tmp_path / "downloads" / "v1.mp4").write_bytes(b"source")
    (tmp_path / "transcripts").mkdir()
    (tmp_path / "transcripts" / "v1.json").write_text(
        json.dumps({"segments": [{"start": s.start, "end": s.end, "text": "", "words": s.words} for s in segments]}),
        encoding="utf-8")
    seen: list = []

    def capture(_source, candidate, _segments, _clip_dir, _config, opts, _lang):
        seen.append(((candidate.start, candidate.end), opts.get("stop_by")))
        raise RuntimeError("stop before any file is made")

    monkeypatch.setattr(pipeline, "_render_files", capture)
    # Its sound: the last word has ended at the transcript's end.
    monkeypatch.setattr(pipeline, "_end_dip", lambda _path, t: t)
    job = SimpleNamespace(config={"paths": {"data_dir": str(tmp_path)}})
    for edit in edits:
        with pytest.raises(RuntimeError, match="stop before"):
            Worker._rerender_clip(job, db, {"clip_id": clip_id, **edit})
    return seen


def test_a_rerender_works_the_stop_out_for_the_clip_as_it_is_now(db, tmp_path, monkeypatch):
    segments = [_seg(105.0, 110.0, _words(105.0, 109.5)), _seg(110.2, 113.0, _words(110.2, 111.0, 112.0))]
    seen = _rerender(db, tmp_path, monkeypatch, {"stop_by": 10.1}, segments,
                     [{}, {"end": 108.0}, {"end": 110.9}, {"start": 102.0}])
    assert seen == [
        ((100.0, 110.0), 10.15),    # worked out again: the next word at 110.2, the least pad
        ((100.0, 108.0), None),     # trimmed: the next word is "w" at 109.5, past the pad
        ((100.0, 110.9), 10.98),    # grown over a word: the next one is at 111.0, the onset gap
        ((102.0, 110.0), 8.15),     # the start moved: counted from the new start
    ]


def test_a_rerender_of_a_whole_or_sport_clip_gets_no_word_stop(db, tmp_path, monkeypatch):
    segments = [_seg(110.02, 112.0, _words(110.02))]
    assert _rerender(db, tmp_path, monkeypatch, {"whole": True}, segments, [{}]) == [((100.0, 110.0), None)]


def test_a_rerender_of_a_sport_clip_keeps_its_own_stop(db, tmp_path, monkeypatch):
    segments = [_seg(110.02, 112.0, _words(110.02))]
    assert _rerender(db, tmp_path, monkeypatch, {"sport": "soccer"}, segments, [{}]) == [((100.0, 110.0), None)]


def test_a_plain_run_saves_the_stop_only_on_the_clip_whose_next_word_is_close(monkeypatch, tmp_path, db):
    """Through process_video: of two clips, only the one followed at once by
    the next word gets a stop; a whole-video clip never does."""
    pytest.importorskip("cv2")
    pytest.importorskip("PIL")
    from analysis.metadata import ClipMetadata
    from core.models import DownloadedVideo
    from main import BUNDLED_CONFIG, load_config

    source = tmp_path / "stream.mp4"
    source.write_bytes(b"not really a video")
    video = DownloadedVideo(video_id="vid001", title="Stream", path=source, duration=600.0)
    segments = [_seg(10.0, 20.0, _words(10.0, 19.0)), _seg(20.05, 25.0, _words(20.05, 24.0)),
                _seg(40.0, 50.0, _words(40.0, 49.0)), _seg(52.0, 55.0, _words(52.0))]
    monkeypatch.setattr(pipeline, "_cached_or_download", lambda *_a, **_k: video)
    monkeypatch.setattr(pipeline, "transcribe", lambda *_a, **_k: segments)
    monkeypatch.setattr("transcription.transcriber.detected_language", lambda *_a, **_k: "en")
    monkeypatch.setattr("video.encoding.source_codec", lambda _p: "h264")
    monkeypatch.setattr("analysis.audio_features.extract_audio_features", lambda _p: {})
    monkeypatch.setattr("analysis.visual_features.extract_visual_features", lambda _p: {})
    monkeypatch.setattr("analysis.hype.audience_signals", lambda *_a, **_k: (None, None))
    monkeypatch.setattr(pipeline, "_with_usable_model", lambda cfg: cfg)
    monkeypatch.setattr(pipeline, "create_backend", lambda cfg: object())
    monkeypatch.setattr(pipeline, "clip_direction", lambda *_a, **_k: None)
    monkeypatch.setattr(pipeline, "_whole_duration", lambda path: 600.0, raising=False)
    found = [ClipCandidate(start=10.0, end=20.0, score=90), ClipCandidate(start=40.0, end=50.0, score=80)]
    monkeypatch.setattr(pipeline, "find_clips", lambda *_a, **_k: (list(found), []))
    monkeypatch.setattr(pipeline, "_refine_windows", lambda _p, candidates, *_a: candidates)
    monkeypatch.setattr(pipeline, "generate_metadata_batch",
                        lambda candidates, *_a, **_k: [ClipMetadata("t", "d") for _ in candidates])
    seen: dict = {}

    def render(_source, candidate, _segments, _clip_dir, _config, opts, *_a, **_k):
        seen[(candidate.start, candidate.end)] = (opts or {}).get("stop_by")
        raise RuntimeError("stop before any file is made")

    monkeypatch.setattr(pipeline, "_render_files", render)
    asked: list = []
    monkeypatch.setattr(pipeline, "_end_dip", lambda path, t: (asked.append((path, t)), t)[1])

    def run(**clips):
        config = load_config(BUNDLED_CONFIG)
        config["paths"]["data_dir"] = str(tmp_path / "data")
        config["clips"].update({"captions": False, **clips})
        config.setdefault("video", {})["parallel_renders"] = 1
        seen.clear()
        with pytest.raises(Exception, match=r"stop before|clip"):
            pipeline.process_video("local:stream", config, db, force=True)
        return dict(seen)

    assert run() == {(10.0, 20.0): 10.03, (40.0, 50.0): None}
    # The next word 0.05 s on leaves no room: the sound of the source was asked.
    assert asked == [(source, 20.0)]
    monkeypatch.setattr(pipeline, "_end_dip", lambda path, t: None)
    assert run()[(10.0, 20.0)] == pytest.approx(10.0 + pipeline.END_TAIL)
    whole = run(whole=True)
    assert whole and all(stop is None for stop in whole.values())


# ---- a last word Whisper squashed onto the next one: the audio decides ------


def _squashed(end=110.0):
    """A sentence whose last word Whisper gave 0.02 s, the next word 0.02 s on
    (seen in a test video: "roof." 251.12-251.14, "Okay," 251.16)."""
    return [_seg(105.0, end, [{"start": 109.0, "end": end - 0.02, "word": " the"},
                              {"start": end - 0.02, "end": end, "word": " roof."}]),
            _seg(end + 0.02, end + 0.6, [{"start": end + 0.02, "end": end + 0.14, "word": " Okay,"}])]


def test_a_squashed_last_word_stops_at_the_quietest_moment_of_the_pad():
    asked = []

    def quiet(t0, t1):
        asked.append((t0, t1))
        return 110.24
    assert pipeline._word_stop(_clip(), _squashed(), quiet=quiet) == pytest.approx(10.24)
    assert asked == [(110.0, pytest.approx(110.0 + pipeline.END_PAD))]


def test_the_quiet_stop_stays_inside_the_pad_and_never_before_the_end():
    assert pipeline._word_stop(_clip(), _squashed(), quiet=lambda a, b: 109.5) == 10.0
    assert pipeline._word_stop(_clip(), _squashed(), quiet=lambda a, b: 111.0) == pytest.approx(10.4)


def test_with_no_audio_a_squashed_word_keeps_the_word_rule():
    assert pipeline._word_stop(_clip(), _squashed(), quiet=lambda a, b: None) == 10.0
    assert pipeline._word_stop(_clip(), _squashed()) == 10.0


def test_a_last_word_with_its_length_never_asks_the_audio():
    segments = [_seg(105.0, 110.0, _words(105.0, 109.8)), _seg(110.02, 112.0, _words(110.02))]

    def quiet(t0, t1):
        raise AssertionError("asked")
    assert pipeline._word_stop(_clip(), segments, quiet=quiet) == 10.0
    # Nor a squashed word whose next word is further than the least pad.
    segments = [_seg(105.0, 110.0, [{"start": 109.99, "end": 110.0, "word": "w"}]),
                _seg(110.3, 112.0, _words(110.3))]
    assert pipeline._word_stop(_clip(), segments, quiet=quiet) == pytest.approx(10.2)


def test_a_squashed_word_with_the_next_word_a_little_on_keeps_the_word_rule():
    """Seen in a test video: "buddy." 213.28-213.36, "You" 213.46. The
    quietest moment of the pad fell inside "you"; the word rule stops just
    before it."""
    segments = [_seg(105.0, 110.0, [{"start": 109.92, "end": 110.0, "word": " buddy."}]),
                _seg(110.1, 112.0, [{"start": 110.1, "end": 110.2, "word": " You"}])]

    def quiet(t0, t1):
        raise AssertionError("asked")
    assert pipeline._word_stop(_clip(), segments, quiet=quiet) == pytest.approx(10.08)
    # Right on the end (at most SQUASHED_NEXT on), the audio still decides.
    segments[1] = _seg(110.04, 112.0, [{"start": 110.04, "end": 110.2, "word": " You"}])
    assert pipeline._word_stop(_clip(), segments, quiet=lambda a, b: 110.03) == pytest.approx(10.03)


def test_quietest_finds_the_quiet_frame_in_real_audio(tmp_path):
    """FFmpeg makes 0.3 s of tone, 0.06 s of silence, 0.3 s of tone; the
    quietest frame is inside the silence."""
    import subprocess

    from core.binaries import ffmpeg
    try:
        exe = ffmpeg()
    except Exception:
        pytest.skip("no FFmpeg")
    wav = tmp_path / "a.wav"
    expr = r"if(between(t\,0.30\,0.36)\,0\,0.5*sin(2*PI*440*t))"
    try:
        r = subprocess.run([exe, "-v", "error", "-f", "lavfi", "-i", f"aevalsrc={expr}:s=16000:d=0.66",
                            str(wav)], capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        pytest.skip("no FFmpeg")
    if r.returncode != 0:
        pytest.skip("FFmpeg can't make the test sound")
    t = pipeline._quietest(wav, 0.1, 0.6)
    assert t is not None and 0.29 <= t <= 0.36
    assert pipeline._quietest(tmp_path / "missing.wav", 0.0, 0.4) is None


def _no_room(gap=0.0, length=0.3):
    """The clip's last word ends at 110.0 and the next word starts `gap` on
    (seen in a test video: "waterfall!" ends at 227.16 and "Not" starts there,
    while the word's sound runs to 227.36)."""
    return [_seg(105.0, 110.0, [{"start": 109.7, "end": 110.0, "word": " waterfall!"}]),
            _seg(110.0 + gap, 112.0, [{"start": 110.0 + gap, "end": 110.0 + gap + length, "word": " Not"}])]


def test_with_no_room_the_clip_stops_where_the_last_words_sound_ends():
    asked = []

    def dip(t):
        asked.append(t)
        return 110.22
    assert pipeline._word_stop(_clip(), _no_room(), dip=dip) == pytest.approx(10.22)
    assert asked == [110.0]
    # A next word 0.06 s on leaves less than NO_ROOM: the sound decides too.
    assert pipeline._word_stop(_clip(), _no_room(0.06), dip=dip) == pytest.approx(10.22)


def test_with_no_gap_in_the_sound_the_last_word_keeps_a_short_tail():
    assert pipeline._word_stop(_clip(), _no_room(), dip=lambda t: None) == pytest.approx(10.0 + pipeline.END_TAIL)


def test_a_last_word_already_ended_keeps_the_word_rule():
    # _end_dip gives the end itself when the sound has stopped there.
    assert pipeline._word_stop(_clip(), _no_room(), dip=lambda t: t) == 10.0
    assert pipeline._word_stop(_clip(), _no_room(0.06), dip=lambda t: t) == pytest.approx(10.04)
    # Never before the word rule, never past the pad.
    assert pipeline._word_stop(_clip(), _no_room(), dip=lambda t: 109.0) == 10.0
    assert pipeline._word_stop(_clip(), _no_room(), dip=lambda t: 111.0) == pytest.approx(10.4)


def test_with_room_before_the_next_word_the_sound_is_never_asked():
    def dip(t):
        raise AssertionError("asked")
    # 0.12 s on: the word rule leaves 0.10 s of tail, NO_ROOM.
    assert pipeline._word_stop(_clip(), _no_room(0.12), dip=dip) == pytest.approx(10.1)
    assert pipeline._word_stop(_clip(), _no_room(0.2), dip=dip) == pytest.approx(10.15)
    # Without the sound (no dip given) a plain call keeps the word rule.
    assert pipeline._word_stop(_clip(), _no_room()) == 10.0


def test_a_next_word_with_no_length_never_asks_the_sound():
    """Seen in a test video: "style." ends at 307.83 and "I", "don't", "like"
    all sit at 307.83 with no length: the sound past the end is those words."""
    def dip(t):
        raise AssertionError("asked")
    segments = [_seg(105.0, 110.0, [{"start": 109.7, "end": 110.0, "word": " style."}]),
                _seg(110.0, 112.0, [{"start": 110.0, "end": 110.0, "word": " I"},
                                    {"start": 110.0, "end": 110.08, "word": " that"}])]
    assert pipeline._word_stop(_clip(), segments, dip=dip) == 10.0


def test_a_squashed_last_word_keeps_the_quiet_stop_before_the_sound_rule():
    def dip(t):
        raise AssertionError("asked")
    assert pipeline._word_stop(_clip(), _squashed(), quiet=lambda a, b: 110.24, dip=dip) == pytest.approx(10.24)


def _sound(tmp_path, expr, seconds=1.0):
    import subprocess

    from core.binaries import ffmpeg
    try:
        exe = ffmpeg()
    except Exception:
        pytest.skip("no FFmpeg")
    wav = tmp_path / "a.wav"
    try:
        r = subprocess.run([exe, "-y", "-v", "error", "-f", "lavfi", "-i", f"aevalsrc={expr}:s=16000:d={seconds}",
                            str(wav)], capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        pytest.skip("no FFmpeg")
    if r.returncode != 0:
        pytest.skip("FFmpeg can't make the test sound")
    return wav


def test_end_dip_finds_the_gap_after_the_last_words_sound(tmp_path):
    """The word's sound runs 0.2 s past the transcript's end (0.5 s), then
    0.06 s of silence, then the next word."""
    wav = _sound(tmp_path, r"if(between(t\,0.70\,0.76)\,0\,0.5*sin(2*PI*440*t))")
    t = pipeline._end_dip(wav, 0.5)
    assert t is not None and 0.69 <= t <= 0.76


def test_end_dip_gives_the_end_when_the_word_has_already_stopped(tmp_path):
    wav = _sound(tmp_path, r"if(between(t\,0.5\,0.6)\,0\,0.5*sin(2*PI*440*t))")
    assert pipeline._end_dip(wav, 0.5) == 0.5
    # A much louder sound after the end is the next word starting.
    wav = _sound(tmp_path, r"if(lt(t\,0.5)\,0.02\,0.9)*sin(2*PI*440*t)")
    assert pipeline._end_dip(wav, 0.5) == 0.5


def test_end_dip_without_a_gap_or_audio_is_none(tmp_path):
    wav = _sound(tmp_path, r"0.5*sin(2*PI*440*t)")
    assert pipeline._end_dip(wav, 0.5) is None
    assert pipeline._end_dip(tmp_path / "missing.wav", 0.5) is None


# ---- a new sound inside the pad that the transcript does not hold ---------


def test_a_new_sound_in_the_pad_stops_the_clip_in_the_gap_before_it():
    """Whisper left the next words out ("Okay, perfect." then "Let me take
    this one off" missing): the pad played them, so the sound decides."""
    segments = [_seg(105.0, 110.0, _words(105.0, 109.0))]
    assert pipeline._word_stop(_clip(), segments) is None
    assert pipeline._word_stop(_clip(), segments, resume=lambda t: 110.04) == pytest.approx(10.04)
    assert pipeline._word_stop(_clip(), segments, resume=lambda t: None) is None
    # Never before the clip's own end, and never past the pad.
    assert pipeline._word_stop(_clip(), segments, resume=lambda t: 109.5) == pytest.approx(10.0)
    assert pipeline._word_stop(_clip(), segments, resume=lambda t: 110.5) is None


def test_the_new_sound_never_gives_a_later_stop_than_the_word_rule():
    segments = [_seg(110.3, 112.0, _words(110.3))]
    stop = pipeline._word_stop(_clip(), segments)
    assert stop == pytest.approx(10.2)
    assert pipeline._word_stop(_clip(), segments, resume=lambda t: 110.25) == pytest.approx(10.2)
    assert pipeline._word_stop(_clip(), segments, resume=lambda t: 110.08) == pytest.approx(10.08)


def test_next_sound_finds_the_gap_before_a_new_sound(tmp_path):
    """A word to 0.5 s, 0.1 s of silence, then the next sound."""
    wav = _sound(tmp_path, r"if(between(t\,0.5\,0.6)\,0\,0.5*sin(2*PI*440*t))")
    t = pipeline._next_sound(wav, 0.5)
    assert t is not None and 0.5 <= t < 0.6


def test_next_sound_picks_the_real_pause_after_a_short_dip(tmp_path):
    """A soft dip right at the word's end (0.50-0.54), a little more of it,
    then the real pause (0.58-0.70) before the next sound: the stop is in
    the pause, not on the word's end ("way," then "but")."""
    expr = (r"if(lt(t\,0.5)\,0.5*sin(2*PI*440*t)\,if(lt(t\,0.54)\,0.02*(random(0)-0.5)\,"
            r"if(lt(t\,0.58)\,0.04*sin(2*PI*440*t)\,if(lt(t\,0.70)\,0\,0.5*sin(2*PI*440*t)))))")
    wav = _sound(tmp_path, expr)
    t = pipeline._next_sound(wav, 0.5)
    assert t is not None and 0.58 <= t < 0.70


def test_next_sound_is_none_when_the_speaker_goes_quiet_or_never_stops(tmp_path):
    wav = _sound(tmp_path, r"if(lt(t\,0.5)\,0.5*sin(2*PI*440*t)\,0)")
    assert pipeline._next_sound(wav, 0.5) is None
    wav = _sound(tmp_path, r"0.5*sin(2*PI*440*t)")
    assert pipeline._next_sound(wav, 0.5) is None
    assert pipeline._next_sound(tmp_path / "missing.wav", 0.5) is None
