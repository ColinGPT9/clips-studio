"""The ONNX copy of the speaker-detection model for AMD and Intel cards (#227, #296).

scripts/export_talknet_onnx.py makes talknet.onnx at build time and checks it
against config/talknet-onnx.json. Most of these use a fake export, so they run
without torch or onnx; the last ones export for real when torch, onnx,
onnxruntime and the TalkNet weights are all here, and check the copy gives
PyTorch's scores.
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

import export_talknet_onnx as et  # noqa: E402
import onnx_copy  # noqa: E402

MANIFEST = json.loads((ROOT / "config" / "talknet-onnx.json").read_text(encoding="utf-8"))
VERSIONS = {"torch": "2.13.0", "onnx": "1.23.2"}


def test_the_manifest_records_the_copy():
    entry = MANIFEST["models"]["talknet.onnx"]
    assert set(MANIFEST["models"]) == {"talknet.onnx"}
    assert entry["source"] == "pretrain_TalkSet.model" and entry["required"] is False
    assert re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])
    assert re.fullmatch(r"[0-9a-f]{64}", entry["source_sha256"])
    # fp32 weights in both; the checkpoint also holds the training-only heads (lossA, lossV).
    assert 50e6 < entry["size"] < entry["source_size"] < 80e6


def test_the_export_settings_are_the_design_ones():
    assert et.SETTINGS["opset"] == 17 and et.SETTINGS["device"] == "cpu"
    assert et.SETTINGS["inputs"] == {"mfcc": ["n", "4t", 13], "faces": ["n", "t", 112, 112], "around": [4, 112, 112]}
    recorded = MANIFEST["settings"]
    assert recorded["opset"] == 17 and recorded["precision"] == "fp32"
    assert recorded["inputs"] == {"mfcc": ["n", "4t", 13], "faces": ["n", "t", 112, 112], "around": [4, 112, 112]}
    assert set(MANIFEST["versions"]) == {"torch", "onnx"}


def test_the_recorded_onnx_matches_requirements_export():
    lines = (ROOT / "requirements-export.txt").read_text(encoding="utf-8")
    m = re.search(r"^onnx==(\S+) ", lines, re.MULTILINE)
    assert m and m.group(1) == MANIFEST["versions"]["onnx"]


def test_the_build_exports_it_bundles_it_and_checks_it():
    build = (SCRIPTS / "build_installer.py").read_text(encoding="utf-8")
    body = build[build.index("def export_vision_onnx"):build.index("def stage_animations")]
    assert "export_talknet_onnx.py" in body  # build_msix.py calls the same function
    spec = (ROOT / "clips-studio.spec").read_text(encoding="utf-8")
    assert '"talknet.onnx"' in spec and '"talknet-onnx.json"' in spec


def test_a_frozen_engine_missing_the_copy_is_caught(tmp_path):
    import build_installer

    for name in ("yolov8n.onnx", "yolov8n-pose.onnx", "config/vision-onnx.json"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_bytes(b"x")
    assert build_installer.missing_vision_onnx(tmp_path) == []  # no TalkNet weights, nothing wanted
    (tmp_path / "pretrain_TalkSet.model").write_bytes(b"x")
    assert build_installer.missing_vision_onnx(tmp_path) == ["talknet.onnx", "config/talknet-onnx.json"]
    (tmp_path / "talknet.onnx").write_bytes(b"x")
    (tmp_path / "config" / "talknet-onnx.json").write_bytes(b"x")
    assert build_installer.missing_vision_onnx(tmp_path) == []


def test_the_copy_stays_out_of_git():
    ignore = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "/talknet.onnx" in ignore and "/talknet-onnx-out-*/" in ignore


def test_notice_names_the_converted_weights():
    notice = (ROOT / "NOTICE").read_text(encoding="utf-8")
    assert "scripts/export_talknet_onnx.py" in notice and "talknet.onnx" in notice


# ---- the run itself, with a fake export -----------------------------------------------


@pytest.fixture
def fake(tmp_path, monkeypatch):
    weights = tmp_path / "pretrain_TalkSet.model"
    weights.write_bytes(b"talknet weights")
    state = {"suffix": b"", "exports": 0}

    def export_one(src, dest):
        state["exports"] += 1
        dest.write_bytes(b"onnx:" + src.read_bytes() + state["suffix"])

    monkeypatch.setattr(onnx_copy, "check_export_packages", lambda: None)
    monkeypatch.setattr(onnx_copy, "versions", lambda: dict(VERSIONS))
    monkeypatch.setattr(et, "export_one", export_one)
    monkeypatch.setattr(et, "find_weights", lambda: weights if weights.exists() else None)
    return {"weights": weights, "out": tmp_path / "out", "manifest": tmp_path / "talknet-onnx.json",
            "state": state}


def test_record_then_check_passes(fake):
    assert et.run(fake["out"], True, fake["manifest"]) == 0
    written = json.loads(fake["manifest"].read_text(encoding="utf-8"))
    entry = written["models"]["talknet.onnx"]
    expect = b"onnx:talknet weights"
    assert entry["sha256"] == hashlib.sha256(expect).hexdigest() and entry["size"] == len(expect)
    assert entry["source_sha256"] == hashlib.sha256(b"talknet weights").hexdigest()
    assert written["versions"] == VERSIONS and written["settings"]["precision"] == "fp32"
    assert et.run(fake["out"], False, fake["manifest"]) == 0
    assert fake["state"]["exports"] == 1  # the matching copy was kept, not exported again
    assert et.run(fake["out"], False, fake["manifest"], force=True) == 0
    assert fake["state"]["exports"] == 2


def test_a_different_export_changes_no_file(fake, capsys):
    et.run(fake["out"], True, fake["manifest"])
    copy = fake["out"] / "talknet.onnx"
    good = copy.read_bytes()
    fake["state"]["suffix"] = b"!"
    assert et.run(fake["out"], False, fake["manifest"], force=True) == 1
    assert copy.read_bytes() == good
    assert "differs from the recorded export" in capsys.readouterr().out
    assert not list(fake["out"].glob("talknet-onnx-out-*"))


def test_different_weights_stop_the_check(fake, capsys):
    et.run(fake["out"], True, fake["manifest"])
    fake["weights"].write_bytes(b"other weights")
    assert et.run(fake["out"], False, fake["manifest"]) == 1
    assert "pretrain_TalkSet.model is not the recorded file" in capsys.readouterr().out


def test_no_weights_is_not_an_error(fake, capsys):
    fake["weights"].unlink()
    assert et.run(fake["out"], False, fake["manifest"]) == 0
    assert "not here, skipped" in capsys.readouterr().out
    assert not (fake["out"] / "talknet.onnx").exists()


# ---- for real -------------------------------------------------------------------------


def _real_or_skip():
    pytest.importorskip("numpy", reason="CI's light install has no numpy")
    pytest.importorskip("torch", reason="CI's light install has no torch")
    pytest.importorskip("onnx", reason="onnx comes from requirements-export.txt")
    pytest.importorskip("onnxruntime", reason="no ONNX Runtime here")
    weights = et.find_weights()
    if weights is None:
        pytest.skip("the TalkNet weights are not here (scripts/fetch_asd_model.py)")
    return weights


@pytest.fixture(scope="module")
def exported(tmp_path_factory):
    weights = _real_or_skip()
    out = tmp_path_factory.mktemp("talknet") / "talknet.onnx"
    et.export_one(weights, out)
    return weights, out


def test_the_real_export_is_the_recorded_file(exported):
    import torch

    weights, out = exported
    entry = MANIFEST["models"]["talknet.onnx"]
    if onnx_copy.sha256(weights) != entry["source_sha256"]:
        pytest.skip("not the recorded weights")
    if torch.__version__ != MANIFEST["versions"]["torch"]:
        pytest.skip(f"torch {torch.__version__}, the record was made with {MANIFEST['versions']['torch']}")
    assert onnx_copy.sha256(out) == entry["sha256"] and out.stat().st_size == entry["size"]


def test_the_copy_gives_pytorchs_scores_for_every_window_shape(exported):
    """ONNX Runtime on the processor against PyTorch on the processor, for
    the window lengths asd.py uses (1, 2, 4, 6 s and an odd tail), several
    windows at once, in one call and split into smaller ones: the exact maths, so the gap is only fp32 rounding."""
    import numpy as np
    import onnxruntime as ort

    from video import asd

    weights, out = exported
    app = asd._torch_model("cpu")  # the app's own PyTorch path, torch's own attention
    session = ort.InferenceSession(str(out), providers=["CPUExecutionProvider"])
    rng = np.random.default_rng(7)
    for n, t in ((3, 25), (2, 50), (1, 100), (2, 150), (1, 37)):
        mfcc = rng.normal(0, 8, (n, 4 * t, 13)).astype(np.float32)
        faces = rng.integers(0, 256, (n, t, 112, 112)).astype(np.float32)
        want = app.scores(mfcc, faces)
        for frames in (1500, t, 2 * t):  # whole, window by window, two by two
            copy = asd._DirectML(session, "ONNX Runtime CPU")
            copy.call_frames = frames
            got = copy.scores(mfcc, faces)
            assert got.shape == (n * t,)
            assert copy.calls == -(-n // max(1, frames // t))
            # The network looks across the windows of a batch: a split that
            # lost that would be off by far more than this.
            assert np.max(np.abs(got - want)) < 1e-3, (n, t, frames)
