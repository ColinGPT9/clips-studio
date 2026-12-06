"""scripts/fetch_node.py: the pinned Node.js is taken only when the zip matches
its SHASUMS256.txt line and the pin, and only node.exe and LICENSE come out.

Runs on a tiny fake Node zip with a pin computed here; nothing is downloaded.
"""

import hashlib
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import bundle_tree  # noqa: E402
import fetch_node  # noqa: E402

VERSION = "22.99.0"
FOLDER = f"node-v{VERSION}-win-x64"


def _sha(blob: bytes) -> str:
    return hashlib.sha256(blob).hexdigest()


def _fake(tmp_path, node=b"MZ node", licence=b"MIT and friends") -> tuple[Path, Path, dict]:
    """A fake release zip (with npm and friends beside node.exe), its
    SHASUMS256.txt, and the pin that matches them."""
    folder = tmp_path / "dl"
    folder.mkdir()
    zip_path = folder / f"{FOLDER}.zip"
    with zipfile.ZipFile(zip_path, "w") as z:
        z.writestr(f"{FOLDER}/node.exe", b"MZ node")
        z.writestr(f"{FOLDER}/LICENSE", b"MIT and friends")
        z.writestr(f"{FOLDER}/npm.cmd", b"@echo npm")
        z.writestr(f"{FOLDER}/node_modules/npm/package.json", b"{}")
        z.writestr(f"{FOLDER}/corepack", b"#!/bin/sh")
    zip_sha = bundle_tree.file_sha256(zip_path)
    (folder / "SHASUMS256.txt").write_text(
        f"{'0' * 64}  node-v{VERSION}-linux-x64.tar.xz\n{zip_sha}  {FOLDER}.zip\n"
        f"{_sha(b'MZ node')}  win-x64/node.exe\n", encoding="utf-8")
    pin = {"version": VERSION, "zip": f"{FOLDER}.zip", "zip_sha256": zip_sha,
           "node_exe_sha256": _sha(node), "license_sha256": _sha(licence),
           "tree_sha256": bundle_tree.digest_of({"LICENSE": _sha(licence), "node.exe": _sha(node)}),
           "files": 2}
    return zip_path, folder / "SHASUMS256.txt", pin


def test_the_real_pin_is_one_consistent_node_22_release():
    pin = fetch_node.PIN
    assert pin["version"].startswith("22.")
    assert pin["zip"] == f"node-v{pin['version']}-win-x64.zip"
    assert pin["files"] == 2 and set(fetch_node.SHIPPED) == {"node.exe", "LICENSE"}
    assert pin["tree_sha256"] == bundle_tree.digest_of(
        {"LICENSE": pin["license_sha256"], "node.exe": pin["node_exe_sha256"]})
    assert fetch_node.release_url() == f"https://nodejs.org/dist/v{pin['version']}/"


def test_shasums_lines_are_read():
    text = f"{'a' * 64}  node-v22.1.0-win-x64.zip\n{'b' * 64} *win-x64/node.exe\nnot a line\n"
    assert fetch_node.parse_shasums(text) == {"node-v22.1.0-win-x64.zip": "a" * 64,
                                              "win-x64/node.exe": "b" * 64}


def test_a_matching_zip_gives_only_node_and_its_licence(tmp_path):
    zip_path, shasums, pin = _fake(tmp_path)
    dest = tmp_path / "vendor" / "node"
    fetch_node.from_zip(zip_path, shasums, dest, pin)
    assert sorted(p.name for p in dest.iterdir()) == ["LICENSE", "node.exe"]  # no npm, npx, corepack
    assert fetch_node.present(dest, pin)


def test_the_zip_must_match_the_pin(tmp_path):
    zip_path, shasums, pin = _fake(tmp_path)
    pin = dict(pin, zip_sha256="f" * 64)
    with pytest.raises(fetch_node.FetchError, match="pin says"):
        fetch_node.from_zip(zip_path, shasums, tmp_path / "vendor" / "node", pin)
    assert not (tmp_path / "vendor" / "node").exists()


def test_the_zip_must_match_its_shasums_line(tmp_path):
    zip_path, shasums, pin = _fake(tmp_path)
    with zipfile.ZipFile(zip_path, "a") as z:  # changed after the hashes were taken
        z.writestr("extra.txt", b"x")
    with pytest.raises(fetch_node.FetchError, match="does not match the pin"):
        fetch_node.from_zip(zip_path, shasums, tmp_path / "vendor" / "node", pin)
    shasums.write_text("", encoding="utf-8")
    with pytest.raises(fetch_node.FetchError, match="no line for"):
        fetch_node.from_zip(zip_path, shasums, tmp_path / "vendor" / "node", pin)


def test_node_exe_must_match_its_own_pin(tmp_path):
    zip_path, shasums, pin = _fake(tmp_path, node=b"MZ another node")
    dest = tmp_path / "vendor" / "node"
    dest.mkdir(parents=True)
    (dest / "node.exe").write_bytes(b"the old one")
    with pytest.raises(fetch_node.FetchError, match=r"node.exe .* does not match"):
        fetch_node.from_zip(zip_path, shasums, dest, pin)
    assert (dest / "node.exe").read_bytes() == b"the old one"  # left as it was
    assert not (tmp_path / "vendor" / "node.partial").exists()


def test_download_fetches_only_the_zip_and_its_shasums_from_nodejs_org(tmp_path):
    zip_path, shasums, pin = _fake(tmp_path)
    asked = []

    def get(url, target):
        asked.append(url)
        target.write_bytes((shasums if url.endswith("SHASUMS256.txt") else zip_path).read_bytes())

    fetch_node.download(tmp_path / "vendor" / "node", pin, get=get)
    base = f"https://nodejs.org/dist/v{VERSION}/"
    assert asked == [base + "SHASUMS256.txt", base + f"{FOLDER}.zip"]
    assert fetch_node.present(tmp_path / "vendor" / "node", pin)


def test_stage_copies_the_checked_pair_with_its_pin_record(tmp_path):
    zip_path, shasums, pin = _fake(tmp_path)
    vendor = fetch_node.from_zip(zip_path, shasums, tmp_path / "vendor" / "node", pin)
    files = fetch_node.stage(vendor, tmp_path / "build" / "node", pin)
    assert sorted(files) == ["LICENSE", "node.exe"]
    assert bundle_tree.read_pin(tmp_path / "build" / "node")["tree_sha256"] == pin["tree_sha256"]

    (vendor / "node.exe").write_bytes(b"changed")
    with pytest.raises(fetch_node.FetchError, match="does not match the pin"):
        fetch_node.stage(vendor, tmp_path / "build" / "node", pin)
    assert (tmp_path / "build" / "node" / "node.exe").read_bytes() == b"MZ node"  # untouched


def test_stage_without_a_fetch_says_what_to_run(tmp_path):
    with pytest.raises(fetch_node.FetchError, match=r"fetch_node.py"):
        fetch_node.stage(tmp_path / "nothing", tmp_path / "build" / "node")


def test_the_real_vendor_copy_matches_when_it_is_here():
    if not (fetch_node.VENDOR / "node.exe").is_file():
        pytest.skip("vendor/node not fetched on this PC")
    assert fetch_node.present()
