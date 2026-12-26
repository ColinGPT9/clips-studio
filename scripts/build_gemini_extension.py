"""Pack the Gemini CLI extension as a small file for the GitHub release.

`gemini extensions install https://github.com/ColinGPT9/clips-studio` takes the
newest release, not the main branch. It looks there for an attached file whose
name starts with "win32.". Without one it takes the only file attached, which is
Clips Kitty's setup program, and fails. So this zip goes on every release, next
to the setup (docs/RELEASING.md).

    py scripts/build_gemini_extension.py          # release/win32.clips-kitty-gemini.zip
"""

import argparse
import json
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAME = "win32.clips-kitty-gemini.zip"

# gemini-extension.json has to sit at the top. Gemini CLI reads skills/ by itself,
# so every skill goes in with all its pages.
SKILLS = sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / "skills").rglob("*")
                if p.is_file() and "__pycache__" not in p.parts)
FILES = ("gemini-extension.json", "integrations/gemini/start-mcp.js", *SKILLS, "LICENSE")


def build(out_dir: Path) -> Path:
    """Write the zip. The same files always give the same bytes."""
    manifest = json.loads((ROOT / "gemini-extension.json").read_text(encoding="utf-8"))
    out_dir.mkdir(parents=True, exist_ok=True)
    target = out_dir / NAME
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as pack:
        for name in FILES:
            data = (ROOT / name).read_bytes()
            if b"\0" not in data:  # text: a Windows checkout's line endings don't change the file
                data = data.replace(b"\r\n", b"\n")
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            pack.writestr(info, data)
    print(f"{target}  ({target.stat().st_size:,} bytes, extension {manifest['version']})")
    return target


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=ROOT / "release", help="folder to write to (default: release)")
    build(parser.parse_args().out)
