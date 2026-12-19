"""Make the ONNX copy of the speaker-detection model that AMD and Intel cards run (#227, #296).

    python scripts/export_talknet_onnx.py                  # export, check against the manifest
    python scripts/export_talknet_onnx.py --write-manifest # export, record the hashes
    python scripts/export_talknet_onnx.py --out DIR        # put talknet.onnx somewhere else
    python scripts/export_talknet_onnx.py --force          # export again even when the copy matches

video/asd.py asks TalkNet-ASD which face on screen is speaking. On an NVIDIA
card (CUDA), an Intel card with XPU, or the processor, it runs the PyTorch
model exactly as before. On any other DirectX 12 card it runs this ONNX copy
through ONNX Runtime's DirectML provider. The copy holds the same weights
(pretrain_TalkSet.model, fetched by fetch_asd_model.py) in another file
format, and the same maths: the audio and visual frontends, the cross
attention, the joint backend and the speaking/not-speaking head, as one graph.
The MFCCs and the windowing stay asd.py's own Python.

The graph: inputs "mfcc" (n, 4t, 13) float32, "faces" (n, t, 112, 112)
float32 (greyscale pixel values 0-255) and "around" (4, 112, 112) float32, the
two frames before the first window and the two after the last; output "scores"
(n*t,), the "speaking" logit for each visual frame, window by window. n
(windows) and t (frames per window) are dynamic. "around" is there because the
network's first layer sees the whole batch as one run of frames and looks two
frames each way: with it, a batch split into smaller calls (less video memory)
scores the same as in one call. Opset 17, fp32, exported with PyTorch's TorchScript
exporter on the processor, constants folded, nothing else changed.

Not committed, like every other model file in this repo: build_installer.py
and build_msix.py run this script before freezing when the weights are
there, and the installer carries the result. A source install on an AMD or
Intel PC runs it once; until then speaker detection uses PyTorch on the
processor.

The same weights with the same torch give the same bytes: the export has no
time stamp and no random input (the example input is a fixed pattern, and it
only fixes the graph's shape, never its numbers). config/talknet-onnx.json
records the sha256 of the weights in and of talknet.onnx out. A plain run
keeps a copy that is already the recorded file, otherwise exports into a
scratch folder and stops (exit 1), changing no file, if the hash differs from
that record; the app checks the same hash before it loads the copy.

Needs torch (requirements.txt) and onnx (requirements-export.txt) for the
model check:

    pip install --no-deps --require-hashes -r requirements-export.txt

--append-path DIR adds a folder of packages at the END of sys.path, for a
Python that has torch but keeps onnx elsewhere (a second virtual
environment's site-packages). Nothing is installed while this runs.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
import tempfile
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "config" / "talknet-onnx.json"

SOURCE = "pretrain_TalkSet.model"
TARGET = "talknet.onnx"

SETTINGS = {
    "opset": 17,
    "exporter": "torchscript",
    "constant_folding": True,
    "inputs": {"mfcc": ["n", "4t", 13], "faces": ["n", "t", 112, 112], "around": [4, 112, 112]},
    "outputs": {"scores": ["n*t"]},
    "device": "cpu",
}

# The example input the exporter traces with: 2 windows of 25 frames. Its
# values never reach the file (no data-dependent branch in the model); a fixed
# pattern rather than random numbers keeps the run free of any seed.
EXAMPLE_WINDOWS = 2
EXAMPLE_FRAMES = 25

INSTALL_HINT = "pip install --no-deps --require-hashes -r requirements-export.txt"


class ExportError(RuntimeError):
    pass


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def find_weights() -> Path | None:
    """The checkpoint the app itself would load (video.asd.weights_path)."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from video import asd

    found = asd.weights_path()
    return found if found.is_file() else None


def load_manifest(path: Path = MANIFEST) -> dict:
    if not path.is_file():
        return {"models": {}}
    return json.loads(path.read_text(encoding="utf-8"))


def versions() -> dict:
    import onnx
    import torch

    return {"torch": torch.__version__, "onnx": onnx.__version__}


def _check_export_packages() -> None:
    try:
        import onnx  # noqa: F401
    except ImportError:
        raise ExportError(f"onnx not installed. Run: {INSTALL_HINT}") from None


def _attention_class():
    import torch
    import torch.nn.functional as F

    class TraceableAttention(torch.nn.Module):
        """nn.MultiheadAttention's maths for TalkNet's call (no masks, no
        dropout in eval, need_weights left at its default), op for op as
        torch.nn.functional.multi_head_attention_forward does it, holding the
        same weight tensors. Only the reshapes differ: torch's own code reads
        the sequence length and batch as Python numbers, which the exporter
        records as constants, so a graph traced on 25 frames refuses 50.
        These reshapes keep both sizes as -1 or read them from the tensor."""

        def __init__(self, mha: torch.nn.MultiheadAttention):
            super().__init__()
            if not mha._qkv_same_embed_dim or mha.bias_k is not None or mha.add_zero_attn or mha.batch_first:
                raise ExportError("TalkNet's attention is not the plain kind this export reproduces")
            self.mha = mha
            self.heads = mha.num_heads
            self.head_dim = mha.embed_dim // mha.num_heads

        def forward(self, query, key, value, attn_mask=None, key_padding_mask=None):
            if attn_mask is not None or key_padding_mask is not None:
                raise ExportError("masks are not part of TalkNet's attention")
            m, d = self.mha, self.head_dim
            e = m.embed_dim
            w, b = m.in_proj_weight, m.in_proj_bias
            q = F.linear(query, w[:e], b[:e])
            k = F.linear(key, w[e:2 * e], b[e:2 * e])
            v = F.linear(value, w[2 * e:], b[2 * e:])
            # (L, N, E) -> (N*H, L, D), as torch's q.view(L, N*H, D).transpose(0, 1)
            q = q.reshape(q.shape[0], -1, d).transpose(0, 1)
            k = k.reshape(k.shape[0], -1, d).transpose(0, 1)
            v = v.reshape(v.shape[0], -1, d).transpose(0, 1)
            q_scaled = q * math.sqrt(1.0 / float(d))
            weights = torch.softmax(torch.bmm(q_scaled, k.transpose(-2, -1)), dim=-1)
            out = torch.bmm(weights, v)                       # (N*H, L, D)
            out = out.transpose(0, 1).reshape(-1, e)          # (L*N, E)
            out = F.linear(out, m.out_proj.weight, m.out_proj.bias)
            return out.reshape(query.shape[0], -1, e), None   # (L, N, E)

    return TraceableAttention


def scoring_graph(weights: Path):
    """TalkNet and its scoring head as one torch module, on the processor,
    in eval mode: (mfcc, faces, around) -> the speaking logit of every frame.
    The same five calls, in the same order, that video/asd.py makes, with two
    changes of form: the three attention blocks' maths so the exporter can
    trace them for any length (TraceableAttention), and the first 3D
    convolution taking the two frames either side from "around" where the
    original pads with zeros. The vendored files stay unmodified."""
    import torch
    import torch.nn.functional as F

    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from video import asd

    with asd._vendor_on_path():
        from loss import lossAV
        from model.talkNetModel import talkNetModel

    TraceableAttention = _attention_class()
    model, head = talkNetModel(), lossAV()
    state = torch.load(weights, map_location="cpu", weights_only=True)
    model.load_state_dict({k[len("model."):]: v for k, v in state.items() if k.startswith("model.")})
    head.load_state_dict({k[len("lossAV."):]: v for k, v in state.items() if k.startswith("lossAV.")})
    for layer in (model.crossA2V, model.crossV2A, model.selfAV):
        layer.self_attn = TraceableAttention(layer.self_attn)

    class TalkNetScores(torch.nn.Module):
        def __init__(self):
            super().__init__()
            self.model, self.head = model, head

        def visual(self, faces, around):
            """talkNetModel.forward_visual_frontend with visualFrontend's
            first step given its neighbouring frames."""
            m = self.model
            x = torch.cat((around[:2], faces.reshape(-1, 112, 112), around[2:]), 0)
            x = (x / 255 - 0.4161) / 0.1688
            conv, norm, relu, pool = m.visualFrontend.frontend3D
            x = F.conv3d(x.reshape(1, 1, -1, 112, 112), conv.weight, None, conv.stride, (0, 3, 3))
            x = pool(relu(norm(x)))
            x = x.transpose(1, 2).reshape(-1, x.shape[1], x.shape[3], x.shape[4])
            x = m.visualFrontend.resnet(x).reshape(faces.shape[0], -1, 512).transpose(1, 2)
            return m.visualConv1D(m.visualTCN(x)).transpose(1, 2)

        def forward(self, mfcc, faces, around):
            a = self.model.forward_audio_frontend(mfcc)
            v = self.visual(faces, around)
            a, v = self.model.forward_cross_attention(a, v)
            out = self.model.forward_audio_visual_backend(a, v)
            # lossAV.forward(labels=None) without its .numpy(): the FC, then
            # the "speaking" column, flattened window by window. Its
            # squeeze(1) is left out: on (n*t, 256) it never does anything,
            # and traced with a dynamic size it becomes an If node that ONNX
            # Runtime's shape check refuses.
            return self.head.FC(out)[:, 1].reshape(-1)

    conv = model.visualFrontend.frontend3D[0]
    if conv.padding != (2, 3, 3) or conv.kernel_size[0] != 5 or conv.bias is not None:
        raise ExportError("TalkNet's first layer is not the one this export reproduces")
    return TalkNetScores().eval()


def example_inputs():
    import torch

    n, t = EXAMPLE_WINDOWS, EXAMPLE_FRAMES
    mfcc = (torch.arange(n * 4 * t * 13, dtype=torch.float32).reshape(n, 4 * t, 13) % 41) - 20
    faces = torch.arange(n * t * 112 * 112, dtype=torch.float32).reshape(n, t, 112, 112) % 256
    around = torch.arange(4 * 112 * 112, dtype=torch.float32).reshape(4, 112, 112) % 256
    return mfcc, faces, around


def export_one(weights: Path, out: Path) -> None:
    """Export the scoring graph of `weights` to `out`, then check it."""
    import onnx
    import torch

    module = scoring_graph(weights)
    with tempfile.TemporaryDirectory(prefix="talknet-onnx-") as tmp:
        raw = Path(tmp) / TARGET
        with torch.no_grad(), warnings.catch_warnings():
            # torch says the TorchScript exporter is the old one; it is the
            # design's choice (the new one changes the graph between releases).
            warnings.simplefilter("ignore", DeprecationWarning)
            torch.onnx.export(
                module, example_inputs(), str(raw),
                dynamo=False,
                opset_version=SETTINGS["opset"],
                do_constant_folding=SETTINGS["constant_folding"],
                input_names=["mfcc", "faces", "around"],
                output_names=["scores"],
                dynamic_axes={"mfcc": {0: "n", 1: "t4"}, "faces": {0: "n", 1: "t"}, "scores": {0: "nt"}},
            )
        model = onnx.load(str(raw))
        for tensor in model.graph.initializer:
            if tensor.data_type == onnx.TensorProto.FLOAT16:
                raise ExportError(f"fp16 weights in the export ({tensor.name}); it must be fp32")
        onnx.checker.check_model(model)
        out.parent.mkdir(parents=True, exist_ok=True)
        part = out.with_name(out.name + ".part")
        part.write_bytes(raw.read_bytes())
        part.replace(out)


def _matches(path: Path, want: dict | None) -> bool:
    """Whether `path` is already the recorded file (size, then sha256)."""
    if not want or not path.is_file():
        return False
    try:
        return path.stat().st_size == int(want.get("size") or -1) and sha256(path) == want.get("sha256")
    except OSError:
        return False


def run(out_dir: Path, write_manifest: bool, manifest_path: Path = MANIFEST, force: bool = False) -> int:
    """Export, then check (or with write_manifest, record) the hash. The rules
    are export_vision_onnx.run's: a copy that is already the recorded file is
    kept; a fresh export goes to a scratch folder and moves into place only
    when it matches the record, so a failed check never overwrites a good copy.
    No weights here (they are an optional download): nothing to do, exit 0."""
    want = load_manifest(manifest_path).get("models", {}).get(TARGET)
    weights = find_weights()
    if weights is None:
        print(f"    {SOURCE}: not here, skipped (optional; scripts/fetch_asd_model.py fetches it)")
        return 0
    source_hash = sha256(weights)
    if want and not write_manifest and want["source_sha256"] != source_hash:
        print(f"\n{SOURCE} is not the recorded file (sha256 {source_hash}, recorded {want['source_sha256']}); "
              "no file was changed")
        return 1
    out = out_dir / TARGET
    if not write_manifest and not force and _matches(out, want):
        print(f"    {SOURCE}: {TARGET} is already the recorded file, kept")
        return 0

    _check_export_packages()
    now = versions()
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="talknet-onnx-out-", dir=str(out_dir)) as scratch:
        part = Path(scratch) / TARGET
        print(f"    {SOURCE}: exporting to {TARGET}")
        export_one(weights, part)
        entry = {
            "source": SOURCE,
            "source_size": weights.stat().st_size,
            "source_sha256": source_hash,
            "size": part.stat().st_size,
            "sha256": sha256(part),
            "required": False,
        }
        print(f"      {entry['size']:,} bytes, sha256 {entry['sha256']}")
        if want and not write_manifest and want["sha256"] != entry["sha256"]:
            was = load_manifest(manifest_path).get("versions", {})
            differ = [f"{k} {now[k]} (recorded {was.get(k)})" for k in now if was.get(k) != now[k]]
            print(f"\n{TARGET} differs from the recorded export (sha256 {entry['sha256']}, recorded "
                  f"{want['sha256']}); no file was changed.")
            if differ:
                print("Different package versions from the ones recorded: " + ", ".join(differ) + ". "
                      "Export with the recorded versions (docs/RELEASING.md), or re-record with "
                      "--write-manifest and check the new file with scripts/gpu_parity.py before committing.")
            return 1
        part.replace(out)

    if write_manifest:
        manifest = {
            "about": "ONNX copy of the TalkNet-ASD weights and scoring head for DirectML, made by "
                     "scripts/export_talknet_onnx.py. sha256 of the source checkpoint and of the .onnx; the "
                     "export settings and package versions that produced it.",
            "settings": SETTINGS | {"precision": "fp32"},
            "versions": now,
            "models": {TARGET: entry},
        }
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        print(f"\nRecorded {TARGET} in {manifest_path.name}")
    else:
        print(f"\n{TARGET} matches {manifest_path.name}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=ROOT, help="folder for talknet.onnx (default: the repo root)")
    parser.add_argument("--write-manifest", action="store_true",
                        help="record the hashes in config/talknet-onnx.json instead of checking them")
    parser.add_argument("--force", action="store_true",
                        help="export again even when the copy is already the recorded file")
    parser.add_argument("--manifest", type=Path, default=MANIFEST, help=argparse.SUPPRESS)
    parser.add_argument("--append-path", action="append", default=[], metavar="DIR",
                        help="add DIR at the end of sys.path (onnx kept in another environment)")
    args = parser.parse_args(argv)
    for extra in args.append_path:
        sys.path.append(str(Path(extra)))
    try:
        return run(args.out.resolve(), args.write_manifest, args.manifest, args.force)
    except ExportError as e:
        print(f"\n{e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
