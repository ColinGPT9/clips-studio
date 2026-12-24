"""The worker's own record of how far a running job has got.

An integration's dock may connect in the middle of a two-hour job and never
see the progress events that went out before. What it reads must agree with
the percentage and time left the app itself is showing.
"""

import json
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

try:
    from server.jobs import _STAGES, Worker
except ImportError as e:  # CI installs only the light dependencies
    pytest.skip(f"worker imports unavailable: {e}", allow_module_level=True)

JOB_PROGRESS = Path(__file__).resolve().parent.parent / "ui/src/renderer/src/lib/jobProgress.ts"


@pytest.fixture
def worker(tmp_path):
    w = Worker({"paths": {"data_dir": str(tmp_path)}})
    w._progress[7] = {"started": time.time() - 100, "fraction": 0.0, "stage": "", "label": "Starting"}
    return w


def test_stage_weights_match_the_app(worker):
    worker._record_progress(7, {"stage": "transcribe", "fraction": 0.5})
    snap = worker.progress_snapshot(7)
    assert snap["percent"] == round((0.15 + 0.25 * 0.5) * 100)
    assert snap["label"] == "Transcribing speech"


def test_progress_never_moves_backwards(worker):
    worker._record_progress(7, {"stage": "analyze", "current": 3, "total": 4})
    before = worker.progress_snapshot(7)["percent"]
    worker._record_progress(7, {"stage": "download", "fraction": 0.2})
    assert worker.progress_snapshot(7)["percent"] == before


def test_time_left_is_extrapolated_from_elapsed_time(worker):
    worker._record_progress(7, {"stage": "analyze", "fraction": 0.5})  # 55%
    eta = worker.progress_snapshot(7)["eta_seconds"]
    assert 70 <= eta <= 90  # 100 s elapsed * 45 / 55


def test_no_time_left_is_claimed_this_early(worker):
    worker._record_progress(7, {"stage": "download", "fraction": 0.1})  # 1.5%
    assert worker.progress_snapshot(7)["eta_seconds"] is None


def test_render_names_the_clip(worker):
    worker._record_progress(7, {"stage": "render", "clip": 3, "total": 12})
    assert worker.progress_snapshot(7)["label"] == "Rendering clip 3/12"


def test_a_job_that_is_not_running_has_no_progress(worker):
    assert worker.progress_snapshot(99) is None


def test_stage_tables_match_the_app():
    """The worker's stages and the app's (jobProgress.ts STAGES), the same
    stages in the same order with the same figures and labels."""
    source = JOB_PROGRESS.read_text(encoding="utf-8")
    table = source[source.index("const STAGES"):]
    table = table[:table.index("\n}\n")]
    app = {name: (float(base), float(weight), label) for name, base, weight, label in re.findall(
        r"^  '?([\w .]+?)'?: \{ base: ([\d.]+), weight: ([\d.]+), label: '([^']*)' \}", table, re.MULTILINE)}
    assert list(app) == list(_STAGES)
    assert app == {name: (float(base), float(weight), label) for name, (base, weight, label) in _STAGES.items()}
    assert _STAGES["understand"] == (0.65, 0.05, "Understanding the moments")
    # Suggest edits shares the reactions' span, as understand shares ranking's.
    assert _STAGES["edit"] == (0.70, 0.08, "Suggesting edits") and _STAGES["edit"][:2] == _STAGES["reactions"][:2]
    assert list(_STAGES).index("edit") == list(_STAGES).index("render") - 1


def test_moment_runs_name_the_plugin_in_the_label(worker):
    worker._record_progress(7, {"stage": "ranking", "fraction": 0.5, "plugin": "Quarkbloom Rater"})
    snap = worker.progress_snapshot(7)
    assert snap["label"] == "Rating moments with Quarkbloom Rater"
    assert snap["percent"] == round((0.65 + 0.05 * 0.5) * 100)
    worker._record_progress(7, {"stage": "understand", "fraction": 0.5, "plugin": "Quarkbloom Notes"})
    assert worker.progress_snapshot(7)["label"] == "Understanding moments with Quarkbloom Notes"
    # Clips Kitty's own ranking carries no plugin, and keeps its label.
    worker._record_progress(7, {"stage": "ranking", "current": 2, "total": 3})
    assert worker.progress_snapshot(7)["label"] == "Ranking the best moments"
    worker._record_progress(7, {"stage": "understand", "fraction": 0.2})
    assert worker.progress_snapshot(7)["label"] == "Understanding the moments"
    # A plugin name on another stage changes nothing.
    worker._record_progress(7, {"stage": "analyze", "fraction": 0.5, "plugin": "Quarkbloom Finder"})
    assert worker.progress_snapshot(7)["label"] == "Finding the best moments"


def test_an_edit_run_names_the_plugin_and_the_bar_never_goes_back(worker):
    worker._record_progress(7, {"stage": "understand", "fraction": 1.0, "plugin": "Quarkbloom Notes"})
    worker._record_progress(7, {"stage": "edit", "fraction": 0.5, "plugin": "Quarkbloom Trimmer"})
    snap = worker.progress_snapshot(7)
    assert snap["label"] == "Suggesting edits with Quarkbloom Trimmer"
    assert snap["percent"] == round((0.70 + 0.08 * 0.5) * 100)
    worker._record_progress(7, {"stage": "edit", "fraction": 0.2})
    assert worker.progress_snapshot(7)["label"] == "Suggesting edits"


def _apply_events(tmp_path, events: list, field: str) -> list:
    """applyEvent in jobProgress.ts, run under Node over `events` in turn from
    an empty bar: `field` of the bar after each one."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node isn't available")
    module = tmp_path / "jobProgress.ts"
    module.write_text(JOB_PROGRESS.read_text(encoding="utf-8"), encoding="utf-8")
    script = (f"const m = await import({json.dumps(module.as_uri())});"
              f"const events = {json.dumps(events)};"
              "let p = m.emptyProgress; const out = [];"
              f"for (const e of events) {{ p = m.applyEvent(p, e); out.push(p[{json.dumps(field)}]); }}"
              "console.log(JSON.stringify(out));")
    r = subprocess.run([node, "--experimental-strip-types", "--no-warnings", "--input-type=module", "-e", script],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0 and "strip-types" in r.stderr:
        pytest.skip("this Node can't run TypeScript directly")
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_cancel_targets_the_running_job_not_the_next_download(tmp_path):
    """The next queued video downloads in the background while this one runs
    (core/prefetch.py). The bar's video id is what its Cancel button sends, so
    a prefetch event must never take it over: it did, and Cancel stopped the
    background download while the running job carried on (#315)."""
    events = [{"type": "job", "status": "running", "job_id": 1},
              {"type": "progress", "job_id": 1, "stage": "download", "fraction": 0.1, "video_id": "running"},
              {"type": "progress", "job_id": None, "stage": "prefetch", "prefetch": True,
               "fraction": 0.2, "video_id": "next"},
              {"type": "progress", "job_id": 1, "stage": "download", "fraction": 0.3, "video_id": "running"},
              {"type": "progress", "job_id": None, "stage": "prefetch", "prefetch": True,
               "fraction": 0.4, "video_id": "next"}]
    assert _apply_events(tmp_path, events, "videoId") == ["", "running", "running", "running", "running"]
    # A prefetch heard before the job's own first event lights nothing either.
    assert _apply_events(tmp_path, events[:1] + events[2:3], "videoId") == ["", ""]


def test_the_apps_frame_follows_the_job_on_every_page():
    """Only some pages show the bar, and only they followed the events: a
    video that ended while the Editor page was open was still at 55%, with a
    Cancel button, back on Clips. App.tsx has no React test harness, so this
    is checked in its source."""
    app = (JOB_PROGRESS.parent.parent / "App.tsx").read_text(encoding="utf-8")
    listens = app[app.index("  useEvents((e: StudioEvent) => {"):]
    first = next(line.strip() for line in listens.splitlines()[1:] if not line.strip().startswith("//"))
    assert first == "progressStore.current = applyEvent(progressStore.current, e)"


def test_the_app_names_the_plugin_in_the_label_too(tmp_path):
    """applyEvent in jobProgress.ts, run under Node: the same labels."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node isn't available")
    module = tmp_path / "jobProgress.ts"
    module.write_text(JOB_PROGRESS.read_text(encoding="utf-8"), encoding="utf-8")
    events = [{"type": "progress", "stage": "ranking", "fraction": 0.5, "plugin": "Quarkbloom Rater"},
              {"type": "progress", "stage": "understand", "fraction": 0.5, "plugin": "Quarkbloom Notes"},
              {"type": "progress", "stage": "ranking", "current": 1, "total": 2},
              {"type": "progress", "stage": "analyze", "fraction": 0.5, "plugin": "Quarkbloom Finder"},
              {"type": "progress", "stage": "edit", "fraction": 0.5, "plugin": "Quarkbloom Trimmer"},
              {"type": "progress", "stage": "edit", "fraction": 0.5}]
    script = (f"const m = await import({json.dumps(module.as_uri())});"
              f"const events = {json.dumps(events)};"
              "console.log(JSON.stringify(events.map((e) => m.applyEvent(m.emptyProgress, e).label)));")
    r = subprocess.run([node, "--experimental-strip-types", "--no-warnings", "--input-type=module", "-e", script],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0 and "strip-types" in r.stderr:
        pytest.skip("this Node can't run TypeScript directly")
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == ["Rating moments with Quarkbloom Rater",
                                    "Understanding moments with Quarkbloom Notes",
                                    "Ranking the best moments", "Finding the best moments",
                                    "Suggesting edits with Quarkbloom Trimmer", "Suggesting edits"]


def test_a_download_without_a_fraction_starts_at_zero(worker):
    """'Downloading video' with no byte figure yet is the start of the job, not
    halfway through the download: a placeholder 8% hid the real byte progress
    (the bar never moves backwards) and made the time left climb."""
    worker._record_progress(7, {"stage": "download"})
    assert worker.progress_snapshot(7)["percent"] == 0
    worker._record_progress(7, {"stage": "download", "fraction": 0.2})
    assert worker.progress_snapshot(7)["percent"] == 3
    # Other stages without a figure still sit in the middle of their span.
    worker._record_progress(7, {"stage": "transcribe"})
    assert worker.progress_snapshot(7)["percent"] == round((0.15 + 0.25 * 0.5) * 100)


def test_the_app_starts_a_download_at_zero_too(tmp_path):
    """applyEvent in jobProgress.ts, run under Node: the real download bytes
    move the bar from the first event."""
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node isn't available")
    module = tmp_path / "jobProgress.ts"
    module.write_text(JOB_PROGRESS.read_text(encoding="utf-8"), encoding="utf-8")
    events = [{"type": "progress", "stage": "download"},
              {"type": "progress", "stage": "download", "fraction": 0.2},
              {"type": "progress", "stage": "transcribe"}]
    script = (f"const m = await import({json.dumps(module.as_uri())});"
              f"let p = m.emptyProgress; const out = [];"
              f"for (const e of {json.dumps(events)}) {{ p = m.applyEvent(p, e); out.push(p.fraction); }}"
              "console.log(JSON.stringify(out));")
    r = subprocess.run([node, "--experimental-strip-types", "--no-warnings", "--input-type=module", "-e", script],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0 and "strip-types" in r.stderr:
        pytest.skip("this Node can't run TypeScript directly")
    assert r.returncode == 0, r.stderr
    fractions = json.loads(r.stdout)
    assert fractions[0] == 0
    assert fractions[1] == pytest.approx(0.15 * 0.2)
    assert fractions[2] == pytest.approx(0.15 + 0.25 * 0.5)


def test_the_one_time_conversion_has_its_own_label(worker):
    """A long AV1 file's up-front H.264 conversion used to leave the bar on
    'Downloaded' (or 'Starting') with nothing to say what was happening
    (#309, #314, #332)."""
    worker._record_progress(7, {"stage": "converting source to H.264"})
    snap = worker.progress_snapshot(7)
    assert snap["label"] == "Converting video to H.264 (one time)"
    assert snap["percent"] == 15


def test_the_conversion_shows_its_own_share_and_time_left(worker):
    """The conversion has no share of the bar, so its own percentage goes in
    the label, and the time left is the conversion's alone, from its start:
    extrapolating the whole job from a bar frozen at 15% made the time left
    grow for as long as it ran (#309)."""
    worker._record_progress(7, {"stage": "converting source to H.264"})
    snap = worker.progress_snapshot(7)
    assert snap["eta_seconds"] is None  # nothing converted yet: no guess
    assert snap["label"] == "Converting video to H.264 (one time)"
    worker._progress[7]["stage_started"] = time.time() - 30
    worker._record_progress(7, {"stage": "converting source to H.264", "fraction": 0.25})
    snap = worker.progress_snapshot(7)
    assert snap["label"] == "Converting video to H.264 (one time) · 25%"
    assert snap["percent"] == 15  # the bar keeps the stages it had
    assert 85 <= snap["eta_seconds"] <= 95  # 30 s for a quarter: 90 s to go
    worker._progress[7]["stage_started"] = time.time() - 60
    worker._record_progress(7, {"stage": "converting source to H.264", "fraction": 0.5})
    assert 55 <= worker.progress_snapshot(7)["eta_seconds"] <= 65


def test_a_conversion_barely_started_claims_no_time_left(worker):
    worker._progress[7]["started"] = time.time() - 3600  # a long wait before it
    worker._record_progress(7, {"stage": "converting source to H.264", "fraction": 0.01})
    assert worker.progress_snapshot(7)["eta_seconds"] is None


def test_the_next_stage_goes_back_to_the_whole_job(worker):
    worker._record_progress(7, {"stage": "converting source to H.264", "fraction": 0.9})
    worker._record_progress(7, {"stage": "transcribe", "fraction": 0.5})
    snap = worker.progress_snapshot(7)
    assert snap["label"] == "Transcribing speech"
    assert 255 <= snap["eta_seconds"] <= 275  # 100 s elapsed, 27.5% done: 264 s to go


def _node_or_skip(tmp_path, script_body: str):
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node isn't available")
    module = tmp_path / "jobProgress.ts"
    module.write_text(JOB_PROGRESS.read_text(encoding="utf-8"), encoding="utf-8")
    script = f"const m = await import({json.dumps(module.as_uri())});" + script_body
    r = subprocess.run([node, "--experimental-strip-types", "--no-warnings", "--input-type=module", "-e", script],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0 and "strip-types" in r.stderr:
        pytest.skip("this Node can't run TypeScript directly")
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_the_app_shows_the_conversion_share_and_a_time_left_that_falls(tmp_path):
    """applyEvent and etaSeconds in jobProgress.ts, run under Node: while the
    bar is frozen at 15% for the conversion, the time left counts down with
    the conversion instead of growing with the clock (#309)."""
    out = _node_or_skip(tmp_path, """
        const conv = 'converting source to H.264';
        let p = m.applyEvent(m.emptyProgress, { type: 'job', status: 'running' });
        p = m.applyEvent(p, { type: 'progress', stage: 'download', fraction: 1 });
        p = m.applyEvent(p, { type: 'progress', stage: conv });
        const t0 = p.stageStartedAt;
        const start = p.startedAt;
        // Time left before any share is known, long after the job started.
        const before = m.etaSeconds({ ...p, startedAt: t0 - 600000 }, t0 + 120000);
        const labels = [p.label], fractions = [p.fraction], etas = [];
        // Converting steadily: 10% every 20 s.
        for (const [f, sec] of [[0.1, 20], [0.2, 40], [0.4, 80], [0.8, 160]]) {
          p = m.applyEvent(p, { type: 'progress', stage: conv, fraction: f });
          labels.push(p.label); fractions.push(p.fraction);
          etas.push(Math.round(m.etaSeconds(p, t0 + sec * 1000)));
        }
        const sameStart = p.stageStartedAt === t0;
        p = m.applyEvent(p, { type: 'progress', stage: 'transcribe', fraction: 0 });
        console.log(JSON.stringify({ before, labels, fractions, etas, sameStart,
                                     after: p.label, afterStage: p.stage, kept: p.startedAt === start }));
    """)
    assert out["before"] is None
    assert out["labels"] == ["Converting video to H.264 (one time)",
                             "Converting video to H.264 (one time) · 10%",
                             "Converting video to H.264 (one time) · 20%",
                             "Converting video to H.264 (one time) · 40%",
                             "Converting video to H.264 (one time) · 80%"]
    assert all(f == pytest.approx(0.15) for f in out["fractions"])  # the bar keeps its stages
    assert out["etas"] == [180, 160, 120, 40]
    assert out["etas"] == sorted(out["etas"], reverse=True)
    assert out["sameStart"] is True
    assert out["after"] == "Transcribing speech" and out["afterStage"] == "transcribe"
    assert out["kept"] is True
