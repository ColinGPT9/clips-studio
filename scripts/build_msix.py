"""Build the Microsoft Store package.

    python scripts/build_msix.py

The sibling of build_installer.py. That script produces the NSIS installer
that ships from GitHub and Hugging Face; this one produces the MSIX/appx
package that goes to Partner Center. They build the same application from the
same source: only the wrapper and two runtime behaviours differ, and those are
decided at runtime in ui/src/main/distribution.ts rather than by compiling
something different.

    1. check the build Python and its packages, the build tools, and
       Developer Mode
    2. freeze the Python engine (or reuse it with --skip-backend)
    3. build the Electron front end
    4. wrap both in an appx package -> release/, then check that the
       licence files are inside it and that the manifest declares the
       microphone (AI Chat's microphone, ui/build/appxManifest.cjs)

Flags:
    --skip-backend    reuse the frozen backend from a previous run
    --skip-ui         reuse the previously built renderer

WHAT YOU MUST DO FIRST
    Fill in the four placeholders in the `appx:` block of
    ui/electron-builder.yml with the values Partner Center gives you. This
    script refuses to build without them, because a package built on
    placeholder identity cannot be uploaded and finding that out at the upload
    step wastes an hour of packaging.

    docs/MSSTORE.md walks through getting them.
"""

import argparse
import json
import os
import re
import sys
import winreg
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
UI = ROOT / "ui"
BUILDER_CONFIG = UI / "electron-builder.yml"
PACKAGE_JSON = UI / "package.json"
RELEASE = ROOT / "release"

sys.path.insert(0, str(ROOT / "scripts"))
import msix_capabilities  # noqa: E402
import release_bundles  # noqa: E402
import release_legal  # noqa: E402
from build_installer import (  # noqa: E402
    build_ui,
    check_packed_bundles,
    check_packed_legal,
    check_release_python,
    check_staged_bundles,
    check_tools,
    ensure_vendored,
    export_vision_onnx,
    freeze_backend,
    python_problem,
    run,
    say,
    smoke_test_backend,
    stage_animations,
    stage_legal,
)


def store_version(app_version: str) -> str:
    """The four-part package version: the app's own version, plus ".0".

        1.1.3  ->  1.1.3.0
        1.2.0  ->  1.2.0.0
        2.0.0  ->  2.0.0.0

    Microsoft's rule, from the MSIX app package requirements: the fourth part
    is reserved for the Store and must be 0, the rest are 0-65535, "except for
    the first section, which cannot be 0".

    This used to add one to the major, because the app was on 0.x and 0.1.2.0
    is rejected at upload. That produced two version numbers for one release --
    0.1.2 in the app, 1.1.2.0 on the Store -- which is a mapping somebody has
    to remember and get right on every submission.

    The app moved to 1.1.3 to end that. It is deliberately not 1.0.0: the
    Store also requires each submission to be higher than the last, and
    1.1.2.0 is already published, so 1.0.0.0 would be refused. 1.1.3.0 clears
    it and lets the two numbers finally be the same one.

    Which is why the major may never be 0 again -- that would reintroduce the
    offset and the confusion with it.
    """
    parts = app_version.split("-")[0].split(".")
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        sys.exit(f"\nCannot map version {app_version!r} to a Store version: expected X.Y.Z")
    major, minor, patch = (int(p) for p in parts)
    if major == 0:
        sys.exit(
            f"\nversion {app_version} has a major of 0, which the Store rejects. "
            "Since 1.1.3 the app version IS the Store version — use 1.x or above."
        )
    for name, value in (("major", major), ("minor", minor), ("patch", patch)):
        if value > 65535:
            sys.exit(f"\n{name} version {value} exceeds the 65535 the Store allows")
    return f"{major}.{minor}.{patch}.0"


def developer_mode_on() -> bool:
    """Windows Developer Mode.

    NOT required to build -- see makeappx_available(). It is required to
    *install* the finished package, because the package is deliberately
    unsigned and Windows will not sideload one without it.
    """
    try:
        key = winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\AppModelUnlock",
        )
        with key:
            return winreg.QueryValueEx(key, "AllowDevelopmentWithoutDevLicense")[0] == 1
    except OSError:
        return False


def wincodesign_dirs() -> list[Path]:
    """Extracted winCodeSign copies in electron-builder's cache.

    A failed appx build leaves one of these behind every time, because
    app-builder downloads the archive again and extracts to a fresh
    numerically-named directory rather than reusing the last one.

    DO NOT DELETE THEM. They look like litter and they are not:
    ui/build/afterPack.cjs finds rcedit-x64.exe by scanning exactly this
    directory, and it is the only copy on the machine. Removing them costs the
    NSIS installer its embedded icon, and afterPack warns rather than failing,
    so the loss is silent.

    They also each contain makeappx.exe and signtool.exe, which is what makes
    them look usable for the appx build. They are not usable for that either:
    app-builder picks its own directory per attempt and never reads these.
    """
    cache = Path(os.environ.get("LOCALAPPDATA", "")) / "electron-builder" / "Cache" / "winCodeSign"
    if not cache.is_dir():
        return []
    return [d for d in cache.iterdir() if d.is_dir() and d.name.isdigit()]


def read_app_version() -> str:
    return json.loads(PACKAGE_JSON.read_text(encoding="utf-8"))["version"]


def stale_backend() -> tuple[Path, float] | None:
    """The newest engine source newer than the frozen api.exe, if any.

    --skip-backend is there to save the several minutes PyInstaller spends on
    PyTorch, and it is genuinely useful while iterating on packaging. It is
    also a trap: the package looks finished and ships an engine from whenever
    you last froze it.

    That is not hypothetical. The first Store package built here carried an
    engine two days old, so it was missing the very fix that stops settings
    writes landing inside the read-only package -- and switching models in the
    installed package failed with HTTP 500, which is precisely the bug the fix
    exists to prevent.

    Timestamps, because there is no cheap way to ask the exe what it contains.
    PyInstaller stores modules zlib-compressed inside the executable's PYZ
    archive, so grepping api.exe for a function name finds nothing whether or
    not it is in there -- `resolve_data_dir` has been in core/paths.py for
    months and is equally invisible. The only real check is behavioural: run
    the packaged app and see what it does.
    """
    exe = ROOT / "build" / "dist" / "backend" / "api.exe"
    if not exe.exists():
        return None
    frozen_at = exe.stat().st_mtime
    newest: tuple[Path, float] | None = None
    for folder in ("core", "server", "llm", "video", "analysis", "multilingual",
                   "sources", "transcription", "publish", "longform", "creator",
                   "video_editor", "config"):
        for path in (ROOT / folder).rglob("*.py"):
            mtime = path.stat().st_mtime
            if mtime > frozen_at and (newest is None or mtime > newest[1]):
                newest = (path, mtime)
    for name in ("main.py", "clips-studio.spec"):
        path = ROOT / name
        if path.exists() and path.stat().st_mtime > frozen_at:
            if newest is None or path.stat().st_mtime > newest[1]:
                newest = (path, path.stat().st_mtime)
    return newest


def check_identity() -> None:
    """Refuse to build on placeholder Store identity."""
    text = BUILDER_CONFIG.read_text(encoding="utf-8")
    block = re.search(r"^appx:\n(?:[ \t].*\n|\n)*", text, re.MULTILINE)
    if not block:
        sys.exit(f"\nNo `appx:` block in {BUILDER_CONFIG.relative_to(ROOT)}.")
    missing = [
        field
        for field in ("identityName", "publisher", "publisherDisplayName")
        if re.search(rf"^\s+{field}:\s*PLACEHOLDER", block.group(0), re.MULTILINE)
    ]
    if missing:
        sys.exit(
            "\nStore identity is still on placeholders: "
            + ", ".join(missing)
            + f"\n\nFill them in in {BUILDER_CONFIG.relative_to(ROOT)} with the values from\n"
            "Partner Center -> General -> View product identity.\n"
            "docs/MSSTORE.md walks through it.\n\n"
            "A package built on placeholders cannot be uploaded, so this stops here\n"
            "rather than after twenty minutes of packaging."
        )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--skip-backend", action="store_true")
    parser.add_argument("--skip-ui", action="store_true")
    args = parser.parse_args()

    if sys.platform != "win32":
        sys.exit("The Store package can only be built on Windows.")

    app_version = read_app_version()
    package_version = store_version(app_version)

    say("1/4", "checking build tools and Store identity")
    if not args.skip_backend:
        # The same checks as the installer, before anything is frozen.
        problem = python_problem(sys.version_info)
        if problem:
            sys.exit(f"\n{problem}")
        check_release_python()
    check_tools(args.skip_ui)
    check_identity()
    if not developer_mode_on():
        leftovers = wincodesign_dirs()
        sys.exit(
            "\nWindows Developer Mode is off, and the appx build cannot work without it.\n\n"
            "  Settings > System > For developers > Developer Mode\n\n"
            "electron-builder fetches makeappx.exe inside an archive that also contains\n"
            "macOS symlinks. An ordinary Windows account cannot create those, so the\n"
            "extraction exits non-zero and the whole build is abandoned -- every time,\n"
            "because it re-downloads to a fresh directory on each attempt rather than\n"
            "reusing the previous one.\n\n"
            "Developer Mode is also what lets you install the finished package to\n"
            "test it, so it is needed either way.\n"
            + (
                f"\nNote: the {len(leftovers)} numbered directories under\n"
                f"  {leftovers[0].parent}\n"
                "look like leftovers from those failed attempts. Do not delete them --\n"
                "build/afterPack.cjs takes rcedit out of there to put the icon on the\n"
                "installer .exe, and it is the only copy on this machine.\n"
                if leftovers
                else ""
            )
        )
    print("    Developer Mode:  on")
    print(f"    app version:     {app_version}")
    print(f"    package version: {package_version}   (the app version, plus the Store's trailing .0)")

    if not args.skip_backend:
        say("2/4", "fetching vendored binaries and freezing the Python engine")
        ensure_vendored()
        export_vision_onnx()
        freeze_backend()
        smoke_test_backend()
    else:
        print("\n=== 2/4: reusing the frozen backend")
        stale = stale_backend()
        if stale:
            path, mtime = stale
            when = datetime.fromtimestamp(mtime).strftime("%Y-%m-%d %H:%M")
            sys.exit(
                f"\nThe frozen engine is older than the source.\n\n"
                f"  {path.relative_to(ROOT)} changed {when}, after api.exe was built.\n\n"
                "Packaging now would ship an engine that does not contain that change,\n"
                "and the package would look perfectly fine while behaving like old code.\n\n"
                "Drop --skip-backend and build properly."
            )

    if not args.skip_ui:
        build_ui()
    else:
        print("\n=== 3/4: reusing the previously built renderer")

    say("4/4", "packaging for the Microsoft Store")
    # Node.js and HyperFrames into build/, checked (it may reuse a backend, so
    # it stages here too, not only in the installer build).
    stage_animations()
    stage_legal()
    check_staged_bundles()
    # extraMetadata.version is what electron-builder reads to compute the
    # package version, so the Store's numbering is applied here rather than by
    # editing package.json -- the repo keeps saying 0.1.2.
    run(
        [
            "npx",
            "electron-builder",
            "--win",
            "appx",
            "--x64",
            "-c.extraMetadata.version=" + ".".join(package_version.split(".")[:3]),
        ],
        UI,
        "appx packaging",
    )

    packages = sorted(RELEASE.glob("*.appx"), key=lambda p: p.stat().st_mtime, reverse=True)
    if packages:
        check_packed_legal(RELEASE)
        problem = release_legal.problem_text(packages[0].name, release_legal.check_appx(packages[0]))
        if problem:
            sys.exit(f"\n{problem}")
        print(f"    licence files: present in {packages[0].name}")
        check_packed_bundles(packages[0].name, release_bundles.check_appx(packages[0]))
        # The microphone (AI Chat) is added by ui/build/appxManifest.cjs;
        # without it in the manifest Windows never lets the app record.
        missing_caps = msix_capabilities.check_appx(packages[0])
        if missing_caps:
            sys.exit("\n" + "\n".join(missing_caps))
        print(f"    capabilities: runFullTrust and microphone declared in {packages[0].name}")
    print("\nDone.")
    if packages:
        built = packages[0]
        print(f"    {built.relative_to(ROOT)}  ({built.stat().st_size / 1e9:.2f} GB)")
        print(f"\n    Package version {package_version}, app version {app_version}.")
        print("    Upload this file on the Packages page in Partner Center.")
        print("    To test it first, see 'Installing it yourself' in docs/MSSTORE.md.")
    else:
        print("    No .appx found in release/ — check the electron-builder output above.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
