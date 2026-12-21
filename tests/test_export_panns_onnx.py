"""The ONNX copy of the game-sound model for AMD and Intel cards (#227, #296).

scripts/export_panns_onnx.py makes panns.onnx at build time and checks it
against config/panns-onnx.json. The record-and-check half (scripts/onnx_copy.py)
is tested through the TalkNet script in tests/test_export_talknet_onnx.py; here
are the parts of this model's own, and a real export when torch, onnx,
onnxruntime and the weights are all here.
"""

import json
import re
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import export_panns_onnx as ep  # noqa: E402
import onnx_copy  # noqa: E402

MANIFEST = json.loads((ROOT / "config" / "panns-onnx.json").read_text(encoding="utf-8"))


def test_the_manifest_records_the_copy():
    entry = MANIFEST["models"]["panns.onnx"]
    assert set(MANIFEST["models"]) == {"panns.onnx"}
    assert entry["source"] == "panns_mobilenetv1.pth" and entry["required"] is False
    assert re.fullmatch(r"[0-9a-f]{64}", entry["sha256"])
    assert re.fullmatch(r"[0-9a-f]{64}", entry["source_sha256"])
    # fp32 weights in both; the checkpoint also holds the STFT and the mel filterbank.
    assert 15e6 < entry["size"] < entry["source_size"] < 30e6
    assert MANIFEST["settings"] == ep.SETTINGS | {"precision": "fp32"}
    assert ep.SETTINGS["opset"] == 17 and ep.SETTINGS["inputs"] == {"logmel": ["n", 1, "time", 64]}


def test_the_recorded_onnx_matches_requirements_export():
    lines = (ROOT / "requirements-export.txt").read_text(encoding="utf-8")
    m = re.search(r"^onnx==(\S+) ", lines, re.MULTILINE)
    assert m and m.group(1) == MANIFEST["versions"]["onnx"]


def test_the_build_exports_it_bundles_it_and_checks_it():
    build = (SCRIPTS / "build_installer.py").read_text(encoding="utf-8")
    body = build[build.index("def export_vision_onnx"):build.index("def stage_animations")]
    assert "export_panns_onnx.py" in body  # build_msix.py calls the same function
    spec = (ROOT / "clips-studio.spec").read_text(encoding="utf-8")
    assert '"panns.onnx"' in spec and '"panns-onnx.json"' in spec


def test_a_frozen_engine_missing_the_copy_is_caught(tmp_path):
    import build_installer

    for name in ("yolov8n.onnx", "yolov8n-pose.onnx", "config/vision-onnx.json", "panns_mobilenetv1.pth"):
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_bytes(b"x")
    assert build_installer.missing_vision_onnx(tmp_path) == ["panns.onnx", "config/panns-onnx.json"]
    (tmp_path / "panns.onnx").write_bytes(b"x")
    (tmp_path / "config" / "panns-onnx.json").write_bytes(b"x")
    assert build_installer.missing_vision_onnx(tmp_path) == []


def test_the_copy_stays_out_of_git_and_notice_names_it():
    ignore = (ROOT / ".gitignore").read_text(encoding="utf-8").splitlines()
    assert "/panns.onnx" in ignore and "/panns-onnx-out-*/" in ignore
    notice = (ROOT / "NOTICE").read_text(encoding="utf-8")
    assert "scripts/export_panns_onnx.py" in notice and "panns.onnx" in notice


def test_no_weights_is_not_an_error(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ep, "find_weights", lambda: None)
    assert ep.main(["--out", str(tmp_path)]) == 0
    assert "fetch_panns.py" in capsys.readouterr().out
    assert list(tmp_path.iterdir()) == []


def test_other_weights_stop_the_check(tmp_path, monkeypatch, capsys):
    other = tmp_path / "panns_mobilenetv1.pth"
    other.write_bytes(b"other weights")
    monkeypatch.setattr(ep, "find_weights", lambda: other)
    assert ep.main(["--out", str(tmp_path / "out")]) == 1
    assert "panns_mobilenetv1.pth is not the recorded file" in capsys.readouterr().out


# ---- for real -------------------------------------------------------------------------


@pytest.fixture(scope="module")
def exported(tmp_path_factory):
    for name in ("numpy", "torch", "onnx", "onnxruntime"):
        pytest.importorskip(name, reason=f"{name} is not here")
    weights = ep.find_weights()
    if weights is None:
        pytest.skip("the PANNs weights are not here (scripts/fetch_panns.py)")
    out = tmp_path_factory.mktemp("panns") / "panns.onnx"
    ep.export_one(weights, out)
    return weights, out


def test_the_real_export_is_the_recorded_file(exported):
    import torch

    weights, out = exported
    entry = MANIFEST["models"]["panns.onnx"]
    if onnx_copy.sha256(weights) != entry["source_sha256"]:
        pytest.skip("not the recorded weights")
    if torch.__version__ != MANIFEST["versions"]["torch"]:
        pytest.skip(f"torch {torch.__version__}, the record was made with {MANIFEST['versions']['torch']}")
    assert onnx_copy.sha256(out) == entry["sha256"] and out.stat().st_size == entry["size"]


def test_the_copy_gives_pytorchs_probabilities(exported):
    """ONNX Runtime on the processor against the whole PyTorch network on the
    processor, for full and partial batches and another window length: silence,
    noise and a tone."""
    import numpy as np
    import onnxruntime as ort

    from analysis import panns

    _weights, out = exported
    model = panns._torch_model("cpu")
    app = panns._Torch(model, "cpu")
    copy = panns._DirectML(ort.InferenceSession(str(out), providers=["CPUExecutionProvider"]), model, "ORT CPU")
    rng = np.random.default_rng(7)
    for n, seconds in ((32, 2), (27, 2), (1, 2), (3, 5)):
        samples = seconds * panns.SAMPLE_RATE
        wave = rng.normal(0, 0.1, (n, samples)).astype(np.float32)
        wave[0] = 0
        wave[-1] += np.sin(np.arange(samples, dtype=np.float32) * 0.1) * 0.5
        want, got = app.probs(wave), copy.probs(wave)
        assert got.shape == (n, panns.CLASSES) and got.dtype == np.float32
        assert np.max(np.abs(got - want)) < 1e-4, (n, seconds)
