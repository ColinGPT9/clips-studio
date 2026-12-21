"""The editor's Layout changes have a worker of their own (server/jobs.py).

A Layout change used to wait behind the video being processed: 347 s in the
real gaming test (finding S3). It now starts at once, beside the pipeline
worker, and also while the queue is paused, one change at a time, with the
same job rows, events, cancel, failures and start-up recovery as before. The
pipeline worker never runs one, and no job is ever claimed twice.
"""

import json
import threading
import time
import types

import pytest

from core import cancel, progress, queue
from core.state import StateDB

try:
    from server import jobs
except ImportError as e:  # CI installs only the light dependencies
    pytest.skip(f"worker imports unavailable: {e}", allow_module_level=True)


def _wait(check, seconds=10.0):
    deadline = time.time() + seconds
    while time.time() < deadline:
        if check():
            return True
        time.sleep(0.02)
    return False


def _told(env, job_id, status):
    """The app was told how the job ended. The worker writes the database
    first and tells the app right after, so this waits for the second part."""
    return _wait(lambda: any(e.get("type") == "job" and e.get("job_id") == job_id and e["status"] == status
                             for e in list(env.events)))


@pytest.fixture
def env(tmp_path, monkeypatch):
    worker = jobs.Worker({"paths": {"data_dir": str(tmp_path)}})
    worker.prefetch = types.SimpleNamespace(wait_for=lambda vid: None, maybe_start=lambda _db: None)
    monkeypatch.setattr(progress, "_handler", progress._handler)  # put back after the test
    events: list = []
    monkeypatch.setattr(jobs.broadcaster, "publish", events.append)
    db = StateDB(tmp_path / "state.db")
    queue.set_paused(db, False)

    # A render holds the pipeline worker until it is let go: a video being processed.
    release = threading.Event()
    rendering = threading.Event()

    def render(self, _db, payload, keep_project_export=False):
        rendering.set()
        assert release.wait(30)

    monkeypatch.setattr(jobs.Worker, "_rerender_clip", render)

    # The Layout change's own work (kitty_editor/relayout.prepare), as the test says.
    ran: list = []
    plan: dict = {"work": lambda payload: None}

    def layout(self, _db, payload):
        ran.append((payload["project_id"], threading.current_thread().name))
        progress.emit(stage="editor_layout", message="Framing the clip", fraction=0.5,
                      project_id=payload["project_id"])
        plan["work"](payload)

    monkeypatch.setattr(jobs.Worker, "_editor_layout", layout)

    def add_layout(name="p1"):
        job_id = db.add_job("editor_layout", json.dumps({"project_id": name, "crop": "letterbox"}))
        worker.notify_layout()
        return job_id

    def status(job_id):
        return db.get_job(job_id)["status"]

    started = []

    def start():
        worker.start()
        started.append(worker)

    yield types.SimpleNamespace(worker=worker, db=db, events=events, release=release, rendering=rendering,
                                ran=ran, plan=plan, add_layout=add_layout, status=status, start=start)
    release.set()
    worker.stop()
    for w in started:
        w.join(timeout=10)
        assert not w.is_alive()
        assert w._layout_thread is not None
        w._layout_thread.join(timeout=10)
        assert not w._layout_thread.is_alive()   # both workers stop cleanly
    cancel.set_active(None)
    db.close()


def test_a_layout_change_runs_while_a_video_holds_the_pipeline_worker(env):
    env.start()
    video = env.db.add_job("render", json.dumps({"clip_id": 1}))
    env.worker.notify()
    assert env.rendering.wait(10)
    assert env.status(video) == "running"

    began = time.time()
    layout = env.add_layout()
    assert _wait(lambda: env.status(layout) == "done", 5)
    assert time.time() - began < 5                       # not after the video
    assert env.status(video) == "running"                # the video is still going
    assert env.ran == [("p1", "editor-layout-worker")]   # on its own worker, once

    # Its events carry its own job, never the video's.
    mine = [e for e in env.events if e.get("type") == "progress" and e.get("stage") == "editor_layout"]
    assert mine and all(e["job_id"] == layout for e in mine)
    assert _told(env, layout, "done")
    done = [e for e in env.events if e.get("type") == "job" and e.get("job_id") == layout]
    assert [e["status"] for e in done] == ["running", "done"]
    # Tagged as a Layout change, so the app's processing bar (jobProgress.ts
    # applyEvent) leaves the video's progress alone.
    assert all(e.get("job_type") == "editor_layout" for e in mine + done)
    assert env.worker.progress_snapshot(layout) is None   # nothing left running for it

    env.release.set()
    assert _wait(lambda: env.status(video) == "done")


def test_a_layout_change_runs_while_the_queue_is_paused(env):
    queue.set_paused(env.db, True)
    env.start()
    video = env.db.add_job("render", json.dumps({"clip_id": 1}))
    layout = env.add_layout()
    assert _wait(lambda: env.status(layout) == "done", 5)
    time.sleep(0.3)
    assert env.status(video) == "queued"                 # paused still means paused for the queue


def test_layout_changes_run_one_at_a_time_in_order(env):
    inside = []
    most = []

    def work(payload):
        inside.append(payload["project_id"])
        most.append(len(inside))
        time.sleep(0.05)
        inside.remove(payload["project_id"])

    env.plan["work"] = work
    ids = [env.add_layout(f"p{i}") for i in range(4)]
    env.start()
    assert _wait(lambda: all(env.status(i) == "done" for i in ids))
    assert max(most) == 1
    assert [p for p, _ in env.ran] == ["p0", "p1", "p2", "p3"]


def test_a_cancelled_layout_change_ends_cancelled(env):
    def stop(payload):
        raise cancel.CancelledError(payload["project_id"])

    env.plan["work"] = stop
    env.start()
    layout = env.add_layout()
    assert _wait(lambda: env.status(layout) == "cancelled")
    assert env.db.get_job(layout)["error"] == "Cancelled by user"
    assert _told(env, layout, "cancelled")


def test_cancelling_the_video_being_processed_never_stops_a_layout_change(env):
    env.start()
    video = env.db.add_job("render", json.dumps({"clip_id": 1}))
    env.worker.notify()
    assert env.rendering.wait(10)
    cancel.set_active("vid1")
    cancel.request_cancel("vid1")
    with pytest.raises(cancel.CancelledError):
        cancel.check_active()                            # the video's own work stops

    env.plan["work"] = lambda payload: cancel.check_active()   # deep render code asks
    layout = env.add_layout()
    assert _wait(lambda: env.status(layout) == "done")
    assert env.status(video) == "running"
    cancel.clear("vid1")


def test_a_layout_change_removed_before_it_starts_never_runs(env):
    layout = env.add_layout()
    env.db.conn.execute("DELETE FROM jobs WHERE id = ?", (layout,))   # DELETE /jobs/{id}
    env.db.conn.commit()
    after = env.add_layout("p2")
    env.start()
    assert _wait(lambda: env.status(after) == "done")
    assert [p for p, _ in env.ran] == ["p2"]


def test_a_failed_layout_change_says_why_and_the_next_one_still_runs(env):
    def fail(payload):
        if payload["project_id"] == "bad":
            raise RuntimeError("This clip isn't in Clips Kitty any more.")

    env.plan["work"] = fail
    env.start()
    bad = env.add_layout("bad")
    assert _wait(lambda: env.status(bad) == "failed")
    assert env.db.get_job(bad)["error"] == "This clip isn't in Clips Kitty any more."
    assert _told(env, bad, "failed")
    ended = [e for e in env.events if e.get("type") == "job" and e.get("job_id") == bad and e["status"] == "failed"]
    assert ended and ended[0]["error"] == "This clip isn't in Clips Kitty any more."
    good = env.add_layout("good")
    assert _wait(lambda: env.status(good) == "done")


def test_a_layout_change_the_app_closed_in_the_middle_of_runs_again_once(env):
    layout = env.add_layout("left")
    env.db.conn.execute("UPDATE jobs SET status = 'running' WHERE id = ?", (layout,))   # a crash mid-run
    env.db.conn.commit()
    env.start()
    assert _wait(lambda: env.status(layout) == "done")
    row = env.db.get_job(layout)
    assert row["attempts"] == 1
    assert [p for p, _ in env.ran] == ["left"]


def test_the_layout_worker_waits_for_start_up_recovery(env, monkeypatch):
    """A job left running is queued again by the pipeline worker's start-up
    recovery; the Layout worker claims nothing before that, so it can never
    take a job that recovery then queues a second time."""
    gate = threading.Event()
    real = StateDB.recover_interrupted_jobs

    def slow(self):
        assert gate.wait(10)
        return real(self)

    monkeypatch.setattr(StateDB, "recover_interrupted_jobs", slow)
    layout = env.add_layout()
    env.start()
    time.sleep(0.5)
    assert env.status(layout) == "queued" and env.ran == []
    gate.set()
    assert _wait(lambda: env.status(layout) == "done")
    assert len(env.ran) == 1


def test_the_pipeline_worker_never_runs_a_layout_change(env):
    layout = env.add_layout()
    thread = threading.Thread(target=env.worker.run, daemon=True)   # the pipeline worker alone
    thread.start()
    video = env.db.add_job("render", json.dumps({"clip_id": 1}))
    env.worker.notify()
    assert env.rendering.wait(10)
    env.release.set()
    assert _wait(lambda: env.status(video) == "done")
    time.sleep(0.3)
    assert env.status(layout) == "queued" and env.ran == []
    env.worker.stop()
    thread.join(timeout=10)


def test_claims_are_atomic_and_never_cross_workers(tmp_path):
    db = StateDB(tmp_path / "state.db")
    for i in range(30):
        db.add_job("editor_layout" if i % 2 else "render", json.dumps({"n": i}))
    claimed: list = []
    guard = threading.Lock()

    def claimer(**kinds):
        mine = StateDB(tmp_path / "state.db")   # one connection per thread, as the workers
        try:
            while (row := mine.claim_next_job(**kinds)) is not None:
                assert row["status"] == "running"
                with guard:
                    claimed.append((row["id"], row["type"], kinds))
        finally:
            mine.close()

    threads = [threading.Thread(target=claimer, kwargs={"only": jobs.LAYOUT_JOBS}) for _ in range(3)]
    threads += [threading.Thread(target=claimer, kwargs={"skip": jobs.LAYOUT_JOBS}) for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    ids = [c[0] for c in claimed]
    assert len(ids) == 30 and len(set(ids)) == 30            # every job once, none twice
    for _id, kind, how in claimed:
        assert (kind == "editor_layout") == ("only" in how)  # each worker only its own
    assert db.claim_next_job() is None
    db.close()
