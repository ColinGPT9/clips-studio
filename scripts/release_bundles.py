"""The separate programs the installer carries as whole folders, and the checks.

Each bundle is staged into build/<name>/ by its fetch script (checked against
its pin, scripts/bundle_tree.py, with PIN.json written beside the files) and
packed by its own extraResources entry in ui/electron-builder.yml into the
app's resources/. Both build scripts:

  * before packing, call staged_problems(): a missing or unchecked bundle stops
    the build with a plain message saying how to fetch it, and so does one
    whose PIN.json is not the pin in its fetch script (a folder left from an
    older build after a re-pin, or one made by hand);
  * after packing, call check_unpacked() (release/win-unpacked) and
    check_appx() (the Store package): the packed copy is digested again
    against its PIN.json, which must again be the fetch script's pin, so a file an electron-builder filter dropped or
    changed stops the build instead of shipping.

The bundles' own licence files are part of the folder; release_legal.py adds
them to the files every installed copy must have.
"""

from __future__ import annotations

import hashlib
import json
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

import bundle_tree

ROOT = Path(__file__).resolve().parent.parent


@dataclass(frozen=True)
class Bundle:
    name: str            # what the messages call it
    stage_dir: Path      # filled by the fetch script, packed by electron-builder
    resource_dir: str    # where it lands, under the app's resources/
    marker: str          # a file that must be in it, relative to the folder
    licence_files: tuple[str, ...]  # relative to resources/
    fix: str             # the command that stages it
    # The pin in the fetch script, read when checked. A staged or packed copy
    # must match it as well as its own PIN.json, so a folder left from an
    # older build (or made by hand) never ships after the script is re-pinned.
    expected_pin: Callable[[], dict] | None = None


def _editor_pin() -> dict:
    import fetch_editor
    return fetch_editor.PIN


def _node_pin() -> dict:
    import fetch_node
    return fetch_node.PIN


def _hyperframes_pin() -> dict:
    import fetch_hyperframes
    return fetch_hyperframes.stage_pin()


BUNDLES = [
    Bundle(
        name="Clips Kitty Editor",
        stage_dir=ROOT / "build" / "editor",
        resource_dir="editor",
        marker="clips-kitty-editor.exe",
        licence_files=("editor/LICENSE", "editor/THIRD_PARTY_NOTICES.md", "editor/PATCHES.md"),
        fix="python scripts/fetch_editor.py --from-dir <the fork's Actions bundle>  "
            "(or --from-zip <artifact.zip>)",
        expected_pin=_editor_pin,
    ),
    # The animations: the Node that runs HyperFrames' CLI, and HyperFrames
    # with its pinned chrome-headless-shell (video/hyperframes.py).
    Bundle(
        name="Node.js",
        stage_dir=ROOT / "build" / "node",
        resource_dir="node",
        marker="node.exe",
        licence_files=("node/LICENSE",),
        fix="python scripts/fetch_node.py, then python scripts/fetch_node.py --stage",
        expected_pin=_node_pin,
    ),
    Bundle(
        name="HyperFrames",
        stage_dir=ROOT / "build" / "hyperframes",
        resource_dir="hyperframes",
        marker="node_modules/hyperframes/bin/hyperframes.mjs",
        licence_files=("hyperframes/NOTICE-HYPERFRAMES.txt", "hyperframes/THIRD-PARTY-NPM.txt",
                       "hyperframes/chrome/LICENSE.headless_shell"),
        fix="python scripts/fetch_hyperframes.py, then python scripts/fetch_hyperframes.py --stage",
        expected_pin=_hyperframes_pin,
    ),
]


def licence_files(bundles=None) -> list[str]:
    return [name for b in (BUNDLES if bundles is None else bundles) for name in b.licence_files]


def _not_the_pinned_build(b: Bundle, pin: dict) -> str | None:
    """How a copy's own PIN.json differs from the fetch script's pin, or None."""
    if b.expected_pin is None:
        return None
    want = b.expected_pin()
    have_tree, want_tree = pin.get("tree_sha256"), want.get("tree_sha256")
    have_files, want_files = pin.get("files"), want.get("files")
    if have_tree == want_tree and (want_files is None or have_files == want_files):
        return None
    label = want.get("version")
    return ("is not the build the fetch script pins"
            + (f" ({label})" if label else "")
            + f": expected tree {want_tree} ({want_files} files), "
              f"found tree {have_tree} ({have_files} files)"
            + (f", version {pin['version']}" if pin.get("version") else ""))


def staged_problems(bundles=None) -> str | None:
    """Before packing: one plain message for every bundle that is missing or
    does not match its pin, or None when all are ready."""
    problems = []
    for b in BUNDLES if bundles is None else bundles:
        if not (b.stage_dir / b.marker).is_file():
            problems.append(f"{b.name} is not staged ({b.stage_dir.name}/{b.marker} is missing).\n"
                            f"    Run: {b.fix}")
            continue
        pin = bundle_tree.read_pin(b.stage_dir)
        if pin is None:
            problems.append(f"{b.name} in build/{b.stage_dir.name} has no {bundle_tree.PIN_FILE}, "
                            f"so it was not checked.\n    Run: {b.fix}")
            continue
        stale = _not_the_pinned_build(b, pin)
        if stale:
            problems.append(f"{b.name} in build/{b.stage_dir.name} {stale}. It is left from "
                            f"another build.\n    Run: {b.fix}")
            continue
        try:
            bundle_tree.check(b.stage_dir, pin)
        except bundle_tree.PinMismatch as exc:
            problems.append(f"{b.name} changed after it was checked.\n    {exc}\n    Run: {b.fix}")
    if not problems:
        return None
    return ("These programs must be inside every installed copy, and are not ready:\n  - "
            + "\n  - ".join(problems) + "\nNothing was packaged.")


def _packed_problem(b: Bundle, files: dict[str, str], pin: dict | None) -> str | None:
    if pin is None:
        return f"{b.name}: resources/{b.resource_dir}/{bundle_tree.PIN_FILE} is missing"
    stale = _not_the_pinned_build(b, pin)
    if stale:
        return f"{b.name}: resources/{b.resource_dir} {stale}"
    got = bundle_tree.digest_of(files)
    if got == pin.get("tree_sha256"):
        return None
    lines = bundle_tree.first_differences(files, pin.get("manifest") or {})
    return (f"{b.name}: resources/{b.resource_dir} does not match its pin"
            + "".join(f"\n      {line}" for line in lines))


def check_unpacked(unpacked: Path, bundles=None) -> list[str]:
    """After packing: problems with each bundle in an unpacked app folder."""
    problems = []
    for b in BUNDLES if bundles is None else bundles:
        folder = Path(unpacked) / "resources" / b.resource_dir
        problem = _packed_problem(b, bundle_tree.manifest(folder), bundle_tree.read_pin(folder))
        if problem:
            problems.append(problem)
    return problems


def check_appx(appx: Path, bundles=None) -> list[str]:
    """The same check inside a Store package (a zip with the app under app/).
    makeappx percent-encodes its entry names: a space is %20 and the '@' of
    every scoped npm folder (@hyperframes/...) is %40, so names are decoded in
    full before they are compared."""
    problems = []
    with zipfile.ZipFile(appx) as z:
        entries = {unquote(i.filename): i for i in z.infolist() if not i.is_dir()}
        for b in BUNDLES if bundles is None else bundles:
            prefix = f"app/resources/{b.resource_dir}/"
            files, pin = {}, None
            for name, info in entries.items():
                if not name.startswith(prefix):
                    continue
                rel = name[len(prefix):]
                if rel == bundle_tree.PIN_FILE:
                    try:
                        pin = json.loads(z.read(info).decode("utf-8"))
                    except ValueError:
                        pin = None
                    continue
                digest = hashlib.sha256()
                with z.open(info) as f:
                    for chunk in iter(lambda: f.read(1 << 20), b""):
                        digest.update(chunk)
                files[rel] = digest.hexdigest()
            problem = _packed_problem(b, files, pin)
            if problem:
                problems.append(problem)
    return problems


def problem_text(where: str, problems: list[str]) -> str | None:
    if not problems:
        return None
    return (f"{where} does not carry its bundled programs intact:\n  - " + "\n  - ".join(problems)
            + "\nNothing was published. Check the extraResources entries in ui/electron-builder.yml "
              "and scripts/release_bundles.py.")
