"""Install HyperFrames (HeyGen, Apache-2.0) for the animations on clips.

HyperFrames turns an HTML page with a paused animation timeline into video: it
films the page frame by frame in its own pinned headless Chrome. Clips Kitty
uses it exactly as published: their npm package, their composition format,
their catalog blocks and their own lint, check and render commands
(video/hyperframes.py). Nothing of theirs is changed or rebuilt here.

    python scripts/fetch_hyperframes.py            # install if missing
    python scripts/fetch_hyperframes.py --force    # install again

It needs Node 22.19 or newer on this PC (their package says so), and npm.

What it does, into vendor/hyperframes/ (gitignored, like every fetched tool):
  1. downloads the pinned package tarball with `npm pack` and checks it
     against the sha512 the npm registry published for that version;
  2. installs that tarball with `npm install` (npm checks every dependency
     against the integrity in the registry as it goes);
  3. runs their own `hyperframes browser ensure`, which fetches the Chrome
     build their renderer is pinned to, into vendor/hyperframes/cache.

HyperFrames is Apache-2.0 (its package.json says so; the npm package ships no
LICENSE file, so the full text travels in licences/Apache-2.0-HyperFrames.txt).
A NOTICE is written beside it.

For the installer and the Store package:

    python scripts/fetch_hyperframes.py --stage    # vendor/hyperframes -> build/hyperframes

copies only what an installed copy runs (the package, its node_modules, and
the pinned chrome-headless-shell flattened to chrome/, so paths stay short in
WindowsApps), writes THIRD-PARTY-NPM.txt (every npm package with its licence
file), and checks the result against TREE_SHA256 and CHROME_VERSION. Caches,
history, fonts, locks, the pack/ tarball and the WebAssembly fallback of sharp
are left out. ui/electron-builder.yml packs build/hyperframes as
resources/hyperframes; video/hyperframes.py finds it there when frozen.
"""

import argparse
import base64
import fnmatch
import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

import bundle_tree  # noqa: E402

from video import hyperframes as hf  # noqa: E402  (after the path lines above)

DEST = ROOT / "vendor" / "hyperframes"

# Pinned so a build is reproducible. Bump deliberately, after a real render:
# `python scripts/update_hyperframes.py --apply <version>` writes both, with the
# integrity the npm registry published (docs/API.md, "Keeping HyperFrames up
# to date").
VERSION = hf.VERSION
INTEGRITY = (
    "sha512-95wZggvuCq4ioHL/ytTIfw+qAC7vvXbUm0h1kjJ2qZnIPKb9yBzEmUMnugmi9uR6DfGAqn0DApNvu8CHc7YpNA=="
)
SOURCE_URL = "https://github.com/heygen-com/hyperframes"
# The headless Chrome build HyperFrames 0.10.33 pins (their `browser ensure`).
CHROME_VERSION = "158.0.8127.107"


def notice(version: str = VERSION, integrity: str = INTEGRITY) -> str:
    """The NOTICE written beside an install."""
    return f"""HyperFrames {version}
-------------------
This application uses an unmodified copy of HyperFrames by HeyGen, installed
from the npm registry (package "hyperframes@{version}", integrity
{integrity}).

Source: {SOURCE_URL}
Licence: Apache License 2.0, https://www.apache.org/licenses/LICENSE-2.0
(declared in node_modules/hyperframes/package.json). The npm package ships no
LICENSE file; the full text is in the app's legal/licences/Apache-2.0-HyperFrames.txt.

Its catalog blocks animate with GSAP, which is under its own licence
(https://gsap.com/standard-license). The other npm packages it uses are
listed with their licences in THIRD-PARTY-NPM.txt beside this file.

In an installed copy it renders with chrome-headless-shell {CHROME_VERSION}
(Chromium, BSD-3-Clause and the credits in chrome/LICENSE.headless_shell),
the build HyperFrames pins, unmodified.
"""


NOTICE = notice()


def integrity_of(blob: bytes) -> str:
    """The npm-style sha512 integrity string of a tarball."""
    return "sha512-" + base64.b64encode(hashlib.sha512(blob).digest()).decode("ascii")


def check_tarball(blob: bytes, expected: str = INTEGRITY, version: str = VERSION) -> str | None:
    """None when the tarball is the pinned release; otherwise why not."""
    got = integrity_of(blob)
    if got == expected:
        return None
    return (
        f"The download is not the pinned HyperFrames {version}: its integrity is\n"
        f"  {got}\n"
        f"but should be\n"
        f"  {expected}\n"
        "Nothing was installed."
    )


def _npm() -> str | None:
    return shutil.which("npm.cmd") or shutil.which("npm")


def fetch(force: bool = False) -> int:
    """Install the pinned HyperFrames into vendor/hyperframes."""
    return install(DEST, VERSION, INTEGRITY, force=force)


def install(dest: Path, version: str, integrity: str, force: bool = False) -> int:
    """Install HyperFrames `version` into `dest`, checked against `integrity`.

    scripts/update_hyperframes.py --try uses this too, with a temp folder, so
    a new version is tried exactly the way it would later be installed."""
    dest = Path(dest)
    node = hf.find_node()
    if node is None or node[1] < hf.NODE_MIN:
        print(hf.NODE_MESSAGE)
        return 1
    npm = _npm()
    if npm is None:
        print("npm was not found. It comes with Node from https://nodejs.org (version 22.19 or newer).")
        return 1

    installed = hf.cli_script(dest)
    if installed.exists() and not force and hf.installed_version(dest) == version:
        print(f"  present: HyperFrames {version} in {dest}")
    else:
        dest.mkdir(parents=True, exist_ok=True)
        pack_dir = dest / "pack"
        pack_dir.mkdir(exist_ok=True)
        print(f"Downloading HyperFrames {version} from the npm registry")
        out = subprocess.run(
            [npm, "pack", f"hyperframes@{version}", "--json", "--pack-destination", str(pack_dir)],
            capture_output=True, text=True, cwd=str(dest),
        )
        if out.returncode != 0:
            print(f"\nnpm pack failed:\n{out.stderr[-1500:]}")
            return 1
        tarball = pack_dir / json.loads(out.stdout)[0]["filename"]
        problem = check_tarball(tarball.read_bytes(), integrity, version)
        if problem:
            print("\n" + problem)
            tarball.unlink(missing_ok=True)
            return 1
        print("  integrity checked")
        (dest / "package.json").write_text(
            json.dumps({"name": "clips-kitty-hyperframes", "private": True,
                        "description": "HyperFrames, installed by scripts/fetch_hyperframes.py"}, indent=2),
            encoding="utf-8",
        )
        out = subprocess.run(
            [npm, "install", "--no-audit", "--no-fund", "--omit=dev", str(tarball)],
            capture_output=True, text=True, cwd=str(dest), env=hf.env(dest),
        )
        if out.returncode != 0:
            print(f"\nnpm install failed:\n{out.stderr[-1500:]}")
            return 1
        (dest / "NOTICE-HYPERFRAMES.txt").write_text(notice(version, integrity), encoding="utf-8")
        print(f"  installed HyperFrames {hf.installed_version(dest)} into {dest}")

    print("Fetching HyperFrames' pinned headless Chrome (their `browser ensure`)")
    try:
        result = hf.run_cli(["browser", "ensure"], cwd=dest, root=dest, timeout=1800)
    except hf.HyperFramesError as e:
        print(f"\n{e}")
        return 1
    if result.returncode != 0:
        print(f"\nbrowser ensure failed:\n{(result.stderr or result.stdout)[-1500:]}")
        return 1
    print("  browser ready in", hf.cache_dir(dest))
    return 0


# ---- the copy an installed app carries ------------------------------------------

STAGE = ROOT / "build" / "hyperframes"
CHROME_SRC = Path("cache") / "chrome" / "chrome-headless-shell" / f"win64-{CHROME_VERSION}" / "chrome-headless-shell-win64"
STAGED_TOP = ("package.json", "package-lock.json")
# sharp's WebAssembly fallback: the native win32-x64 build is what runs.
NODE_MODULES_LEFT_OUT = ("@img/sharp-wasm32",)
# Chrome writes this beside itself while it runs; it is not part of the build.
CHROME_LEFT_OUT = ("debug.log", "chrome_debug.log")
# Editor and publishing leftovers inside three npm packages. electron-builder's
# default ignore list can drop names like these while packing, which would fail
# the packed-copy check (scripts/release_bundles.py); nothing runs them.
DEV_LEFTOVERS = ("*.iml", ".npmignore", ".gitkeep")
THIRD_PARTY = "THIRD-PARTY-NPM.txt"
NOTICE_FILE = "NOTICE-HYPERFRAMES.txt"

# The staged folder, every file (scripts/bundle_tree.py). Moving to a new
# HyperFrames or Chrome: install it, run --print-pin, paste the two values.
TREE_SHA256 = "c80ea7cbfda2c87713265aba5e92afef42c504d1b6096f327fdd0f6ef537dd44"
TREE_FILES = 5964


def stage_pin() -> dict:
    return {"version": VERSION, "chrome_version": CHROME_VERSION,
            "tree_sha256": TREE_SHA256, "files": TREE_FILES}


def _package_dirs(node_modules: Path) -> list[Path]:
    """Every installed package folder, nested ones included."""
    found = []
    for pkg_json in sorted(node_modules.rglob("package.json")):
        folder = pkg_json.parent
        parent = folder.parent
        if parent.name == "node_modules" and not folder.name.startswith("."):
            found.append(folder)
        elif parent.name.startswith("@") and parent.parent.name == "node_modules":
            found.append(folder)
    return found


def _licence_file(folder: Path) -> Path | None:
    for path in sorted(folder.iterdir()):
        if path.is_file() and path.name.upper().startswith(("LICENSE", "LICENCE", "COPYING")):
            return path
    return None


GSAP_LICENCE_URL = "https://gsap.com/standard-license"
GSAP_VENDOR = "node_modules/hyperframes/dist/vendor/npm"


def gsap_copies(root: Path) -> list[tuple[str, list[str]]]:
    """The GSAP builds vendored inside HyperFrames' own package: (version, files).

    They are not npm packages of their own (no package.json, no licence file),
    so the package scan below does not see them; each file's header names its
    licence, the GSAP Standard License."""
    vendor = Path(root) / GSAP_VENDOR
    found = []
    for folder in sorted(vendor.glob("gsap@*")) if vendor.is_dir() else []:
        files = sorted(p.relative_to(root).as_posix() for p in folder.rglob("*.js") if p.is_file())
        if files:
            found.append((folder.name.split("@", 1)[1], files))
    return found


def gsap_text(root: Path) -> str:
    copies = gsap_copies(root)
    if not copies:
        return ""
    lines = ["\nGSAP, vendored inside the hyperframes package (not an npm package of its own):\n"]
    for version, files in copies:
        lines.append(f"GSAP {version}\n  licence: GSAP Standard License, {GSAP_LICENCE_URL}\n"
                     "  licence file: none in the package; each file's header names the licence\n"
                     + "".join(f"  file: {f}\n" for f in files))
    lines.append("GSAP is free to use, including commercially, but it is not open source.\n"
                 "Copyright GreenSock (Webflow). The files are unmodified, with their headers.\n")
    return "\n".join(lines)


def third_party_text(root: Path) -> str:
    """THIRD-PARTY-NPM.txt: name, version, declared licence and licence file of
    every npm package in root/node_modules, then the ones with no licence file."""
    root = Path(root)
    rows, without = [], []
    for folder in _package_dirs(root / "node_modules"):
        try:
            data = json.loads((folder / "package.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        name, version = data.get("name") or folder.name, data.get("version") or "?"
        licence = data.get("license") or data.get("licenses") or "not declared"
        if isinstance(licence, dict):
            licence = licence.get("type", "not declared")
        if isinstance(licence, list):
            licence = " OR ".join(str(x.get("type", x) if isinstance(x, dict) else x) for x in licence)
        found = _licence_file(folder)
        where = found.relative_to(root).as_posix() if found else "none in the package"
        rows.append(f"{name} {version}\n  licence: {licence}\n  licence file: {where}\n")
        if found is None:
            without.append(f"{name} {version} ({licence})")
    head = (f"npm packages carried with HyperFrames {VERSION} in this folder's node_modules,\n"
            "unmodified, as npm installed them. Each package's licence file (where it has\n"
            "one) sits in its own folder, as listed.\n\n")
    tail = ("\nPackages that ship no licence file of their own. Their declared licence\n"
            "applies; for the Apache-2.0 ones the full text is in\n"
            "legal/licences/Apache-2.0-HyperFrames.txt:\n"
            + "".join(f"  {line}\n" for line in without)) if without else ""
    return head + "\n".join(rows) + tail + gsap_text(root)


class StageError(Exception):
    """A plain message for the person running the build."""


def _copy_tree(src: Path, dest: Path, left_out=()) -> None:
    for path in sorted(src.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(src).as_posix()
        if any(rel == x or rel.startswith(x + "/") for x in left_out):
            continue
        if any(fnmatch.fnmatch(path.name, pattern) for pattern in DEV_LEFTOVERS):
            continue
        target = dest / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, target)


def assemble(src: Path, into: Path) -> None:
    """The installed layout of src (a fetched vendor/hyperframes) in into."""
    src, into = Path(src), Path(into)
    if hf.installed_version(src) != VERSION:
        raise StageError(f"{src} does not hold HyperFrames {VERSION} "
                         f"(found {hf.installed_version(src) or 'none'}). Run: python scripts/fetch_hyperframes.py")
    chrome = src / CHROME_SRC
    if not (chrome / "chrome-headless-shell.exe").is_file():
        raise StageError(f"{chrome} has no chrome-headless-shell.exe (Chrome {CHROME_VERSION}). "
                         "Run: python scripts/fetch_hyperframes.py")
    into.mkdir(parents=True)
    for name in STAGED_TOP:
        shutil.copyfile(src / name, into / name)
    _copy_tree(src / "node_modules", into / "node_modules", NODE_MODULES_LEFT_OUT)
    _copy_tree(chrome, into / "chrome", CHROME_LEFT_OUT)
    (into / NOTICE_FILE).write_text(NOTICE, encoding="utf-8")
    (into / THIRD_PARTY).write_text(third_party_text(into), encoding="utf-8")


def stage(src: Path = DEST, dest: Path = STAGE, pin: dict | None = None) -> dict[str, str]:
    """Assemble into <dest>.partial, check it against the pin, write PIN.json and
    only then replace dest; a failed check leaves dest as it was."""
    pin = stage_pin() if pin is None else pin
    dest = Path(dest)
    earlier = bundle_tree.read_pin(dest)
    if "manifest" not in pin and earlier and earlier.get("tree_sha256") == pin["tree_sha256"]:
        # The last good stage's file list names what differs on a mismatch.
        pin = dict(pin, manifest=earlier.get("manifest") or {})
    partial = dest.with_name(dest.name + ".partial")
    shutil.rmtree(partial, ignore_errors=True)
    try:
        assemble(src, partial)
        try:
            files = bundle_tree.check(partial, pin)
        except bundle_tree.PinMismatch as exc:
            raise StageError(f"{exc}\nNothing was written. If this is a new HyperFrames or Chrome "
                             "on purpose, re-pin with --print-pin.") from None
        record = {k: v for k, v in pin.items() if k != "manifest"}
        record["manifest"] = files
        (partial / bundle_tree.PIN_FILE).write_text(json.dumps(record, indent=1, sort_keys=True) + "\n",
                                                    encoding="utf-8")
        if dest.exists():
            shutil.rmtree(dest)
        partial.rename(dest)
    except BaseException:
        shutil.rmtree(partial, ignore_errors=True)
        raise
    return files


def print_pin(src: Path = DEST) -> str:
    """The TREE_SHA256 / TREE_FILES lines for what src would stage as."""
    import tempfile

    STAGE.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=STAGE.parent, prefix="hyperframes-pin-") as tmp:
        assemble(src, Path(tmp) / "hyperframes")
        files = bundle_tree.manifest(Path(tmp) / "hyperframes")
    return f'TREE_SHA256 = "{bundle_tree.digest_of(files)}"\nTREE_FILES = {len(files)}'


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--force", action="store_true", help="install again even if present")
    ap.add_argument("--stage", action="store_true",
                    help="copy the installed layout into build/hyperframes, checked against the pin")
    ap.add_argument("--print-pin", action="store_true", help="print TREE_SHA256 and TREE_FILES to paste")
    args = ap.parse_args(argv)
    if args.print_pin:
        print(print_pin())
        return 0
    if args.stage:
        try:
            files = stage()
        except (StageError, OSError) as exc:
            print(f"\n{exc}", file=sys.stderr)
            return 1
        print(f"HyperFrames {VERSION} with Chrome {CHROME_VERSION}: {len(files)} files checked into {STAGE}")
        return 0
    return fetch(args.force)


if __name__ == "__main__":
    sys.exit(main())
