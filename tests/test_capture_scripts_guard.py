"""The Store screenshot scripts take over the real mouse and keyboard, so they
refuse to start unless -AllowRealInput is given: an agent or a test that runs
one by accident must not grab the screen of whoever is using the PC."""

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = [ROOT / "scripts" / "capture_store_pages.ps1", ROOT / "scripts" / "capture_screenshots.ps1"]


@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_the_guard_comes_before_anything_touches_the_screen(script):
    text = script.read_text(encoding="utf-8-sig")
    assert "[switch]$AllowRealInput" in text
    guard = text.index("if (-not $AllowRealInput)")
    assert guard < text.index("Add-Type")
    assert guard < text.index("SetForegroundWindow(")
    assert "exit 2" in text[guard:text.index("Add-Type")]
    assert "-AllowRealInput" in text.splitlines()[2]   # the usage line shows the switch


def _powershell():
    if sys.platform != "win32":
        return None
    return shutil.which("powershell") or shutil.which("pwsh")


@pytest.mark.skipif(_powershell() is None, reason="needs Windows PowerShell")
@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_without_the_switch_it_refuses_and_says_why(script):
    run = subprocess.run([_powershell(), "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                          "-File", str(script)], capture_output=True, text=True, timeout=60)
    assert run.returncode == 2
    assert "takes over the mouse and keyboard" in run.stdout
    assert "-AllowRealInput" in run.stdout


@pytest.mark.skipif(_powershell() is None, reason="needs Windows PowerShell")
@pytest.mark.parametrize("script", SCRIPTS, ids=lambda p: p.name)
def test_the_script_still_parses(script):
    # Only parsed, never run with the switch: that would take the real screen.
    command = ("$e = $null; [void][System.Management.Automation.Language.Parser]::ParseFile("
               f"'{script}', [ref]$null, [ref]$e); $e.Count")
    run = subprocess.run([_powershell(), "-NoProfile", "-NonInteractive", "-Command", command],
                         capture_output=True, text=True, timeout=60)
    assert run.stdout.strip() == "0", run.stdout + run.stderr
