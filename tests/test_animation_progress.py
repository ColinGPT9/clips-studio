"""The time left while an animation is made (N7): their live render progress,
the estimate, the run record and GET /animations/progress.

No Node, no Chrome: their CLI is faked (spawn for the quick commands, popen
for the live render).
"""

import json
import subprocess
from pathlib import Path

import pytest

from video import hyperframes as hf

LINT_OK = {"ok": True, "errorCount": 0, "findings": []}
CHECK_OK = {"ok": True, "lint": LINT_OK, "runtime": {"findings": []}, "layout": {"findings": []}}
LINT_BAD = {"ok": False, "errorCount": 1, "findings": [
    {"code": "missing_timeline_registry", "severity": "error", "message": "Missing registration."}]}

GOOD_HTML = """<!doctype html>
<html><head><style>html, body, #root { background: transparent; }</style></head>
<body><div id="root" data-composition-id="main" data-start="0" data-duration="3"
 data-width="1080" data-height="1920"><div id="t" class="clip" data-start="0" data-duration="3">Hi</div></div>
<script>window.__timelines["main"] = gsap.timeline({ paused: true });</script></body></html>"""


class FakeProc:
    """A Popen stand-in: its stdout yields the given lines; wait() returns rc."""

    def __init__(self, lines, rc=0, hang=False, on_start=None):
        self.stdout = iter(lines)
        self.rc = rc
        self.hang = hang
        self.killed = False
        if on_start:
            on_start()

    def wait(self, timeout=None):
        if self.hang:
            raise subprocess.TimeoutExpired("hf", timeout)
        return self.rc

    def kill(self):
        self.killed = True


def _progress(done, total):
    return f'@hf-progress {{"code": "frames", "done": {done}, "total": {total}, "pct": {100 * done / total:.1f}}}\n'


@pytest.fixture
def fake_cli(monkeypatch, tmp_path):
    """spawn answers init/add/lint/check; popen renders (writes the -o file)."""
    root = tmp_path / "vendor-hf"
    script = hf.cli_script(root)
    script.parent.mkdir(parents=True)
    script.write_text("// their CLI", encoding="utf-8")
    monkeypatch.setenv("CLIPS_STUDIO_HYPERFRAMES", str(root))
    monkeypatch.setenv("CLIPS_STUDIO_NODE", "node-test")
    state = {"lint": [LINT_OK], "calls": [], "popen": []}

    def spawn(cmd, cwd=None, env=None, **kw):
        if cmd[-1] == "--version":
            return subprocess.CompletedProcess(cmd, 0, "v22.11.0\n", "")
        args = cmd[2:]
        state["calls"].append(args)
        out = ""
        if args[0] == "init":
            project = Path(cwd) / args[1]
            project.mkdir(parents=True)
            (project / "index.html").write_text("<html></html>", encoding="utf-8")
        elif args[0] == "add":
            block = args[1]
            project = Path(args[args.index("--dir") + 1])
            (project / "compositions").mkdir(exist_ok=True)
            (project / "compositions" / f"{block}.html").write_text("<html></html>", encoding="utf-8")
            snippet = (f'<div data-composition-id="{block}" data-duration="4" data-width="1080" '
                       'data-height="1920"></div>')
            out = json.dumps({"ok": True, "name": block, "snippet": snippet})
        elif args[0] == "lint":
            out = json.dumps(state["lint"].pop(0) if len(state["lint"]) > 1 else state["lint"][0])
        elif args[0] == "check":
            out = json.dumps(CHECK_OK)
        elif args[0] == "render":
            Path(args[args.index("-o") + 1]).write_bytes(b"mov")
        return subprocess.CompletedProcess(cmd, 0, out, "")

    def popen(cmd, cwd=None, env=None, **kw):
        args = cmd[2:]
        state["popen"].append(args)
        out = Path(args[args.index("-o") + 1])
        return FakeProc([_progress(60, 240), "rendering...\n", _progress(240, 240)],
                        on_start=lambda: out.write_bytes(b"mov"))

    monkeypatch.setattr(hf, "spawn", spawn)
    monkeypatch.setattr(hf, "popen", popen)
    monkeypatch.setattr(hf, "sleep", lambda s: None)
    monkeypatch.setattr(hf, "alpha_cover", lambda mov, at: 0.2)
    monkeypatch.setattr(hf, "visibility", lambda mov, duration, *a, **kw: {
        "frames": 9, "shown": 9, "peak_share": 0.01, "mean_alpha": 0.05, "moved": True}, raising=False)
    return state


# ---- parse_progress ----------------------------------------------------------------


def test_parse_progress_reads_their_line():
    assert hf.parse_progress('@hf-progress {"code":"frames","done":3,"total":10,"pct":30}') == {
        "code": "frames", "done": 3, "total": 10, "pct": 30.0}


def test_parse_progress_ignores_other_lines_and_bad_json():
    assert hf.parse_progress("[hyperframes] rendering") is None
    assert hf.parse_progress("@hf-progress {nope") is None
    assert hf.parse_progress("@hf-progress [1, 2]") is None
    assert hf.parse_progress("") is None


# ---- run_cli_live ------------------------------------------------------------------


def test_run_cli_live_passes_progress_in_order_and_keeps_the_tail(fake_cli, tmp_path):
    seen = []
    out = tmp_path / "o.mov"
    result = hf.run_cli_live(["render", "-o", str(out)], cwd=tmp_path, on_line=seen.append)
    assert [p["done"] for p in seen] == [60, 240]
    assert result.returncode == 0 and "rendering..." in result.stdout


def test_run_cli_live_retries_ebusy(fake_cli, monkeypatch, tmp_path):
    procs = [FakeProc(["Error: spawn EBUSY\n"], rc=1), FakeProc([_progress(1, 1)])]
    monkeypatch.setattr(hf, "popen", lambda cmd, **kw: procs.pop(0))
    assert hf.run_cli_live(["render"], cwd=tmp_path).returncode == 0
    assert procs == []


def test_run_cli_live_timeout_kills_and_says_so(fake_cli, monkeypatch, tmp_path):
    proc = FakeProc([], hang=True)
    monkeypatch.setattr(hf, "popen", lambda cmd, **kw: proc)
    with pytest.raises(hf.HyperFramesError, match="longer than 5 seconds"):
        hf.run_cli_live(["render"], cwd=tmp_path, timeout=5)
    assert proc.killed


def test_a_failing_progress_callback_never_stops_the_render(fake_cli, tmp_path):
    def boom(_p):
        raise RuntimeError("x")

    out = tmp_path / "o.mov"
    assert hf.run_cli_live(["render", "-o", str(out)], cwd=tmp_path, on_line=boom).returncode == 0


def test_render_without_a_callback_is_todays_quiet_run(fake_cli, tmp_path):
    out = tmp_path / "o.mov"
    hf.render(tmp_path, out, fps=30)
    assert fake_cli["calls"][-1] == ["render", "--format", "mov", "--fps", "30", "--quiet", "-o", str(out)]
    assert fake_cli["popen"] == []


# ---- estimate ----------------------------------------------------------------------


def test_the_default_estimate_matches_the_measured_renders():
    assert abs(hf.estimate("block", 240, 4.0)["render"] - 22.2) < 0.5
    assert abs(hf.estimate("block", 1291, 21.5)["render"] - 80) < 1.5


def test_ready_made_effects_have_no_write_stage():
    for kind in ("block", "html", "template", "component"):
        assert hf.estimate(kind, 240, 4.0)["write"] == 0


def test_a_cloud_writer_is_estimated_quicker_than_a_local_one():
    assert hf.estimate("request", 240, 4, model="openrouter/x/y")["write"] < hf.estimate(
        "request", 240, 4, model="ollama/gemma4:e4b")["write"]


def test_history_moves_the_estimate_within_the_clamp():
    slow = [{"kind": "block", "model": "", "frames": 240, "seconds": 4, "check_s": 50, "render_s": 500}] * 3
    est = hf.estimate("block", 240, 4.0, history=slow)
    assert est["render"] == round(hf._render_default(240) * 2.0, 1)
    assert est["check"] == round(hf._check_default(4.0) * 2.0, 1)
    same = [{"kind": "request", "model": "m", "write_s": 12}, {"kind": "request", "model": "m", "write_s": 14}]
    assert hf.estimate("request", 240, 4, model="m", history=same)["write"] == 13


def test_bad_history_means_the_defaults():
    base = hf.estimate("block", 240, 4.0)
    for history in (None, "x", [1, "a", {"frames": "?"}], []):
        assert hf.estimate("block", 240, 4.0, history=history) == base


# ---- make() reports its stages -----------------------------------------------------


def _stages(events):
    out = []
    for e in events:
        key = (e["stage"], e.get("attempt"))
        if not out or out[-1] != key:
            out.append(key)
    return [s if a in (None, 1) else f"{s}#{a}" for s, a in out]


def test_a_block_make_reports_check_render_done(fake_cli, tmp_path):
    events = []
    made = hf.make({"block": "lt-x", "duration": 4}, size=(1080, 1920), fps=60, out_dir=tmp_path / "out",
                   on_progress=events.append)
    stages = _stages(events)
    assert stages[0] in ("start", "check") and stages[-1] == "done"
    assert "check" in stages and "render" in stages and "write" not in stages
    assert made["frames"] == 240
    renders = [e for e in events if e["stage"] == "render" and e.get("total")]
    assert [e["done"] for e in renders] == [60, 240]


def test_html_make_reports_check_render_done(fake_cli, tmp_path):
    events = []
    hf.make({"html": GOOD_HTML}, size=(1080, 1920), fps=30, out_dir=tmp_path / "out", on_progress=events.append)
    stages = _stages(events)
    assert stages.index("check") < stages.index("render") < stages.index("done")
    assert all(e["eta_s"] is None or e["eta_s"] >= 0 for e in events)


def test_the_time_left_never_rises_within_a_stage(fake_cli, tmp_path):
    events = []
    hf.make({"block": "lt-x", "duration": 21.52}, size=(1080, 1920), fps=60, out_dir=tmp_path / "out",
            on_progress=events.append)
    by_stage: dict = {}
    for e in events:
        if e["eta_s"] is not None:
            by_stage.setdefault(e["stage"], []).append(e["eta_s"])
    for stage, values in by_stage.items():
        assert values == sorted(values, reverse=True), stage
    assert hf.make.__doc__


def test_frames_for_a_whole_clip(fake_cli, tmp_path):
    made = hf.make({"block": "lt-x", "duration": 21.52}, size=(1080, 1920), fps=60, out_dir=tmp_path / "out",
                   on_progress=lambda e: None)
    assert made["frames"] == 1291


def test_without_a_callback_make_still_returns_its_numbers(fake_cli, tmp_path):
    made = hf.make({"block": "lt-x", "duration": 4}, size=(1080, 1920), fps=30, out_dir=tmp_path / "out")
    assert made["frames"] == 120 and set(made["estimate"]) >= {"check", "render"}
    assert fake_cli["popen"] == []  # the quiet path


# ---- the run record and the route --------------------------------------------------


def test_runs_counts_down_between_reports_and_expires():
    pytest.importorskip("fastapi")
    from server.animations_api import PROGRESS_KEEP_S, Runs

    now = [100.0]
    runs = Runs(clock=lambda: now[0])
    assert runs.get("r1") == {"run": "r1", "stage": None}
    runs.start("r1", "block")
    runs.update("r1", {"stage": "render", "eta_s": 30.0, "elapsed_s": 5.0, "done": 10, "total": 100})
    now[0] += 4
    got = runs.get("r1")
    assert got["eta_s"] == 26.0 and got["elapsed_s"] == 9.0 and got["done"] == 10
    runs.update("r1", {"stage": "done", "eta_s": 0.0, "finished": True})
    now[0] += PROGRESS_KEEP_S + 1
    assert runs.get("r1")["stage"] is None


def test_a_stage_change_clears_the_frame_counts():
    pytest.importorskip("fastapi")
    from server.animations_api import Runs

    runs = Runs()
    runs.start("r", "block")
    runs.update("r", {"stage": "render", "done": 5, "total": 9})
    runs.update("r", {"stage": "gate"})
    assert runs.get("r")["done"] is None


def test_run_ids_are_plain_and_short():
    pytest.importorskip("fastapi")
    from server.animations_api import run_id

    assert run_id("0f9e-AB") == "0f9e-AB"
    assert run_id("../x") == "" and run_id("a" * 65) == "" and run_id(None) == ""


def test_timings_keep_twenty_and_a_bad_file_is_no_history(tmp_path):
    pytest.importorskip("fastapi")
    from server.animations_api import TIMINGS_KEPT, read_timings, write_timing

    for i in range(25):
        write_timing(tmp_path, {"n": i})
    kept = read_timings(tmp_path)
    assert len(kept) == TIMINGS_KEPT and kept[-1]["n"] == 24
    (tmp_path / "animations" / "timings.json").write_text("{bad", encoding="utf-8")
    assert read_timings(tmp_path) == []


def test_a_timings_write_failure_is_only_logged(tmp_path):
    pytest.importorskip("fastapi")
    from server.animations_api import write_timing

    blocker = tmp_path / "animations"
    blocker.write_text("a file where the folder should be", encoding="utf-8")
    write_timing(tmp_path, {"n": 1})  # no raise


# ---- mcp: the real time in the result -----------------------------------------------


def test_took_says_the_real_time():
    from server import mcp

    assert mcp._took(71.4) == " It took about 71 seconds to make."
    assert mcp._took(0.2) == " It took about 1 seconds to make." or mcp._took(0.2).startswith(" It took about 1")
    assert mcp._took(None) == "" and mcp._took(0) == "" and mcp._took("x") == ""


def test_progress_id_is_never_in_add_animations_schema():
    from server import mcp

    tool = next(t for t in mcp.TOOLS if t["name"] == "add_animation")
    assert "progress_id" not in tool["inputSchema"]["properties"]


# ---- the route, through the engine ---------------------------------------------------


@pytest.fixture
def client(tmp_path):
    pytest.importorskip("fastapi")
    pytest.importorskip("yaml")
    pytest.importorskip("numpy")
    pytest.importorskip("httpx")
    pytest.importorskip("yt_dlp")
    import shutil as _shutil

    from fastapi.testclient import TestClient

    from main import BUNDLED_CONFIG, load_config
    from server.api import create_app

    root = Path(__file__).resolve().parent.parent
    settings = tmp_path / "settings.yaml"
    _shutil.copy(root / "config" / "settings.yaml", settings)
    config = load_config(BUNDLED_CONFIG)
    config["paths"]["data_dir"] = str(tmp_path / "data")
    config["llm"]["data_dir"] = str(tmp_path / "data")
    return TestClient(create_app(config, settings), base_url="http://127.0.0.1")


def test_an_unknown_run_is_quiet(client):
    assert client.get("/animations/progress?run=nope").json() == {"run": "nope", "stage": None}
    assert client.get("/animations/progress?run=../x").json()["stage"] is None


def test_the_render_time_left_follows_their_pct_without_jumping_up(monkeypatch):
    # Measured 2026-11-30 (eng:app proof): their pct says 25 after 4 s of
    # set-up, then climbs about 2 a second. Time from the stage's start made
    # the line drop to 17 s and jump back to 35 s.
    clock = [0.0]
    monkeypatch.setattr(hf.time, "monotonic", lambda: clock[0])
    seen = []
    p = hf._Progress(seen.append, 0.0)
    p.plan(646, {"write": 0.0, "check": 10.0, "render": 50.0, "gate": 7.0, "review": 0.0})
    p.report("render")
    for t, pct in [(4.5, 25), (6, 25), (8, 26), (12, 30), (20, 40), (30, 55), (40, 70), (50, 85), (60, 98)]:
        clock[0] = t
        p.report("render", pct=pct)
    etas = [s["eta_s"] for s in seen]
    times = [0.0, 4.5, 6, 8, 12, 20, 30, 40, 50, 60]
    # Never up by more than (RISE_S - 1) for each second gone by.
    assert all(b <= a + (hf.RISE_S - 1) * (t2 - t1) + 0.1
               for a, b, t1, t2 in zip(etas, etas[1:], times, times[1:]))
    # At 70 % after 35.5 s of measured progress: their pct says about 24 s of
    # render left, plus the gate's 7.
    at70 = seen[7]["eta_s"]
    assert 15 <= at70 <= 32


def test_a_slow_render_raises_the_time_left_bit_by_bit(monkeypatch):
    # A busy PC: the wall-time guess would reach 0 at 30 %; their pct keeps it honest.
    clock = [0.0]
    monkeypatch.setattr(hf.time, "monotonic", lambda: clock[0])
    seen = []
    p = hf._Progress(seen.append, 0.0)
    p.plan(646, {"write": 0.0, "check": 0.0, "render": 20.0, "gate": 0.0, "review": 0.0})
    p.report("render")
    for t in range(2, 60, 2):
        clock[0] = float(t)
        p.report("render", pct=5 + t * 0.5)
    assert seen[-1]["eta_s"] > 0
    etas = [s["eta_s"] for s in seen]
    assert max(etas[-10:]) > min(etas[:12])  # it went back up, gently


@pytest.mark.parametrize("gap", [0.3, 1.0, 2.0])
def test_the_time_left_on_a_busy_pc_neither_sticks_nor_runs_to_one_second(monkeypatch, gap):
    # review:anim R6: a 130 s render planned at 44.5 s. Reports 1 s apart sat
    # at "31.7 s left" for 60 s; 2 s apart it fell to "1 s left" at 76 %.
    clock = [0.0]
    monkeypatch.setattr(hf.time, "monotonic", lambda: clock[0])
    seen = []
    p = hf._Progress(seen.append, 0.0)
    p.plan(646, {"write": 0.0, "check": 0.0, "render": 44.5, "gate": 0.0, "review": 0.0})
    p.report("render")
    t = 0.0
    while t < 128:
        t += gap
        clock[0] = t
        p.report("render", pct=min(99.0, 100 * t / 130))
        seen[-1]["t"] = t
    at76 = next(s for s in seen if s.get("t", 0) >= 0.76 * 130)
    assert at76["eta_s"] > 10            # not "1 s left" with a quarter to go
    # Never stuck: within any 20 s the time left moves.
    for s in seen:
        if s.get("t", 0) + 20 <= 128:
            window = [x["eta_s"] for x in seen if s.get("t", 0) <= x.get("t", 0) <= s.get("t", 0) + 20]
            assert max(window) - min(window) > 1, (gap, s)


def test_past_the_planned_render_time_the_time_left_jumps_once_to_their_figure(monkeypatch):
    # review:anim-r2 A5: a 130 s render planned at 44.5 s climbed 0.5 s every
    # second for a minute. Past the planned render time, one step up to the
    # figure their pct gives; then it counts down.
    clock = [0.0]
    monkeypatch.setattr(hf.time, "monotonic", lambda: clock[0])
    seen = []
    p = hf._Progress(seen.append, 0.0)
    p.plan(646, {"write": 0.0, "check": 0.0, "render": 44.5, "gate": 0.0, "review": 0.0})
    p.report("render")
    for t in range(1, 128):
        clock[0] = float(t)
        p.report("render", pct=min(99.0, 100 * t / 130))
        seen[-1]["t"] = t
    etas = [s["eta_s"] for s in seen]
    rises = sum(1 for a, b in zip(etas, etas[1:]) if b > a + 0.01)
    assert rises < 0.3 * len(etas)       # was about half; the rest climb before the planned time
    at60 = next(s for s in seen if s.get("t") == 60)
    assert 60 <= at60["eta_s"] <= 80     # about 70 s really left
