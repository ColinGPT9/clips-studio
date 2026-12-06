"""The licence files every installed copy carries, and the check that they do.

Clips Kitty's own LICENSE and NOTICE, and the full texts of the third-party
licences that ask to travel with every copy (licences/README.txt lists them),
go into the installer and the Store package through one extraResources entry
in ui/electron-builder.yml:

    - from: ../build/legal
      to: legal

stage_legal() fills build/legal/ before electron-builder runs, and after
packing check_unpacked() and check_appx() make sure the files really landed
in release/win-unpacked and in the .appx. Both build scripts call them, so a
package without its licences stops the build instead of shipping.

The bundled Python packages' own licences are a separate file,
THIRD-PARTY-LICENSES.txt, which clips-studio.spec writes into the frozen
engine (scripts/third_party_licenses.py). The checks look for it too.
"""

from __future__ import annotations

import shutil
import zipfile
from pathlib import Path

# Bundled programs (Clips Kitty Editor, ...) carry their own licence files in
# their folders under resources/; release_bundles lists them.
import release_bundles

ROOT = Path(__file__).resolve().parent.parent
STAGE = ROOT / "build" / "legal"
LICENCES = ROOT / "licences"

# Where extraResources puts the staged folder, inside the app's resources/.
LEGAL_DIR = "legal"

# (source in the repo, path inside build/legal/)
EXTRA = [
    (ROOT / "LICENSE", "LICENSE"),
    (ROOT / "NOTICE", "NOTICE"),
    (ROOT / "third_party" / "icons" / "NOTICE.md", "licences/Icons-NOTICE.md"),
]

# Written into the frozen engine by the spec, not staged here.
PYTHON_LICENCES = "backend/_internal/THIRD-PARTY-LICENSES.txt"


def expected_files(licences: Path = LICENCES) -> list[str]:
    """Every path, relative to resources/, an installed copy must have."""
    wanted = [f"{LEGAL_DIR}/{name}" for _, name in EXTRA]
    for path in sorted(licences.rglob("*")):
        if path.is_file():
            wanted.append(f"{LEGAL_DIR}/licences/{path.relative_to(licences).as_posix()}")
    wanted.append(PYTHON_LICENCES)
    wanted.extend(release_bundles.licence_files())
    return wanted


def stage_legal(dest: Path = STAGE, licences: Path = LICENCES, extra=None) -> list[Path]:
    """Fill dest with LICENSE, NOTICE and licences/, from scratch every time,
    so a file removed from the repo never lingers in a package."""
    if dest.exists():
        shutil.rmtree(dest)
    (dest / "licences").mkdir(parents=True)
    written = []
    for path in sorted(licences.rglob("*")):
        if path.is_file():
            target = dest / "licences" / path.relative_to(licences)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
            written.append(target)
    for source, name in EXTRA if extra is None else extra:
        if not source.is_file():
            raise FileNotFoundError(f"{source} is missing, and every installed copy must carry it.")
        target = dest / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        written.append(target)
    return written


def _missing(have: set[str], wanted: list[str]) -> list[str]:
    return [name for name in wanted if name not in have]


def check_unpacked(unpacked: Path, wanted: list[str] | None = None) -> list[str]:
    """The licence files missing from an unpacked app folder (win-unpacked),
    as paths under its resources/. Empty when everything is there."""
    resources = unpacked / "resources"
    wanted = expected_files() if wanted is None else wanted
    return [name for name in wanted if not (resources / name).is_file()]


def check_appx(appx: Path, wanted: list[str] | None = None) -> list[str]:
    """The same check inside a Store package. An .appx is a zip, with the
    app under app/, and it may percent-encode names, so spaces are undone."""
    wanted = expected_files() if wanted is None else wanted
    with zipfile.ZipFile(appx) as z:
        names = {n.replace("%20", " ") for n in z.namelist()}
    have = {n[len("app/resources/"):] for n in names if n.startswith("app/resources/")}
    return _missing(have, wanted)


def problem_text(where: str, missing: list[str]) -> str | None:
    """One plain message for a build log, or None when nothing is missing."""
    if not missing:
        return None
    lines = "\n".join(f"  - resources/{name}" for name in missing)
    return (f"{where} is missing licence files every copy must carry:\n{lines}\n"
            "Nothing was published. Check the extraResources entry in ui/electron-builder.yml "
            "and scripts/release_legal.py.")
