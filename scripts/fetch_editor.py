"""Get Clips Kitty Editor, checked against its pin, ready for the installer.

Clips Kitty Editor is a separate program (AGPL-3.0-or-later, based on Concat)
built from the fork's own Windows workflow. The installer and the Store
package carry it unchanged in resources/editor, where core.binaries.editor_dir
finds it. This script puts exactly the pinned build into build/editor/
(gitignored), which the extraResources entry in ui/electron-builder.yml packs.

    python scripts/fetch_editor.py --from-dir <bundle folder>   # a local Actions bundle
    python scripts/fetch_editor.py --from-zip <artifact.zip>    # the Actions artifact zip
    python scripts/fetch_editor.py                              # keep a matching build/editor, else download
    python scripts/fetch_editor.py --print-pin <bundle folder> [--zip <artifact.zip>]

Every file is checked: the folder's tree digest (scripts/bundle_tree.py) must
equal PIN["tree_sha256"], and a zip must also match PIN["zip_sha256"]. Any
mismatch stops with the first files that differ, and nothing is written.

With no option, a build/editor/ that already matches the pin is kept and
nothing is downloaded. Otherwise the zip comes from PIN["zip_url"]: a release
asset on the fork, next to its source code, which the owner publishes at
packaging (docs/RELEASING.md, "Publish the editor zip"). Until it is published
the download stops with a message saying so; --from-dir and --from-zip never
need the network.

Re-pinning to a new editor build is one edit: run --print-pin on the new
bundle and paste the dict it prints over PIN below.
"""

from __future__ import annotations

import argparse
import shutil
import sys
import tempfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import bundle_tree  # noqa: E402

DEST = ROOT / "build" / "editor"

# The build every installer and Store package carries. Paste --print-pin's
# output over this dict to move to a new build; nothing else changes.
PIN = {
    "version": "0.2.12",
    "based_on": "Concat 0.2.12",
    "fork": "ColinGPT9/clips-kitty-editor",
    "commit": "a7ae71414ce347f7395bd22d402016f2e2fbe419",
    "actions_run": 47586852079,
    "release_tag": "clips-kitty-editor-0.2.12-a7ae7141",
    "asset": "clips-kitty-editor-windows-x86_64.zip",
    "zip_url": "https://github.com/ColinGPT9/clips-kitty-editor/releases/download/clips-kitty-editor-0.2.12-a7ae7141/clips-kitty-editor-windows-x86_64.zip",
    "zip_sha256": "80e94be9f1e7e609b525d39040bd21fd02f489d746e0b6a233c93d63b669f5b8",
    "tree_sha256": "f72bb180a85d5b468877efda3af577339b5b3d495c26bdbc00c54682139d8819",
    "files": 30,
}

MARKER = "clips-kitty-editor.exe"
LICENCE_FILES = ("LICENSE", "THIRD_PARTY_NOTICES.md", "PATCHES.md")


def source_url(pin: dict = PIN) -> str:
    return f"https://github.com/{pin['fork']}/tree/{pin['commit']}"


def release_url(pin: dict = PIN) -> str:
    """Where the pinned zip is published: a release on the fork, tagged for the pinned commit."""
    return f"https://github.com/{pin['fork']}/releases/download/{pin['release_tag']}/{pin['asset']}"


class FetchError(Exception):
    """A plain message for the person running the build."""


def stage_from_dir(folder: Path, dest: Path = DEST, pin: dict = PIN) -> dict[str, str]:
    folder = Path(folder)
    if not (folder / MARKER).is_file():
        raise FetchError(f"{folder} has no {MARKER}; give the folder the Actions bundle unpacked into.")
    try:
        return bundle_tree.copy_checked(folder, dest, pin)
    except bundle_tree.PinMismatch as exc:
        raise FetchError(f"{exc}\nNothing was written. If this is a new editor build on purpose, "
                         "re-pin with --print-pin.") from None


def _extract(zip_path: Path, into: Path) -> None:
    with zipfile.ZipFile(zip_path) as z:
        for info in z.infolist():
            name = info.filename
            parts = Path(name).parts
            if name.startswith(("/", "\\")) or ".." in parts or (parts and ":" in parts[0]):
                raise FetchError(f"{zip_path.name} holds an unsafe path: {name}")
        z.extractall(into)


def stage_from_zip(zip_path: Path, dest: Path = DEST, pin: dict = PIN) -> dict[str, str]:
    zip_path = Path(zip_path)
    if not zip_path.is_file():
        raise FetchError(f"{zip_path} does not exist.")
    got = bundle_tree.file_sha256(zip_path)
    if got != pin["zip_sha256"]:
        raise FetchError(f"{zip_path.name} does not match the pin.\n  expected {pin['zip_sha256']}\n"
                         f"  found    {got}\nNothing was written.")
    Path(dest).parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=Path(dest).parent, prefix="editor-unzip-") as tmp:
        _extract(zip_path, Path(tmp))
        return stage_from_dir(Path(tmp), dest, pin)


def already_staged(dest: Path = DEST, pin: dict = PIN) -> dict[str, str] | None:
    """dest's manifest when it already holds exactly the pinned build, else None."""
    dest = Path(dest)
    if not (dest / MARKER).is_file():
        return None
    try:
        return bundle_tree.check(dest, pin)
    except bundle_tree.PinMismatch:
        return None


def not_published_message(pin: dict = PIN) -> str:
    return (f"The editor zip is not published yet: nothing was found at\n  {pin['zip_url']}\n"
            f"The owner needs to publish it first: {pin.get('asset', 'the zip')} as an asset of the release "
            f"{pin.get('release_tag', '?')} on {pin['fork']}\n"
            "(docs/RELEASING.md, \"Publish the editor zip\"). Until then, use --from-zip with the fork's "
            "Actions artifact zip, or --from-dir with the unzipped bundle.")


def download(dest: Path = DEST, pin: dict = PIN, opener=urllib.request.urlopen) -> dict[str, str]:
    url = pin.get("zip_url")
    if not url:
        raise FetchError(
            "No download address is set for the editor yet (PIN['zip_url'] is None).\n"
            "Use --from-dir with the fork's Actions bundle, or --from-zip with its artifact.zip.")
    if not url.startswith("https://"):
        raise FetchError(f"PIN['zip_url'] must be an https address, not {url!r}.")
    Path(dest).parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=Path(dest).parent, prefix="editor-dl-") as tmp:
        target = Path(tmp) / "editor.zip"
        try:
            with opener(url, timeout=60) as response, open(target, "wb") as out:
                shutil.copyfileobj(response, out)
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                raise FetchError(not_published_message(pin)) from None
            raise FetchError(f"Downloading the editor zip failed: HTTP {exc.code} from {url}.\n"
                             "Try again, or use --from-zip or --from-dir.") from None
        except OSError as exc:  # URLError is an OSError: no connection, DNS, timeout
            raise FetchError(f"Could not download {url}\n  ({exc})\n"
                             "Check the connection, or use --from-zip or --from-dir.") from None
        return stage_from_zip(target, dest, pin)


def print_pin(folder: Path, zip_path: Path | None = None, base: dict = PIN) -> dict:
    """The PIN dict for a new bundle, keeping the descriptive fields of base."""
    files = bundle_tree.manifest(Path(folder))
    pin = dict(base)
    pin["tree_sha256"] = bundle_tree.digest_of(files)
    pin["files"] = len(files)
    pin["zip_sha256"] = bundle_tree.file_sha256(zip_path) if zip_path else None
    return pin


def format_pin(pin: dict) -> str:
    body = "".join(f"    {k!r}: {v!r},\n".replace("'", '"') for k, v in pin.items())
    return "PIN = {\n" + body + "}"


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--from-dir", type=Path, help="a local Actions bundle folder")
    group.add_argument("--from-zip", type=Path, help="the Actions artifact zip")
    group.add_argument("--print-pin", type=Path, metavar="DIR", help="print the PIN dict for this bundle")
    parser.add_argument("--zip", type=Path, help="with --print-pin: the matching artifact zip")
    parser.add_argument("--dest", type=Path, default=DEST, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    if args.print_pin:
        print(format_pin(print_pin(args.print_pin, args.zip)))
        return 0
    try:
        if args.from_dir:
            files = stage_from_dir(args.from_dir, args.dest)
        elif args.from_zip:
            files = stage_from_zip(args.from_zip, args.dest)
        elif (files := already_staged(args.dest, PIN)) is not None:
            print(f"{args.dest} already holds the pinned build; nothing was downloaded.")
        else:
            files = download(args.dest, PIN)
    except FetchError as exc:
        print(f"\n{exc}", file=sys.stderr)
        return 1
    print(f"Clips Kitty Editor {PIN['version']} ({PIN['commit'][:8]}): {len(files)} files checked "
          f"into {args.dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
