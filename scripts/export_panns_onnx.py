"""Make the ONNX copy of the game-sound model that AMD and Intel cards run (#227, #296).

    python scripts/export_panns_onnx.py                  # export, check against the manifest
    python scripts/export_panns_onnx.py --write-manifest # export, record the hashes
    python scripts/export_panns_onnx.py --out DIR        # put panns.onnx somewhere else
    python scripts/export_panns_onnx.py --force          # export again even when the copy matches

analysis/panns.py hears gunfire, a goal or a crowd in a video's sound. On an
NVIDIA card (CUDA), an Intel card with XPU, or the processor, it runs the
PyTorch network exactly as before. On any other DirectX 12 card it runs this
ONNX copy through ONNX Runtime's DirectML provider: the same weights
(panns_mobilenetv1.pth, fetched by fetch_panns.py) in another file format.

The graph: input "logmel" (n, 1, time, 64) float32, output "probs" (n, 527),
from the network's first batch norm (bn0) to its sigmoid. n (windows) and time
are dynamic. The step before it, sound to log-mel, stays in PyTorch on the
processor: it goes through complex numbers, which the exporter cannot write,
and it is the cheap part. Opset 17, fp32, exported with PyTorch's TorchScript
exporter on the processor, constants folded, nothing else changed.

Not committed, like every other model file in this repo: build_installer.py
and build_msix.py run this script before freezing when the weights are there,
and the installer carries the result. A source install on an AMD or Intel PC
runs it once; until then game sounds use PyTorch on the processor.

The same weights with the same torch give the same bytes (no time stamp, no
random input). config/panns-onnx.json records the sha256 of the weights in and
of panns.onnx out; the check against it, --append-path and the packages needed
are the same as export_talknet_onnx.py's (scripts/onnx_copy.py).
"""

from __future__ import annotations

import sys
import tempfile
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import onnx_copy  # noqa: E402

MANIFEST = ROOT / "config" / "panns-onnx.json"
SOURCE = "panns_mobilenetv1.pth"
TARGET = "panns.onnx"

SETTINGS = {
    "opset": 17,
    "exporter": "torchscript",
    "constant_folding": True,
    "inputs": {"logmel": ["n", 1, "time", 64]},
    "outputs": {"probs": ["n", 527]},
    "device": "cpu",
}


def _panns():
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from analysis import panns

    return panns


def find_weights() -> Path | None:
    """The checkpoint the app itself would load (analysis.panns.weights_path)."""
    found = _panns().weights_path()
    return found if found.is_file() else None


def export_one(weights: Path, out: Path) -> None:
    """Export the network of `weights` from bn0 on to `out`, then check it."""
    import torch

    panns = _panns()
    network = panns._torch_model("cpu", weights)

    class FromLogMel(torch.nn.Module):
        """The app's own layers and maths, without its sound-to-log-mel half."""

        def __init__(self):
            super().__init__()
            self.network = network

        def forward(self, logmel):
            return self.network.classify(logmel)

    # Two 2 s windows of a fixed pattern: it only fixes the graph's shape,
    # never its numbers.
    frames = 2 * panns.SAMPLE_RATE // panns.HOP + 1
    example = -(torch.arange(2 * frames * panns.MEL_BINS, dtype=torch.float32) % 97)
    example = example.reshape(2, 1, frames, panns.MEL_BINS)
    with tempfile.TemporaryDirectory(prefix="panns-onnx-") as tmp:
        raw = Path(tmp) / TARGET
        with torch.no_grad(), warnings.catch_warnings():
            # The TorchScript exporter is the design's choice (see
            # export_talknet_onnx.py); torch says it is the old one.
            warnings.simplefilter("ignore", DeprecationWarning)
            torch.onnx.export(
                FromLogMel().eval(), (example,), str(raw),
                dynamo=False,
                opset_version=SETTINGS["opset"],
                do_constant_folding=SETTINGS["constant_folding"],
                input_names=["logmel"],
                output_names=["probs"],
                dynamic_axes={"logmel": {0: "n", 2: "time"}, "probs": {0: "n"}},
            )
        onnx_copy.check_and_move(raw, out)


def run(out_dir: Path, write_manifest: bool, manifest_path: Path = MANIFEST, force: bool = False) -> int:
    """Export, then check (or with write_manifest, record) the hash: onnx_copy.run."""
    return onnx_copy.run(
        onnx_copy.Copy(
            source=SOURCE, target=TARGET, settings=SETTINGS, scratch="panns-onnx-out-",
            fetch="scripts/fetch_panns.py",
            about="ONNX copy of the PANNs MobileNetV1 weights (from bn0 on) for DirectML, made by "
                  "scripts/export_panns_onnx.py. sha256 of the source checkpoint and of the .onnx; the "
                  "export settings and package versions that produced it."),
        find_weights(), export_one, out_dir, write_manifest, manifest_path, force)


def main(argv: list[str] | None = None) -> int:
    return onnx_copy.main(__doc__.splitlines()[0], TARGET, MANIFEST, ROOT, run, argv)


if __name__ == "__main__":
    sys.exit(main())
