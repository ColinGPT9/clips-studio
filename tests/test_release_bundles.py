"""scripts/release_bundles.py and its place in both builds: Clips Kitty Editor
must be staged and checked before packing, and arrive intact after.

Everything runs on fake folders and a fake .appx; nothing is built.
"""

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
import release_bundles  # noqa: E402
import release_legal  # noqa: E402

EDITOR = release_bundles.BUNDLES[0]


def _bundles(stage: Path, expected_pin=None):
    return [release_bundles.Bundle(name=EDITOR.name, stage_dir=stage, resource_dir=EDITOR.resource_dir,
                                   marker=EDITOR.marker, licence_files=EDITOR.licence_files,
                                   fix=EDITOR.fix, expected_pin=expected_pin)]


def _staged(tmp_path) -> Path:
    src = tmp_path / "bundle"
    src.mkdir()
    (src / "clips-kitty-editor.exe").write_bytes(b"MZ editor")
    (src / "avcodec-62.dll").write_bytes(b"MZ codec")
    for name in ("LICENSE", "THIRD_PARTY_NOTICES.md", "PATCHES.md"):
        (src / name).write_text(name, encoding="utf-8")
    files = bundle_tree.manifest(src)
    pin = {"tree_sha256": bundle_tree.digest_of(files), "files": len(files)}
    stage = tmp_path / "build" / "editor"
    bundle_tree.copy_checked(src, stage, pin)
    return stage


# ---- the builder config -----------------------------------------------------------

def test_the_editor_entry_sits_right_after_the_legal_one():
    yaml = pytest.importorskip("yaml")
    config = yaml.safe_load((ROOT / "ui" / "electron-builder.yml").read_text(encoding="utf-8"))
    entries = config["extraResources"]
    froms = [e["from"] for e in entries]
    at = froms.index("../build/legal")
    assert entries[at + 1] == {"from": "../build/editor", "to": "editor", "filter": ["**/*"]}
    # Top level, so the installer, the zip and the Store package all get it.
    assert "extraResources" not in config.get("win", {}) and "extraResources" not in config.get("appx", {})


def test_the_bundle_lands_where_the_engine_looks():
    assert EDITOR.stage_dir == ROOT / "build" / "editor"
    assert EDITOR.resource_dir == "editor" and EDITOR.marker == "clips-kitty-editor.exe"
    assert "fetch_editor.py" in EDITOR.fix
    for name in ("editor/LICENSE", "editor/THIRD_PARTY_NOTICES.md", "editor/PATCHES.md"):
        assert name in EDITOR.licence_files and name in release_legal.expected_files()


def test_the_build_folder_is_not_committed():
    assert "/build/" in (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()


# ---- before packing --------------------------------------------------------------

def test_staged_problems_is_quiet_when_the_editor_is_staged(tmp_path):
    assert release_bundles.staged_problems(_bundles(_staged(tmp_path))) is None


def test_staged_problems_says_how_to_fetch_a_missing_editor(tmp_path):
    text = release_bundles.staged_problems(_bundles(tmp_path / "build" / "editor"))
    assert "Clips Kitty Editor is not staged" in text and "fetch_editor.py --from-dir" in text
    assert "Nothing was packaged" in text


def test_staged_problems_refuses_an_unchecked_or_changed_copy(tmp_path):
    stage = _staged(tmp_path)
    (stage / "avcodec-62.dll").write_bytes(b"changed")
    text = release_bundles.staged_problems(_bundles(stage))
    assert "changed after it was checked" in text and "changed file: avcodec-62.dll" in text

    (stage / "PIN.json").unlink()
    assert "has no PIN.json" in release_bundles.staged_problems(_bundles(stage))


def test_every_bundle_is_held_to_its_fetch_scripts_pin():
    import fetch_editor
    import fetch_hyperframes
    import fetch_node

    pins = {b.name: b.expected_pin() for b in release_bundles.BUNDLES}
    assert pins == {"Clips Kitty Editor": fetch_editor.PIN, "Node.js": fetch_node.PIN,
                    "HyperFrames": fetch_hyperframes.stage_pin()}


def test_staged_problems_refuses_a_stale_editor_with_its_own_matching_pin(tmp_path):
    """build/editor left from the old build after fetch_editor.PIN moved on: the
    copy matches its own PIN.json, but it is not the build the script pins."""
    stage = _staged(tmp_path)
    own = bundle_tree.read_pin(stage)
    assert release_bundles.staged_problems(_bundles(stage, lambda: {"tree_sha256": own["tree_sha256"],
                                                                      "files": own["files"]})) is None

    new_build = {"version": "0.2.13", "tree_sha256": "0" * 64, "files": own["files"]}
    text = release_bundles.staged_problems(_bundles(stage, lambda: new_build))
    assert "is not the build the fetch script pins (0.2.13)" in text and "left from another build" in text
    assert "fetch_editor.py --from-dir" in text and "Nothing was packaged" in text

    # Same tree, different file count in the pin: refused too.
    text = release_bundles.staged_problems(_bundles(stage, lambda: dict(own, files=own["files"] + 1)))
    assert "is not the build the fetch script pins" in text


# ---- after packing ---------------------------------------------------------------

def _unpacked(tmp_path, stage: Path) -> Path:
    unpacked = tmp_path / "win-unpacked"
    target = unpacked / "resources" / "editor"
    target.mkdir(parents=True)
    for path in stage.iterdir():
        (target / path.name).write_bytes(path.read_bytes())
    return unpacked


def test_check_unpacked_passes_then_names_a_dropped_file(tmp_path):
    bundles = _bundles(_staged(tmp_path))
    unpacked = _unpacked(tmp_path, bundles[0].stage_dir)
    assert release_bundles.check_unpacked(unpacked, bundles) == []

    (unpacked / "resources" / "editor" / "avcodec-62.dll").unlink()
    problems = release_bundles.check_unpacked(unpacked, bundles)
    assert len(problems) == 1 and "missing file: avcodec-62.dll" in problems[0]
    text = release_bundles.problem_text("release/win-unpacked", problems)
    assert "Nothing was published" in text and release_bundles.problem_text("x", []) is None

    assert "PIN.json is missing" in release_bundles.check_unpacked(tmp_path / "nothing", bundles)[0]


def test_check_unpacked_and_appx_refuse_a_packed_copy_of_another_build(tmp_path):
    stage = _staged(tmp_path)
    unpacked = _unpacked(tmp_path, stage)
    new_build = lambda: {"version": "0.2.13", "tree_sha256": "f" * 64, "files": 5}  # noqa: E731
    problems = release_bundles.check_unpacked(unpacked, _bundles(stage, new_build))
    assert len(problems) == 1 and "is not the build the fetch script pins (0.2.13)" in problems[0]

    appx = tmp_path / "old.appx"
    with zipfile.ZipFile(appx, "w") as z:
        for path in (unpacked / "resources").rglob("*"):
            if path.is_file():
                z.write(path, "app/resources/" + path.relative_to(unpacked / "resources").as_posix())
    problems = release_bundles.check_appx(appx, _bundles(stage, new_build))
    assert len(problems) == 1 and "is not the build the fetch script pins" in problems[0]


def test_check_appx_reads_the_package(tmp_path):
    bundles = _bundles(_staged(tmp_path))
    unpacked = _unpacked(tmp_path, bundles[0].stage_dir)
    appx = tmp_path / "ClipsKitty-x64.appx"
    with zipfile.ZipFile(appx, "w") as z:
        z.writestr("AppxManifest.xml", "<Package/>")
        for path in (unpacked / "resources").rglob("*"):
            if path.is_file():
                z.write(path, "app/resources/" + path.relative_to(unpacked / "resources").as_posix())
    assert release_bundles.check_appx(appx, bundles) == []

    changed = tmp_path / "changed.appx"
    with zipfile.ZipFile(appx) as src, zipfile.ZipFile(changed, "w") as z:
        for item in src.infolist():
            data = b"tampered" if item.filename.endswith("clips-kitty-editor.exe") else src.read(item)
            z.writestr(item, data)
    problems = release_bundles.check_appx(changed, bundles)
    assert len(problems) == 1 and "changed file: clips-kitty-editor.exe" in problems[0]


def test_check_appx_decodes_percent_encoded_names(tmp_path):
    # makeappx stores '@' as %40 and a space as %20; a package that bundles
    # scoped npm folders (HyperFrames) is fine and must pass.
    src = tmp_path / "bundle"
    (src / "node_modules" / "@hyperframes" / "core").mkdir(parents=True)
    (src / "clips-kitty-editor.exe").write_bytes(b"MZ editor")
    (src / "node_modules" / "@hyperframes" / "core" / "index.js").write_bytes(b"export {}")
    (src / "node_modules" / "@hyperframes" / "core" / "read me.txt").write_bytes(b"hi")
    for name in ("LICENSE", "THIRD_PARTY_NOTICES.md", "PATCHES.md"):
        (src / name).write_text(name, encoding="utf-8")
    files = bundle_tree.manifest(src)
    stage = tmp_path / "build" / "editor"
    bundle_tree.copy_checked(src, stage, {"tree_sha256": bundle_tree.digest_of(files), "files": len(files)})
    bundles = _bundles(stage)

    appx = tmp_path / "ClipsKitty-x64.appx"
    with zipfile.ZipFile(appx, "w") as z:
        for path in stage.rglob("*"):
            if path.is_file():
                rel = path.relative_to(stage).as_posix().replace("@", "%40").replace(" ", "%20")
                z.write(path, "app/resources/editor/" + rel)
    with zipfile.ZipFile(appx) as z:
        names = z.namelist()
    assert any("%40hyperframes" in n for n in names) and any("read%20me.txt" in n for n in names)
    assert release_bundles.check_appx(appx, bundles) == []


# ---- both build scripts, read as text: nothing is built --------------------------

def test_the_installer_build_checks_the_editor_before_and_after_packing():
    installer = (SCRIPTS / "build_installer.py").read_text(encoding="utf-8")
    package = installer[installer.index("def package_installer"):]
    assert (package.index("stage_legal()") < package.index("check_staged_bundles()")
            < package.index('"electron-builder"') < package.index("release_bundles.check_unpacked("))


def test_the_store_build_checks_the_editor_before_and_after_packing():
    msix = (SCRIPTS / "build_msix.py").read_text(encoding="utf-8")
    main = msix[msix.index("def main"):]
    assert (main.index("stage_legal()") < main.index("check_staged_bundles()") < main.index('"appx"')
            < main.index("release_bundles.check_appx(packages[0])"))


def test_the_build_steps_stop_with_the_message(monkeypatch, capsys):
    import build_installer

    monkeypatch.setattr(release_bundles, "staged_problems", lambda: "Clips Kitty Editor is not staged")
    with pytest.raises(SystemExit) as stop:
        build_installer.check_staged_bundles()
    assert "Clips Kitty Editor is not staged" in str(stop.value.code)

    monkeypatch.setattr(release_bundles, "staged_problems", lambda: None)
    build_installer.check_staged_bundles()
    with pytest.raises(SystemExit) as stop:
        build_installer.check_packed_bundles("release/win-unpacked", ["Clips Kitty Editor: missing"])
    assert "Clips Kitty Editor: missing" in str(stop.value.code)
    build_installer.check_packed_bundles("release/win-unpacked", [])
    assert "intact in release/win-unpacked" in capsys.readouterr().out


# ---- the installed app finds it ---------------------------------------------------

def test_the_frozen_engine_finds_resources_editor(tmp_path, monkeypatch):
    """The real installed layout: resources/backend/api.exe beside resources/editor."""
    from core import binaries

    backend = tmp_path / "resources" / "backend"
    editor = tmp_path / "resources" / "editor"
    backend.mkdir(parents=True)
    editor.mkdir()
    (backend / "api.exe").write_bytes(b"")
    name = "clips-kitty-editor.exe" if os.name == "nt" else "clips-kitty-editor"
    monkeypatch.delenv("CLIPS_KITTY_EDITOR_DIR", raising=False)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(backend / "api.exe"))
    assert binaries.editor_dir() is None  # the folder alone is not enough
    (editor / name).write_bytes(b"")
    assert binaries.editor_dir() == editor
    assert binaries.editor_exe() == str(editor / name)
