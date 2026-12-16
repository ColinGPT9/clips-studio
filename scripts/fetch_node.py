"""Get the pinned Node.js that runs HyperFrames in an installed copy.

The animations run HyperFrames' own CLI (`node hyperframes.mjs ...`,
video/hyperframes.py), so every installed copy carries one Node.js 22 LTS
node.exe in resources/node. Only node.exe and its LICENSE ship: npm, npx and
corepack are not needed to run an installed package, and are left out.

    python scripts/fetch_node.py                 # download, check, extract into vendor/node
    python scripts/fetch_node.py --from-zip Z    # the same from a zip already on disk
                                                 #   (with its SHASUMS256.txt: --shasums S)
    python scripts/fetch_node.py --stage         # vendor/node -> build/node, checked

Downloads only two files, from https://nodejs.org/dist/v<version>/: the
win-x64 zip and that release's SHASUMS256.txt. The zip must match both the
line in SHASUMS256.txt and PIN["zip_sha256"]; node.exe and LICENSE must match
their own pins. Any mismatch stops with a plain message and writes nothing.

Moving to a newer Node 22 is one edit: the PIN dict (version, zip name and the
three hashes; tree_sha256 is the digest of the two files, scripts/bundle_tree.py).
"""

from __future__ import annotations

import argparse
import hashlib
import shutil
import sys
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import bundle_tree  # noqa: E402

VENDOR = ROOT / "vendor" / "node"
DEST = ROOT / "build" / "node"
DIST = "https://nodejs.org/dist"

# Node.js 22 LTS for Windows x64. The hashes are the ones nodejs.org's
# SHASUMS256.txt publishes for this release (node.exe's equals its
# "win-x64/node.exe" line).
PIN = {
    "version": "22.23.5",
    "zip": "node-v22.23.5-win-x64.zip",
    "zip_sha256": "4a191082e9706866830379d577d2cc8a50c776fcd9436a8d061b063ed0d9a0e3",
    "node_exe_sha256": "247e9693d316da9857e44990e5e11709f596f18112251b8026ec6eed80bdf38a",
    "license_sha256": "8cc9bb466b19fc7e7cc99d03e9df1132021fda8b01eea2624c58bb372dbef576",
    "tree_sha256": "ba495727925de02c5d4034bcdca11a40eb70d7949b0dc0cff27e5e0ad26398fd",
    "files": 2,
}

SHIPPED = ("node.exe", "LICENSE")


class FetchError(Exception):
    """A plain message for the person running the build."""


def release_url(pin: dict = PIN) -> str:
    return f"{DIST}/v{pin['version']}/"


def parse_shasums(text: str) -> dict[str, str]:
    """{file name: SHA-256} from a SHASUMS256.txt ("<sha>  <name>" lines)."""
    found = {}
    for line in text.splitlines():
        parts = line.strip().split()
        if len(parts) == 2 and len(parts[0]) == 64:
            found[parts[1].lstrip("*")] = parts[0].lower()
    return found


def check_zip(zip_path: Path, shasums_text: str, pin: dict = PIN) -> None:
    """The zip matches both its SHASUMS256.txt line and the pin, or FetchError."""
    listed = parse_shasums(shasums_text).get(pin["zip"])
    if listed is None:
        raise FetchError(f"SHASUMS256.txt has no line for {pin['zip']}. Nothing was written.")
    if listed != pin["zip_sha256"]:
        raise FetchError(f"SHASUMS256.txt lists {listed} for {pin['zip']}, but the pin says "
                         f"{pin['zip_sha256']}. Nothing was written.")
    got = bundle_tree.file_sha256(zip_path)
    if got != pin["zip_sha256"]:
        raise FetchError(f"{Path(zip_path).name} does not match the pin.\n  expected {pin['zip_sha256']}\n"
                         f"  found    {got}\nNothing was written.")


def extract(zip_path: Path, dest: Path = VENDOR, pin: dict = PIN) -> Path:
    """node.exe and LICENSE only, each checked, into a fresh dest."""
    folder = pin["zip"][:-len(".zip")]
    wanted = {"node.exe": pin["node_exe_sha256"], "LICENSE": pin["license_sha256"]}
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = dest.with_name(dest.name + ".partial")
    shutil.rmtree(partial, ignore_errors=True)
    partial.mkdir()
    try:
        with zipfile.ZipFile(zip_path) as z:
            for name, sha in wanted.items():
                try:
                    blob = z.read(f"{folder}/{name}")
                except KeyError:
                    raise FetchError(f"{Path(zip_path).name} has no {folder}/{name}. Nothing was written.") from None
                got = hashlib.sha256(blob).hexdigest()
                if got != sha:
                    raise FetchError(f"{name} in {Path(zip_path).name} does not match the pin "
                                     f"(found {got}). Nothing was written.")
                (partial / name).write_bytes(blob)
        if dest.exists():
            shutil.rmtree(dest)
        partial.rename(dest)
    except BaseException:
        shutil.rmtree(partial, ignore_errors=True)
        raise
    return dest


def present(folder: Path = VENDOR, pin: dict = PIN) -> bool:
    try:
        bundle_tree.check(folder, pin)
        return True
    except (bundle_tree.PinMismatch, OSError):
        return False


def from_zip(zip_path: Path, shasums: Path | None = None, dest: Path = VENDOR, pin: dict = PIN) -> Path:
    zip_path = Path(zip_path)
    if not zip_path.is_file():
        raise FetchError(f"{zip_path} does not exist.")
    shasums = Path(shasums) if shasums else zip_path.with_name("SHASUMS256.txt")
    if not shasums.is_file():
        raise FetchError(f"{shasums} does not exist. Put that release's SHASUMS256.txt beside the zip, "
                         "or name it with --shasums.")
    check_zip(zip_path, shasums.read_text(encoding="utf-8", errors="replace"), pin)
    return extract(zip_path, dest, pin)


def _get(url: str, target: Path) -> None:
    with urllib.request.urlopen(url, timeout=60) as response, open(target, "wb") as out:
        shutil.copyfileobj(response, out)


def download(dest: Path = VENDOR, pin: dict = PIN, get=_get) -> Path:
    """The zip and SHASUMS256.txt from nodejs.org, checked, then extracted."""
    base = release_url(pin)
    Path(dest).parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=Path(dest).parent, prefix="node-dl-") as tmp:
        shasums = Path(tmp) / "SHASUMS256.txt"
        zip_path = Path(tmp) / pin["zip"]
        print(f"Downloading Node.js {pin['version']} from {base}")
        get(base + "SHASUMS256.txt", shasums)
        get(base + pin["zip"], zip_path)
        return from_zip(zip_path, shasums, dest, pin)


def stage(src: Path = VENDOR, dest: Path = DEST, pin: dict = PIN) -> dict[str, str]:
    """vendor/node -> build/node (for electron-builder), checked, with PIN.json."""
    if not (Path(src) / "node.exe").is_file():
        raise FetchError(f"{src} has no node.exe. Run: python scripts/fetch_node.py")
    try:
        return bundle_tree.copy_checked(src, dest, pin)
    except bundle_tree.PinMismatch as exc:
        raise FetchError(f"{exc}\nNothing was written. Run: python scripts/fetch_node.py --force") from None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--from-zip", type=Path, help="a Node zip already on disk")
    parser.add_argument("--shasums", type=Path, help="with --from-zip: its SHASUMS256.txt")
    parser.add_argument("--force", action="store_true", help="fetch again even if vendor/node matches")
    parser.add_argument("--stage", action="store_true", help="copy vendor/node into build/node, checked")
    args = parser.parse_args(argv)
    try:
        if args.stage:
            files = stage()
            print(f"Node.js {PIN['version']}: {len(files)} files checked into {DEST}")
            return 0
        if args.from_zip:
            from_zip(args.from_zip, args.shasums)
        elif present() and not args.force:
            print(f"  present: Node.js {PIN['version']} in {VENDOR}")
            return 0
        else:
            download()
    except (FetchError, OSError) as exc:
        print(f"\n{exc}", file=sys.stderr)
        return 1
    print(f"Node.js {PIN['version']}: node.exe and LICENSE checked into {VENDOR}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
