"""One pin format for every folder the installer carries as-is.

A bundle (Clips Kitty Editor, and later Node and HyperFrames) is pinned by a
tree digest: the SHA-256 of the sorted lines

    <path relative to the folder, with forward slashes>\\t<SHA-256 of the file>\\n

for every file in it, PIN.json itself left out. One changed byte, one extra
file or one missing file changes the digest, so a copy either matches its pin
exactly or is refused.

copy_checked() is how a fetch script stages a bundle into build/: it copies
into a fresh folder, digests the copy, and on a mismatch removes it again and
names the first files that differ. On success it writes PIN.json beside the
files, holding the pin and the file list, so the packed copy can be checked
again after electron-builder (scripts/release_bundles.py).
"""

from __future__ import annotations

import fnmatch
import hashlib
import json
import shutil
from pathlib import Path

PIN_FILE = "PIN.json"


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _excluded(rel: str, exclude) -> bool:
    return any(rel == pattern or rel.startswith(pattern.rstrip("/") + "/")
               or fnmatch.fnmatch(rel, pattern) for pattern in exclude)


def manifest(folder: Path, exclude=()) -> dict[str, str]:
    """{relative posix path: SHA-256} for every file, PIN.json left out."""
    folder = Path(folder)
    found = {}
    for path in sorted(folder.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(folder).as_posix()
        if rel == PIN_FILE or _excluded(rel, exclude):
            continue
        found[rel] = file_sha256(path)
    return found


def digest_of(files: dict[str, str]) -> str:
    lines = "".join(f"{rel}\t{sha}\n" for rel, sha in sorted(files.items()))
    return hashlib.sha256(lines.encode("utf-8")).hexdigest()


def tree_digest(folder: Path, exclude=()) -> str:
    return digest_of(manifest(folder, exclude))


def first_differences(have: dict[str, str], want: dict[str, str], limit: int = 5) -> list[str]:
    """Plain lines naming up to `limit` files that differ between two manifests."""
    lines = []
    for rel in sorted(set(have) | set(want)):
        if rel not in want:
            lines.append(f"extra file: {rel}")
        elif rel not in have:
            lines.append(f"missing file: {rel}")
        elif have[rel] != want[rel]:
            lines.append(f"changed file: {rel}")
        if len(lines) >= limit:
            break
    return lines


class PinMismatch(Exception):
    """A folder does not match its pin. The message says how."""


def check(folder: Path, pin: dict, exclude=()) -> dict[str, str]:
    """The folder's manifest when its digest and file count match the pin;
    otherwise PinMismatch."""
    files = manifest(folder, exclude)
    got = digest_of(files)
    if got == pin["tree_sha256"] and len(files) == pin.get("files", len(files)):
        return files
    detail = [f"expected tree {pin['tree_sha256']} ({pin.get('files', '?')} files)",
              f"found    tree {got} ({len(files)} files)"]
    if pin.get("manifest"):
        detail += first_differences(files, pin["manifest"])
    raise PinMismatch(f"{folder} does not match the pin.\n  " + "\n  ".join(detail))


def copy_checked(src: Path, dest: Path, pin: dict, exclude=()) -> dict[str, str]:
    """Copy src into a fresh dest, check the copy against pin, write PIN.json.

    The copy is made in a sibling "<dest>.partial" folder and only replaces
    dest once it has passed, so a failed check raises PinMismatch and leaves
    dest exactly as it was.
    """
    src, dest = Path(src), Path(dest)
    partial = dest.with_name(dest.name + ".partial")
    if partial.exists():
        shutil.rmtree(partial)
    try:
        for path in sorted(src.rglob("*")):
            if not path.is_file():
                continue
            rel = path.relative_to(src).as_posix()
            if rel == PIN_FILE or _excluded(rel, exclude):
                continue
            target = partial / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
        partial.mkdir(parents=True, exist_ok=True)
        files = check(partial, pin)
        record = {k: v for k, v in pin.items() if k != "manifest"}
        record["manifest"] = files
        (partial / PIN_FILE).write_text(json.dumps(record, indent=1, sort_keys=True) + "\n",
                                        encoding="utf-8")
        if dest.exists():
            shutil.rmtree(dest)
        partial.rename(dest)
    except BaseException:
        shutil.rmtree(partial, ignore_errors=True)
        raise
    return files


def read_pin(folder: Path) -> dict | None:
    path = Path(folder) / PIN_FILE
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
