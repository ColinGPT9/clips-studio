"""espeak-ng's data, in a folder espeak-ng can open.

Both voices turn text into sounds with espeak-ng before they speak: Piper
through its own espeakbridge, the built-in Kokoro voice through
espeakng_loader. Each reads a data folder that ships inside its package, so
inside the install folder. espeak-ng cannot open that folder when its path has
a letter outside English (a Windows user name like José or Олександр puts one
in the default install path). It then prints "Error processing file
'...phontab'" and ends the whole engine process: no Python exception, nothing
to catch, every job gone.

So before either voice loads, the data folder's path is checked. An English
path is used as it is, which is every install today that works. Otherwise the
folder (about 15-20 MB) is copied once into an English-only folder under
ProgramData and that copy is passed in. If even that fails, the voice refuses
with a plain message instead of letting espeak-ng end the engine.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import threading
from pathlib import Path

from voice.base import VoiceError

PATH_MESSAGE = (
    "The voice can't start because the Clips Kitty folder path has non-English "
    "letters. Install Clips Kitty in a folder like C:\\ClipsKitty and try again."
)

# Written last into a finished copy, holding the source's fingerprint: a copy
# without it (cut off half way) or with another one (a new version's data) is
# made again.
_MARKER = ".clips-kitty-copy"

_lock = threading.Lock()
_ready: dict[str, Path] = {}


def _home() -> Path | None:
    """An English-only folder the copies can live in, or None."""
    candidates = [os.environ.get("PROGRAMDATA"), os.environ.get("ALLUSERSPROFILE")]
    if os.name == "nt":
        candidates.append("C:\\ProgramData")
    for root in candidates:
        if root and root.isascii():
            return Path(root) / "Clips Kitty" / "espeak-ng-data"
    # The temp folder the engine started with, not its own per-run one
    # (core/apptemp.py), which is emptied after every run.
    from core.apptemp import system_temp

    tmp = system_temp()
    if tmp.isascii():
        return Path(tmp) / "clips-kitty-espeak-ng-data"
    return None


def _fingerprint(source: Path) -> str:
    """Names and sizes of every file in the data folder, hashed."""
    h = hashlib.sha256()
    for path in sorted(p for p in source.rglob("*") if p.is_file()):
        rel = path.relative_to(source).as_posix()
        h.update(f"{rel}\0{path.stat().st_size}\n".encode())
    return h.hexdigest()[:16]


def _finished(folder: Path, stamp: str) -> bool:
    try:
        return (folder / _MARKER).read_text(encoding="ascii").strip() == stamp
    except (OSError, UnicodeDecodeError):
        return False


def _copy(source: Path, label: str) -> Path:
    home = _home()
    if home is None:
        raise OSError("no folder with an English-only path to copy into")
    stamp = _fingerprint(source)
    target = home / f"{label}-{stamp}"
    if _finished(target, stamp):
        return target
    home.mkdir(parents=True, exist_ok=True)
    work = home / f".{label}-{stamp}-{os.getpid()}"
    shutil.rmtree(work, ignore_errors=True)
    shutil.copytree(source, work)
    (work / _MARKER).write_text(stamp, encoding="ascii")
    shutil.rmtree(target, ignore_errors=True)
    try:
        os.replace(work, target)
    except OSError:
        # Another engine finished the same copy first: use it.
        shutil.rmtree(work, ignore_errors=True)
        if not _finished(target, stamp):
            raise
    return target


def usable(source: Path | str, label: str) -> Path | None:
    """The data folder to pass to espeak-ng, or None to keep the default.

    None when `source` is already an English path (or is not there, which
    espeak-ng reports on its own): the voice then loads exactly as before.
    Raises VoiceError with PATH_MESSAGE when no usable copy can be made.
    """
    source = Path(source)
    if str(source).isascii() or not source.is_dir():
        return None
    with _lock:
        key = f"{label}|{source}"
        if key not in _ready:
            try:
                _ready[key] = _copy(source, label)
            except Exception as e:
                raise VoiceError(PATH_MESSAGE, "failed") from e
        return _ready[key]


def piper_dir() -> Path | None:
    """For PiperVoice.load(espeak_data_dir=...), or None for its default."""
    try:
        from piper.phonemize_espeak import ESPEAK_DATA_DIR
    except Exception:
        return None
    return usable(ESPEAK_DATA_DIR, "piper")


def kokoro_config():
    """For kokoro_onnx's espeak_config=..., or None for its default."""
    try:
        import espeakng_loader
        from kokoro_onnx import EspeakConfig
    except Exception:
        return None
    data = usable(espeakng_loader.get_data_path(), "kokoro")
    return None if data is None else EspeakConfig(data_path=str(data))
