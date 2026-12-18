"""Make the ONNX copies of the YOLO weights that AMD and Intel cards run (#227, #296).

    python scripts/export_vision_onnx.py                  # export, check against the manifest
    python scripts/export_vision_onnx.py --write-manifest # export, record the hashes
    python scripts/export_vision_onnx.py --out DIR        # put the .onnx files somewhere else
    python scripts/export_vision_onnx.py --force          # export again even when a copy matches

The tracker, gaming's facecam finder, soccer and basketball all run YOLOv8n
weights through ultralytics. On an NVIDIA card (CUDA), an Intel card with XPU,
or the processor, they run the .pt files exactly as before. On any other
DirectX 12 card they run these ONNX copies through ONNX Runtime's DirectML
provider. The copies hold the same weights in another file format; the
numbers and the pre- and post-processing (letterbox, NMS, keypoints) stay
ultralytics' own.

Not committed, like every other model file in this repo (see
fetch_basketball_model.py): scripts/build_installer.py runs this script
before freezing, and the installer carries the results. A source install on an
AMD or Intel PC runs it once; until then tracking uses the .pt files on the
processor.

The settings never change: dynamic input size (the letterbox then pads
exactly as it does for a .pt, and soccer's 1280 and basketball's 512-1280
sizes keep working), opset 17, fp32, simplified with onnxslim, no NMS in the
graph (NMS stays in ultralytics' Python, the same code the .pt path runs),
batch 1, traced on the processor.

ultralytics stamps the export time into the file's metadata, so two exports
would never match. This script replaces that stamp with a constant, so the
same .pt with the same torch, onnx and onnxslim gives the same bytes, and
vision-onnx.json in config/ records the sha256 of each .pt in and each .onnx
out. A plain run keeps a copy that is already the recorded file, exports the
rest into a scratch folder, and stops (exit 1), changing no file, if any hash
differs from that record; the app checks the same hash before it loads a copy.
--force exports every file again.

Needs ultralytics and torch (requirements.txt) plus onnx and onnxslim
(requirements-export.txt):

    pip install --no-deps --require-hashes -r requirements-export.txt

--append-path DIR adds a folder of packages at the END of sys.path, for a
Python that has ultralytics and torch but keeps onnx and onnxslim elsewhere
(a second virtual environment's site-packages). Nothing is ever installed
while this runs: ultralytics' own requirement check, which would run pip, is
replaced by a plain import check.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MANIFEST = ROOT / "config" / "vision-onnx.json"

# (weights file, needed in every installer). E-BARD's basketball detector is
# fetched separately (fetch_basketball_model.py) and optional, as its .pt is.
MODELS = (
    ("yolov8n-pose.pt", True),
    ("yolov8n.pt", True),
    ("BODD_yolov8n_0001.pt", False),
)

SETTINGS = {
    "format": "onnx",
    "dynamic": True,
    "opset": 17,
    "simplify": True,
    "nms": False,
    "batch": 1,
    "device": "cpu",
}

# Stands in for ultralytics' export time in the file's metadata. Nothing reads
# it (AutoBackend ignores "date"); a fixed value makes the bytes repeatable.
FIXED_DATE = "1980-01-01T00:00:00+00:00"

EXPORT_PACKAGES = ("onnx", "onnxslim")
INSTALL_HINT = "pip install --no-deps --require-hashes -r requirements-export.txt"


class ExportError(RuntimeError):
    pass


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def onnx_name(pt_name: str) -> str:
    return Path(pt_name).with_suffix(".onnx").name


def find_weights(name: str) -> Path | None:
    """The .pt the app itself would load (core.binaries.yolo_weights)."""
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from core.binaries import yolo_weights

    found = Path(yolo_weights(name))
    return found if found.is_file() else None


def load_manifest(path: Path = MANIFEST) -> dict:
    if not path.is_file():
        return {"models": {}}
    return json.loads(path.read_text(encoding="utf-8"))


def versions() -> dict:
    import onnx
    import onnxslim
    import torch
    import ultralytics

    return {
        "ultralytics": ultralytics.__version__,
        "torch": torch.__version__,
        "onnx": onnx.__version__,
        "onnxslim": onnxslim.__version__,
    }


def _check_export_packages() -> None:
    missing = []
    for name in EXPORT_PACKAGES:
        try:
            __import__(name)
        except ImportError:
            missing.append(name)
    if missing:
        raise ExportError(f"{' and '.join(missing)} not installed. Run: {INSTALL_HINT}")


def _prepare_ultralytics() -> None:
    """Never let ultralytics install anything, and fail loudly where it would
    only warn."""
    os.environ["YOLO_AUTOINSTALL"] = "false"
    os.environ.setdefault("YOLO_OFFLINE", "true")
    _check_export_packages()
    from ultralytics.engine import exporter

    # Its export_onnx asks check_requirements for onnx, onnxslim and an
    # onnxruntime build by name, and pip-installs whatever is missing. Ours
    # only checks onnx and onnxslim import: ONNX Runtime is not needed to
    # export, and onnxruntime-directml is not a name it knows.
    exporter.check_requirements = lambda *a, **k: _check_export_packages()


class _Warnings(logging.Handler):
    def __init__(self) -> None:
        super().__init__(logging.WARNING)
        self.messages: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.messages.append(record.getMessage())


def export_one(pt: Path, out: Path) -> None:
    """Export `pt` to `out` with SETTINGS and the fixed date."""
    import onnx
    from ultralytics import YOLO
    from ultralytics.utils import LOGGER

    with tempfile.TemporaryDirectory(prefix="vision-onnx-") as tmp:
        # Exported in a scratch folder: ultralytics writes beside its input,
        # and the input may sit in a shared models/ folder.
        work = Path(tmp) / pt.name
        shutil.copyfile(pt, work)
        warnings = _Warnings()
        LOGGER.addHandler(warnings)
        try:
            produced = YOLO(str(work)).export(**SETTINGS)
        finally:
            LOGGER.removeHandler(warnings)
        # ultralytics only warns when onnxslim fails and keeps the unslimmed
        # graph; that would be a different file from the one recorded.
        failed = [m for m in warnings.messages if "simplifier failure" in m]
        if failed:
            raise ExportError(f"{pt.name}: {failed[0]}")

        model = onnx.load(str(produced))
        stamped = [p for p in model.metadata_props if p.key == "date"]
        if len(stamped) != 1:
            raise ExportError(f"{pt.name}: expected one 'date' metadata entry, found {len(stamped)}")
        stamped[0].value = FIXED_DATE
        for tensor in model.graph.initializer:
            if tensor.data_type == onnx.TensorProto.FLOAT16:
                raise ExportError(f"{pt.name}: fp16 weights in the export ({tensor.name}); it must be fp32")
        onnx.checker.check_model(model)
        out.parent.mkdir(parents=True, exist_ok=True)
        part = out.with_name(out.name + ".part")
        onnx.save(model, str(part))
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
    """Export, then check (or with write_manifest, record) the hashes.

    A copy already in `out_dir` that is the recorded file, made from the
    recorded .pt, is kept and not exported again (unless `force`): a build
    PC whose torch or ultralytics has moved on still builds with the checked
    files. Exports go to a scratch folder beside `out_dir` and are moved into
    place only when every file matches the record, so a failed check never
    overwrites good copies."""
    recorded = load_manifest(manifest_path).get("models", {})
    entries: dict[str, dict] = {}
    problems: list[str] = []
    todo: list[tuple[str, bool, Path, str, dict | None]] = []

    for name, needed in MODELS:
        pt = find_weights(name)
        if pt is None:
            if needed:
                problems.append(f"{name} not found (it belongs in the repo root)")
            else:
                print(f"    {name}: not here, skipped (optional)")
            continue
        pt_hash = sha256(pt)
        want = recorded.get(onnx_name(name))
        if want and not write_manifest and want["source_sha256"] != pt_hash:
            problems.append(f"{name} is not the recorded file (sha256 {pt_hash}, recorded {want['source_sha256']})")
            continue
        out = out_dir / onnx_name(name)
        if not write_manifest and not force and _matches(out, want):
            print(f"    {name}: {out.name} is already the recorded file, kept")
            entries[out.name] = want
            continue
        todo.append((name, needed, pt, pt_hash, want))

    now: dict = {}
    staged: list[tuple[Path, Path]] = []
    if todo:
        _prepare_ultralytics()
        now = versions()
        out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="vision-onnx-out-", dir=str(out_dir) if todo else None) as scratch:
        for name, needed, pt, pt_hash, want in todo:
            out = out_dir / onnx_name(name)
            part = Path(scratch) / out.name
            print(f"    {name}: exporting to {out.name}")
            export_one(pt, part)
            entry = {
                "source": name,
                "source_size": pt.stat().st_size,
                "source_sha256": pt_hash,
                "size": part.stat().st_size,
                "sha256": sha256(part),
                "required": needed,
            }
            entries[out.name] = entry
            staged.append((part, out))
            print(f"      {entry['size']:,} bytes, sha256 {entry['sha256']}")
            if want and not write_manifest and want["sha256"] != entry["sha256"]:
                problems.append(f"{out.name} differs from the recorded export (sha256 {entry['sha256']}, "
                                f"recorded {want['sha256']})")

        if problems:
            if not write_manifest:
                was = load_manifest(manifest_path).get("versions", {})
                differ = [f"{k} {now[k]} (recorded {was.get(k)})" for k in now if was.get(k) != now[k]]
                print("\nThe export does not match config/vision-onnx.json (no file was changed):")
                for p in problems:
                    print(f"  - {p}")
                if differ:
                    print("Different package versions from the ones recorded: " + ", ".join(differ) + ". "
                          "Export with the recorded versions (docs/RELEASING.md), or re-record with "
                          "--write-manifest and check the new files with scripts/gpu_parity.py before "
                          "committing.")
            else:
                for p in problems:
                    print(f"  - {p}")
            return 1
        for part, out in staged:
            part.replace(out)

    if write_manifest:
        manifest = {
            "about": "ONNX copies of the YOLO weights for DirectML, made by scripts/export_vision_onnx.py. "
                     "sha256 of each source .pt and each .onnx; the export settings and package versions "
                     "that produced them.",
            "settings": {k: v for k, v in SETTINGS.items() if k != "format"} | {"precision": "fp32",
                                                                            "date": FIXED_DATE},
            "versions": now,
            "models": entries,
        }
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        print(f"\nRecorded {len(entries)} files in {manifest_path.name}")
    else:
        print(f"\nAll {len(entries)} copies match config/vision-onnx.json")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=ROOT, help="folder for the .onnx files (default: the repo root)")
    parser.add_argument("--write-manifest", action="store_true",
                        help="record the hashes in config/vision-onnx.json instead of checking them")
    parser.add_argument("--force", action="store_true",
                        help="export again even when a copy is already the recorded file")
    parser.add_argument("--manifest", type=Path, default=MANIFEST, help=argparse.SUPPRESS)
    parser.add_argument("--append-path", action="append", default=[], metavar="DIR",
                        help="add DIR at the end of sys.path (onnx and onnxslim kept in another environment)")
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
