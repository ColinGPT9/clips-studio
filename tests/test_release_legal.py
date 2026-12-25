"""Licence files travel with every installed copy, and the build checks it.

Covers scripts/release_legal.py (staging resources/legal and the after-pack
check on win-unpacked and the .appx), scripts/third_party_licenses.py (the
bundled Python packages' THIRD-PARTY-LICENSES.txt), the licence texts in
licences/, and the small notices: NOTICE, QuickJS and the Ollama hash.
Everything here runs on fake folders, fake packages and fake downloads.
"""

import hashlib
import importlib.metadata as md
import io
import re
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import release_bundles  # noqa: E402
import release_legal  # noqa: E402
import third_party_licenses as tpl  # noqa: E402

LICENCE_FILES = ["MIT-reframe-helpers.txt", "MIT-TalkNet-ASD.txt", "MIT-PANNs.txt", "MIT-pyannote.txt", "MIT-openai-whisper.txt",
                 "Apache-2.0-Kokoro.txt", "MIT-HarfBuzz.txt", "MIT-libtashkeel.txt"]


# ---- licences/ ----------------------------------------------------------------

def test_the_licence_texts_the_report_lists_are_there():
    folder = ROOT / "licences"
    for name in LICENCE_FILES:
        text = (folder / name).read_text(encoding="utf-8")
        if name == "MIT-HarfBuzz.txt":  # the "Old MIT" wording
            assert "Permission is hereby granted, without written agreement" in text and "Copyright" in text
            assert "MAINTENANCE, SUPPORT, UPDATES, ENHANCEMENTS, OR MODIFICATIONS." in text
        elif name.startswith("MIT-"):
            assert "Permission is hereby granted, free of charge" in text and "Copyright" in text, name
        else:
            assert "Apache License" in text and "Version 2.0, January 2004" in text
            assert "END OF TERMS AND CONDITIONS" in text
    for name in ("ctranslate2-MIT.txt", "onnxruntime-MIT.txt", "rapidocr-Apache-2.0.txt"):
        assert (folder / "python" / name).is_file(), name


@pytest.mark.parametrize("part, package, copyright_line", [
    ("HarfBuzz", "uharfbuzz", "Behdad Esfahbod"),
    ("libtashkeel", "piper-tts", "Copyright (c) 2023 Musharraf"),
])
def test_libraries_hidden_inside_a_package_are_named_with_their_text(part, package, copyright_line):
    # Their packages do not carry these texts, so THIRD-PARTY-LICENSES.txt
    # cannot find them: NOTICE names the part, its package and the file.
    notice = (ROOT / "NOTICE").read_text(encoding="utf-8")
    entry = next(e for e in re.split(r"\n(?=  \S)", notice) if f"licences/MIT-{part}.txt" in e)
    assert part in entry and package in entry
    assert copyright_line in (ROOT / "licences" / f"MIT-{part}.txt").read_text(encoding="utf-8")


def test_vendored_code_and_its_licence_copy_agree():
    def norm(path):
        return " ".join(path.read_text(encoding="utf-8").split())

    assert norm(ROOT / "licences" / "MIT-TalkNet-ASD.txt") == norm(ROOT / "third_party" / "talknet" / "LICENSE.md")


def test_the_readme_names_every_licence_file():
    readme = (ROOT / "licences" / "README.txt").read_text(encoding="utf-8")
    for path in (ROOT / "licences").rglob("*"):
        if path.is_file() and path.name != "README.txt":
            assert path.relative_to(ROOT / "licences").as_posix() in readme, path.name
    assert "Icons-NOTICE.md" in readme


# ---- staging and the after-pack checks --------------------------------------------

def test_expected_files_cover_license_notice_licences_and_python_licences():
    wanted = release_legal.expected_files()
    for name in ("legal/LICENSE", "legal/NOTICE", "legal/licences/README.txt",
                 "legal/licences/Icons-NOTICE.md", "legal/licences/python/ctranslate2-MIT.txt",
                 "backend/_internal/THIRD-PARTY-LICENSES.txt"):
        assert name in wanted
    for name in LICENCE_FILES:
        assert f"legal/licences/{name}" in wanted


def test_staging_starts_from_scratch(tmp_path):
    licences = tmp_path / "licences"
    (licences / "python").mkdir(parents=True)
    (licences / "MIT-A.txt").write_text("a", encoding="utf-8")
    (licences / "python" / "b.txt").write_text("b", encoding="utf-8")
    licence = tmp_path / "LICENSE"
    licence.write_text("agpl", encoding="utf-8")
    dest = tmp_path / "build" / "legal"
    (dest / "licences").mkdir(parents=True)
    (dest / "licences" / "stale.txt").write_text("old", encoding="utf-8")

    written = release_legal.stage_legal(dest, licences, extra=[(licence, "LICENSE")])
    assert sorted(p.relative_to(dest).as_posix() for p in written) == [
        "LICENSE", "licences/MIT-A.txt", "licences/python/b.txt"]
    assert not (dest / "licences" / "stale.txt").exists()

    with pytest.raises(FileNotFoundError):
        release_legal.stage_legal(dest, licences, extra=[(tmp_path / "NOTICE", "NOTICE")])


def _fake_unpacked(tmp_path):
    """A win-unpacked folder laid out as electron-builder lays it out."""
    unpacked = tmp_path / "win-unpacked"
    release_legal.stage_legal(unpacked / "resources" / "legal")
    internal = unpacked / "resources" / "backend" / "_internal"
    internal.mkdir(parents=True)
    (internal / "THIRD-PARTY-LICENSES.txt").write_text("licences", encoding="utf-8")
    # The bundled programs' own licence files (scripts/release_bundles.py).
    for name in release_bundles.licence_files():
        (unpacked / "resources" / name).parent.mkdir(parents=True, exist_ok=True)
        (unpacked / "resources" / name).write_text("licence", encoding="utf-8")
    return unpacked


def test_check_unpacked_passes_on_a_real_staging_and_names_what_is_missing(tmp_path):
    unpacked = _fake_unpacked(tmp_path)
    assert release_legal.check_unpacked(unpacked) == []

    (unpacked / "resources" / "legal" / "NOTICE").unlink()
    (unpacked / "resources" / "backend" / "_internal" / "THIRD-PARTY-LICENSES.txt").unlink()
    missing = release_legal.check_unpacked(unpacked)
    assert missing == ["legal/NOTICE", "backend/_internal/THIRD-PARTY-LICENSES.txt"]
    text = release_legal.problem_text("release/win-unpacked", missing)
    assert "  - resources/legal/NOTICE" in text and "Nothing was published" in text
    assert release_legal.problem_text("x", []) is None

    assert len(release_legal.check_unpacked(tmp_path / "nothing")) == len(release_legal.expected_files())


def test_check_appx_reads_the_package(tmp_path):
    unpacked = _fake_unpacked(tmp_path)
    appx = tmp_path / "ClipsKitty-x64.appx"
    with zipfile.ZipFile(appx, "w") as z:
        z.writestr("AppxManifest.xml", "<Package/>")
        for path in (unpacked / "resources").rglob("*"):
            if path.is_file():
                name = "app/resources/" + path.relative_to(unpacked / "resources").as_posix()
                z.writestr(name.replace(" ", "%20"), path.read_bytes())
    assert release_legal.check_appx(appx) == []

    stripped = tmp_path / "stripped.appx"
    with zipfile.ZipFile(appx) as src, zipfile.ZipFile(stripped, "w") as z:
        for item in src.infolist():
            if not item.filename.endswith("legal/LICENSE"):
                z.writestr(item, src.read(item))
    assert release_legal.check_appx(stripped) == ["legal/LICENSE"]


def test_one_extra_resources_entry_ships_the_legal_folder():
    yaml = pytest.importorskip("yaml")
    config = yaml.safe_load((ROOT / "ui" / "electron-builder.yml").read_text(encoding="utf-8"))
    entries = [e for e in config["extraResources"] if e["from"] == "../build/legal"]
    assert entries == [{"from": "../build/legal", "to": "legal", "filter": ["**/*"]}]
    assert release_legal.STAGE == ROOT / "build" / "legal"
    # Top level, not under win: or appx:, so every target gets it.
    assert "extraResources" not in config.get("win", {}) and "extraResources" not in config.get("appx", {})


def test_both_builds_stage_before_packing_and_check_after():
    installer = (SCRIPTS / "build_installer.py").read_text(encoding="utf-8")
    package = installer[installer.index("def package_installer"):]
    assert package.index("stage_legal()") < package.index('"electron-builder"') < package.index(
        "check_packed_legal(release)")
    msix = (SCRIPTS / "build_msix.py").read_text(encoding="utf-8")
    main = msix[msix.index("def main"):]
    assert main.index("stage_legal()") < main.index('"appx"') < main.index("check_appx(packages[0])")
    assert "check_packed_legal(RELEASE)" in main


# ---- THIRD-PARTY-LICENSES.txt ----------------------------------------------------

def _dist(site: Path, name: str, version: str, files: list[str], meta: list[str] = (),
          dist_files: dict | None = None) -> None:
    info = site / f"{name.replace('-', '_')}-{version}.dist-info"
    info.mkdir(parents=True)
    lines = ["Metadata-Version: 2.4", f"Name: {name}", f"Version: {version}", *meta]
    (info / "METADATA").write_text("\n".join(lines) + "\n", encoding="utf-8")
    record = [f"{f},," for f in files] + [f"{info.name}/METADATA,,", f"{info.name}/RECORD,,"]
    for rel, text in (dist_files or {}).items():
        target = info / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        record.append(f"{info.name}/{rel},,")
    (info / "RECORD").write_text("\n".join(record) + "\n", encoding="utf-8")


@pytest.fixture
def fake_site(tmp_path):
    site = tmp_path / "site"
    _dist(site, "alpha", "1.0", ["alpha/__init__.py", "alpha/core.py"],
          ["License-Expression: MIT", "License-File: LICENSE", "Home-page: https://alpha.invalid"],
          {"licenses/LICENSE": "MIT alpha text"})
    _dist(site, "beta-lib", "2.0", ["beta/__init__.py", "beta/_native.cp311-win_amd64.pyd"],
          ["License: BSD-3-Clause"], {"LICENSE.txt": "BSD beta text"})
    _dist(site, "ctranslate2", "4.8.2", ["ctranslate2/__init__.py"], ["License: MIT"])
    _dist(site, "gamma", "3.0", ["gamma.py"], ["Classifier: License :: OSI Approved :: ISC License (ISCL)"])
    _dist(site, "unused", "9.9", ["unused/__init__.py"], ["License: MIT"], {"LICENSE": "unused"})
    return site


def test_bundled_is_read_from_the_analysis(fake_site):
    dists = {d.metadata["Name"]: d for d in md.distributions(path=[str(fake_site)])}
    modules, files = tpl.bundled_from_toc(
        pure=[("alpha.core", "x", "PYMODULE"), ("gamma", "x", "PYMODULE")],
        binaries=[("beta\\_native.cp311-win_amd64.pyd", "x", "BINARY")],
        datas=[("config/settings.yaml", "x", "DATA")])
    assert tpl.is_bundled(dists["alpha"], modules, files)
    assert tpl.is_bundled(dists["beta-lib"], modules, files)  # by its binary alone
    assert tpl.is_bundled(dists["gamma"], modules, files)
    assert not tpl.is_bundled(dists["ctranslate2"], modules, files)
    assert not tpl.is_bundled(dists["unused"], modules, files)


def test_the_file_carries_every_licence_text(fake_site, tmp_path):
    dists = list(md.distributions(path=[str(fake_site)]))
    out = tmp_path / "work" / "THIRD-PARTY-LICENSES.txt"
    without = tpl.write_for_analysis(
        out, pure=[("alpha", "x", "PYMODULE"), ("ctranslate2", "x", "PYMODULE"), ("gamma", "x", "PYMODULE")],
        binaries=[("beta/_native.cp311-win_amd64.pyd", "x", "BINARY")], datas=[], dists=dists)
    text = out.read_text(encoding="utf-8")
    assert "4 packages:" in text
    assert "  alpha 1.0: MIT" in text and "  beta-lib 2.0: BSD-3-Clause" in text
    assert "  gamma 3.0: ISC License (ISCL)" in text
    assert "MIT alpha text" in text and "BSD beta text" in text and "Home: https://alpha.invalid" in text
    # ctranslate2's wheel carries no licence file: the copy kept by hand.
    assert "python/ctranslate2-MIT.txt (kept by hand" in text and "SYSTRAN" in text
    assert "unused" not in text
    assert without == ["gamma"]
    assert text.index("alpha 1.0\n") < text.index("beta-lib 2.0\n") < text.index("ctranslate2 4.8.2\n")


def test_the_by_hand_texts_cover_the_packages_without_one():
    for name in ("ctranslate2", "onnxruntime", "rapidocr", "rapidocr-onnxruntime",
                 "espeakng-loader", "flatbuffers", "nvidia-ml-py",
                 "python-speech-features", "tokenizers"):
        assert (ROOT / "licences" / tpl.BY_HAND[name]).is_file(), name


def test_the_generator_runs_on_this_python(tmp_path):
    """Every distribution of the Python running the tests, as the CLI does."""
    out = tmp_path / "all.txt"
    assert tpl.main([str(out)]) == 0
    text = out.read_text(encoding="utf-8")
    names = {d.metadata["Name"] for d in md.distributions() if d.metadata["Name"]}
    assert f"{len({tpl.canonical(n) for n in names})} packages:" in text
    assert "\npytest " in text
    assert "Permission is hereby granted" in text  # pytest's own MIT text


def test_the_spec_writes_and_bundles_the_file():
    spec = (ROOT / "clips-studio.spec").read_text(encoding="utf-8")
    assert "from third_party_licenses import write_for_analysis" in spec
    assert "write_for_analysis(_licences, a.pure, a.binaries, a.datas)" in spec
    assert 'a.datas += [("THIRD-PARTY-LICENSES.txt", str(_licences), "DATA")]' in spec
    assert spec.index("a.datas += [(\"THIRD-PARTY-LICENSES.txt\"") < spec.index("coll = COLLECT(")
    # Standard library only: nothing for the build PC to install.
    source = (SCRIPTS / "third_party_licenses.py").read_text(encoding="utf-8")
    imports = {line.split()[1].split(".")[0] for line in source.splitlines()
               if line.startswith(("import ", "from "))}
    assert imports <= {"__future__", "importlib", "re", "sys", "pathlib"}


# ---- NOTICE, QuickJS and Ollama ----------------------------------------------------

def test_notice_names_the_copyleft_pieces_and_the_talknet_weights():
    notice = (ROOT / "NOTICE").read_text(encoding="utf-8")
    assert "PyAV (av)" in notice and "libx264" in notice and "libx265" in notice
    assert "opencv_videoio_" in notice and "LGPL-2.1-or-later" in notice
    assert "pretrain_TalkSet.model" in notice
    assert "THIRD-PARTY-LICENSES.txt" in notice and "resources/legal/" in notice
    assert chr(0x2014) not in notice[notice.index("Where the licence texts are"):][:800]


def test_quickjs_notice_has_upstreams_copyright_lines():
    fetch = (SCRIPTS / "fetch_quickjs.py").read_text(encoding="utf-8")
    for line in ("Copyright (c) 2017-2026 Fabrice Bellard", "Copyright (c) 2017-2024 Charlie Gordon",
                 "Copyright (c) 2023-2026 Ben Noordhuis", "Copyright (c) 2023-2026 Saúl Ibarra Corretgé"):
        assert line in fetch
    assert 'VERSION = "v0.17.0"' in fetch


@pytest.fixture
def fetch_ollama():
    import importlib

    return importlib.import_module("fetch_ollama")


def test_ollama_zip_is_checked_against_the_published_sha256(fetch_ollama):
    assert fetch_ollama.OLLAMA_VERSION == "v0.32.6"
    assert fetch_ollama.BUILD_SHA256 == "756dd7e41fbde34b8869bd7106d626d913a566cce4d0a95a61aa0579f455ddbc"
    blob = b"some zip"
    assert fetch_ollama.check_archive(blob, hashlib.sha256(blob).hexdigest()) is None
    problem = fetch_ollama.check_archive(blob)
    assert "not the pinned Ollama v0.32.6 build" in problem and hashlib.sha256(blob).hexdigest() in problem


def test_a_wrong_ollama_download_is_never_extracted(tmp_path, monkeypatch, fetch_ollama):
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        z.writestr("ollama.exe", b"not the real one")
    blob = buffer.getvalue()

    class Response(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    monkeypatch.setattr(fetch_ollama, "DEST", tmp_path / "ollama")
    monkeypatch.setattr(fetch_ollama.urllib.request, "urlopen", lambda url, timeout=0: Response(blob))
    assert fetch_ollama.fetch() == 1
    assert not (tmp_path / "ollama" / "ollama.exe").exists()

    monkeypatch.setattr(fetch_ollama, "BUILD_SHA256", hashlib.sha256(blob).hexdigest())
    monkeypatch.setattr(fetch_ollama.check_archive, "__defaults__", (hashlib.sha256(blob).hexdigest(),))
    assert fetch_ollama.fetch() == 0
    assert (tmp_path / "ollama" / "ollama.exe").is_file()


def test_the_parts_inside_ollama_are_named_with_their_licences(tmp_path, monkeypatch, fetch_ollama):
    """Ollama's download carries llama.cpp, LLVM's and mingw-w64's libraries, NVIDIA's and Microsoft's: a new
    version means a look at that list again."""
    parts = (ROOT / "licences" / "Ollama-parts.txt").read_text(encoding="utf-8")
    assert f"Ollama {fetch_ollama.OLLAMA_VERSION} for Windows" in parts
    for words in ("The ggml authors", "Niels Lohmann", "yhirose", "LLVM Exceptions to the Apache 2.0 License", "mingw-w64 project",
                  "Lockless Inc.", "The Go Authors", "NVIDIA CUDA Toolkit End User License", "Microsoft Visual C++"):
        assert words in parts, words
    assert "legal/licences/Ollama-parts.txt" in release_legal.expected_files()
    assert "licences/Ollama-parts.txt" in (ROOT / "NOTICE").read_text(encoding="utf-8")

    # The note beside the runtime points there, also when the runtime was fetched by an older version of the script.
    monkeypatch.setattr(fetch_ollama, "DEST", tmp_path)
    (tmp_path / "ollama.exe").write_bytes(b"")
    (tmp_path / fetch_ollama.STAMP).write_text(fetch_ollama.OLLAMA_VERSION, encoding="utf-8")
    (tmp_path / "README-OLLAMA.txt").write_text("old", encoding="utf-8")
    assert fetch_ollama.fetch() == 0
    assert "licences/Ollama-parts.txt" in (tmp_path / "README-OLLAMA.txt").read_text(encoding="utf-8")


# ---- the LGPL-3.0 libraries and the MIT npm packages without a licence file ------

def test_the_gnu_texts_and_the_npm_mit_texts_ship_in_every_copy():
    """libvips (inside sharp) and the editor's FFmpeg DLLs are LGPL-3.0, whose
    section 4 needs the LGPL-3.0 and GPL-3.0 texts with every copy."""
    folder = ROOT / "licences"
    wanted = release_legal.expected_files()
    lgpl = (folder / "LGPL-3.0.txt").read_text(encoding="utf-8")
    gpl = (folder / "GPL-3.0.txt").read_text(encoding="utf-8")
    assert "GNU LESSER GENERAL PUBLIC LICENSE" in lgpl and "Version 3, 29 June 2007" in lgpl
    assert "6. Revised Versions of the GNU Lesser General Public License." in lgpl
    assert gpl.lstrip().startswith("GNU GENERAL PUBLIC LICENSE") and "Version 3, 29 June 2007" in gpl
    assert "END OF TERMS AND CONDITIONS" in gpl
    owners = {"esbuild": "Evan Wallace", "brotli": "Devon Govett", "dfa": "Devon Govett",
              "fontkit": "Devon Govett"}
    for name, owner in owners.items():
        text = (folder / f"MIT-{name}.txt").read_text(encoding="utf-8")
        assert "Permission is hereby granted, free of charge" in text and "Copyright (c)" in text
        assert owner in text, name
    for name in ["LGPL-3.0.txt", "GPL-3.0.txt"] + [f"MIT-{n}.txt" for n in owners]:
        assert f"legal/licences/{name}" in wanted, name

    notice = (ROOT / "NOTICE").read_text(encoding="utf-8")
    assert "https://github.com/lovell/sharp-libvips/tree/v1.3.4" in notice
    assert notice.count("legal/licences/LGPL-3.0.txt and GPL-3.0.txt") == 2


# ---- libvips's bundled libraries, GSAP, and what the animations download ---------

def test_libvips_notices_ship_as_a_file_not_a_link():
    """sharp-libvips 1.3.4 is the release that builds libvips 8.18.7 for sharp
    0.35.5. Its THIRD-PARTY-NOTICES.md names the licence of every library
    built into libvips-42.dll; it ships in legal/licences, unchanged."""
    name = "sharp-libvips-1.3.4-THIRD-PARTY-NOTICES.md"
    path = ROOT / "licences" / name
    assert tpl_sha256(path) == "6f0d5086e3bcbee12bcdacf5878b31d1104002aeecaeb241d3fff466108082fe"
    text = path.read_text(encoding="utf-8")
    for library in ("libvips", "glib", "librsvg", "pango", "mozjpeg", "zlib-ng"):
        assert f"| {library} " in text, library
    assert f"legal/licences/{name}" in release_legal.expected_files()
    notice = (ROOT / "NOTICE").read_text(encoding="utf-8")
    assert f"legal/licences/{name}" in notice
    assert "sharp-libvips/tree/v8.18.7" not in notice  # that tag does not exist
    assert name in (ROOT / "licences" / "README.txt").read_text(encoding="utf-8")


def tpl_sha256(path):
    import hashlib

    # Hash the text with LF endings, so a CRLF checkout gives the same answer.
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def test_gsap_and_its_licence_are_named():
    notice = " ".join((ROOT / "NOTICE").read_text(encoding="utf-8").split())
    readme = " ".join((ROOT / "licences" / "README.txt").read_text(encoding="utf-8").split())
    for text in (notice, readme):
        assert "GSAP 3.14.2 and 3.15.0" in text
        assert "GSAP Standard License" in text and "https://gsap.com/standard-license" in text
        assert "not open source" in text


def test_notice_and_the_store_sheets_say_the_same_about_downloads():
    """The bundling review's M1: NOTICE said nothing is downloaded while the
    Store sheet's own 10.2.2 note says a catalog block's code is. Both now say
    exactly what is downloaded, and when."""
    def flat(name):
        return " ".join((ROOT / name).read_text(encoding="utf-8").split())

    said = ("the built-in animations need no download. Only when the person picks an animation "
            "from HyperFrames' online catalog does the app download that animation's HTML and JS "
            "(with its CSS and a short preview video) and render it in the bundled headless Chrome.")
    for name in ("NOTICE", "docs/msstore-submission-sheet.md", "docs/MSSTORE.md"):
        text = flat(name)
        assert said in text, name
        assert "Nothing executable is downloaded" not in text and "Nothing of theirs is downloaded" not in text
    assert flat("docs/msstore-submission-sheet.md").count("10.2.2") >= 2
