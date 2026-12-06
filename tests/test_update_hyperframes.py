"""The HyperFrames update check (scripts/update_hyperframes.py) and its weekly
workflow (.github/workflows/hyperframes-update.yml).

The registry is answered here, so nothing reaches the network, and --apply
writes temp copies of the two pinned files, never the real ones. --try needs
Node, npm and Chrome, so the workflow runs it for real; here only its result
counting is pinned.
"""

import re
import shutil
from pathlib import Path

import pytest

from scripts import update_hyperframes as up

ROOT = Path(__file__).resolve().parent.parent
WORKFLOW = ROOT / ".github" / "workflows" / "hyperframes-update.yml"

PINNED = "0.9.94"
PINNED_INTEGRITY = "sha512-" + "A" * 86 + "=="
NEW_INTEGRITY = "sha512-" + "B" * 86 + "=="


def doc(latest="0.9.100", pinned_integrity=PINNED_INTEGRITY):
    """The registry's short package document, as it looks."""
    return {
        "name": "hyperframes",
        "dist-tags": {"latest": latest, "alpha": "0.9.28-alpha.4", "desktop": "0.8.53-desktop.0"},
        "versions": {
            PINNED: {"dist": {"integrity": pinned_integrity, "tarball": "https://example.invalid/a.tgz"}},
            "0.9.100": {"dist": {"integrity": NEW_INTEGRITY, "tarball": "https://example.invalid/b.tgz"}},
        },
    }


@pytest.fixture(autouse=True)
def real_pins_untouched():
    """No test may change the real pinned files."""
    before = [p.read_bytes() for p in (up.HF_MODULE, up.FETCH_SCRIPT)]
    yield
    assert [p.read_bytes() for p in (up.HF_MODULE, up.FETCH_SCRIPT)] == before


@pytest.fixture
def registry(monkeypatch):
    """The registry's answer, settable; any real request fails the test."""
    answer = {"doc": doc()}
    seen = []

    def fake(url):
        seen.append(url)
        return answer["doc"]

    monkeypatch.setattr(up, "get_json", fake)
    answer["seen"] = seen
    return answer


@pytest.fixture
def pins(tmp_path, monkeypatch):
    """Temp copies of the two pinned files, in place of the real ones."""
    hf_copy = tmp_path / "hyperframes.py"
    fetch_copy = tmp_path / "fetch_hyperframes.py"
    shutil.copyfile(up.HF_MODULE, hf_copy)
    shutil.copyfile(up.FETCH_SCRIPT, fetch_copy)
    up.write_pins(PINNED, PINNED_INTEGRITY, hf_copy, fetch_copy)
    monkeypatch.setattr(up, "HF_MODULE", hf_copy)
    monkeypatch.setattr(up, "FETCH_SCRIPT", fetch_copy)
    return hf_copy, fetch_copy


# ---- versions ------------------------------------------------------------------


@pytest.mark.parametrize(("newer", "older"), [
    ("0.9.100", "0.9.94"),     # by number, not by text
    ("0.10.0", "0.9.100"),
    ("1.0.0", "0.99.99"),
    ("1.0.0", "1.0.0-beta.2"),  # a release after its pre-releases
    ("1.0.0-beta.10", "1.0.0-beta.2"),
    ("1.0.0-beta.1", "1.0.0-alpha.9"),
])
def test_versions_compare_by_number(newer, older):
    assert up.is_newer(newer, older)
    assert not up.is_newer(older, newer)


def test_the_same_version_is_not_newer():
    assert not up.is_newer("0.9.94", "0.9.94")


@pytest.mark.parametrize("bad", ["", "latest", "0.9", "v0.9.94", "0.9.94; rm -rf /", "0.9.94\nupdate=true"])
def test_anything_but_a_version_is_refused(bad):
    with pytest.raises(up.UpdateError):
        up.parse_version(bad)


# ---- the pins ------------------------------------------------------------------


def test_the_real_pins_read():
    version, integrity = up.read_pins()
    from video import hyperframes as hf

    assert version == hf.VERSION
    assert up.INTEGRITY_RE.fullmatch(integrity)


def test_apply_writes_both_pins_and_nothing_else(pins, registry, capsys):
    hf_copy, fetch_copy = pins
    hf_before, fetch_before = hf_copy.read_text(encoding="utf-8"), fetch_copy.read_text(encoding="utf-8")

    assert up.main(["--apply", "0.9.100"]) == 0

    assert up.read_pins(hf_copy, fetch_copy) == ("0.9.100", NEW_INTEGRITY)
    hf_after, fetch_after = hf_copy.read_text(encoding="utf-8"), fetch_copy.read_text(encoding="utf-8")
    assert hf_after == hf_before.replace(f'VERSION = "{PINNED}"', 'VERSION = "0.9.100"')
    assert fetch_after == fetch_before.replace(PINNED_INTEGRITY, NEW_INTEGRITY)
    out = capsys.readouterr().out
    assert "Nothing was installed" in out
    assert "fetch_hyperframes.py --force" in out
    assert "pull request" in out


def test_apply_refuses_a_version_the_registry_lacks(pins, registry):
    hf_copy, fetch_copy = pins
    assert up.main(["--apply", "0.9.101"]) == 1
    assert up.read_pins(hf_copy, fetch_copy) == (PINNED, PINNED_INTEGRITY)


def test_apply_refuses_an_integrity_that_isnt_sha512(pins, registry):
    registry["doc"]["versions"]["0.9.100"]["dist"]["integrity"] = 'sha1-abc"\nimport os'
    assert up.main(["--apply", "0.9.100"]) == 1
    assert up.read_pins(*pins) == (PINNED, PINNED_INTEGRITY)


def test_write_pins_leaves_both_files_alone_when_one_has_no_pin(tmp_path):
    hf_copy, fetch_copy = tmp_path / "a.py", tmp_path / "b.py"
    hf_copy.write_text('VERSION = "0.9.94"\n', encoding="utf-8")
    fetch_copy.write_text("nothing pinned here\n", encoding="utf-8")
    with pytest.raises(up.UpdateError):
        up.write_pins("0.9.100", NEW_INTEGRITY, hf_copy, fetch_copy)
    assert hf_copy.read_text(encoding="utf-8") == 'VERSION = "0.9.94"\n'


# ---- the check and its summary ---------------------------------------------------


def test_check_sees_the_update(registry):
    result = up.check(registry["doc"], PINNED, PINNED_INTEGRITY)
    assert result["update"] is True
    assert result["latest"] == "0.9.100"
    assert result["latest_integrity"] == NEW_INTEGRITY
    assert result["problems"] == []


def test_check_with_nothing_newer(registry):
    result = up.check(doc(latest=PINNED), PINNED, PINNED_INTEGRITY)
    assert result["update"] is False
    assert up.summary_text(result) == "## HyperFrames\n\nHyperFrames 0.9.94 is the newest.\n"


def test_check_flags_a_pin_the_registry_disagrees_with():
    result = up.check(doc(latest=PINNED, pinned_integrity=NEW_INTEGRITY), PINNED, PINNED_INTEGRITY)
    assert result["problems"]
    assert "**Problem:**" in up.summary_text(result)


def test_check_refuses_a_latest_that_isnt_a_version():
    with pytest.raises(up.UpdateError):
        up.check(doc(latest="0.9.100\nupdate=false"), PINNED, PINNED_INTEGRITY)


def test_the_summary_names_the_version_and_every_step(registry):
    text = up.summary_text(up.check(registry["doc"], PINNED, PINNED_INTEGRITY))
    assert "HyperFrames **0.9.100** is out. Clips Kitty pins 0.9.94." in text
    assert "1. `python scripts/update_hyperframes.py --apply 0.9.100`" in text
    assert "2. `python scripts/fetch_hyperframes.py --force`" in text
    assert "3. `python -m pytest tests/test_hyperframes.py tests/test_update_hyperframes.py`" in text
    assert "4. for the installer: if their pinned Chrome changed, set CHROME_VERSION" in text
    assert "`python scripts/fetch_hyperframes.py --print-pin`" in text
    assert '5. open a pull request with the changed files ("Update HyperFrames to 0.9.100")' in text
    assert chr(0x2014) not in text  # no em dashes in what he reads


def test_check_writes_the_summary_and_the_outputs(pins, registry, tmp_path, monkeypatch, capsys):
    summary, outputs = tmp_path / "summary.md", tmp_path / "outputs.txt"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.setenv("GITHUB_OUTPUT", str(outputs))

    assert up.main(["--check"]) == 0

    assert registry["seen"] == [up.REGISTRY_URL]
    assert "HyperFrames **0.9.100** is out" in summary.read_text(encoding="utf-8")
    assert outputs.read_text(encoding="utf-8").splitlines() == [
        "pinned=0.9.94", "latest=0.9.100", "update=true", "problems=false"]
    assert "0.9.100" in capsys.readouterr().out


def test_check_without_the_registry_says_so(pins, monkeypatch, tmp_path):
    def down(url):
        raise OSError("no network")

    monkeypatch.setattr(up, "get_json", down)
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    monkeypatch.delenv("GITHUB_OUTPUT", raising=False)
    assert up.main(["--check"]) == 1
    assert "couldn't be read" in summary.read_text(encoding="utf-8")


def test_try_refuses_a_version_before_anything_runs(monkeypatch):
    monkeypatch.setattr(up, "try_version", lambda *a, **k: pytest.fail("nothing may run"))
    assert up.main(["--try", "0.9.94 && echo"]) == 1


def test_try_uses_the_pinned_integrity_for_the_pinned_version(pins, monkeypatch):
    monkeypatch.setattr(up, "get_json", lambda url: pytest.fail("the pin needs no registry"))
    got = {}

    def fake_try(version, integrity, block, keep):
        got.update(version=version, integrity=integrity)
        return [{"step": s, "ok": True, "detail": ""} for s in range(6)]

    monkeypatch.setattr(up, "try_version", fake_try)
    assert up.main(["--try", PINNED]) == 0
    assert got == {"version": PINNED, "integrity": PINNED_INTEGRITY}


def test_try_uses_the_registry_integrity_for_a_new_version(pins, registry, monkeypatch):
    got = {}
    monkeypatch.setattr(up, "try_version",
                        lambda version, integrity, block, keep: got.update(i=integrity) or [])
    assert up.main(["--try", "0.9.100"]) == 1  # no steps ran, so it didn't pass
    assert got == {"i": NEW_INTEGRITY}


def test_try_passes_only_when_every_step_did():
    six = [{"step": str(n), "ok": True, "detail": ""} for n in range(6)]
    assert up.passed(six)
    assert not up.passed(six[:5])
    assert not up.passed([*six[:5], {"step": "alpha", "ok": False, "detail": ""}])


def test_try_summary_is_a_table():
    text = up.try_summary("0.9.100", [{"step": "install", "ok": True, "detail": "a | b"},
                                      {"step": "render (make)", "ok": False, "detail": "x\ny"}], "the update")
    assert text.splitlines() == [
        "### Tried HyperFrames 0.9.100 (the update)", "",
        "| Step | Result | Detail |", "|---|---|---|",
        "| install | pass | a / b |",
        "| render (make) | FAIL | x y |",
    ]


# ---- the workflow ----------------------------------------------------------------


@pytest.fixture
def workflow():
    yaml = pytest.importorskip("yaml")
    return yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))


def test_the_workflow_parses_and_runs_when_it_should(workflow):
    on = workflow.get("on", workflow.get(True))  # YAML 1.1 reads a bare `on` as True
    assert on["schedule"][0]["cron"]
    assert "workflow_dispatch" in on
    assert set(on["pull_request"]["paths"]) == {".github/workflows/hyperframes-update.yml",
                                                "scripts/update_hyperframes.py",
                                                "scripts/fetch_hyperframes.py",
                                                "video/hyperframes.py"}


def test_the_workflow_only_reads(workflow):
    assert workflow["permissions"] == {"contents": "read"}
    for job in workflow["jobs"].values():
        assert job.get("permissions", {"contents": "read"}) == {"contents": "read"}
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "secrets." not in text
    for step in workflow["jobs"]["check"]["steps"]:
        if str(step.get("uses", "")).startswith("actions/checkout"):
            assert step["with"]["persist-credentials"] is False


def test_every_action_is_pinned_to_a_commit(workflow):
    text = WORKFLOW.read_text(encoding="utf-8")
    uses = re.findall(r"^\s*-?\s*uses:\s*(\S+)(.*)$", text, re.M)
    assert uses
    for ref, comment in uses:
        assert re.fullmatch(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}", ref), ref
        assert re.match(r"\s+# v\d", comment), f"{ref} needs a version comment"


def test_the_workflow_ends_red_when_an_update_waits(workflow):
    steps = {s.get("id") or s.get("name"): s for s in workflow["jobs"]["check"]["steps"]}
    assert "--check" in steps["look"]["run"]
    assert '--try "$PINNED"' in steps["pinned"]["run"]
    assert steps["newer"]["if"] == "steps.look.outputs.update == 'true'"
    assert '--try "$LATEST"' in steps["newer"]["run"]
    verdict = steps["Say what to do"]
    assert verdict["if"] == "always()"
    assert "is waiting" in verdict["run"]
    assert 'exit "$red"' in verdict["run"]
    # Registry values reach the shell through env, never pasted into a script.
    for step in steps.values():
        assert "${{" not in str(step.get("run", ""))
