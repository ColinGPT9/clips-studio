"""Run a stage two ways and compare the results against pass marks (#227, #296).

    python scripts/gpu_parity.py                       # every stage, CPU vs DirectML
    python scripts/gpu_parity.py --stage voice-segmentation --audio clip.mp4
    python scripts/gpu_parity.py --device 0 --json out.json
    python scripts/gpu_parity.py --stage yolo-pose --video a.mp4 --video b.mp4
    python scripts/gpu_parity.py --stage tracker-crop --video gym.mp4 --gaming stream.mp4

The plan (PLAN.md in the research notes, phases 1-3) moves
the CUDA-only stages to ONNX models that run on DirectML on AMD and Intel
cards. Before a stage ships, it is run on the developer's RTX 3060 both ways,
its reference (CUDA, or ONNX Runtime on the CPU) and DirectML, and the two
answers are held to the pass marks below. This file is the harness: the
comparisons and their marks, and a small registry of stages. Phase 0 has the
stages that already exist as ONNX models: a smoke model, and the two voice
models behind the second speaker's caption colour. Later phases add theirs
with @stage. Phase 2 adds the YOLO stages (yolo-detect, yolo-pose,
yolo-sports, tracker-crop): the reference there is the .pt on CUDA with TF32
off, that is the exact fp32 maths, with the same .onnx on ONNX Runtime's CPU
as a second reference, to tell "the export changed it" from "DirectML changed
it". The app's CUDA path leaves TF32 on (torch's default for convolutions on
an RTX 30 card or newer), which rounds each convolution to about 1e-3; on the
first measurements the CPU .pt, today's path for every PC without a usable
GPU, missed that CUDA answer by exactly as much as DirectML did, while CUDA
with TF32 off matched DirectML to 0.005 px. So the marks are held against the
exact maths, and DirectML against CUDA as the app runs it is shown for
information (INFO lines), with the speed figures.

The clips the vision stages are meant to be run on (phase 2 plan, section 5):
the gym tracking footage, a gaming stream with a facecam (each gaming split
layout), a two-person talk clip, a soccer clip and a basketball clip. Give
them with --video (people, pose, tracking), --gaming (facecam finding) and
--sports (soccer and basketball detection).

Needs the onnxruntime-directml package for the DirectML side; with the plain
onnxruntime it says so and exits 2. Exits 1 when a stage misses a mark.
"""

from __future__ import annotations

import argparse
import difflib
import json
import statistics
import sys
import time
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# ---- pass marks (PLAN.md, approach-directml.md section 6) ---------------------------

MARKS = {
    "array_max_abs": 1e-3,        # raw model outputs, float32
    "log_prob_max_abs": 0.05,     # log-softmax outputs; the decision taken from them is the real mark
    "cosine_min": 0.999,          # voice vectors and other embeddings
    "decision_agree_min": 0.995,  # per-frame decisions (speaking, who)
    "box_iou_min": 0.95,          # a box matches when IoU >= this
    "box_matched_min": 0.99,      # share of reference boxes matched
    "conf_max_abs": 0.01,         # box confidence
    "keypoint_px": 2.0,
    "crop_centre_px": 4.0,
    "prob_max_abs": 0.005,        # PANNs probabilities
    "words_ratio_min": 0.98,      # Whisper: difflib word-sequence ratio
    "word_time_median_s": 0.050,
    "word_time_p95_s": 0.200,
    "segments_rel": 0.02,
    "score_corr_min": 0.99,       # TalkNet per-frame scores
}


@dataclass
class Check:
    name: str
    value: float
    mark: float
    passed: bool
    note: str = ""


@dataclass
class Report:
    stage: str
    reference: str
    candidate: str
    checks: list[Check] = field(default_factory=list)
    seconds: dict = field(default_factory=dict)
    info: bool = False  # shown for context (a reference's own noise), never a pass or a fail

    @property
    def passed(self) -> bool:
        return self.info or (bool(self.checks) and all(c.passed for c in self.checks))

    def lines(self) -> list[str]:
        verdict = "INFO" if self.info else ("PASS" if self.passed else "FAIL")
        head = f"{verdict}  {self.stage}: {self.candidate} vs {self.reference}"
        ref, cand = self.seconds.get("reference"), self.seconds.get("candidate")
        if ref and cand:
            head += f"  ({cand:.3f}s vs {ref:.3f}s, x{cand / ref:.2f})"
        out = [head]
        for c in self.checks:
            out.append(f"   {'ok ' if c.passed else 'BAD'} {c.name}: {c.value:.6g} (mark {c.mark:g})"
                       + (f"  {c.note}" if c.note else ""))
        return out


def _check(name: str, value: float, mark: float, at_least: bool, note: str = "") -> Check:
    return Check(name, float(value), float(mark), value >= mark if at_least else value <= mark, note)


# ---- comparisons -------------------------------------------------------------------


def compare_arrays(ref, cand, mark: float = MARKS["array_max_abs"], name: str = "max abs diff") -> list[Check]:
    import numpy as np

    ref, cand = np.asarray(ref, dtype=np.float64), np.asarray(cand, dtype=np.float64)
    if ref.shape != cand.shape:
        return [Check("shape", 0, 0, False, f"{ref.shape} vs {cand.shape}")]
    diff = float(np.max(np.abs(ref - cand))) if ref.size else 0.0
    return [_check(name, diff, mark, at_least=False)]


def compare_vectors(ref, cand, mark: float = MARKS["cosine_min"]) -> list[Check]:
    """Row by row cosine similarity; the worst row must reach the mark."""
    import numpy as np

    ref, cand = np.atleast_2d(np.asarray(ref, np.float64)), np.atleast_2d(np.asarray(cand, np.float64))
    if ref.shape != cand.shape:
        return [Check("shape", 0, 0, False, f"{ref.shape} vs {cand.shape}")]
    if not ref.size:
        return [Check("rows", 0, 1, False, "nothing to compare")]
    norms = np.linalg.norm(ref, axis=1) * np.linalg.norm(cand, axis=1)
    both_zero = norms == 0
    cos = np.where(both_zero, 1.0, (ref * cand).sum(1) / np.where(both_zero, 1.0, norms))
    return [_check("min cosine", float(cos.min()), mark, at_least=True, note=f"{len(cos)} rows")]


def compare_decisions(ref, cand, mark: float = MARKS["decision_agree_min"]) -> list[Check]:
    """Share of positions where two label arrays agree exactly."""
    import numpy as np

    ref, cand = np.asarray(ref), np.asarray(cand)
    if ref.shape != cand.shape:
        return [Check("shape", 0, 0, False, f"{ref.shape} vs {cand.shape}")]
    rows = ref.reshape(ref.shape[0], -1) if ref.ndim > 1 else ref.reshape(-1, 1)
    other = cand.reshape(rows.shape)
    agree = float(np.mean(np.all(rows == other, axis=1))) if rows.size else 1.0
    return [_check("decisions agree", agree, mark, at_least=True, note=f"{rows.shape[0]} frames")]


def iou(a, b) -> float:
    """Boxes as (x1, y1, x2, y2)."""
    w = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    h = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = w * h
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


def compare_boxes(ref: list, cand: list) -> list[Check]:
    """ref/cand: per frame, a list of (x1, y1, x2, y2, conf, cls). Greedy
    match by IoU within the same class; marks from PLAN phase 2."""
    total = matched = 0
    worst_conf = 0.0
    for r_frame, c_frame in zip(ref, cand):
        free = list(c_frame)
        for r in r_frame:
            total += 1
            best, best_iou = None, 0.0
            for c in free:
                if int(c[5]) == int(r[5]):
                    v = iou(r, c)
                    if v > best_iou:
                        best, best_iou = c, v
            if best is not None and best_iou >= MARKS["box_iou_min"]:
                matched += 1
                free.remove(best)
                worst_conf = max(worst_conf, abs(float(r[4]) - float(best[4])))
    share = matched / total if total else 1.0
    checks = [_check("boxes matched", share, MARKS["box_matched_min"], at_least=True, note=f"{total} boxes"),
              _check("confidence diff", worst_conf, MARKS["conf_max_abs"], at_least=False)]
    if len(ref) != len(cand):
        checks.append(Check("frames", len(cand), len(ref), False, "frame counts differ"))
    return checks


def compare_words(ref: list[dict], cand: list[dict], ref_segments: int | None = None,
                  cand_segments: int | None = None) -> list[Check]:
    """Whisper words [{"word", "start", "end"}]: sequence ratio, then the
    timing of the words both have."""
    a = [w["word"].strip().lower() for w in ref]
    b = [w["word"].strip().lower() for w in cand]
    sm = difflib.SequenceMatcher(a=a, b=b, autojunk=False)
    checks = [_check("word match", sm.ratio(), MARKS["words_ratio_min"], at_least=True, note=f"{len(a)} words")]
    gaps = []
    for block in sm.get_matching_blocks():
        for k in range(block.size):
            r, c = ref[block.a + k], cand[block.b + k]
            gaps += [abs(r["start"] - c["start"]), abs(r["end"] - c["end"])]
    if gaps:
        gaps.sort()
        p95 = gaps[min(len(gaps) - 1, int(round(0.95 * (len(gaps) - 1))))]
        checks += [_check("word time median s", statistics.median(gaps), MARKS["word_time_median_s"], False),
                   _check("word time p95 s", p95, MARKS["word_time_p95_s"], False)]
    if ref_segments and cand_segments is not None:
        rel = abs(cand_segments - ref_segments) / ref_segments
        checks.append(_check("segment count diff", rel, MARKS["segments_rel"], False))
    return checks


def compare_probabilities(ref, cand, top: int = 5) -> list[Check]:
    """PANNs-style (windows, classes) probabilities: max diff and the same
    top-k classes per window."""
    import numpy as np

    ref, cand = np.atleast_2d(np.asarray(ref, np.float64)), np.atleast_2d(np.asarray(cand, np.float64))
    if ref.shape != cand.shape:
        return [Check("shape", 0, 0, False, f"{ref.shape} vs {cand.shape}")]
    same = np.mean([set(np.argsort(-r)[:top]) == set(np.argsort(-c)[:top]) for r, c in zip(ref, cand)])
    return [*compare_arrays(ref, cand, MARKS["prob_max_abs"], "max prob diff"),
            _check(f"same top-{top}", float(same), 1.0, at_least=True)]


def compare_scores(ref, cand) -> list[Check]:
    """TalkNet-style per-frame scores: correlation."""
    import numpy as np

    ref, cand = np.ravel(np.asarray(ref, np.float64)), np.ravel(np.asarray(cand, np.float64))
    if ref.shape != cand.shape or ref.size < 2:
        return [Check("shape", 0, 0, False, f"{ref.shape} vs {cand.shape}")]
    corr = 1.0 if np.allclose(ref, cand) else float(np.corrcoef(ref, cand)[0, 1])
    return [_check("score correlation", corr, MARKS["score_corr_min"], at_least=True)]


# ---- running a stage both ways ---------------------------------------------------------

STAGES: dict[str, callable] = {}


def stage(name: str):
    def register(fn):
        STAGES[name] = fn
        return fn
    return register


def cpu_session(model):
    import onnxruntime as ort

    return ort.InferenceSession(model if isinstance(model, (bytes, bytearray)) else str(model),
                               providers=["CPUExecutionProvider"])


def timed(fn):
    start = time.perf_counter()
    out = fn()
    return out, time.perf_counter() - start


def _both(session_for, run) -> tuple:
    """Run `run(session)` on the CPU session and the DirectML session, after
    one warm-up each (DirectML compiles a shape the first time it sees it)."""
    ref_s, cand_s = session_for("cpu"), session_for("dml")
    run(ref_s)
    run(cand_s)
    ref, t_ref = timed(lambda: run(ref_s))
    cand, t_cand = timed(lambda: run(cand_s))
    return ref, cand, {"reference": t_ref, "candidate": t_cand}


@stage("smoke")
def _smoke(device: int, opts) -> Report:
    import numpy as np
    from onnxruntime.datasets import get_example

    from core import dml

    model = get_example("mul_1.onnx")
    x = np.arange(1, 7, dtype=np.float32).reshape(3, 2)
    ref, cand, secs = _both(lambda k: cpu_session(model) if k == "cpu" else dml.session(model, device),
                            lambda s: s.run(None, {s.get_inputs()[0].name: x})[0])
    return Report("smoke", "ORT CPU", f"DirectML #{device}", compare_arrays(ref, cand, 0.0), secs)


def _voice_audio(audio: Path | None, seconds: float = 30.0):
    from analysis import voice_turns as vt

    if audio is None:
        raise SystemExit("--audio is needed for the voice stages (any video or audio file with speech)")
    wave = vt._pcm(Path(audio), 0.0, seconds)
    if len(wave) < vt.CHUNK:
        raise SystemExit(f"{audio}: needs at least {vt.CHUNK / vt.SAMPLE_RATE:.0f} s of sound")
    return wave


@stage("voice-segmentation")
def _segmentation(device: int, opts) -> Report:
    """pyannote segmentation (who talks when), every 10 s chunk."""
    import numpy as np

    from analysis import voice_turns as vt
    from core import dml

    wave = _voice_audio(opts.audio)
    model = vt.weights_path(vt.SEGMENTER).read_bytes()
    pieces = [wave[f:f + vt.CHUNK] for f in vt.chunk_starts(wave.size)]
    pieces = [np.pad(p, (0, vt.CHUNK - p.size)) for p in pieces]

    def run(s):
        name = s.get_inputs()[0].name
        return np.stack([s.run(None, {name: p[None, None, :].astype(np.float32)})[0][0] for p in pieces])

    ref, cand, secs = _both(lambda k: cpu_session(model) if k == "cpu" else dml.session(model, device), run)
    powerset = np.asarray(vt._POWERSET)
    checks = compare_arrays(ref, cand, MARKS["log_prob_max_abs"], "max log-prob diff")
    checks += compare_decisions(powerset[ref.argmax(-1)].reshape(-1, 3), powerset[cand.argmax(-1)].reshape(-1, 3))
    return Report("voice-segmentation", "ORT CPU", f"DirectML #{device}", checks, secs)


@stage("voice-embedding")
def _embedding(device: int, opts) -> Report:
    """WeSpeaker voice vectors for 3 s windows."""
    import numpy as np

    from analysis import voice_turns as vt
    from core import dml

    wave = _voice_audio(opts.audio)
    model = vt.weights_path(vt.SPEAKER).read_bytes()
    step = 3 * vt.SAMPLE_RATE
    feats = [vt.fbank(wave[i:i + step])[None, :, :] for i in range(0, wave.size - step + 1, step)]

    def run(s):
        name = s.get_inputs()[0].name
        return np.stack([s.run(None, {name: f})[0][0] for f in feats])

    ref, cand, secs = _both(lambda k: cpu_session(model) if k == "cpu" else dml.session(model, device), run)
    return Report("voice-embedding", "ORT CPU", f"DirectML #{device}", compare_vectors(ref, cand), secs)


# ---- phase 2: the YOLO models ----------------------------------------------------------
#
# Every vision model is YOLOv8n through ultralytics; on DirectML it is the ONNX
# copy (core/yolo.py), with ultralytics' own letterbox, NMS and keypoints on
# the CPU. Each model is checked at the input sizes the app really uses.

# Confidence cuts the app takes decisions at (tracker 0.4, reactions 0.4,
# people 0.35/0.5, the ball 0.10). A box within this of one is counted apart:
# it is how a tiny difference could change a decision.
CUTS = (0.10, 0.35, 0.4, 0.5)
NEAR_CUT = 0.01
FRAMES_PER_VIDEO = 24


def _frames(videos: list[Path], n: int = FRAMES_PER_VIDEO) -> list:
    """n frames spread evenly through each video (BGR, as the app reads them)."""
    import cv2

    from video.capture import video_capture

    out = []
    for video in videos:
        with video_capture(video) as cap:
            total = int(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0)
            for i in range(n):
                if total:
                    cap.set(cv2.CAP_PROP_POS_FRAMES, int((i + 0.5) * total / n))
                ok, frame = cap.read()
                if ok:
                    out.append(frame)
    if not out:
        raise SystemExit("no frames could be read from the videos given")
    return out


class _TF32:
    """Turn CUDA's TF32 rounding off (False) or on (True) for a block, then
    put torch's settings back. Nothing happens without CUDA."""

    def __init__(self, on: bool):
        self.on, self.old = bool(on), None

    def __enter__(self):
        torch = sys.modules.get("torch")
        if torch is not None and torch.cuda.is_available():
            b = torch.backends
            self.old = (b.cudnn.allow_tf32, b.cuda.matmul.allow_tf32)
            b.cudnn.allow_tf32 = b.cuda.matmul.allow_tf32 = self.on
        return self

    def __exit__(self, *exc):
        if self.old is not None:
            torch = sys.modules["torch"]
            torch.backends.cudnn.allow_tf32, torch.backends.cuda.matmul.allow_tf32 = self.old
        return False


def _three(name: str, device: int):
    """(reference .pt, its torch device, ORT-CPU .onnx, DirectML .onnx)."""
    from ultralytics import YOLO

    from core import yolo
    from core.binaries import onnx_weights, yolo_weights
    from core.gpu import torch_device

    ref = YOLO(yolo_weights(name))
    ref_device = torch_device()
    if ref_device != "cpu":
        ref.to(ref_device)
    cand = yolo.open_directml(name, device)
    second = yolo.open_directml(name, device)
    # The same file and the same ultralytics code, on ONNX Runtime's CPU.
    backend = second.predictor.model.backend
    backend._dml_sessions, backend.session = None, cpu_session(onnx_weights(name))
    return ref, ref_device, second, cand


def _run_yolo(model, device: str, frames: list, **kw) -> tuple[list, list, float]:
    """Per frame: boxes [(x1, y1, x2, y2, conf, cls)] and keypoints
    [(n, 17, 3)] or None; plus the seconds per frame, after one warm-up per
    frame size (DirectML compiles each new input shape once, as the app does
    once per video)."""
    for frame in {f.shape: f for f in frames}.values():
        model.predict(frame, device=device, verbose=False, **kw)
    boxes, points = [], []
    start = time.perf_counter()
    for frame in frames:
        r = model.predict(frame, device=device, verbose=False, **kw)[0]
        b = r.boxes
        boxes.append([(*map(float, xyxy), float(c), int(k))
                      for xyxy, c, k in zip(b.xyxy.cpu().numpy(), b.conf.cpu().numpy(), b.cls.cpu().numpy())])
        kp = getattr(r, "keypoints", None)
        points.append(kp.data.cpu().numpy() if kp is not None and kp.data is not None else None)
    return boxes, points, (time.perf_counter() - start) / len(frames)


def near_cut_flips(ref: list, cand: list) -> tuple[int, int]:
    """(boxes within NEAR_CUT of a decision cut, of those the ones on
    different sides of it), boxes paired by IoU as compare_boxes pairs them."""
    near = flips = 0
    for r_frame, c_frame in zip(ref, cand):
        for r in r_frame:
            cut = next((c for c in CUTS if abs(r[4] - c) <= NEAR_CUT), None)
            if cut is None:
                continue
            near += 1
            same = [c for c in c_frame if int(c[5]) == int(r[5])]
            best = max(same, key=lambda c: iou(r, c), default=None)
            if best is None or (best[4] >= cut) != (r[4] >= cut):
                flips += 1
    return near, flips


def compare_keypoints(ref_boxes, ref_points, cand_boxes, cand_points) -> list[Check]:
    """Keypoints both sides see with confidence over 0.5 (the ones the app
    uses), on boxes matched by IoU: the worst distance in pixels."""
    import numpy as np

    worst, n = 0.0, 0
    for rb, rp, cb, cp in zip(ref_boxes, ref_points, cand_boxes, cand_points):
        if rp is None or cp is None:
            continue
        for i, r in enumerate(rb):
            j = max(range(len(cb)), key=lambda k: iou(r, cb[k]), default=None)
            if j is None or iou(r, cb[j]) < MARKS["box_iou_min"]:
                continue
            a, b = rp[i], cp[j]
            seen = (a[:, 2] > 0.5) & (b[:, 2] > 0.5)
            if seen.any():
                n += int(seen.sum())
                worst = max(worst, float(np.max(np.hypot(*(a[seen, :2] - b[seen, :2]).T))))
    return [_check("keypoint px", worst, MARKS["keypoint_px"], at_least=False, note=f"{n} keypoints")]


def _yolo_report(stage_name: str, name: str, device: int, frames: list, sizes: list[int], **kw) -> list[Report]:
    ref, ref_device, second, cand = _three(name, device)
    cuda = ref_device != "cpu"
    exact = f".pt on {ref_device.upper()}" + (" (TF32 off)" if cuda else "")
    reports = []

    def against(label, rb, rp, c_boxes, c_points, seconds, info=False):
        checks = compare_boxes(rb, c_boxes) + compare_boxes(c_boxes, rb)[:1]
        checks[-1] = Check("DirectML boxes matched", checks[-1].value, checks[-1].mark, checks[-1].passed,
                           checks[-1].note)
        if any(p is not None for p in rp):
            checks += compare_keypoints(rb, rp, c_boxes, c_points)
        near, flips = near_cut_flips(rb, c_boxes)
        checks.append(Check("boxes across a decision cut", flips, 0, True,
                            f"{near} boxes within {NEAR_CUT} of a cut (reported, not a mark)"))
        return Report(f"{stage_name} {name} @{size}", label, f"DirectML #{device}", checks, seconds, info=info)

    for size in sizes:
        with _TF32(False):
            r_boxes, r_points, t_exact = _run_yolo(ref, ref_device, frames, imgsz=size, **kw)
        s_boxes, s_points, _ = _run_yolo(second, "cpu", frames, imgsz=size, **kw)
        c_boxes, c_points, t_cand = _run_yolo(cand, "cpu", frames, imgsz=size, **kw)
        reports.append(against(exact, r_boxes, r_points, c_boxes, c_points,
                               {} if cuda else {"reference": t_exact, "candidate": t_cand}))
        reports.append(against("ONNX on ORT CPU", s_boxes, s_points, c_boxes, c_points, {}))
        if cuda:
            # CUDA as the app runs it, TF32 on: the speed figure, and how far
            # DirectML (and the exact maths) sit from that rounded answer.
            with _TF32(True):
                a_boxes, a_points, t_app = _run_yolo(ref, ref_device, frames, imgsz=size, **kw)
            reports.append(against(".pt on CUDA as the app runs it (TF32 on)", a_boxes, a_points,
                                   c_boxes, c_points, {"reference": t_app, "candidate": t_cand}, info=True))
            checks = compare_boxes(a_boxes, r_boxes)
            if any(p is not None for p in a_points):
                checks += compare_keypoints(a_boxes, a_points, r_boxes, r_points)
            reports.append(Report(f"{stage_name} {name} @{size} (TF32's own rounding)",
                                  ".pt on CUDA (TF32 on)", exact, checks, info=True))
    return reports


def _cpu_pt(name: str):
    from ultralytics import YOLO

    from core.binaries import yolo_weights

    return YOLO(yolo_weights(name))


def _need(paths: list[Path] | None, flag: str) -> list[Path]:
    if not paths:
        raise SystemExit(f"{flag} is needed for this stage (one or more video files)")
    return paths


@stage("yolo-pose")
def _yolo_pose(device: int, opts) -> list[Report]:
    """The tracker's model: people and their 17 keypoints, at 640."""
    frames = _frames(_need(opts.video, "--video") + list(opts.gaming or []))
    return _yolo_report("yolo-pose", "yolov8n-pose.pt", device, frames, [640], classes=[0], conf=0.10)


@stage("yolo-detect")
def _yolo_detect(device: int, opts) -> list[Report]:
    """yolov8n: people for reactions and lead-ins (640), people and the ball
    for soccer and basketball (1280)."""
    frames = _frames(_need(opts.video, "--video") + list(opts.sports or []))
    return _yolo_report("yolo-detect", "yolov8n.pt", device, frames, [640, 1280], classes=[0, 32], conf=0.10)


@stage("yolo-sports")
def _yolo_sports(device: int, opts) -> list[Report]:
    """E-BARD's basketball detector (ball, rim, players) at 960 and 704."""
    from core.binaries import yolo_weights

    if not Path(yolo_weights("BODD_yolov8n_0001.pt")).is_file():
        raise SystemExit("BODD_yolov8n_0001.pt is not here (scripts/fetch_basketball_model.py)")
    frames = _frames(_need(opts.sports, "--sports"))
    return _yolo_report("yolo-sports", "BODD_yolov8n_0001.pt", device, frames, [960, 704], conf=0.10)


def _with_backend(forced: str | None, fn, cpu_yolo: bool = False, tf32: bool | None = None):
    """Run fn with the tracker's model loaded fresh, DirectML forced or not.
    `cpu_yolo`: the tracker's .pt on the CPU, everything else as today.
    `tf32`: False for CUDA's exact fp32 maths (the reference), True or None
    for torch's default, as the app runs."""
    import os

    from core import dml, gpu
    from video import tracker

    old = os.environ.pop(gpu.BACKEND_ENV, None)
    try:
        if forced:
            os.environ[gpu.BACKEND_ENV] = forced
        gpu._reset_backend()
        dml._reset()
        tracker._model = tracker._model_device = None
        if cpu_yolo:
            tracker._model, tracker._model_device = _cpu_pt("yolov8n-pose.pt"), "cpu"
        start = time.perf_counter()
        if tf32 is None:
            out = fn()
        else:
            with _TF32(tf32):
                out = fn()
        return out, time.perf_counter() - start
    finally:
        os.environ.pop(gpu.BACKEND_ENV, None)
        if old is not None:
            os.environ[gpu.BACKEND_ENV] = old
        gpu._reset_backend()
        tracker._model = tracker._model_device = None


def compare_paths(ref: dict, cand: dict, width: int) -> list[Check]:
    """Two compute_tracking results: same mode, same samples, crop centre
    within crop_centre_px on every sample."""
    if ref.get("mode") != cand.get("mode"):
        return [Check("mode", 0, 0, False, f"{cand.get('mode')} vs {ref.get('mode')}")]
    a, b = ref.get("path") or [], cand.get("path") or []
    if len(a) != len(b):
        return [Check("path samples", len(b), len(a), False, "sample counts differ")]
    worst = max((abs(x[1] - y[1]) * width for x, y in zip(a, b)), default=0.0)
    return [_check("crop centre px", worst, MARKS["crop_centre_px"], at_least=False, note=f"{len(a)} samples")]


@stage("tracker-crop")
def _tracker_crop(device: int, opts) -> list[Report]:
    """End to end: the tracker's crop path (people videos) and gaming's
    facecam (gaming videos), the app's own code: the .pt with CUDA's exact
    maths (TF32 off) vs DirectML; CUDA as the app runs it is shown as INFO."""
    import cv2

    from gaming.detect import find_cam
    from video.capture import video_capture
    from video.tracker import compute_tracking

    reports = []
    for video in _need(list(opts.video or []) + list(opts.gaming or []), "--video or --gaming"):
        with video_capture(video) as cap:
            width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH) or 1920)
            height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT) or 1080)
        track = partial(compute_tracking, Path(video), shot_aware=True)
        ref, t_exact = _with_backend(None, track, tf32=False)
        # TF32 off on the DirectML side too: the stages still on CUDA there
        # (speaker detection) then do the same maths, and only YOLO differs.
        cand, t_cand = _with_backend("directml", track, tf32=False)
        checks = compare_paths(ref, cand, width)
        app, t_ref = _with_backend(None, track)
        if app != ref:
            # CUDA's TF32 rounding turned into a different tracker decision:
            # shown for information, with how far DirectML is from it.
            reports.append(Report(f"tracker-crop {Path(video).name} (TF32's own rounding)",
                                  "tracker with TF32 off", "tracker as the app runs it (TF32 on)",
                                  compare_paths(ref, app, width), {"reference": t_exact, "candidate": t_ref},
                                  info=True))
            reports.append(Report(f"tracker-crop {Path(video).name} (vs TF32 on)", "tracker as the app runs it",
                                  f"DirectML #{device}", compare_paths(app, cand, width), info=True))
        if video in (opts.gaming or []):
            r_cam, _ = _with_backend(None, partial(find_cam, Path(video)), tf32=False)
            c_cam, _ = _with_backend("directml", partial(find_cam, Path(video)), tf32=False)
            same = r_cam.streamer == c_cam.streamer and (r_cam.cam is None) == (c_cam.cam is None)
            checks.append(Check("same facecam", float(same), 1.0, same, r_cam.reason or ""))
            if same and r_cam.cam is not None:
                box = max(max(abs(p - q) * width, abs(u - v) * height) for p, q, u, v in (
                    (r_cam.cam.box[0], c_cam.cam.box[0], r_cam.cam.box[1], c_cam.cam.box[1]),
                    (r_cam.cam.box[2], c_cam.cam.box[2], r_cam.cam.box[3], c_cam.cam.box[3])))
                checks.append(_check("facecam box px", box, MARKS["crop_centre_px"], at_least=False))
        reports.append(Report(f"tracker-crop {Path(video).name}", "tracker with TF32 off", f"DirectML #{device}",
                              checks, {"reference": t_ref, "candidate": t_cand}))
    return reports


# The stages that need clips, and the flags that give them.
NEEDS_MEDIA = {"voice-segmentation": "audio", "voice-embedding": "audio", "yolo-pose": "video",
               "yolo-detect": "video", "yolo-sports": "sports", "tracker-crop": "video"}


# ---- command line ----------------------------------------------------------------------


def _device(explicit: int | None) -> tuple[int, str]:
    """The DirectML card: --device, else what gpu_backend() picks when
    DirectML is forced (the best real card, any make)."""
    import os

    from core import gpu

    if explicit is not None:
        return explicit, f"DXGI adapter {explicit}"
    os.environ[gpu.BACKEND_ENV] = "directml"
    try:
        gpu._reset_backend()
        kind, reason, index = gpu.gpu_backend()
    finally:
        os.environ.pop(gpu.BACKEND_ENV, None)
        gpu._reset_backend()
    if kind != "directml":
        raise SystemExit(f"DirectML cannot run here: {reason}")
    return index, reason


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--stage", default="all", choices=["all", *STAGES])
    ap.add_argument("--device", type=int, default=None, help="DirectML device_id (DXGI order)")
    ap.add_argument("--audio", type=Path, default=None, help="a file with speech, for the voice stages")
    ap.add_argument("--video", type=Path, action="append", help="a clip with people (repeatable)")
    ap.add_argument("--gaming", type=Path, action="append", help="a gaming clip with a facecam (repeatable)")
    ap.add_argument("--sports", type=Path, action="append", help="a soccer or basketball clip (repeatable)")
    ap.add_argument("--json", type=Path, default=None)
    args = ap.parse_args(argv)

    from core import dml

    if not dml.available():
        print("This Python's onnxruntime has no DirectML provider (install onnxruntime-directml).")
        return 2
    device, card = _device(args.device)
    print(f"DirectML on: {card} (device_id {device})")
    def wanted(n: str) -> bool:
        if args.stage == n:
            return True
        if args.stage != "all":
            return False
        need = NEEDS_MEDIA.get(n)
        return need is None or bool(getattr(args, need)) or (n == "tracker-crop" and bool(args.gaming))

    reports = []
    for n in filter(wanted, STAGES):
        got = STAGES[n](device, args)
        reports += got if isinstance(got, list) else [got]
    for r in reports:
        print("\n".join(r.lines()))
    if args.json:
        args.json.write_text(json.dumps([{"stage": r.stage, "passed": r.passed, "seconds": r.seconds,
                                          "checks": [c.__dict__ for c in r.checks]} for r in reports],
                                        indent=1), encoding="utf-8")
    return 0 if all(r.passed for r in reports) else 1


if __name__ == "__main__":
    raise SystemExit(main())
