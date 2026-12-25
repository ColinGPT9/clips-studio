"""One job that runs although the queue is stopped (core/queue.py allow_solo),
for a watched channel that works with nobody at the PC."""

from core import queue
from core.state import StateDB


def _db(tmp_path) -> StateDB:
    return StateDB(tmp_path / "state.db")


def _claim(d):
    """What the worker does (server/jobs.py run)."""
    alone = queue.solo(d) if queue.is_paused(d) else None
    return None if alone == () else d.claim_next_job(ids=alone)


def test_only_that_job_runs_and_the_others_stay_waiting(tmp_path):
    d = _db(tmp_path)
    staged = [queue.enqueue(d, "process", {"url": f"u{i}"}, video_id=f"v{i}") for i in range(2)]
    mine = queue.enqueue(d, "process", {"url": "mine"}, video_id="mine")
    assert not queue.start_if_alone(d, mine) and _claim(d) is None
    queue.allow_solo(d, mine)
    assert _claim(d)["id"] == mine
    assert _claim(d) is None and queue.is_paused(d)
    assert [r["id"] for r in d.queued_jobs()] == staged


def test_stop_stops_it_too(tmp_path):
    d = _db(tmp_path)
    mine = queue.enqueue(d, "process", {"url": "mine"}, video_id="mine")
    queue.allow_solo(d, mine)
    queue.set_paused(d, True)
    assert queue.solo(d) == () and _claim(d) is None
    queue.allow_solo(d, mine)       # the next video of the channel is a new go-ahead
    assert _claim(d)["id"] == mine


def test_it_runs_again_after_a_crash_and_is_forgotten_when_done(tmp_path):
    d = _db(tmp_path)
    mine, next_ = (queue.enqueue(d, "process", {"url": u}, video_id=u) for u in ("mine", "next"))
    queue.allow_solo(d, mine)
    assert _claim(d)["id"] == mine
    queue.allow_solo(d, next_)
    d.recover_interrupted_jobs()
    assert queue.solo(d) == (mine, next_)
    for job in (mine, next_):
        d.finish_job(job, "done")
    assert queue.solo(d) == ()
    queue.allow_solo(d, queue.enqueue(d, "process", {"url": "third"}, video_id="third"))
    assert d.get_flag(queue.SOLO_KEY) == "[3]"


def test_a_sixth_video_only_with_a_place_of_its_own(tmp_path):
    d = _db(tmp_path)
    for i in range(queue.MAX_ACTIVE):
        assert queue.enqueue_once(d, f"v{i}", {"url": "u"})[0] == "queued"
    assert queue.enqueue_once(d, "six", {"url": "u"}) == ("full", 0)
    assert queue.enqueue_once(d, "six", {"url": "u"}, extra=1)[0] == "queued"
    assert queue.enqueue_once(d, "seven", {"url": "u"}, extra=1) == ("full", 0)


def test_stop_is_under_way_only_while_an_ordinary_video_runs(tmp_path):
    d = _db(tmp_path)
    queue.enqueue(d, "process", {"url": "u"}, video_id="v")
    queue.set_paused(d, False)
    running = _claim(d)["id"]
    assert not queue.stopping(d)
    queue.set_paused(d, True)
    assert queue.stopping(d)
    d.finish_job(running, "done")
    assert not queue.stopping(d)
    mine = queue.enqueue(d, "process", {"url": "mine"}, video_id="mine")
    queue.allow_solo(d, mine)
    assert _claim(d)["id"] == mine and not queue.stopping(d)       # nobody pressed Stop: the next video goes on


def test_the_worker_asks_for_it():
    from pathlib import Path

    source = (Path(__file__).resolve().parent.parent / "server" / "jobs.py").read_text(encoding="utf-8")
    assert "alone = queue.solo(db) if queue.is_paused(db) else None" in source
    assert "db.claim_next_job(skip=LAYOUT_JOBS, ids=alone, held=self.held_jobs(db))" in source


def test_a_job_that_is_held_back_waits_even_if_it_may_run_on_its_own(tmp_path):
    d = _db(tmp_path)
    mine, next_ = (queue.enqueue(d, "process", {"url": u}, video_id=u) for u in ("mine", "next"))
    assert d.claim_next_job(ids=(mine,), held=(mine,)) is None
    assert d.claim_next_job(ids=(mine, next_), held=(mine,))["id"] == next_


def test_the_channel_does_not_say_the_queue_holds_it(tmp_path):
    import pytest

    pytest.importorskip("fastapi")
    from server import automation

    d = _db(tmp_path)
    queue.enqueue(d, "process", {"url": "u"}, video_id="theirs")
    watch = d.insert_watch("twitch", "moonpetal", name="Moonpetal")
    d.insert_watch_item("v1", watch_id=watch, state="queued", job_id=queue.enqueue(d, "process", {"url": "mine"}, video_id="v1"))
    row = d.watch_items(watch_id=watch)[0]
    assert automation.view_item(d, row, None)["queue_paused"] is True
    queue.allow_solo(d, row["job_id"])
    assert automation.view_item(d, row, None)["queue_paused"] is False
