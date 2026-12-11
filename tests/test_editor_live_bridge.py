"""Editor suite step KL: the bridge between the engine and the desktop app's
main process (kitty_editor/live.py Bridge): the poll and done round trip, the
hold ending at once on a job, one job per project in flight, a late answer,
a resend never made, and `shown()` going false when main stops polling."""

import threading
import time

import pytest

from kitty_editor import doc, live


class FakeMain:
    """The main process: polls, and answers each job with `answer(job)`."""

    def __init__(self, bridge, shown, answer, live_on=True):
        self.bridge, self.shown, self.answer, self.live = bridge, shown, answer, live_on
        self.seen: list[dict] = []
        self.stop = False
        self.thread = threading.Thread(target=self.run, daemon=True)

    def run(self):
        while not self.stop:
            got = self.bridge.poll({"shown": self.shown, "live": self.live}, hold=0.2)
            for job in got["jobs"]:
                self.seen.append(job)
                reply = self.answer(job)
                if reply is not None:
                    self.bridge.done({"job": job["job"], **reply})

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop = True
        self.thread.join(timeout=3)


SHOWN = {"project_id": "p1", "path": "D:/x/p", "rev": 4, "ready": True}


def test_shown_needs_a_recent_poll_live_and_the_project():
    clock = [100.0]
    bridge = live.Bridge(clock=lambda: clock[0])
    assert not bridge.shown("p1")
    bridge.poll({"shown": SHOWN, "live": True}, hold=0)
    assert bridge.shown("p1") and not bridge.shown("p2")
    clock[0] += live.SEEN_S + 1
    assert not bridge.shown("p1")
    bridge.poll({"shown": SHOWN, "live": False}, hold=0)
    assert not bridge.shown("p1")
    bridge.poll({"shown": {**SHOWN, "ready": False}, "live": True}, hold=0)
    assert not bridge.shown("p1")


DOCUMENT = {"concat-project": 1, "view": {"showing": "tl1", "tabs": ["tl1"]}, "media": {},
            "sequences": {"tl1": {"name": "Timeline 1", "frame": {"width": 1080, "height": 1920,
                                                                    "rate": {"num": 30, "den": 1}}}},
            "lanes": {"t2": {"sequence": "tl1", "order": "i"}}, "items": {}}


def test_read_and_apply_round_trip():
    bridge = live.Bridge()
    bridge.poll({"shown": SHOWN, "live": True}, hold=0)

    def answer(job):
        if job["method"] == "host.live_read":
            return {"ok": True, "result": {"document": DOCUMENT, "rev": 4, "ui_micros": 300}}
        return {"ok": True, "result": {"rev_before": job["rev"], "rev_after": job["rev"] + 1, "created_id": "c9"}}

    with FakeMain(bridge, SHOWN, answer) as main:
        snap = bridge.read("p1", "D:/x/p")
        # project.concat's own form, read as the editor keeps it and in 3.0's shape.
        assert snap.rev == 4 and snap.raw == DOCUMENT and snap.ui_micros == 300
        assert snap.document == doc.view(DOCUMENT) and snap.document["timelines"][0]["id"] == "tl1"
        done = bridge.apply("p1", "D:/x/p", {"op": "addTextClip"}, rev=4)
    assert (done.rev_before, done.rev_after, done.created_id) == (4, 5, "c9")
    apply_job = main.seen[-1]
    assert apply_job["method"] == "host.live_apply" and apply_job["rev"] == 4
    assert apply_job["command"] == {"op": "addTextClip"} and apply_job["path"] == "D:/x/p"


def test_the_hold_ends_at_once_on_a_job():
    bridge = live.Bridge()
    bridge.poll({"shown": SHOWN, "live": True}, hold=0)
    got = {}

    def poll():
        start = time.monotonic()
        got["jobs"] = bridge.poll({"shown": SHOWN, "live": True}, hold=20)["jobs"]
        got["took"] = time.monotonic() - start

    t = threading.Thread(target=poll)
    t.start()
    time.sleep(0.2)
    with pytest.raises(live.Refused):
        bridge.read("p1", "D:/x/p", timeout=1.5)     # nobody answers: a timeout
    t.join(timeout=5)
    assert got["jobs"] and got["jobs"][0]["method"] == "host.live_read"
    assert got["took"] < 3


def test_refusals_carry_their_code_and_rev():
    bridge = live.Bridge()
    bridge.poll({"shown": SHOWN, "live": True}, hold=0)
    replies = iter([{"ok": False, "error": {"code": "conflict", "message": "x", "rev": 9}},
                    {"ok": False, "error": {"code": "export"}},
                    {"ok": False, "error": {"code": "not_shown"}},
                    {"ok": False, "error": {"code": "weird"}}])
    with FakeMain(bridge, SHOWN, lambda job: next(replies)):
        with pytest.raises(live.Refused) as e:
            bridge.apply("p1", "D:/x/p", {"op": "batch"}, rev=4)
        assert e.value.code == "conflict" and e.value.rev == 9 and str(e.value) == live.MESSAGES["conflict"]
        with pytest.raises(live.Refused) as e:
            bridge.apply("p1", "D:/x/p", {"op": "batch"}, rev=4)
        assert e.value.code == "export"
        with pytest.raises(live.NotShown):
            bridge.apply("p1", "D:/x/p", {"op": "batch"}, rev=4)
        with pytest.raises(live.Refused) as e:
            bridge.apply("p1", "D:/x/p", {"op": "batch"}, rev=4)
        assert e.value.code == "failed"


def test_not_shown_is_refused_without_a_job():
    bridge = live.Bridge()
    bridge.poll({"shown": SHOWN, "live": True}, hold=0)
    with pytest.raises(live.NotShown):
        bridge.apply("p2", "D:/x/q", {"op": "batch"}, rev=1)
    assert bridge.poll({"shown": SHOWN, "live": True}, hold=0)["jobs"] == []


def test_one_job_per_project_in_flight():
    bridge = live.Bridge()
    bridge.poll({"shown": SHOWN, "live": True}, hold=0)
    in_flight, most = [0], [0]
    lock = threading.Lock()

    def answer(job):
        with lock:
            in_flight[0] += 1
            most[0] = max(most[0], in_flight[0])
        time.sleep(0.1)
        with lock:
            in_flight[0] -= 1
        return {"ok": True, "result": {"rev_before": 1, "rev_after": 2}}

    # Two main pollers, so two jobs could be taken at once if the bridge let them.
    with FakeMain(bridge, SHOWN, answer), FakeMain(bridge, SHOWN, answer):
        callers = [threading.Thread(target=bridge.apply, args=("p1", "D:/x/p", {"op": "batch"}),
                                    kwargs={"rev": 1}) for _ in range(4)]
        for c in callers:
            c.start()
        for c in callers:
            c.join(timeout=10)
    assert most[0] == 1


def test_a_late_answer_is_kept_and_the_next_apply_reads_first():
    bridge = live.Bridge()
    bridge.poll({"shown": SHOWN, "live": True}, hold=0)
    held: list = []

    def answer(job):
        if job["method"] == "host.live_apply" and not held:
            held.append(job)
            return None             # answered only after the caller gave up
        if job["method"] == "host.live_read":
            return {"ok": True, "result": {"rev": 5}}
        return {"ok": True, "result": {"rev_before": 5, "rev_after": 6}}

    with FakeMain(bridge, SHOWN, answer) as main:
        with pytest.raises(live.Refused) as e:
            bridge.apply("p1", "D:/x/p", {"op": "batch"}, rev=4, timeout=1.0)
        assert e.value.code == "timeout"
        assert bridge.done({"job": held[0]["job"], "ok": True, "result": {"rev_after": 5}}) is False
        done = bridge.apply("p1", "D:/x/p", {"op": "batch"}, rev=5)
    methods = [j["method"] for j in main.seen]
    assert methods == ["host.live_apply", "host.live_read", "host.live_apply"]
    assert done.rev_after == 6
    # Never resent: the timed-out job's command went out once.
    assert sum(1 for j in main.seen if j["method"] == "host.live_apply" and j["rev"] == 4) == 1


def test_a_project_leaving_the_editor_is_told_once():
    left = []
    bridge = live.Bridge(on_closed=left.append)
    bridge.poll({"shown": SHOWN, "live": True}, hold=0)
    bridge.poll({"shown": SHOWN, "live": True}, hold=0)
    bridge.poll({"shown": {**SHOWN, "project_id": "p2"}, "live": True}, hold=0)
    bridge.poll({"shown": None, "live": True}, hold=0)
    for _ in range(50):
        if len(left) == 2:
            break
        time.sleep(0.02)
    assert left == ["p1", "p2"]
