"""What the Microsoft Store package must declare, checked in the package.

    problems = check_appx(Path("release/Clips Kitty 3.1.0.appx"))

runFullTrust (electron-builder's template) and the microphone, for AI Chat's
microphone button: speech becomes text on this PC and is never uploaded.
electron-builder 24 has no setting for capabilities, so ui/build/appxManifest.cjs
adds the microphone when the manifest is written (electron-builder.yml
`appxManifestCreated`). scripts/build_msix.py calls this on the finished
package, so a manifest that lost it fails the build instead of a Store
review, or a microphone that silently never opens.
"""

from __future__ import annotations

import re
import zipfile
from pathlib import Path

# (element, Name) pairs the manifest must hold.
REQUIRED = (("Capability", "runFullTrust"), ("DeviceCapability", "microphone"))


def missing(manifest: str) -> list[str]:
    """The required capabilities a manifest's text lacks, by name."""
    out = []
    for element, name in REQUIRED:
        pattern = rf'<(?:\w+:)?{element}\s+Name="{re.escape(name)}"\s*/>'
        if not re.search(pattern, manifest):
            out.append(name)
    return out


def check_appx(appx: Path) -> list[str]:
    """Plain lines for what the package's AppxManifest.xml is missing."""
    with zipfile.ZipFile(appx) as z:
        try:
            manifest = z.read("AppxManifest.xml").decode("utf-8")
        except KeyError:
            return [f"{Path(appx).name} has no AppxManifest.xml."]
    return [f"{Path(appx).name} does not declare the {name} capability in AppxManifest.xml."
            for name in missing(manifest)]
