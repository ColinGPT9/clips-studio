"""fix-1205 (M5): HyperFrames' check failing only to end its own processes.

With the PC busy (every core near 100%) their headless browser could not be
stopped ("kill EPERM"), and the animation failed with "The animation didn't
pass HyperFrames' checks: check_runtime_failure: kill EPERM; kill EPERM |
check_cleanup_failure: kill EPERM; ...". That is not a problem with the
animation: the check is run once more, and if only such failures are left
the animation goes on with a warning in the log. A real content failure
(sweep_static, first_frame_empty and the rest) still stops it.

The check outputs below are shaped as their CLI prints `check --json`
(hyperframes dist buildReport / findingAtRoot), with the messages recorded on
Dec 4-5 (int/qc-anim/s3/results.txt, the owner's click-through)."""

import json
import subprocess

import pytest

from video import hyperframes as hf


def finding(code, message, severity="error"):
    return {"code": code, "severity": severity, "message": message, "selector": "[data-composition-id]",
            "dataAttributes": {}, "sourceFile": "index.html", "bbox": {"x": 0, "y": 0, "width": 0, "height": 0},
            "time": 0}


def report(*runtime, layout=(), motion=()):
    ok = not any(f["severity"] == "error" for f in (*runtime, *layout, *motion))
    return {"ok": ok, "strict": False, "browserSkipped": False,
            "lint": {"findings": [], "errorCount": 0, "warningCount": 0},
            "runtime": {"findings": list(runtime)}, "layout": {"findings": list(layout)},
            "motion": {"findings": list(motion), "enabled": True}, "contrast": {"findings": []},
            "craft": {"findings": []}}


def done(rep=None, code=None, stderr=""):
    out = "" if rep is None else "Checking index.html\n" + json.dumps(rep)
    rc = code if code is not None else (0 if rep is None or rep["ok"] else 1)
    return subprocess.CompletedProcess(["node"], rc, stdout=out, stderr=stderr)


LINT_OK = done({"ok": True, "findings": [], "errorCount": 0, "warningCount": 0})

# As recorded: the runtime failure the busy PC gave, both parts kills.
KILLS = report(finding("check_runtime_failure", "kill EPERM; kill EPERM"),
               finding("check_cleanup_failure", "kill EPERM; kill EPERM; kill EPERM; kill EPERM"))
# The once-only form seen on Dec 5.
CLEANUP_ONLY = report(finding("check_cleanup_failure", "kill EPERM"))
PASSED = report()
STILL = report(finding("sweep_static", "Nothing on screen moved under seek.", "warning"))
RUNTIME_ERROR = report(finding("check_runtime_failure", "ReferenceError: gsap is not defined"))


@pytest.fixture
def cli(monkeypatch):
    """run_cli answering lint, then each check from `checks` in turn."""
    calls: list = []

    def install(*checks):
        queue = list(checks)

        def run(args, cwd, root=None, timeout=600):
            calls.append(args[0])
            if args[0] == "lint":
                return LINT_OK
            return queue.pop(0)

        monkeypatch.setattr(hf, "run_cli", run)
        return calls

    return install


def test_kill_failures_twice_go_on_with_a_warning(cli, tmp_path, caplog):
    calls = cli(done(KILLS), done(KILLS))
    with caplog.at_level("WARNING"):
        assert hf.validate(tmp_path) == []
    assert calls == ["lint", "check", "check"]
    assert "could not end its own processes" in caplog.text


def test_cleanup_only_twice_goes_on(cli, tmp_path):
    cli(done(CLEANUP_ONLY), done(CLEANUP_ONLY))
    assert hf.validate(tmp_path) == []


def test_kill_failures_then_a_clean_check_pass(cli, tmp_path):
    calls = cli(done(KILLS), done(PASSED))
    assert hf.validate(tmp_path) == [] and calls.count("check") == 2


def test_a_real_failure_after_the_kills_still_stops_it(cli, tmp_path):
    cli(done(KILLS), done(report(finding("check_runtime_failure", "ReferenceError: gsap is not defined"),
                                 finding("check_cleanup_failure", "kill EPERM"))))
    errors = hf.validate(tmp_path)
    # Only the real failure, in its own words: the kill is left out.
    assert errors == ["check_runtime_failure: ReferenceError: gsap is not defined"]


def test_a_real_failure_is_never_retried(cli, tmp_path):
    calls = cli(done(RUNTIME_ERROR))
    assert hf.validate(tmp_path) == ["check_runtime_failure: ReferenceError: gsap is not defined"]
    assert calls == ["lint", "check"]


def test_a_still_animation_still_stops_even_beside_a_kill(cli, tmp_path):
    rep = report(finding("check_cleanup_failure", "kill EPERM"),
                 motion=[finding(hf.WARN_STILL, "Nothing on screen moved under seek.", "warning")])
    cli(done(rep))
    errors = hf.validate(tmp_path, warn_codes=(hf.WARN_STILL,))
    assert len(errors) == 1 and errors[0].startswith(hf.WARN_STILL)


def test_a_still_warning_alone_stops_it_as_before(cli, tmp_path):
    cli(done(STILL, code=0))
    assert hf.validate(tmp_path, warn_codes=(hf.WARN_STILL,))[0].startswith(hf.WARN_STILL)


def test_an_empty_first_frame_still_stops_it(cli, tmp_path):
    rep = report(finding(hf.WARN_EMPTY_START, "The first frame shows nothing.", "error"))
    cli(done(rep))
    assert hf.validate(tmp_path)[0].startswith(hf.WARN_EMPTY_START)


@pytest.mark.parametrize("error, end", [
    ("check_runtime_failure: kill EPERM; kill EPERM", True),
    ("check_runtime_failure: kill EPERM", True),
    ("check_runtime_failure: kill ESRCH; kill EPERM", True),
    ("check_cleanup_failure: kill EPERM; kill EPERM; kill EPERM; kill EPERM", True),
    ("check_cleanup_failure: Browser closed unexpectedly Fix: run it again", True),
    ("check_runtime_failure: ReferenceError: gsap is not defined", False),
    ("check_runtime_failure: kill EPERM; ReferenceError: x", False),
    ("check_runtime_failure: ", False),
    ("sweep_static: kill EPERM", False),
    ("first_frame_empty: The first frame shows nothing.", False),
    ("check_deadline: kill EPERM", False),
])
def test_what_counts_as_only_ending_processes(error, end):
    assert hf.process_end_failure(error) is end

