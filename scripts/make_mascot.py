"""Write the Clips Kitty mascot PNGs and the Windows icon.

    python scripts/make_mascot.py              # into the repo (below)
    python scripts/make_mascot.py --out DIR    # all three files into DIR instead

Outputs:
    docs/brand/mascot.png        full body — README, website, merch base
    docs/brand/mascot-head.png   head only — what the icon is cut from
    ui/build/icon.ico            multi-size Windows icon for the installer

The artwork itself lives in `video/mascot_art.py` — edit the numbers there and
re-run this. It moved out of here because `scripts/` is not packaged into the
frozen build, and `video/outro.py` needs the same geometry at runtime to
animate Clippy for the end card. One source, three consumers.
"""

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from video.mascot_art import render_full, render_head  # noqa: E402

BRAND = ROOT / "docs" / "brand"
UI_BUILD = ROOT / "ui" / "build"
ICON_SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]


def write(brand: Path = BRAND, ui_build: Path = UI_BUILD) -> dict[str, Path]:
    """Draw the three files into brand/ and ui_build/; returns where each went."""
    brand, ui_build = Path(brand), Path(ui_build)
    brand.mkdir(parents=True, exist_ok=True)
    ui_build.mkdir(parents=True, exist_ok=True)
    out = {"mascot.png": brand / "mascot.png",
           "mascot-head.png": brand / "mascot-head.png",
           "icon.ico": ui_build / "icon.ico"}
    render_full().save(out["mascot.png"])
    head = render_head()
    head.save(out["mascot-head.png"])
    head.save(out["icon.ico"], format="ICO", sizes=ICON_SIZES)
    return out


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--out", type=Path, help="write all three files into this folder instead")
    args = parser.parse_args(argv)
    out = write(args.out, args.out) if args.out else write()
    for path in out.values():
        print(f"  wrote {path}")


if __name__ == "__main__":
    main()
