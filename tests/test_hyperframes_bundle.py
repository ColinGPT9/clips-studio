"""The animations inside the installed app: HyperFrames, its Chrome and Node.

* scripts/fetch_hyperframes.py --stage: the installed layout from a fetched
  vendor folder (trimmed, Chrome flattened), checked against a tree pin;
* the frozen lookups (a fake resources/ layout): bundled root, node.exe and
  Chrome, a per-user writable cache, and no Chrome download when it is missing;
* a checkout (not frozen) behaves as before;
* both build scripts fetch and stage the two before packing (read and run with
  a fake runner: nothing is built).
"""

import json
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import bundle_tree  # noqa: E402
import fetch_hyperframes  # noqa: E402
import release_bundles  # noqa: E402

from video import hyperframes as hf  # noqa: E402

EXE = "chrome-headless-shell.exe" if os.name == "nt" else "chrome-headless-shell"


def _write(path: Path, data="x") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(data, encoding="utf-8")


def _vendor(tmp_path) -> Path:
    """A fetched vendor/hyperframes in miniature, with everything --stage drops."""
    v = tmp_path / "vendor" / "hyperframes"
    _write(v / "package.json", "{}")
    _write(v / "package-lock.json", "{}")
    _write(v / "NOTICE-HYPERFRAMES.txt", "old notice")
    nm = v / "node_modules"
    _write(nm / "hyperframes" / "package.json",
           json.dumps({"name": "hyperframes", "version": hf.VERSION, "license": "Apache-2.0"}))
    _write(nm / "hyperframes" / "bin" / "hyperframes.mjs", "// cli")
    for version in ("3.14.2", "3.15.0"):
        _write(nm / "hyperframes" / "dist" / "vendor" / "npm" / f"gsap@{version}" / "dist" / "gsap.min.js",
               f"/*! GSAP {version} Subject to the terms at https://gsap.com/standard-license. */")
    _write(nm / "left-pad" / "package.json", json.dumps({"name": "left-pad", "version": "1.0.0", "license": "MIT"}))
    _write(nm / "left-pad" / "LICENSE", "MIT")
    _write(nm / "@img" / "sharp-win32-x64" / "package.json",
           json.dumps({"name": "@img/sharp-win32-x64", "version": "0.35.5",
                       "license": "Apache-2.0 AND LGPL-3.0-or-later"}))
    _write(nm / "@img" / "sharp-wasm32" / "package.json", json.dumps({"name": "@img/sharp-wasm32"}))
    _write(nm / "clone" / "package.json", json.dumps({"name": "clone", "version": "2.1.2", "license": "MIT"}))
    _write(nm / "clone" / "clone.iml")
    _write(nm / "clone" / ".npmignore")
    _write(nm / ".bin" / "hyperframes.cmd", "@node ...")
    chrome = v / fetch_hyperframes.CHROME_SRC
    _write(chrome / "chrome-headless-shell.exe", "MZ")
    _write(chrome / "LICENSE.headless_shell", "BSD")
    _write(chrome / "locales" / "en-US.pak", "pak")
    _write(chrome / "debug.log", "noise")
    for junk in ("cache/history/1.json", "cache/fonts/a.woff2", "cache/registry/r.json",
                 "cache/node-compile-cache/c", "pack/hyperframes-0.10.33.tgz"):
        _write(v / junk)
    return v


def _pin(src: Path, tmp_path) -> dict:
    fetch_hyperframes.assemble(src, tmp_path / "pin-probe")
    files = bundle_tree.manifest(tmp_path / "pin-probe")
    return {"version": hf.VERSION, "chrome_version": fetch_hyperframes.CHROME_VERSION,
            "tree_sha256": bundle_tree.digest_of(files), "files": len(files)}


# ---- staging ----------------------------------------------------------------------

def test_the_real_pin_names_the_chrome_hyperframes_pins():
    pin = fetch_hyperframes.stage_pin()
    assert pin["version"] == hf.VERSION == "0.10.33"
    assert pin["chrome_version"] == "158.0.8127.107"
    assert len(pin["tree_sha256"]) == 64 and pin["files"] > 1000
    assert f"win64-{pin['chrome_version']}" in fetch_hyperframes.CHROME_SRC.as_posix()


def test_stage_writes_the_installed_layout_and_drops_the_rest(tmp_path):
    src = _vendor(tmp_path)
    dest = tmp_path / "build" / "hyperframes"
    files = fetch_hyperframes.stage(src, dest, _pin(src, tmp_path))
    assert "chrome/chrome-headless-shell.exe" in files and "chrome/locales/en-US.pak" in files
    assert "node_modules/hyperframes/bin/hyperframes.mjs" in files and "node_modules/.bin/hyperframes.cmd" in files
    for dropped in ("chrome/debug.log", "node_modules/@img/sharp-wasm32/package.json",
                    "node_modules/clone/clone.iml", "node_modules/clone/.npmignore"):
        assert dropped not in files
    assert not any(rel.startswith(("cache/", "pack/")) for rel in files)
    # The notice is the current one, not the vendor copy, and the npm list is written.
    assert "Apache-2.0-HyperFrames.txt" in (dest / "NOTICE-HYPERFRAMES.txt").read_text(encoding="utf-8")
    listing = (dest / "THIRD-PARTY-NPM.txt").read_text(encoding="utf-8")
    assert "left-pad 1.0.0\n  licence: MIT\n  licence file: node_modules/left-pad/LICENSE" in listing
    assert "@img/sharp-win32-x64 0.35.5\n  licence: Apache-2.0 AND LGPL-3.0-or-later" in listing
    assert "sharp-wasm32" not in listing
    tail = listing[listing.index("ship no licence file"):]
    assert f"hyperframes {hf.VERSION} (Apache-2.0)" in tail and "left-pad" not in tail
    # GSAP is vendored inside the hyperframes package, not an npm package of its
    # own, so it is listed by itself with its licence: free, not open source.
    gsap = listing[listing.index("GSAP, vendored inside the hyperframes package"):]
    for version in ("3.14.2", "3.15.0"):
        assert f"GSAP {version}\n  licence: GSAP Standard License, https://gsap.com/standard-license\n" in gsap
        assert f"file: node_modules/hyperframes/dist/vendor/npm/gsap@{version}/dist/gsap.min.js" in gsap
    assert "not open source" in gsap
    record = bundle_tree.read_pin(dest)
    assert record["chrome_version"] == "158.0.8127.107" and set(record["manifest"]) == set(files)
    # The staged copy passes the before-packing check the build scripts run.
    bundle = release_bundles.Bundle("HyperFrames", dest, "hyperframes",
                                    "node_modules/hyperframes/bin/hyperframes.mjs", (), "fix")
    assert release_bundles.staged_problems([bundle]) is None


def test_a_changed_copy_is_refused_and_the_old_stage_kept(tmp_path):
    src = _vendor(tmp_path)
    pin = _pin(src, tmp_path)
    dest = tmp_path / "build" / "hyperframes"
    fetch_hyperframes.stage(src, dest, pin)
    _write(src / "node_modules" / "left-pad" / "index.js", "changed")
    with pytest.raises(fetch_hyperframes.StageError, match=r"extra file: node_modules/left-pad/index.js"):
        fetch_hyperframes.stage(src, dest, pin)
    assert not (dest / "node_modules" / "left-pad" / "index.js").exists()
    assert not (tmp_path / "build" / "hyperframes.partial").exists()


def test_stage_refuses_another_version_or_a_missing_chrome(tmp_path):
    src = _vendor(tmp_path)
    (src / fetch_hyperframes.CHROME_SRC / "chrome-headless-shell.exe").unlink()
    with pytest.raises(fetch_hyperframes.StageError, match=r"no chrome-headless-shell.exe"):
        fetch_hyperframes.stage(src, tmp_path / "out", {"tree_sha256": "0", "files": 0})
    _write(src / "node_modules" / "hyperframes" / "package.json", json.dumps({"version": "0.9.1"}))
    with pytest.raises(fetch_hyperframes.StageError, match=r"found 0.9.1"):
        fetch_hyperframes.stage(src, tmp_path / "out", {"tree_sha256": "0", "files": 0})
    assert not (tmp_path / "out").exists()


def test_the_bundles_and_their_licence_files_are_listed():
    names = {b.name: b for b in release_bundles.BUNDLES}
    assert [b.resource_dir for b in release_bundles.BUNDLES] == ["editor", "node", "hyperframes"]
    assert names["Node.js"].licence_files == ("node/LICENSE",)
    assert "hyperframes/chrome/LICENSE.headless_shell" in names["HyperFrames"].licence_files
    assert names["HyperFrames"].marker == "node_modules/hyperframes/bin/hyperframes.mjs"
    assert (ROOT / "licences" / "Apache-2.0-HyperFrames.txt").read_text(encoding="utf-8").lstrip().startswith(
        "Apache License")


def test_the_builder_packs_node_and_hyperframes_after_the_editor():
    yaml = pytest.importorskip("yaml")
    config = yaml.safe_load((ROOT / "ui" / "electron-builder.yml").read_text(encoding="utf-8"))
    entries = config["extraResources"]
    at = next(i for i, e in enumerate(entries) if isinstance(e, dict) and e.get("from") == "../build/editor")
    assert entries[at + 1] == {"from": "../build/node", "to": "node", "filter": ["**/*"]}
    assert entries[at + 2] == {"from": "../build/hyperframes", "to": "hyperframes", "filter": ["**/*"]}


# ---- the installed app ------------------------------------------------------------

@pytest.fixture
def installed(tmp_path, monkeypatch):
    """resources/backend/api.exe with resources/node and resources/hyperframes."""
    res = tmp_path / "Program Files" / "Clips Kitty" / "resources"
    _write(res / "backend" / "api.exe", "MZ")
    _write(res / "node" / "node.exe", "MZ")
    _write(res / "hyperframes" / "node_modules" / "hyperframes" / "bin" / "hyperframes.mjs", "// cli")
    _write(res / "hyperframes" / "chrome" / EXE, "MZ")
    for name in ("CLIPS_STUDIO_NODE", "CLIPS_STUDIO_HYPERFRAMES", "CLIPS_STUDIO_HYPERFRAMES_CACHE",
                 "HYPERFRAMES_BROWSER_PATH", "CLIPS_STUDIO_DATA_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "LocalAppData"))
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "executable", str(res / "backend" / "api.exe"))
    return res


def test_frozen_lookups_find_the_bundled_parts(installed, monkeypatch):
    from core import binaries

    node_name = "node.exe" if os.name == "nt" else "node"
    if node_name != "node.exe":
        _write(installed / "node" / node_name, "MZ")
    assert binaries.node_exe() == str(installed / "node" / node_name)
    assert binaries.hyperframes_dir() == installed / "hyperframes"
    assert hf.vendor_root() == installed / "hyperframes"
    assert hf.browser_path(installed / "hyperframes") == installed / "hyperframes" / "chrome" / EXE

    seen = []
    monkeypatch.setattr(hf.shutil, "which", lambda name: pytest.fail("PATH must not be asked"))
    monkeypatch.setattr(hf, "spawn", lambda cmd, **kw: seen.append(cmd) or type("R", (), {"stdout": "v22.23.5\n"})())
    assert hf.find_node() == (str(installed / "node" / node_name), (22, 23))
    assert seen[0][0] == str(installed / "node" / node_name)

    monkeypatch.setenv("CLIPS_STUDIO_NODE", "D:/other/node.exe")  # the override still wins
    assert binaries.node_exe() == "D:/other/node.exe"


def test_frozen_cache_is_per_user_and_writable(installed, tmp_path):
    root = hf.vendor_root()
    cache = hf.cache_dir(root)
    assert cache == tmp_path / "LocalAppData" / "Clips Studio" / "hyperframes-cache"
    assert installed not in cache.parents
    cache.mkdir(parents=True)
    (cache / "probe").write_text("ok", encoding="utf-8")

    env = hf.env(root, base={})
    assert env["HYPERFRAMES_CACHE_DIR"] == str(cache)
    assert env["HYPERFRAMES_BROWSER_PATH"] == str(installed / "hyperframes" / "chrome" / EXE)
    assert env["PRODUCER_RENDERS_DIR"] == str(cache / "renders")


def test_frozen_cache_follows_the_data_dir_override(installed, tmp_path, monkeypatch):
    """The bundling review's M3: a copy run with its own data folder
    (CLIPS_STUDIO_DATA_DIR, as the desktop tests do) kept writing HyperFrames'
    cache into the real %LOCALAPPDATA%. It now moves with the data folder, and
    CLIPS_STUDIO_HYPERFRAMES_CACHE still wins over both."""
    from core.paths import resolve_data_dir

    root = hf.vendor_root()
    data = tmp_path / "own-data"
    monkeypatch.setenv("CLIPS_STUDIO_DATA_DIR", str(data))
    cache = hf.cache_dir(root)
    assert cache == resolve_data_dir({"paths": {"data_dir": str(data)}}) / "hyperframes-cache"
    assert cache == data / "hyperframes-cache"
    assert tmp_path / "LocalAppData" not in cache.parents
    assert hf.env(root, base={})["HYPERFRAMES_CACHE_DIR"] == str(cache)

    # A relative data folder resolves the way core/paths.py resolves it.
    monkeypatch.setenv("CLIPS_STUDIO_DATA_DIR", "data")
    assert hf.cache_dir(root) == tmp_path / "LocalAppData" / "Clips Studio" / "data" / "hyperframes-cache"

    monkeypatch.setenv("CLIPS_STUDIO_HYPERFRAMES_CACHE", str(tmp_path / "explicit"))
    assert hf.cache_dir(root) == tmp_path / "explicit"


def test_a_checkout_keeps_its_cache_beside_the_package_whatever_the_data_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    monkeypatch.delenv("CLIPS_STUDIO_HYPERFRAMES_CACHE", raising=False)
    monkeypatch.setenv("CLIPS_STUDIO_DATA_DIR", str(tmp_path / "own-data"))
    root = tmp_path / "vendor" / "hyperframes"
    assert hf.cache_dir(root) == root / "cache"


def test_frozen_without_the_bundled_chrome_says_reinstall_and_never_runs(installed, monkeypatch):
    (installed / "hyperframes" / "chrome" / EXE).unlink()
    monkeypatch.setattr(hf, "spawn", lambda *a, **k: pytest.fail("HyperFrames must not run (it would download Chrome)"))
    with pytest.raises(hf.HyperFramesError) as err:
        hf.run_cli(["render"], cwd=installed, root=installed / "hyperframes")
    assert "Reinstall Clips Kitty" in str(err.value)
    assert hf.node_message() == hf.not_installed_message() == hf.FROZEN_MISSING
    assert "nodejs.org" not in hf.node_message() and "fetch_hyperframes" not in hf.not_installed_message()


def test_frozen_without_the_bundled_folder_falls_back_and_says_reinstall(installed, monkeypatch):
    import shutil

    from core import binaries

    shutil.rmtree(installed / "hyperframes")
    assert binaries.hyperframes_dir() is None
    with pytest.raises(hf.HyperFramesError, match="Reinstall Clips Kitty"):
        hf.run_cli(["render"], cwd=installed, root=installed / "hyperframes")


# ---- a checkout: as before --------------------------------------------------------

def test_dev_mode_is_unchanged(tmp_path, monkeypatch):
    from core import binaries

    for name in ("CLIPS_STUDIO_NODE", "CLIPS_STUDIO_HYPERFRAMES", "CLIPS_STUDIO_HYPERFRAMES_CACHE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setattr(binaries, "_checkout_root", lambda: tmp_path / "no-vendor-node")
    assert binaries.node_exe() is None and binaries.hyperframes_dir() is None
    assert hf._roots() == binaries._search_roots("hyperframes")
    assert hf._roots()[-1] == ROOT / "vendor" / "hyperframes"

    root = tmp_path / "vendor" / "hyperframes"  # the fetch layout: Chrome in its cache
    _write(hf.cli_script(root), "// cli")
    assert hf.cache_dir(root) == root / "cache"
    assert hf.browser_path(root) is None
    env = hf.env(root, base={"PATH": "x"})
    assert "HYPERFRAMES_BROWSER_PATH" not in env and "PRODUCER_RENDERS_DIR" not in env
    assert env["HYPERFRAMES_CACHE_DIR"] == str(root / "cache")

    monkeypatch.setattr(hf.shutil, "which", lambda name: "C:/Program Files/nodejs/node.exe")
    monkeypatch.setattr(hf, "spawn", lambda cmd, **kw: type("R", (), {"stdout": "v22.11.0\n"})())
    assert hf.find_node() == ("C:/Program Files/nodejs/node.exe", (22, 11))
    assert hf.node_message() == hf.NODE_MESSAGE and hf.not_installed_message() == hf.NOT_INSTALLED


def test_a_checkout_runs_hyperframes_on_its_vendor_node(tmp_path, monkeypatch):
    """scripts/fetch_node.py puts Node 22.23.5 in vendor/node: a checkout uses it
    before PATH (PATH may hold a Node older than HyperFrames' 22.19)."""
    from core import binaries

    node_name = "node.exe" if os.name == "nt" else "node"
    monkeypatch.delenv("CLIPS_STUDIO_NODE", raising=False)
    monkeypatch.delattr(sys, "frozen", raising=False)
    monkeypatch.setattr(binaries, "_checkout_root", lambda: tmp_path)
    vendored = tmp_path / "vendor" / "node" / node_name
    _write(vendored, "MZ")
    assert binaries.node_exe() == str(vendored)
    monkeypatch.setenv("CLIPS_STUDIO_NODE", "D:/other/node.exe")  # the override still wins
    assert binaries.node_exe() == "D:/other/node.exe"


def test_an_installed_app_never_falls_back_to_a_checkout_node(installed, tmp_path, monkeypatch):
    """Frozen without resources/node: None (a damaged install), never vendor/node."""
    from core import binaries

    monkeypatch.delenv("CLIPS_STUDIO_NODE", raising=False)
    (installed / "node" / ("node.exe" if os.name == "nt" else "node")).unlink(missing_ok=True)
    monkeypatch.setattr(binaries, "_checkout_root", lambda: tmp_path)
    _write(tmp_path / "vendor" / "node" / ("node.exe" if os.name == "nt" else "node"), "MZ")
    assert binaries.node_exe() is None


def test_a_staged_folder_used_from_a_checkout_gets_the_installed_environment(tmp_path, monkeypatch):
    """CLIPS_STUDIO_HYPERFRAMES=build/hyperframes: the bundled Chrome and a
    renders folder outside the package, as in the installed app."""
    monkeypatch.delattr(sys, "frozen", raising=False)
    root = tmp_path / "build" / "hyperframes"
    _write(root / "chrome" / EXE, "MZ")
    monkeypatch.setenv("CLIPS_STUDIO_HYPERFRAMES_CACHE", str(tmp_path / "cache"))
    env = hf.env(root, base={})
    assert env["HYPERFRAMES_BROWSER_PATH"] == str(root / "chrome" / EXE)
    assert env["PRODUCER_RENDERS_DIR"] == str(tmp_path / "cache" / "renders")


# ---- the build scripts ------------------------------------------------------------

def test_both_builds_fetch_and_stage_the_animations_before_packing():
    installer = (SCRIPTS / "build_installer.py").read_text(encoding="utf-8")
    vendored = installer[installer.index("def ensure_vendored"):installer.index("def stage_animations")]
    assert '"fetch_node.py"' in vendored and '"fetch_hyperframes.py"' in vendored
    main = installer[installer.index("def main"):]
    assert main.index("ensure_vendored()") < main.index("stage_animations()") < main.index("package_installer()")

    msix = (SCRIPTS / "build_msix.py").read_text(encoding="utf-8")
    body = msix[msix.index("def main"):]
    assert body.index("stage_animations()") < body.index("stage_legal()") < body.index("check_staged_bundles()")


def test_stage_animations_runs_both_stage_steps(monkeypatch):
    import build_installer

    ran = []
    monkeypatch.setattr(build_installer, "run", lambda cmd, cwd, what: ran.append((cmd[1:], what)))
    build_installer.stage_animations()
    assert [Path(cmd[0]).name for cmd, _ in ran] == ["fetch_node.py", "fetch_hyperframes.py"]
    assert all(cmd[1:] == ["--stage"] for cmd, _ in ran)

    def failing(cmd, cwd, what):
        raise SystemExit(f"\n{what} failed (exit 1). Nothing was packaged.")

    monkeypatch.setattr(build_installer, "run", failing)
    with pytest.raises(SystemExit, match=r"Node.js staging failed"):
        build_installer.stage_animations()


# ---- no warm-check process left behind ----------------------------------------------

def test_only_check_runs_with_ci_set_so_no_warm_check_outlives_it(tmp_path, monkeypatch):
    """Their check, piped and without CI, starts a detached warmCheck.js node that
    holds resources/node/node.exe for up to 5 minutes (warmCheckClient.js)."""
    seen = {}
    monkeypatch.setattr(hf, "_ready_script", lambda root: tmp_path / "cli.js")
    monkeypatch.setattr(hf, "node_or_error", lambda: "node.exe")

    def fake_spawn(cmd, **kw):
        seen[cmd[2]] = kw["env"]
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    monkeypatch.setattr(hf, "spawn", fake_spawn)
    monkeypatch.delenv("CI", raising=False)
    for command in ("check", "lint", "render"):
        hf.run_cli([command, "--json"], cwd=tmp_path, root=tmp_path)
    assert seen["check"]["CI"] == "1"
    assert "CI" not in seen["lint"] and "CI" not in seen["render"]
    assert "CI" not in hf.env(tmp_path, base={})


def test_their_warm_check_is_off_when_ci_is_set():
    """Reads their own warmCheckEligible, so a HyperFrames update that drops the
    CI rule fails here instead of leaving node.exe locked."""
    roots = [ROOT / "build" / "hyperframes", ROOT / "vendor" / "hyperframes"]
    client = next((r / "node_modules" / "hyperframes" / "dist" / "warmCheckClient.js" for r in roots
                   if (r / "node_modules" / "hyperframes" / "dist" / "warmCheckClient.js").is_file()), None)
    if client is None:
        pytest.skip("HyperFrames is not fetched here")
    text = client.read_text(encoding="utf-8")
    start = text.index("function warmCheckEligible(")
    body = text[start:text.index("}", start)]
    assert 'argv[2] === "check"' in body and "!env.CI" in body
