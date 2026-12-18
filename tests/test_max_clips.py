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
