"""Check the build Python before anything is frozen into an installer.

    python scripts/check_release_deps.py

PyInstaller freezes whatever happens to be installed in the Python that runs
it. Nothing used to compare that with requirements.txt, so an installer could
ship packages older than the app's own floors: a yt-dlp that can no longer
download from Kick, a certifi that still trusts a compromised root. This
checks, before freezing:

  * the Python is the one plugins are promised (3.11, APP_PYTHON in
    sdk/python/clipskitty_sdk/host.py);
  * every package requirements.txt and requirements-build.txt name (for this
    platform) is installed, at a version they allow.

It stops with one plain line per problem, "X is Y; requirements.txt wants Z",
and writes build/BUILD-VERSIONS.txt, the Python and every installed package
with its version, so a shipped installer can always be traced back to exactly
what went into it.

build_installer.py and build_msix.py call it. To fix a failure, see
docs/RELEASING.md: pip install -r requirements.txt -r requirements-build.txt,
then pip install -U yt-dlp. Never -U on the whole file.
"""

from __future__ import annotations

import importlib.metadata as md
import platform
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SDK = ROOT / "sdk" / "python"
REQUIREMENT_FILES = ("requirements.txt", "requirements-build.txt")
VERSIONS_FILE = ROOT / "build" / "BUILD-VERSIONS.txt"


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def app_python() -> tuple[int, int]:
    if str(SDK) not in sys.path:
        sys.path.insert(0, str(SDK))
    from clipskitty_sdk.host import APP_PYTHON

    return tuple(APP_PYTHON)


def installed_versions() -> dict[str, str]:
    """Canonical name -> version of every distribution this Python has."""
    found: dict[str, str] = {}
    for dist in md.distributions():
        name = dist.metadata["Name"]
        if name:
            found.setdefault(canonical(name), dist.version)
    return found


def read_requirements(text: str) -> list[str]:
    """The requirement lines of a requirements file: comments, blank lines
    and pip options (-r, --index-url and the like) left out."""
    lines = []
    for raw in text.splitlines():
        line = re.sub(r"(^|\s)#.*$", "", raw).strip()
        if line and not line.startswith("-"):
            lines.append(line)
    return lines


def python_line(version_info, promised: tuple[int, int]) -> str | None:
    have = tuple(version_info[:2])
    if have == tuple(promised):
        return None
    shown = ".".join(str(p) for p in version_info[:3])
    return f"Python is {shown}; Clips Kitty builds need {promised[0]}.{promised[1]}"


def requirement_problems(file_name: str, text: str, installed: dict[str, str],
                         environment: dict | None = None) -> list[str]:
    """One line per requirement the installed set does not meet."""
    from packaging.requirements import Requirement
    from packaging.version import InvalidVersion, Version

    problems = []
    for line in read_requirements(text):
        req = Requirement(line)
        if req.marker is not None and not req.marker.evaluate(environment):
            continue
        name = canonical(req.name)
        # Floors first, as the files write them: ">=8.4.116,<9".
        wanted = ",".join(str(s) for s in sorted(req.specifier, key=lambda s: s.operator.startswith("<")))
        wanted = wanted or "it"
        have = installed.get(name)
        if have is None:
            problems.append(f"{req.name} is not installed; {file_name} wants {wanted}")
            continue
        try:
            ok = req.specifier.contains(Version(have), prereleases=True)
        except InvalidVersion:
            ok = False
        if not ok:
            problems.append(f"{req.name} is {have}; {file_name} wants {wanted}")
    return problems


def check(root: Path = ROOT, installed: dict[str, str] | None = None, version_info=None,
          promised: tuple[int, int] | None = None, environment: dict | None = None) -> list[str]:
    """Every problem with this build Python, as plain lines. Empty when it
    is fit to build a release."""
    installed = installed_versions() if installed is None else installed
    problems = []
    line = python_line(sys.version_info if version_info is None else version_info,
                       app_python() if promised is None else promised)
    if line:
        problems.append(line)
    for file_name in REQUIREMENT_FILES:
        path = root / file_name
        if not path.is_file():
            problems.append(f"{file_name} is missing from {root}")
            continue
        problems += requirement_problems(file_name, path.read_text(encoding="utf-8"), installed,
                                         environment)
    return problems


def versions_text(installed: dict[str, str], problems: list[str], version_info=None,
                  executable: str | None = None, now: datetime | None = None) -> str:
    version_info = sys.version_info if version_info is None else version_info
    now = datetime.now(timezone.utc) if now is None else now
    lines = [
        "What this Clips Kitty build was made with",
        "",
        f"Checked: {now.strftime('%Y-%m-%d %H:%M UTC')}",
        f"Python: {'.'.join(str(p) for p in version_info[:3])} ({platform.architecture()[0]})",
        f"Interpreter: {executable or sys.executable}",
        "",
    ]
    if problems:
        lines += ["Problems found (this Python was not fit to build a release):"]
        lines += [f"  - {p}" for p in problems] + [""]
    else:
        lines += ["Every package meets requirements.txt and requirements-build.txt.", ""]
    lines += [f"Installed packages ({len(installed)}):"]
    lines += [f"  {name}=={installed[name]}" for name in sorted(installed)]
    return "\n".join(lines) + "\n"


def failure_text(problems: list[str]) -> str:
    listed = "\n".join(f"  - {p}" for p in problems)
    return (
        f"The build Python does not match the requirements:\n{listed}\n\n"
        "Nothing was built. Fix the build Python (docs/RELEASING.md):\n"
        "  pip install -r requirements.txt -r requirements-build.txt\n"
        "  pip install -U yt-dlp\n"
        "Never run -U on the whole file: that pulls versions nobody has tested."
    )


def run(versions_file: Path = VERSIONS_FILE) -> str | None:
    """Check, write BUILD-VERSIONS.txt either way, and return the failure
    text, or None when the build may go on."""
    installed = installed_versions()
    problems = check(installed=installed)
    versions_file.parent.mkdir(parents=True, exist_ok=True)
    versions_file.write_text(versions_text(installed, problems), encoding="utf-8")
    return failure_text(problems) if problems else None


def main() -> int:
    failure = run()
    print(f"Wrote {VERSIONS_FILE}")
    if failure:
        print(f"\n{failure}")
        return 1
    print("The build Python meets requirements.txt and requirements-build.txt.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
