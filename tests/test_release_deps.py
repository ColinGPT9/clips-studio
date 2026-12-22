"""The build Python is checked against the requirements before freezing.

scripts/check_release_deps.py runs before build_installer.py and build_msix.py
freeze anything, because PyInstaller packs whatever the build Python happens
to have. These use fake installed versions, never the real environment.
"""

import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

pytest.importorskip("packaging")
import check_release_deps as deps  # noqa: E402

WINDOWS = {"sys_platform": "win32", "platform_system": "Windows"}
LINUX = {"sys_platform": "linux", "platform_system": "Linux"}


def test_requirement_lines_leave_out_comments_and_options():
    text = """
# a comment
yt-dlp>=2026.8.19   # trailing comment
-r other.txt
--index-url https://example.invalid/simple

piper-tts>=1.5.0,<1.9
"""
    assert deps.read_requirements(text) == ["yt-dlp>=2026.8.19", "piper-tts>=1.5.0,<1.9"]


def test_one_plain_line_per_problem():
    text = "\n".join([
        "yt-dlp>=2026.11.23",
        "certifi>=2026.10.19",
        "urllib3>=2.8,<3",
        "psutil>=5.9.8,<6",
        "uvicorn[standard]>=0.52.4,<1",
        "torch>=2",
        "Pillow>=10.1,<14",
    ])
    installed = {"yt-dlp": "2026.8.19", "certifi": "2026.11.20", "urllib3": "3.0.1",
                 "uvicorn": "0.52.4", "torch": "2.13.0+cu130", "pillow": "9.3.0"}
    assert deps.requirement_problems("requirements.txt", text, installed, WINDOWS) == [
        "yt-dlp is 2026.8.19; requirements.txt wants >=2026.11.23",
        "urllib3 is 3.0.1; requirements.txt wants >=2.8,<3",
        "psutil is not installed; requirements.txt wants >=5.9.8,<6",
        "Pillow is 9.3.0; requirements.txt wants >=10.1,<14",
    ]


def test_platform_markers_are_respected():
    text = 'nvidia-cublas-cu12>=12.8,<13 ; sys_platform == "win32"\nkeyring>=25.6,<26 ; sys_platform != "win32"'
    assert deps.requirement_problems("requirements.txt", text, {}, WINDOWS) == [
        "nvidia-cublas-cu12 is not installed; requirements.txt wants >=12.8,<13"]
    assert deps.requirement_problems("requirements.txt", text, {}, LINUX) == [
        "keyring is not installed; requirements.txt wants >=25.6,<26"]


EJS_PIN = "yt-dlp>=2026.12.12\nyt-dlp-ejs==0.9.0\n"
ASKS = ["websockets>=13.0; extra == 'default'", "yt-dlp-ejs=={}; extra == 'default'", "yt-dlp-ejs=={}; extra == 'pin'"]


def _asks(version):
    return [line.format(version) for line in ASKS]


def test_the_ejs_pin_must_be_the_one_yt_dlp_asks_for():
    new = {"yt-dlp": "2026.12.12", "yt-dlp-ejs": "0.9.0"}
    assert deps.ejs_problems(EJS_PIN, new, _asks("0.9.0")) == []
    # pip install -U yt-dlp brought one that wants newer scripts.
    newer = {"yt-dlp": "2027.1.9", "yt-dlp-ejs": "0.9.0"}
    assert deps.ejs_problems(EJS_PIN, newer, _asks("0.10.0")) == [
        "yt-dlp 2027.1.9 asks for yt-dlp-ejs 0.10.0; requirements.txt pins 0.9.0. Move the two together"]
    assert deps.ejs_problems(EJS_PIN, newer, []) == [
        "yt-dlp 2027.1.9 does not say which yt-dlp-ejs it wants; requirements.txt pins 0.9.0"]
    # Too old or missing has its own line already.
    assert deps.ejs_problems(EJS_PIN, {"yt-dlp": "2026.11.23"}, _asks("0.8.0")) == []
    assert deps.ejs_problems(EJS_PIN, {}, []) == []


def test_the_real_check_reads_what_the_installed_yt_dlp_asks_for(tmp_path, monkeypatch):
    root = _fake_root(tmp_path, app=EJS_PIN, build="")
    installed = {"yt-dlp": "2026.12.12", "yt-dlp-ejs": "0.9.0"}
    monkeypatch.setattr(deps, "installed_versions", lambda: installed)
    monkeypatch.setattr(deps.md, "requires", lambda name: _asks("0.10.0") if name == "yt-dlp" else None)
    check = deps.check
    monkeypatch.setattr(deps, "check", lambda **asked: check(root, promised=sys.version_info[:2], **asked))
    assert "yt-dlp 2026.12.12 asks for yt-dlp-ejs 0.10.0" in deps.run(tmp_path / "out" / "V.txt")


def test_an_unreadable_version_is_a_problem_not_a_crash():
    assert deps.requirement_problems("requirements.txt", "foo>=1", {"foo": "not a version"}, WINDOWS) == [
        "foo is not a version; requirements.txt wants >=1"]


def _fake_root(tmp_path, app="yt-dlp>=2026.11.23\n", build="pyinstaller>=6.21.0\n"):
    (tmp_path / "requirements.txt").write_text(app, encoding="utf-8")
    (tmp_path / "requirements-build.txt").write_text(build, encoding="utf-8")
    return tmp_path


def test_check_covers_python_and_both_files(tmp_path):
    root = _fake_root(tmp_path)
    problems = deps.check(root, installed={"yt-dlp": "2026.8.19"}, version_info=(3, 12, 1),
                          promised=(3, 11), environment=WINDOWS)
    assert problems == [
        "Python is 3.12.1; Clips Kitty builds need 3.11",
        "yt-dlp is 2026.8.19; requirements.txt wants >=2026.11.23",
        "pyinstaller is not installed; requirements-build.txt wants >=6.21.0",
    ]
    ok = deps.check(root, installed={"yt-dlp": "2026.11.23", "pyinstaller": "6.21.0"},
                    version_info=(3, 11, 9), promised=(3, 11), environment=WINDOWS)
    assert ok == []


def test_the_python_must_be_app_python():
    assert deps.app_python() == (3, 11)
    assert deps.python_line((3, 11, 0, "final", 0), (3, 11)) is None
    assert deps.python_line((3, 13, 2), (3, 11)) == "Python is 3.13.2; Clips Kitty builds need 3.11"


def test_the_real_requirement_files_parse_and_name_the_new_floors():
    from packaging.requirements import Requirement

    lines = {}
    for name in deps.REQUIREMENT_FILES:
        for line in deps.read_requirements((ROOT / name).read_text(encoding="utf-8")):
            req = Requirement(line)
            lines[deps.canonical(req.name)] = str(req.specifier)
    from packaging.specifiers import SpecifierSet

    wanted = {
        "certifi": ">=2026.10.19",
        "urllib3": ">=2.8,<3",
        "piper-tts": ">=1.8.0,<1.9",
        "ctranslate2": ">=4.8.2,<5",
        "scipy": ">=1.11,<2",
        "pillow": ">=10.1,<14",
        "nvidia-cublas-cu12": ">=12.8,<13",
        "pyinstaller": ">=6.22.3",
        "ultralytics": ">=8.4.116,<8.4.119",
        "yt-dlp": ">=2026.12.12",
        "yt-dlp-ejs": "==0.9.0",
        "curl-cffi": ">=0.17.1,<0.18",
        "torch": "<2.16",  # no floor: it could make pip replace an NVIDIA build
    }
    assert "torchvision" not in lines
    for name, spec in wanted.items():
        assert SpecifierSet(lines[name]) == SpecifierSet(spec), name


def test_each_new_pin_has_a_one_line_comment_above_it():
    text = (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
    for name in ("certifi", "urllib3", "piper-tts", "ctranslate2", "scipy", "pillow", "nvidia-cublas-cu12", "ultralytics",
                 "yt-dlp", "yt-dlp-ejs", "curl_cffi", "torch"):
        index = next(i for i, line in enumerate(text) if re.match(rf"{re.escape(name)}[<>=]", line))
        assert text[index - 1].startswith("# "), name


def test_build_versions_lists_python_problems_and_every_package():
    text = deps.versions_text({"b-pkg": "2.0", "a-pkg": "1.0"}, ["x is 1; requirements.txt wants >=2"],
                              version_info=(3, 11, 0), executable="C:/Python311/python.exe",
                              now=datetime(2026, 12, 5, 6, 0, tzinfo=timezone.utc))
    assert "Python: 3.11.0" in text and "Interpreter: C:/Python311/python.exe" in text
    assert "Checked: 2026-12-05 06:00 UTC" in text
    assert "  - x is 1; requirements.txt wants >=2" in text
    assert text.index("a-pkg==1.0") < text.index("b-pkg==2.0")


def test_run_writes_build_versions_and_fails_with_the_fix(tmp_path, monkeypatch):
    monkeypatch.setattr(deps, "installed_versions", lambda: {"yt-dlp": "2026.8.19"})
    monkeypatch.setattr(deps.md, "requires", lambda name: [])
    monkeypatch.setattr(deps, "check", lambda installed, yt_dlp_requires: ["yt-dlp is 2026.8.19; requirements.txt wants >=2026.11.23"])
    out = tmp_path / "build" / "BUILD-VERSIONS.txt"
    failure = deps.run(out)
    assert out.is_file() and "yt-dlp==2026.8.19" in out.read_text(encoding="utf-8")
    assert failure.startswith("The build Python does not match the requirements:\n"
                              "  - yt-dlp is 2026.8.19; requirements.txt wants >=2026.11.23")
    assert "pip install -r requirements.txt -r requirements-build.txt" in failure
    assert "pip install -U yt-dlp" in failure

    monkeypatch.setattr(deps, "check", lambda installed, yt_dlp_requires: [])
    assert deps.run(out) is None
    assert "Every package meets" in out.read_text(encoding="utf-8")


def test_installed_versions_reads_this_python():
    found = deps.installed_versions()
    assert found.get("pytest")


def _source(name: str) -> str:
    return (SCRIPTS / name).read_text(encoding="utf-8")


def _function(source: str, name: str) -> str:
    match = re.search(rf"^def {name}\(.*?(?=^def |\Z)", source, re.S | re.M)
    assert match, name
    return match.group(0)


def test_both_builds_check_before_freezing():
    installer = _function(_source("build_installer.py"), "main")
    assert installer.index("check_release_python()") < installer.index("freeze_backend()")
    msix = _function(_source("build_msix.py"), "main")
    assert msix.index("python_problem(sys.version_info)") < msix.index("freeze_backend()")
    assert msix.index("check_release_python()") < msix.index("freeze_backend()")


def test_release_build_uses_npm_ci():
    build_ui = _function(_source("build_installer.py"), "build_ui")
    assert '["npm", "ci"]' in build_ui
    assert '"install"' not in build_ui


@pytest.fixture
def build_installer(monkeypatch):
    import importlib

    module = importlib.import_module("build_installer")
    return module


def test_npm_ci_refuses_a_linked_node_modules(tmp_path, monkeypatch, build_installer):
    if sys.platform != "win32":
        pytest.skip("junctions are Windows only")
    import _winapi

    shared = tmp_path / "shared_node_modules"
    shared.mkdir()
    (shared / "keep.txt").write_text("x", encoding="utf-8")
    ui = tmp_path / "ui"
    ui.mkdir()
    _winapi.CreateJunction(str(shared), str(ui / "node_modules"))
    assert build_installer.is_link(ui / "node_modules")
    calls = []
    monkeypatch.setattr(build_installer, "UI", ui)
    monkeypatch.setattr(build_installer, "run", lambda cmd, cwd, what: calls.append(cmd))
    with pytest.raises(SystemExit) as stop:
        build_installer.build_ui()
    assert "npm ci would empty it" in str(stop.value)
    assert calls == [] and (shared / "keep.txt").is_file()
    os.rmdir(ui / "node_modules")


def test_npm_ci_runs_on_an_own_node_modules(tmp_path, monkeypatch, build_installer):
    ui = tmp_path / "ui"
    (ui / "node_modules").mkdir(parents=True)
    assert not build_installer.is_link(ui / "node_modules")
    assert not build_installer.is_link(tmp_path / "missing")
    calls = []
    monkeypatch.setattr(build_installer, "UI", ui)
    monkeypatch.setattr(build_installer, "run", lambda cmd, cwd, what: calls.append(cmd))
    build_installer.build_ui()
    assert calls == [["npm", "ci"], ["npm", "run", "build"]]


def test_the_build_stops_without_the_yolo_weights(tmp_path, monkeypatch, build_installer):
    assert build_installer.missing_yolo_weights(tmp_path) == ["yolov8n.pt", "yolov8n-pose.pt"]
    (tmp_path / "yolov8n.pt").write_bytes(b"x")
    assert build_installer.missing_yolo_weights(tmp_path) == ["yolov8n-pose.pt"]
    (tmp_path / "yolov8n-pose.pt").write_bytes(b"x")
    assert build_installer.missing_yolo_weights(tmp_path) == []

    monkeypatch.setattr(build_installer, "ROOT", tmp_path / "empty")
    monkeypatch.setattr(build_installer, "missing_yolo_weights", lambda root=None: ["yolov8n.pt"])
    with pytest.raises(SystemExit) as stop:
        build_installer.ensure_vendored()
    assert "yolov8n.pt missing" in str(stop.value)


def test_the_spec_refuses_to_freeze_without_the_yolo_weights():
    spec = (ROOT / "clips-studio.spec").read_text(encoding="utf-8")
    block = spec[spec.index('for weights in ("yolov8n-pose.pt", "yolov8n.pt"):'):]
    block = block[: block.index("datas += [(str(ROOT / weights)")]
    assert "raise SystemExit" in block


# ---- onnxruntime-directml on Windows (#227, #296) --------------------------------

DML = ('onnxruntime-directml==1.24.4 ; sys_platform == "win32" '
       '--hash=sha256:96642a787e5a6f33bf043521c0f06eb1eb663f6b830e5862a2026d03f9c90543\n')


def test_the_real_directml_file_pins_one_hashed_version():
    text = (ROOT / deps.DIRECTML_FILE).read_text(encoding="utf-8")
    assert deps.directml_pin(text) == "1.24.4"
    lines = deps.read_requirements(text)
    assert len(lines) == 1 and "--hash=sha256:" in lines[0]


def test_a_windows_build_needs_onnxruntime_directml_alone_with_its_dll():
    ok = {"onnxruntime-directml": "1.24.4"}
    assert deps.directml_problems(DML, ok, WINDOWS, files=(False, True)) == []
    assert deps.directml_problems(DML, {}, WINDOWS)[0].startswith(
        "onnxruntime-directml is not installed; requirements-directml.txt wants ==1.24.4. Run: pip uninstall")
    assert deps.directml_problems(DML, {"onnxruntime-directml": "1.23.0"}, WINDOWS, files=(False, True)) == [
        "onnxruntime-directml is 1.23.0; requirements-directml.txt wants ==1.24.4"]
    clash = deps.directml_problems(DML, {**ok, "onnxruntime": "1.32.0"}, WINDOWS, files=(True, True))
    assert len(clash) == 1 and "onnxruntime 1.32.0 is installed beside onnxruntime-directml" in clash[0]
    assert "no capi/DirectML.dll" in deps.directml_problems(DML, ok, WINDOWS, files=(False, False))[0]


def test_off_windows_the_plain_onnxruntime_is_right():
    assert deps.directml_problems(DML, {}, LINUX) == []


def test_onnxruntime_directml_meets_requirements_txts_onnxruntime_on_windows(tmp_path):
    root = _fake_root(tmp_path, app="onnxruntime>=1.24.4,<2\n")
    (root / deps.DIRECTML_FILE).write_text(DML, encoding="utf-8")
    base = {"pyinstaller": "6.21.0"}
    assert deps.check(root, installed={**base, "onnxruntime-directml": "1.24.4"}, version_info=(3, 11, 9),
                      promised=(3, 11), environment=WINDOWS, directml_files=(False, True)) == []
    # Linux keeps the plain package
    assert deps.check(root, installed={**base, "onnxruntime": "1.32.0"}, version_info=(3, 11, 9),
                      promised=(3, 11), environment=LINUX) == []
    # Windows with only the plain package: the release would ship without DirectML
    problems = deps.check(root, installed={**base, "onnxruntime": "1.32.0"}, version_info=(3, 11, 9),
                          promised=(3, 11), environment=WINDOWS, directml_files=(False, False))
    assert problems and problems[0].startswith("onnxruntime-directml is not installed")


def test_the_floor_lets_the_directml_version_through():
    from packaging.requirements import Requirement

    line = next(l for l in deps.read_requirements((ROOT / "requirements.txt").read_text(encoding="utf-8"))
                if Requirement(l).name == "onnxruntime")
    assert Requirement(line).specifier.contains("1.24.4") and Requirement(line).specifier.contains("1.26.0")


def test_the_spec_refuses_to_freeze_without_directml_dll():
    spec = (ROOT / "clips-studio.spec").read_text(encoding="utf-8")
    block = spec[spec.index('if sys.platform == "win32" and not any('):]
    block = block[: block.index("# kokoro_onnx asks")]
    assert 'directml.dll' in block and '"onnxruntime/capi"' in block and "raise SystemExit" in block
    # after collect_all has filled `binaries`
    assert spec.index("binaries += pkg_binaries") < spec.index('if sys.platform == "win32" and not any(')


def test_the_release_steps_install_directml_last():
    text = (ROOT / "docs" / "RELEASING.md").read_text(encoding="utf-8")
    steps = text[text.index("## Build"):text.index("python scripts/build_installer.py")]
    assert steps.index("pip install -r requirements.txt") < steps.index("pip uninstall -y onnxruntime") \
        < steps.index("pip install --no-deps --require-hashes -r requirements-directml.txt")
