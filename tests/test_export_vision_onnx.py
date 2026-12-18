"""The ONNX copies of the YOLO weights for AMD and Intel cards (#227, #296).

scripts/export_vision_onnx.py makes them at build time and checks each file
against the hashes in config/vision-onnx.json. Most of these use a fake
export, so they run without torch, ultralytics or onnx; the last one exports
for real when those are installed at the recorded versions.
"""

import hashlib
import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import export_vision_onnx as ev  # noqa: E402

MANIFEST = json.loads((ROOT / "config" / "vision-onnx.json").read_text(encoding="utf-8"))
VERSIONS = {"ultralytics": "8.4.116", "torch": "2.13.0", "onnx": "1.23.2", "onnxslim": "0.1.100"}


def test_the_manifest_records_all_three_files():
    models = MANIFEST["models"]
    assert set(models) == {"yolov8n-pose.onnx", "yolov8n.onnx", "BODD_yolov8n_0001.onnx"}
    for name, entry in models.items():
        assert entry["source"] == Path(name).with_suffix(".pt").name
        assert re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])
        assert re.fullmatch(r"[0-9a-f]{64}", entry["source_sha256"])
        assert entry["size"] > entry["source_size"] > 0  # fp32 copies of fp16 .pt files
    assert models["yolov8n.onnx"]["required"] and models["yolov8n-pose.onnx"]["required"]
    assert not models["BODD_yolov8n_0001.onnx"]["required"]


def test_the_manifest_names_the_pinned_basketball_weights():
    import fetch_basketball_model

    assert MANIFEST["models"]["BODD_yolov8n_0001.onnx"]["source_sha256"] == fetch_basketball_model.SHA256


def test_the_export_settings_are_the_design_ones():
    assert ev.SETTINGS == {"format": "onnx", "dynamic": True, "opset": 17, "simplify": True,
                           "nms": False, "batch": 1, "device": "cpu"}
    recorded = MANIFEST["settings"]
    assert recorded["dynamic"] is True and recorded["opset"] == 17 and recorded["nms"] is False
    assert recorded["simplify"] is True and recorded["precision"] == "fp32"
    assert recorded["date"] == ev.FIXED_DATE
    assert [name for name, _ in ev.MODELS] == ["yolov8n-pose.pt", "yolov8n.pt", "BODD_yolov8n_0001.pt"]


def test_requirements_export_pins_the_recorded_versions_with_hashes():
    lines = [l for l in (ROOT / "requirements-export.txt").read_text(encoding="utf-8").splitlines()
             if l.strip() and not l.startswith("#")]
    pins = {}
    for line in lines:
        m = re.fullmatch(r"([A-Za-z0-9_.-]+)==(\S+) --hash=sha256:[0-9a-f]{64}", line)
        assert m, line
        pins[m.group(1)] = m.group(2)
    assert pins["onnx"] == MANIFEST["versions"]["onnx"]
    assert pins["onnxslim"] == MANIFEST["versions"]["onnxslim"]


def test_the_export_tools_never_reach_the_release_build():
    directml = (ROOT / "requirements-directml.txt").read_text(encoding="utf-8")
    assert not re.search(r"^onnx(slim)?\b", directml, re.MULTILINE)
    spec = (ROOT / "clips-studio.spec").read_text(encoding="utf-8")
    excludes = spec[spec.index("excludes = ["):]
    excludes = excludes[: excludes.index("]")]
    assert '"onnx"' in excludes and '"onnxslim"' in excludes


def test_both_build_scripts_export_before_freezing():
    for script in ("build_installer.py", "build_msix.py"):
        text = (SCRIPTS / script).read_text(encoding="utf-8")
        assert text.index("export_vision_onnx()") < text.rindex("freeze_backend()"), script


def test_the_copies_stay_out_of_git():
    ignore = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "/yolov8n*.onnx" in ignore and "/BODD_yolov8n_*.onnx" in ignore


# ---- the run itself, with a fake export -----------------------------------------------


@pytest.fixture
def fake(tmp_path, monkeypatch):
    """Three fake .pt files; the 'export' writes bytes derived from the .pt."""
    src = tmp_path / "src"
    src.mkdir()
    for name, _ in ev.MODELS:
        (src / name).write_bytes(f"weights of {name}".encode())
    out = tmp_path / "out"
    state = {"suffix": b""}

    def export_one(pt, dest):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"onnx:" + pt.read_bytes() + state["suffix"])

    monkeypatch.setattr(ev, "_prepare_ultralytics", lambda: None)
    monkeypatch.setattr(ev, "versions", lambda: dict(VERSIONS))
    monkeypatch.setattr(ev, "export_one", export_one)
    monkeypatch.setattr(ev, "find_weights", lambda name: (src / name) if (src / name).exists() else None)
    return {"src": src, "out": out, "manifest": tmp_path / "vision-onnx.json", "state": state}


def test_record_then_check_passes(fake):
    assert ev.run(fake["out"], True, fake["manifest"]) == 0
    written = json.loads(fake["manifest"].read_text(encoding="utf-8"))
    entry = written["models"]["yolov8n.onnx"]
    expect = b"onnx:weights of yolov8n.pt"
    assert entry["sha256"] == hashlib.sha256(expect).hexdigest() and entry["size"] == len(expect)
    assert written["versions"] == VERSIONS
    assert ev.run(fake["out"], False, fake["manifest"]) == 0


def test_a_different_export_stops_the_build(fake, capsys):
    ev.run(fake["out"], True, fake["manifest"])
    fake["state"]["suffix"] = b"drift"
    assert ev.run(fake["out"], False, fake["manifest"], force=True) == 1
    assert "differs from the recorded export" in capsys.readouterr().out


def test_a_different_source_file_stops_the_build(fake, capsys):
    ev.run(fake["out"], True, fake["manifest"])
    (fake["src"] / "yolov8n-pose.pt").write_bytes(b"another file")
    assert ev.run(fake["out"], False, fake["manifest"]) == 1
    assert "yolov8n-pose.pt is not the recorded file" in capsys.readouterr().out


def test_version_differences_are_named(fake, capsys, monkeypatch):
    ev.run(fake["out"], True, fake["manifest"])
    fake["state"]["suffix"] = b"drift"
    monkeypatch.setattr(ev, "versions", lambda: {**VERSIONS, "onnxslim": "0.2.0"})
    assert ev.run(fake["out"], False, fake["manifest"], force=True) == 1
    assert "onnxslim 0.2.0 (recorded 0.1.100)" in capsys.readouterr().out


def test_copies_that_already_match_are_kept_without_exporting(fake, monkeypatch, capsys):
    """A build PC whose torch or ultralytics moved on still builds: the
    checked copies are kept, and neither the export nor its packages run."""
    ev.run(fake["out"], True, fake["manifest"])
    capsys.readouterr()

    def no(*a, **k):
        raise AssertionError("exported or prepared again")

    monkeypatch.setattr(ev, "export_one", no)
    monkeypatch.setattr(ev, "_prepare_ultralytics", no)
    monkeypatch.setattr(ev, "versions", no)
    assert ev.run(fake["out"], False, fake["manifest"]) == 0
    assert capsys.readouterr().out.count("is already the recorded file, kept") == 3


def test_only_a_wrong_or_missing_copy_is_exported_again(fake, capsys):
    ev.run(fake["out"], True, fake["manifest"])
    (fake["out"] / "yolov8n.onnx").write_bytes(b"damaged")
    (fake["out"] / "yolov8n-pose.onnx").unlink()
    capsys.readouterr()
    assert ev.run(fake["out"], False, fake["manifest"]) == 0
    out = capsys.readouterr().out
    assert "yolov8n.pt: exporting" in out and "yolov8n-pose.pt: exporting" in out
    assert "BODD_yolov8n_0001.onnx is already the recorded file" in out
    assert (fake["out"] / "yolov8n.onnx").read_bytes() == b"onnx:weights of yolov8n.pt"


def test_a_failed_check_changes_no_file(fake, capsys):
    """Exports go to a scratch folder; a mismatch leaves the good copies."""
    ev.run(fake["out"], True, fake["manifest"])
    before = {p.name: p.read_bytes() for p in fake["out"].glob("*.onnx")}
    fake["state"]["suffix"] = b"drift"
    assert ev.run(fake["out"], False, fake["manifest"], force=True) == 1
    assert "no file was changed" in capsys.readouterr().out
    assert {p.name: p.read_bytes() for p in fake["out"].glob("*.onnx")} == before
    assert sorted(p.name for p in fake["out"].iterdir()) == sorted(before)  # no scratch left


def test_missing_required_weights_fail_but_the_basketball_ones_are_optional(fake):
    (fake["src"] / "BODD_yolov8n_0001.pt").unlink()
    assert ev.run(fake["out"], True, fake["manifest"]) == 0
    assert not (fake["out"] / "BODD_yolov8n_0001.onnx").exists()
    (fake["src"] / "yolov8n.pt").unlink()
    assert ev.run(fake["out"], True, fake["manifest"]) == 1


def test_missing_export_packages_say_how_to_install(monkeypatch):
    real_import = __import__

    def no_onnx(name, *a, **k):
        if name == "onnxslim":
            raise ImportError(name)
        return real_import(name, *a, **k)

    monkeypatch.setattr("builtins.__import__", no_onnx)
    with pytest.raises(ev.ExportError, match=r"requirements-export\.txt"):
        ev._check_export_packages()


def test_append_path_goes_last(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(ev, "run", lambda *a: 0)
    assert ev.main(["--append-path", str(tmp_path)]) == 0
    assert sys.path[-1] == str(tmp_path)


# ---- the real export -------------------------------------------------------------------


def test_a_real_export_matches_the_manifest(tmp_path, monkeypatch):
    pytest.importorskip("torch")
    ultralytics = pytest.importorskip("ultralytics")
    onnx = pytest.importorskip("onnx")
    onnxslim = pytest.importorskip("onnxslim")
    rec = MANIFEST["versions"]
    if (ultralytics.__version__, onnx.__version__, onnxslim.__version__) != (
            rec["ultralytics"], rec["onnx"], rec["onnxslim"]):
        pytest.skip("not the recorded export versions")
    import torch

    if torch.__version__ != rec["torch"]:
        pytest.skip("not the recorded torch")
    pt = ev.find_weights("yolov8n.pt")
    if pt is None:
        pytest.skip("yolov8n.pt is not in this checkout")
    from ultralytics.engine import exporter

    # _prepare_ultralytics changes these for the process; put them back after.
    monkeypatch.setenv("YOLO_AUTOINSTALL", "false")
    monkeypatch.setenv("YOLO_OFFLINE", "true")
    monkeypatch.setattr(exporter, "check_requirements", exporter.check_requirements)
    ev._prepare_ultralytics()
    out = tmp_path / "yolov8n.onnx"
    ev.export_one(pt, out)
    assert ev.sha256(out) == MANIFEST["models"]["yolov8n.onnx"]["sha256"]
    meta = {p.key: p.value for p in onnx.load(str(out)).metadata_props}
    assert meta["date"] == ev.FIXED_DATE


def test_releasing_pins_the_recorded_torch():
    """The copies' bytes depend on torch: the build installs the recorded one."""
    text = (ROOT / "docs" / "RELEASING.md").read_text(encoding="utf-8")
    torch = MANIFEST["versions"]["torch"].split("+")[0]
    assert f"pip install torch=={torch} " in text
