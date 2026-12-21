"""What the one-model ONNX export scripts share (export_talknet_onnx.py,
export_panns_onnx.py): the hash record in config/, the check against it, and
the command line. Not run by itself.

A plain run keeps a copy that is already the recorded file; otherwise it
exports into a scratch folder and moves the file into place only when its
sha256 matches the record, so a failed check never overwrites a good copy.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

INSTALL_HINT = "pip install --no-deps --require-hashes -r requirements-export.txt"


class ExportError(RuntimeError):
    pass


@dataclass
class Copy:
    source: str     # the PyTorch weights' file name
    target: str     # the .onnx it becomes
    settings: dict  # export settings, recorded in the manifest
    about: str      # the manifest's first line
    scratch: str    # scratch folder prefix (ignored by git)
    fetch: str      # the script that fetches the weights


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def load_manifest(path: Path) -> dict:
    if not path.is_file():
        return {"models": {}}
    return json.loads(path.read_text(encoding="utf-8"))


def versions() -> dict:
    import onnx
    import torch

    return {"torch": torch.__version__, "onnx": onnx.__version__}


def check_export_packages() -> None:
    try:
        import onnx  # noqa: F401
    except ImportError:
        raise ExportError(f"onnx not installed. Run: {INSTALL_HINT}") from None


def check_and_move(raw: Path, out: Path) -> None:
    """Check the exported file (a valid graph, no fp16 weights), then put it at `out`."""
    import onnx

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


def run(copy: Copy, weights: Path | None, export_one, out_dir: Path, write_manifest: bool,
        manifest_path: Path, force: bool = False) -> int:
    """Export, then check (or with write_manifest, record) the hash. The rules
    are export_vision_onnx.run's. No weights here (they are an optional
    download): nothing to do, exit 0."""
    source, target = copy.source, copy.target
    want = load_manifest(manifest_path).get("models", {}).get(target)
    if weights is None:
        print(f"    {source}: not here, skipped (optional; {copy.fetch} fetches it)")
        return 0
    source_hash = sha256(weights)
    if want and not write_manifest and want["source_sha256"] != source_hash:
        print(f"\n{source} is not the recorded file (sha256 {source_hash}, recorded {want['source_sha256']}); "
              "no file was changed")
        return 1
    out = out_dir / target
    if not write_manifest and not force and _matches(out, want):
        print(f"    {source}: {target} is already the recorded file, kept")
        return 0

    check_export_packages()
    now = versions()
    out_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=copy.scratch, dir=str(out_dir)) as scratch:
        part = Path(scratch) / target
        print(f"    {source}: exporting to {target}")
        export_one(weights, part)
        entry = {
            "source": source,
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
            print(f"\n{target} differs from the recorded export (sha256 {entry['sha256']}, recorded "
                  f"{want['sha256']}); no file was changed.")
            if differ:
                print("Different package versions from the ones recorded: " + ", ".join(differ) + ". "
                      "Export with the recorded versions (docs/RELEASING.md), or re-record with "
                      "--write-manifest and check the new file with scripts/gpu_parity.py before committing.")
            return 1
        part.replace(out)

    if write_manifest:
        manifest = {
            "about": copy.about,
            "settings": copy.settings | {"precision": "fp32"},
            "versions": now,
            "models": {target: entry},
        }
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        print(f"\nRecorded {target} in {manifest_path.name}")
    else:
        print(f"\n{target} matches {manifest_path.name}")
    return 0


def main(description: str, target: str, manifest: Path, root: Path, run_script, argv: list[str] | None) -> int:
    """The command line both scripts have; `run_script(out, write_manifest, manifest, force)`."""
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--out", type=Path, default=root, help=f"folder for {target} (default: the repo root)")
    parser.add_argument("--write-manifest", action="store_true",
                        help=f"record the hashes in config/{manifest.name} instead of checking them")
    parser.add_argument("--force", action="store_true",
                        help="export again even when the copy is already the recorded file")
    parser.add_argument("--manifest", type=Path, default=manifest, help=argparse.SUPPRESS)
    parser.add_argument("--append-path", action="append", default=[], metavar="DIR",
                        help="add DIR at the end of sys.path (onnx kept in another environment)")
    args = parser.parse_args(argv)
    for extra in args.append_path:
        sys.path.append(str(Path(extra)))
    try:
        return run_script(args.out.resolve(), args.write_manifest, args.manifest, args.force)
    except ExportError as e:
        print(f"\n{e}")
        return 1
