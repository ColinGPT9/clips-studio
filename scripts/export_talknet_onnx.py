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

import math
import sys
import tempfile
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(ROOT / "scripts"))

import onnx_copy  # noqa: E402
from onnx_copy import ExportError  # noqa: E402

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


def find_weights() -> Path | None:
    """The checkpoint the app itself would load (video.asd.weights_path)."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from video import asd

    found = asd.weights_path()
    return found if found.is_file() else None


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
        onnx_copy.check_and_move(raw, out)


def run(out_dir: Path, write_manifest: bool, manifest_path: Path = MANIFEST, force: bool = False) -> int:
    """Export, then check (or with write_manifest, record) the hash: onnx_copy.run."""
    return onnx_copy.run(
        onnx_copy.Copy(
            source=SOURCE, target=TARGET, settings=SETTINGS, scratch="talknet-onnx-out-",
            fetch="scripts/fetch_asd_model.py",
            about="ONNX copy of the TalkNet-ASD weights and scoring head for DirectML, made by "
                  "scripts/export_talknet_onnx.py. sha256 of the source checkpoint and of the .onnx; the "
                  "export settings and package versions that produced it."),
        find_weights(), export_one, out_dir, write_manifest, manifest_path, force)


def main(argv: list[str] | None = None) -> int:
    return onnx_copy.main(__doc__.splitlines()[0], TARGET, MANIFEST, ROOT, run, argv)


if __name__ == "__main__":
    sys.exit(main())
