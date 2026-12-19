"""Max clips (#258): an upper limit on how many clips one video gives.

Auto (no number) keeps every clip that passes the quality bar, as before. A
number keeps only that many, the highest-scoring, and the others are never
rendered. Every door a job comes in by (POST /jobs, the batch, a file, a
queued job's settings, a watched channel, Make clips again) holds the number
to 1-50 in one place, server/api.py's _process_options.
"""

import pytest

pytest.importorskip("fastapi")
from server import api
from server.jobs import apply_max_clips


@pytest.mark.parametrize("asked, held", [(1, 1), (7, 7), (10, 10), (25, 25), (50, 50), (99, 50),
                                         (0, 1), (-3, 1)])
def test_every_door_holds_the_number_to_one_to_fifty(asked, held):
    assert api.MAX_CLIPS_LIMIT == 50
    for body in (api.JobIn(url="u", max_clips=asked), api.JobPatch(max_clips=asked),
                 api.BatchItemIn(url="u", max_clips=asked), api.LocalVideoIn(path="p", max_clips=asked),
                 api.RemakeIn(max_clips=asked)):
        assert api._process_options(body)["max_clips"] == held


def test_auto_sends_nothing_and_a_cleared_limit_goes_back_to_auto():
    # Auto: no number in the job, so the worker leaves the config alone.
    assert "max_clips" not in api._process_options(api.JobIn(url="u"))
    # A queued job set to Auto again: the panel clears the key.
    kept = api._process_options(api.JobPatch(clear=["max_clips"]), into={"url": "u", "max_clips": 5})
    assert "max_clips" not in kept


def test_a_job_limit_sets_the_config_and_keeps_ranking_batched():
    cfg = {"clips": {"max_clips_per_video": 0}, "scoring": {"rerank_pool": 8}}
    apply_max_clips(cfg, 3)
    assert cfg["clips"]["max_clips_per_video"] == 3 and cfg["scoring"]["rerank_pool"] == 8
    cfg = {"clips": {"max_clips_per_video": 0}, "scoring": {"rerank_pool": 8}}
    apply_max_clips(cfg, 10)
    assert cfg["clips"]["max_clips_per_video"] == 10 and cfg["scoring"]["rerank_pool"] == 10  # as before
    cfg = {"clips": {"max_clips_per_video": 0}}
    apply_max_clips(cfg, 40)
    # 40 clips are still ranked 10 at a time, not in one call over all 40.
    assert cfg["clips"]["max_clips_per_video"] == 40 and cfg["scoring"]["rerank_pool"] == 10


# ---- the engine keeps the highest-scoring and renders no others ----------------------


def _signals(length):
    """Noise from integer arithmetic (the same on every machine), with a dozen
    audio peaks of growing strength, so the run finds many clips."""
    import numpy

    def noise(n, seed):
        out, x = [], seed
        for _ in range(n):
            x = (1103515245 * x + 12345) % 2147483648
            out.append(x / 2147483648)
        return numpy.array(out)

    spike = noise(length, 7)
    for k, t in enumerate(range(60, length - 60, 90)):
        spike[t:t + 3] = 2.0 + 0.1 * k
    return {"spike": spike}, {"motion": noise(length, 11)}


def _config(max_clips):
    return {
        "clips": {"min_duration": 10, "max_duration": 60, "min_score": 40, "max_clips_per_video": max_clips},
        "analysis": {"chunk_seconds": 600, "chunk_overlap_seconds": 30, "long_video_threshold_seconds": 3600,
                     "max_overlap": 0.3, "max_text_similarity": 0.8, "max_segment_reuse": 0.5},
        "scoring": {"rerank_pool": 0, "read_screen": False, "look_at_game": False},
        "tracking": {"detector": "yolov8n-pose.pt"},
    }


class _Says:
    def generate(self, *_a, **_k):
        return "{}"


def test_the_limit_keeps_the_top_scores_and_the_rest_are_over_limit(monkeypatch):
    pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    from analysis import fusion, highlights
    from core.models import ClipCandidate, Segment

    length = 1500
    picks = [(100.0 + 120 * k, 130.0 + 120 * k, 45 + 4 * k) for k in range(10)]
    monkeypatch.setattr(highlights, "find_highlights", lambda *_a, **_k: (
        [ClipCandidate(start=a, end=b, score=s, hook="h", reason="r") for a, b, s in picks], []))
    monkeypatch.setattr(highlights, "score_windows", lambda _s, _l, wins, **_k: [
        ClipCandidate(start=a, end=b, score=60, hook="w", source="signal") for a, b in wins])
    monkeypatch.setattr(fusion, "reaction_for_window", lambda *_a, **_k: 0.5)
    segments = [Segment(start=float(s), end=float(s + 5), text=f"line {s} of a chat") for s in range(0, length, 5)]

    def run(limit):
        return fusion.find_clips("vod.mp4", segments, _Says(), _config(limit), signals=_signals(length),
                                 measure_reaction=False)

    auto, _ = run(0)
    assert len(auto) > 4  # Auto: everything over the bar, unchanged
    kept, rejected = run(4)
    assert len(kept) == 4
    # The kept ones are Auto's four best, and nothing kept scores under a clip left out.
    best = sorted(auto, key=lambda c: c.score, reverse=True)[:4]
    assert sorted((c.start, c.end) for c in kept) == sorted((c.start, c.end) for c in best)
    left_out = [r.candidate for r in rejected if r.reason == "over_limit"]
    assert left_out and min(c.score for c in kept) >= max(c.score for c in left_out)


# ---- Longform Highlights is one video: a job's cap never shrinks it ------------------


def _longform_limit(monkeypatch, tmp_path, db, mode, max_clips):
    """The max_clips_per_video Longform hands the scorer for a job that asked
    for `max_clips`. Download, transcription and the scorer are stubbed."""
    pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    import analysis.fusion as fusion
    import core.pipeline as pipeline
    import llm.registry as registry
    import transcription.transcriber as transcriber
    from core.models import DownloadedVideo
    from longform import process as longform

    source = tmp_path / "talk.mp4"
    source.write_bytes(b"not really a video")
    monkeypatch.setattr(pipeline, "_cached_or_download", lambda *_a, **_k: DownloadedVideo(
        video_id="local_talk", title="Talk", path=source, duration=600.0))
    monkeypatch.setattr(pipeline, "convert_slow_source", lambda *_a, **_k: None)
    monkeypatch.setattr(transcriber, "transcribe", lambda *_a, **_k: [])
    monkeypatch.setattr(registry, "create_backend", lambda *_a, **_k: _Says())
    seen = {}

    def find(_path, _segments, _llm, cfg, **_kw):
        seen["limit"] = cfg["clips"].get("max_clips_per_video")
        return [], []

    monkeypatch.setattr(fusion, "find_clips", find)
    config = {"clips": {"captions": False, "max_clips_per_video": 0}, "paths": {"data_dir": str(tmp_path)},
              "whisper": {"model": "tiny", "device": "cpu"}, "llm": {}, "scoring": {"rerank_pool": 8}}
    apply_max_clips(config, max_clips)  # as the worker does for the job's copy
    longform.process_longform("local:talk", config, db, {"mode": mode})
    return seen["limit"], config


def test_highlights_ignores_a_jobs_max_clips(monkeypatch, tmp_path, db):
    limit, config = _longform_limit(monkeypatch, tmp_path, db, "highlights", 2)
    assert limit == 0  # every moment over the bar, not the top two
    assert config["clips"]["max_clips_per_video"] == 2  # only Longform's own copy changes


def test_longform_separate_clips_keep_the_jobs_max_clips(monkeypatch, tmp_path, db):
    limit, _config = _longform_limit(monkeypatch, tmp_path, db, "short_clips", 2)
    assert limit == 2


# ---- the screens: a hidden field sends nothing, and no screen caps without a field ----
# There is no React test harness, so what the screens must keep doing is
# checked in their source, as tests/test_ui_remake.py does.


def _ui(relative):
    from pathlib import Path

    return (Path(__file__).resolve().parent.parent / "ui" / "src" / "renderer" / "src" / relative).read_text(
        encoding="utf-8")


def test_a_hidden_max_clips_is_never_sent():
    field = _ui("components/queue/MaxClipsField.tsx")
    assert "export function withoutUnusedMaxClips" in field
    assert "if (o.max_clips !== undefined && maxClipsApplies(o)) return o" in field
    add = _ui("components/queue/AddVideos.tsx")
    # Both ways Add videos queues a video drop a Max clips its field hides.
    assert "...withoutUnusedMaxClips(s.options)" in add and "...withoutUnusedMaxClips(slot.options)" in add
    assert "url: s.url.trim(), ...s.options" not in add
    assert "source_url: slot.sourceUrl?.trim() ?? '',\n            ...slot.options," not in add
    watch = _ui("pages/Watch.tsx")
    assert "options: withoutUnusedMaxClips(addClip)" in watch
    panel = _ui("components/queue/QueueItemSettings.tsx")
    assert "if (maxClips !== undefined && maxClipsShown) patch.max_clips = maxClips" in panel
    assert "{maxClipsShown && (" in panel
    # A watched channel on the Stream highlights preset counts as Highlights.
    assert ": channel?.presetLongformMode" in panel
    assert "presetLongformMode: automation.presets.find(" in _ui("components/watch/WatchCard.tsx")


def test_the_remembered_limit_is_only_where_its_field_is():
    add = _ui("components/queue/AddVideos.tsx")
    seed = add[add.index("export function seedOptions()"):add.index("export function rememberedMaxClips()")]
    # AI Chat and the Connected accounts card start from seedOptions() and
    # show no Max clips, so it never carries one.
    assert "max_clips" not in seed and "PREF.max_clips" not in seed
    assert "max_clips: rememberedMaxClips()" in add  # Add videos' new rows
    assert "max_clips: rememberedMaxClips()" in _ui("pages/Watch.tsx")  # adding a watched channel
    assert "rememberedMaxClips" not in _ui("components/Assistant.tsx")
    assert "rememberedMaxClips" not in _ui("components/ConnectedAccountsCard.tsx")
