"""scripts/fetch_editor.py and scripts/bundle_tree.py: Clips Kitty Editor is
staged only when every file matches its pin.

Runs on a tiny fake bundle with a pin computed here. One opt-in test checks
the real stand-in build when it is on this PC (CLIPS_KITTY_EDITOR_BUNDLE).
"""

import ast
import json
import os
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import bundle_tree  # noqa: E402
import fetch_editor  # noqa: E402


def _bundle(folder: Path) -> Path:
    folder.mkdir(parents=True)
    (folder / "clips-kitty-editor.exe").write_bytes(b"MZ editor")
    (folder / "avcodec-62.dll").write_bytes(b"MZ codec")
    for name in fetch_editor.LICENCE_FILES:
        (folder / name).write_text(name, encoding="utf-8")
    (folder / "BUILD.txt").write_text("build", encoding="utf-8")
    return folder


def _pin_for(folder: Path, zip_path: Path | None = None) -> dict:
    return fetch_editor.print_pin(folder, zip_path)


def _zip(folder: Path, dest: Path) -> Path:
    with zipfile.ZipFile(dest, "w") as z:
        for path in sorted(folder.iterdir()):
            z.write(path, path.name)
    return dest


def test_a_matching_bundle_is_staged_with_its_pin(tmp_path):
    src = _bundle(tmp_path / "bundle")
    pin = _pin_for(src)
    dest = tmp_path / "build" / "editor"
    files = fetch_editor.stage_from_dir(src, dest, pin)
    assert len(files) == pin["files"] == 6
    record = json.loads((dest / "PIN.json").read_text(encoding="utf-8"))
    assert record["tree_sha256"] == pin["tree_sha256"] and record["commit"] == fetch_editor.PIN["commit"]
    assert set(record["manifest"]) == set(files)
    assert bundle_tree.tree_digest(dest) == pin["tree_sha256"]  # PIN.json itself is left out
    assert not (tmp_path / "build" / "editor.partial").exists()


@pytest.mark.parametrize("change", ["byte", "extra", "missing"])
def test_any_difference_is_refused_and_nothing_is_written(tmp_path, change):
    src = _bundle(tmp_path / "bundle")
    pin = _pin_for(src)
    if change == "byte":
        (src / "avcodec-62.dll").write_bytes(b"MZ codeX")
    elif change == "extra":
        (src / "stray.dll").write_bytes(b"x")
    else:
        (src / "PATCHES.md").unlink()
    dest = tmp_path / "build" / "editor"
    with pytest.raises(fetch_editor.FetchError) as err:
        fetch_editor.stage_from_dir(src, dest, pin)
    assert "does not match the pin" in str(err.value) and "Nothing was written" in str(err.value)
    assert not dest.exists() and not (tmp_path / "build" / "editor.partial").exists()


def test_a_failed_check_leaves_an_earlier_good_copy_alone(tmp_path):
    src = _bundle(tmp_path / "bundle")
    pin = _pin_for(src)
    dest = tmp_path / "build" / "editor"
    fetch_editor.stage_from_dir(src, dest, pin)
    before = bundle_tree.manifest(dest)
    (src / "clips-kitty-editor.exe").write_bytes(b"other")
    with pytest.raises(fetch_editor.FetchError):
        fetch_editor.stage_from_dir(src, dest, pin)
    assert bundle_tree.manifest(dest) == before and (dest / "PIN.json").is_file()


def test_the_mismatch_names_the_file_when_the_pin_has_a_manifest(tmp_path):
    src = _bundle(tmp_path / "bundle")
    pin = dict(_pin_for(src), manifest=bundle_tree.manifest(src))
    (src / "avcodec-62.dll").write_bytes(b"changed")
    with pytest.raises(fetch_editor.FetchError) as err:
        fetch_editor.stage_from_dir(src, tmp_path / "out", pin)
    assert "changed file: avcodec-62.dll" in str(err.value)


def test_a_folder_without_the_editor_is_refused(tmp_path):
    (tmp_path / "empty").mkdir()
    with pytest.raises(fetch_editor.FetchError, match=r"clips-kitty-editor\.exe"):
        fetch_editor.stage_from_dir(tmp_path / "empty", tmp_path / "out", fetch_editor.PIN)


def test_from_zip_checks_the_zip_then_every_file(tmp_path):
    src = _bundle(tmp_path / "bundle")
    archive = _zip(src, tmp_path / "artifact.zip")
    pin = _pin_for(src, archive)
    dest = tmp_path / "build" / "editor"
    assert len(fetch_editor.stage_from_zip(archive, dest, pin)) == 6
    assert not list((tmp_path / "build").glob("editor-unzip-*"))

    other = tmp_path / "other.zip"
    other.write_bytes(archive.read_bytes() + b"\0")
    with pytest.raises(fetch_editor.FetchError, match="does not match the pin"):
        fetch_editor.stage_from_zip(other, tmp_path / "out2", pin)
    assert not (tmp_path / "out2").exists()


def test_a_zip_with_an_unsafe_path_is_refused(tmp_path):
    archive = tmp_path / "bad.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("../evil.dll", b"x")
    pin = dict(fetch_editor.PIN, zip_sha256=bundle_tree.file_sha256(archive))
    with pytest.raises(fetch_editor.FetchError, match="unsafe path"):
        fetch_editor.stage_from_zip(archive, tmp_path / "build" / "editor", pin)
    assert not (tmp_path / "evil.dll").exists() and not (tmp_path / "build" / "evil.dll").exists()


def test_without_a_download_address_it_says_what_to_do(tmp_path):
    with pytest.raises(fetch_editor.FetchError, match="--from-dir"):
        fetch_editor.download(tmp_path / "editor", dict(fetch_editor.PIN, zip_url=None))
    assert not (tmp_path / "editor").exists()


def test_print_pin_round_trips(tmp_path, capsys):
    src = _bundle(tmp_path / "bundle")
    archive = _zip(src, tmp_path / "artifact.zip")
    assert fetch_editor.main(["--print-pin", str(src), "--zip", str(archive)]) == 0
    printed = capsys.readouterr().out
    assert printed.startswith("PIN = {")
    pin = ast.literal_eval(printed[len("PIN = "):])  # pasted as Python, so it must parse as a literal
    assert set(pin) == set(fetch_editor.PIN)
    assert pin["tree_sha256"] == bundle_tree.tree_digest(src) and pin["files"] == 6
    assert pin["zip_sha256"] == bundle_tree.file_sha256(archive)
    assert len(fetch_editor.stage_from_zip(archive, tmp_path / "out", pin)) == 6


def test_main_reports_a_mismatch_as_a_plain_failure(tmp_path, capsys):
    src = _bundle(tmp_path / "bundle")
    assert fetch_editor.main(["--from-dir", str(src), "--dest", str(tmp_path / "out")]) == 1
    assert "does not match the pin" in capsys.readouterr().err
    assert not (tmp_path / "out").exists()


def test_the_pin_is_complete_and_named_in_notice():
    pin = fetch_editor.PIN
    for key in ("version", "based_on", "fork", "commit", "actions_run", "zip_url", "zip_sha256",
                "tree_sha256", "files"):
        assert key in pin
    assert len(pin["commit"]) == 40 and len(pin["tree_sha256"]) == 64 and len(pin["zip_sha256"]) == 64
    notice = (ROOT / "NOTICE").read_text(encoding="utf-8")
    assert pin["commit"] in notice and f"Clips Kitty Editor {pin['version']}" in notice
    assert fetch_editor.source_url() in notice
    assert fetch_editor.DEST == ROOT / "build" / "editor"


@pytest.mark.skipif(not os.environ.get("CLIPS_KITTY_EDITOR_BUNDLE"),
                    reason="set CLIPS_KITTY_EDITOR_BUNDLE to the pinned Actions bundle folder")
def test_the_real_pinned_bundle_matches(tmp_path):
    files = fetch_editor.stage_from_dir(Path(os.environ["CLIPS_KITTY_EDITOR_BUNDLE"]), tmp_path / "editor")
    assert len(files) == fetch_editor.PIN["files"]


def test_the_pin_is_the_fix_round_build_with_the_narrow_animations_panel():
    """The release ships the build with the narrow Animations panel and Tab fix
    (fork commit a7ae7141, Actions run 47586852079), not the earlier f63089d6."""
    pin = fetch_editor.PIN
    assert pin["commit"].startswith("a7ae7141") and pin["actions_run"] == 47586852079
    assert pin["zip_sha256"] == "80e94be9f1e7e609b525d39040bd21fd02f489d746e0b6a233c93d63b669f5b8"
    assert "f63089d6" not in (ROOT / "NOTICE").read_text(encoding="utf-8")


@pytest.mark.skipif(not os.environ.get("CLIPS_KITTY_EDITOR_ZIP"),
                    reason="set CLIPS_KITTY_EDITOR_ZIP to the pinned Actions artifact zip")
def test_the_real_pinned_zip_matches(tmp_path):
    files = fetch_editor.stage_from_zip(Path(os.environ["CLIPS_KITTY_EDITOR_ZIP"]), tmp_path / "editor")
    assert len(files) == fetch_editor.PIN["files"]
