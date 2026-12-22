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
    platform) is installed, at a version they allow;
  * the yt-dlp-ejs that requirements.txt pins is the one the installed yt-dlp
    asks for in its own metadata: with another, yt-dlp ignores the scripts and
    the YouTube cookies fallback stops working;
  * on Windows, the onnxruntime is Microsoft's onnxruntime-directml at the
    version requirements-directml.txt pins, alone in its folder and with
    DirectML.dll inside: the one graphics path for AMD, Intel and NVIDIA
    cards (core/dml.py). The plain onnxruntime that faster-whisper, Piper,
    Kokoro and RapidOCR pull in writes the same folder, so it must be gone.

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
DIRECTML_FILE = "requirements-directml.txt"
DIRECTML_FIX = ("pip uninstall -y onnxruntime onnxruntime-directml, then "
                "pip install --no-deps --require-hashes -r requirements-directml.txt")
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


def ejs_problems(text: str, installed: dict[str, str], requires: list[str]) -> list[str]:
    """requirements.txt's yt-dlp-ejs pin against the one the installed yt-dlp
    asks for (`requires`, the requirement lines of its metadata). Quiet while
    yt-dlp is missing or too old: that has its own line, and an old yt-dlp
    must not talk anyone into moving the pin back."""
    from packaging.requirements import Requirement

    ours = {canonical(r.name): r for r in map(Requirement, read_requirements(text))}
    have, floor = installed.get("yt-dlp"), ours.get("yt-dlp")
    if have is None or floor is None or not floor.specifier.contains(have, prereleases=True):
        return []
    pin = next((s.version for s in ours["yt-dlp-ejs"].specifier if s.operator == "=="), None) \
        if "yt-dlp-ejs" in ours else None
    wanted = next((r.specifier for r in map(Requirement, requires) if canonical(r.name) == "yt-dlp-ejs"), None)
    if wanted is None:
        return [f"yt-dlp {have} does not say which yt-dlp-ejs it wants; requirements.txt pins {pin}"]
    if pin is None or not wanted.contains(pin):
        return [f"yt-dlp {have} asks for yt-dlp-ejs {str(wanted).removeprefix('==')}; requirements.txt pins {pin}. "
                "Move the two together"]
    return []


def directml_pin(text: str) -> str | None:
    """The version requirements-directml.txt pins onnxruntime-directml to."""
    for line in read_requirements(text):
        match = re.match(r"onnxruntime[-_]directml\s*==\s*([0-9][^\s;]*)", line, re.IGNORECASE)
        if match:
            return match.group(1)
    return None


def _real_directml_files() -> tuple[bool, bool]:
    """(onnxruntime shares onnxruntime-directml's folder, DirectML.dll is in
    the onnxruntime package), read from this Python. Two distributions in
    different site folders (a venv over the system Python) do not clash."""
    import importlib.util

    folders = {}
    for dist in md.distributions():
        name = canonical(dist.metadata["Name"] or "")
        if name in ("onnxruntime", "onnxruntime-gpu", "onnxruntime-directml"):
            folders.setdefault(name, set()).add(str(Path(dist.locate_file("")).resolve()).lower())
    mine = folders.get("onnxruntime-directml", set())
    clash = any(mine & folders.get(other, set()) for other in ("onnxruntime", "onnxruntime-gpu"))
    spec = importlib.util.find_spec("onnxruntime")
    places = list(spec.submodule_search_locations or []) if spec else []
    dll = any((Path(p) / "capi" / "DirectML.dll").is_file() for p in places)
    return clash, dll


def directml_problems(text: str, installed: dict[str, str], environment: dict | None = None,
                      files: tuple[bool, bool] | None = None) -> list[str]:
    """Windows only: onnxruntime-directml at the pinned version, alone in its
    folder, with DirectML.dll. `files` is (clash, dll present); None skips
    the folder checks (tests with made-up versions)."""
    from packaging.markers import default_environment

    env = {**default_environment(), **(environment or {})}
    if env.get("sys_platform") != "win32":
        return []
    pin = directml_pin(text)
    if pin is None:
        return [f"{DIRECTML_FILE} pins no onnxruntime-directml version"]
    have = installed.get("onnxruntime-directml")
    if have is None:
        return [f"onnxruntime-directml is not installed; {DIRECTML_FILE} wants =={pin}. Run: {DIRECTML_FIX}"]
    problems = []
    if have != pin:
        problems.append(f"onnxruntime-directml is {have}; {DIRECTML_FILE} wants =={pin}")
    if files is not None:
        clash, dll = files
        if clash:
            other = installed.get("onnxruntime") or installed.get("onnxruntime-gpu") or "?"
            problems.append(f"onnxruntime {other} is installed beside onnxruntime-directml and both write the "
                            f"same onnxruntime folder. Run: {DIRECTML_FIX}")
        if not dll:
            problems.append(f"the onnxruntime package has no capi/DirectML.dll. Run: {DIRECTML_FIX}")
    return problems


def check(root: Path = ROOT, installed: dict[str, str] | None = None, version_info=None,
          promised: tuple[int, int] | None = None, environment: dict | None = None,
          directml_files: tuple[bool, bool] | None = None,
          yt_dlp_requires: list[str] | None = None) -> list[str]:
    """Every problem with this build Python, as plain lines. Empty when it
    is fit to build a release. `yt_dlp_requires` is the requirement lines in
    yt-dlp's metadata; None with a made-up `installed` skips that check."""
    real = installed is None
    installed = installed_versions() if installed is None else installed
    problems = []
    line = python_line(sys.version_info if version_info is None else version_info,
                       app_python() if promised is None else promised)
    if line:
        problems.append(line)
    dml_path = root / DIRECTML_FILE
    seen = dict(installed)
    if dml_path.is_file():
        dml_text = dml_path.read_text(encoding="utf-8")
        files = _real_directml_files() if real and directml_files is None else directml_files
        dml = directml_problems(dml_text, installed, environment, files)
        # requirements.txt names "onnxruntime", the module every user imports.
        # On Windows the build's copy of that module is onnxruntime-directml.
        if not dml and "onnxruntime-directml" in installed and (environment or {}).get(
                "sys_platform", sys.platform) == "win32":
            seen["onnxruntime"] = installed["onnxruntime-directml"]
        problems += dml
    for file_name in REQUIREMENT_FILES:
        path = root / file_name
        if not path.is_file():
            problems.append(f"{file_name} is missing from {root}")
            continue
        text = path.read_text(encoding="utf-8")
        problems += requirement_problems(file_name, text, seen, environment)
        if file_name == "requirements.txt" and yt_dlp_requires is not None:
            problems += ejs_problems(text, seen, yt_dlp_requires)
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
    requires = md.requires("yt-dlp") or [] if "yt-dlp" in installed else None
    problems = check(installed=installed, yt_dlp_requires=requires)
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
