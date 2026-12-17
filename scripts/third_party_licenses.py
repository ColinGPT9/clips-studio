"""THIRD-PARTY-LICENSES.txt: the licence of every Python package the engine bundles.

PyInstaller keeps a package's dist-info folder, where its licence files
live, only for the few packages the spec collects whole. Everything else
(torch, scipy, OpenCV, PyAV, FastAPI, certifi and the rest) used to ship with
no licence text at all, though most of those licences ask for their text to
travel with every binary copy.

clips-studio.spec calls write_for_analysis() once the analysis knows what
goes in, and bundles the file at the top of _internal/. Which distributions
count as bundled is read from the analysis itself: a distribution is in when
one of the files its RECORD lists is in the bundle, as a module or as a file.

Standard library only, so it runs on the build Python with nothing installed.

    python scripts/third_party_licenses.py OUT.txt     # every installed package

The command-line form lists every package installed in the running Python,
which is how it is checked against a real environment.
"""

from __future__ import annotations

import importlib.metadata as md
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LICENCES = ROOT / "licences"

# Packages whose wheels carry no licence file. Their texts are kept by hand in
# licences/python/ and copied from each project's own repository.
BY_HAND = {
    "ctranslate2": "python/ctranslate2-MIT.txt",
    "espeakng-loader": "python/espeakng-loader-MIT.txt",
    "flatbuffers": "python/flatbuffers-Apache-2.0.txt",
    "nvidia-ml-py": "python/nvidia-ml-py-BSD-3-Clause.txt",
    "onnxruntime": "python/onnxruntime-MIT.txt",
    "onnxruntime-gpu": "python/onnxruntime-MIT.txt",
    "onnxruntime-directml": "python/onnxruntime-MIT.txt",
    "rapidocr": "python/rapidocr-Apache-2.0.txt",
    "rapidocr-onnxruntime": "python/rapidocr-Apache-2.0.txt",
    "python-speech-features": "python/python_speech_features-MIT.txt",
    "tokenizers": "python/tokenizers-Apache-2.0.txt",
}

_LICENCE_FILE = re.compile(r"^(licen[cs]e|copying|notice|authors)", re.IGNORECASE)


def canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _module_of(path: str) -> str | None:
    """The dotted module a RECORD path is, if it is Python source."""
    if not path.endswith(".py"):
        return None
    module = path[:-3].replace("/", ".")
    if module.endswith(".__init__"):
        module = module[: -len(".__init__")]
    return module


def is_bundled(dist, modules: set[str], files: set[str]) -> bool:
    """True when one of dist's files is in the bundle: as a module name in
    `modules`, or as a path (lower case, forward slashes) in `files`."""
    for entry in dist.files or ():
        path = entry.as_posix()
        if path.startswith("..") or ".dist-info/" in path:
            continue
        module = _module_of(path)
        if module is not None and module in modules:
            return True
        if path.lower() in files:
            return True
    if not dist.files:
        top = (dist.read_text("top_level.txt") or "").split()
        return any(name in modules for name in top)
    return False


def licence_name(dist) -> str:
    meta = dist.metadata
    expression = meta.get("License-Expression")
    if expression:
        return expression.strip()
    text = (meta.get("License") or "").strip()
    if text and len(text) <= 200 and "\n" not in text:
        return text
    classifiers = [c.split("::")[-1].strip() for c in meta.get_all("Classifier") or ()
                   if c.startswith("License ::")]
    if classifiers:
        return ", ".join(classifiers)
    return "not stated in its metadata"


def licence_texts(dist, licences: Path = LICENCES) -> list[tuple[str, str]]:
    """(file name, text) for each licence file the package carries; the
    by-hand copy when it carries none."""
    texts: list[tuple[str, str]] = []
    for name in dist.metadata.get_all("License-File") or ():
        text = dist.read_text(f"licenses/{name}") or dist.read_text(name)
        if text:
            texts.append((name, text))
    if not texts:
        for entry in dist.files or ():
            path = entry.as_posix()
            if ".dist-info/" in path and _LICENCE_FILE.match(entry.name):
                text = dist.read_text(path.split(".dist-info/", 1)[1])
                if text:
                    texts.append((entry.name, text))
    if not texts:
        by_hand = BY_HAND.get(canonical(dist.metadata["Name"] or ""))
        if by_hand and (licences / by_hand).is_file():
            texts.append((f"{by_hand} (kept by hand: the package carries no licence file)",
                          (licences / by_hand).read_text(encoding="utf-8")))
    return texts


def render(dists, licences: Path = LICENCES) -> tuple[str, list[str]]:
    """The file's text, and the names of packages with no licence text."""
    by_name = {}
    for dist in dists:
        name = dist.metadata["Name"]
        if name:
            by_name.setdefault(canonical(name), dist)
    ordered = [by_name[key] for key in sorted(by_name)]

    head = [
        "Third-party Python packages in the Clips Kitty engine",
        "=====================================================",
        "",
        "The engine (api.exe) bundles the Python packages below. Each is listed",
        "with its version, the licence its own metadata names, and the full text",
        "of every licence file it carries. This file is written at build time",
        "by scripts/third_party_licenses.py from the packages themselves.",
        "Clips Kitty's own licence, NOTICE and the other licence texts are in",
        "resources/legal/.",
        "",
        f"{len(ordered)} packages:",
        "",
    ]
    for dist in ordered:
        head.append(f"  {dist.metadata['Name']} {dist.version}: {licence_name(dist)}")
    body: list[str] = []
    without: list[str] = []
    for dist in ordered:
        meta = dist.metadata
        body += ["", "=" * 79, f"{meta['Name']} {dist.version}", "=" * 79,
                 f"Licence: {licence_name(dist)}"]
        home = meta.get("Home-page") or next(
            (u.split(",", 1)[1].strip() for u in meta.get_all("Project-URL") or () if "," in u), None)
        if home:
            body.append(f"Home: {home}")
        texts = licence_texts(dist, licences)
        if not texts:
            without.append(meta["Name"])
            body.append("The package carries no licence file. Its licence is the one named above.")
        for name, text in texts:
            body += ["", f"--- {name} ---", "", text.rstrip()]
    return "\n".join(head + body) + "\n", without


def bundled_from_toc(pure, binaries, datas) -> tuple[set[str], set[str]]:
    """Module names and file paths in a PyInstaller analysis' tables."""
    modules = {entry[0] for entry in pure}
    files = {str(entry[0]).replace("\\", "/").lower() for entry in list(binaries) + list(datas)}
    return modules, files


def write_for_analysis(out: Path, pure, binaries, datas, dists=None) -> list[str]:
    """Write the file for what an analysis bundles. Returns the packages that
    carry no licence text, for the build log."""
    modules, files = bundled_from_toc(pure, binaries, datas)
    dists = list(md.distributions()) if dists is None else list(dists)
    bundled = [d for d in dists if is_bundled(d, modules, files)]
    text, without = render(bundled)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    return without


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        print(__doc__)
        return 2
    text, without = render(md.distributions())
    Path(argv[0]).write_text(text, encoding="utf-8")
    count = text.split(" packages:", 1)[0].rsplit("\n", 1)[-1]
    print(f"wrote {argv[0]}: {count} packages, {len(without)} without a licence text")
    for name in without:
        print(f"  no licence text: {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
