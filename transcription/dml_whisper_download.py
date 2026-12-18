"""Download the speech model AMD and Intel cards use (Whisper on DirectML).

NVIDIA PCs get Whisper large-v3-turbo inside the installer (CTranslate2 on
CUDA). AMD and Intel cards run the same model through DirectML from our own
ONNX export (transcription/dml_whisper.py), which is too big to put in every
installer for the few PCs that need it. So it downloads here, on the
person's click, from the project's Hugging Face payload repository.

- The six files, their sizes and SHA-256 are pinned below (MANIFEST). A file
  is moved into the model folder only after its size and SHA-256 match.
- A download writes to "<name>.part" next to its final name. A cut or
  cancelled download keeps that file, and the next try asks the server for
  the rest (an HTTP Range request) rather than starting again.
- Only offered where Whisper would really use it: gpu_backend() says
  DirectML on an AMD/Intel card, or DirectML is forced
  (CLIPS_KITTY_GPU_BACKEND=directml). NVIDIA and CPU-only PCs never see it.
- The transcriber looks for the files at the start of every job, so the next
  job after the download uses the card; no restart is needed.

CLIPS_KITTY_WHISPER_ONNX_URL replaces the address (https, or http only to
this PC, for tests).
"""

from __future__ import annotations

import errno
import hashlib
import http.client
import logging
import os
import shutil
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

log = logging.getLogger(__name__)

# The export, as published to the payload repository. The upload waits for the
# developer's go, so until then this address answers 404 (said plainly below).
BASE_URL = ("https://huggingface.co/ColinGPT9/clips-studio-releases/resolve/main/"
            "models/whisper-onnx/large-v3-turbo-fp16-v1/")
ENV_URL = "CLIPS_KITTY_WHISPER_ONNX_URL"
# The same names as transcription/dml_whisper's, kept here so this module
# loads without numpy (the CI's light install); a test holds them equal.
ENV_DIR = "CLIPS_KITTY_WHISPER_ONNX_DIR"
MODEL_NAME = "large-v3-turbo"

# (file, size in bytes, SHA-256): the fp16 export of openai/whisper-large-v3-turbo
# made for phase 1 (the export folder on the build machine, research notes).
MANIFEST: tuple[tuple[str, int, str], ...] = (
    ("encoder.onnx", 1_285_398_872, "3b2d8335e23d2077bb01dc898a485541528a010ca1189055d067367531fa1a7d"),
    ("decoder.onnx", 343_955_281, "742c39b0ae7992a7ec4a08091981f96796038002f65863c1248dc93a6458d2f7"),
    ("decoder_with_past.onnx", 317_726_694, "dc2f1722c5e05c4a2f07c108d85dbf7ee8ea5db0a30b45a3dbabfb636de99244"),
    ("tokenizer.json", 2_710_337, "297b13372ac43916285644fb9687add3cc62ee2a1adb60da3dc25cc94c1871fd"),
    ("preprocessor_config.json", 340, "7ccc62c6f2765af1f3b46c00c9b5894426835a05021c8b9c01eecb6dfb542711"),
    ("generation_config.json", 3_772, "cce11bfe3aaa6ae9e072ea2637caaec8795e68d9b67e655a5af16ee509681a4c"),
)
TOTAL_BYTES = sum(size for _name, size, _sha in MANIFEST)   # 1,949,795,296: "1.95 GB"
CHUNK = 1024 * 1024
# Free space asked for on top of what is still to come, so the download never
# fills the drive to the last byte.
SPARE_BYTES = 200 * 1000 * 1000
TIMEOUT = 30.0
_LOOPBACK = ("127.0.0.1", "localhost", "::1")

# The words a person sees.
NOT_THERE = ("The speech model's files aren't at their download address yet. Try again later; if it keeps "
             "happening, send a report from Feedback.")
OFFLINE = "Couldn't reach the download. Check your internet connection and try again; it carries on where it stopped."
CANCELLED = "Download cancelled. Downloading again carries on where it stopped."
TRY_AGAIN = "Try again; if it happens again, send a report from Feedback."


class DownloadError(Exception):
    """A download that stopped. The message is for the person."""


class Cancelled(Exception):
    pass


def size_text(n: int) -> str:
    return f"{n / 1e9:.2f} GB" if n >= 1e9 else f"{n / 1e6:.0f} MB" if n >= 1e6 else f"{max(1, round(n / 1e3))} KB"


# ---- where, and what is there -----------------------------------------------------


def target_dir(config: dict | None = None) -> Path:
    """Where the download goes: <data>/models/whisper-onnx/large-v3-turbo, the
    folder dml_whisper.onnx_dir() uses when nothing else is set."""
    from core.paths import resolve_data_dir

    return resolve_data_dir(config or {}) / "models" / "whisper-onnx" / MODEL_NAME


def missing(folder: Path) -> list[tuple[str, int, str]]:
    """The manifest's files not in `folder` at their size."""
    out = []
    for name, size, sha in MANIFEST:
        try:
            ok = (Path(folder) / name).stat().st_size == size
        except OSError:
            ok = False
        if not ok:
            out.append((name, size, sha))
    return out


def bytes_left(folder: Path) -> int:
    """What is still to download into `folder`: the missing files, less what
    their .part files already hold (a cut or cancelled download carries on)."""
    left = 0
    for name, size, _sha in missing(folder):
        try:
            have = (Path(folder) / f"{name}.part").stat().st_size
        except OSError:
            have = 0
        left += size - min(have, size)
    return left


def base_url() -> str:
    """The folder address the files are under: CLIPS_KITTY_WHISPER_ONNX_URL,
    else BASE_URL. https, or http only to this PC."""
    url = str(os.environ.get(ENV_URL) or "").strip() or BASE_URL
    parts = urllib.parse.urlsplit(url)
    local = parts.scheme == "http" and parts.hostname in _LOOPBACK
    if parts.scheme != "https" and not local:
        raise DownloadError(f"{ENV_URL} must be an https address (or http to this PC).")
    return url if url.endswith("/") else url + "/"


def offered(config: dict | None = None) -> tuple[bool, str]:
    """(offer the download?, the card's name). Yes only where Whisper would use
    DirectML first: the whisper settings left on auto, and gpu_backend() on
    DirectML for an AMD/Intel card, or DirectML forced. An NVIDIA card whose
    CUDA cannot run is not offered it: its CUDA is tried first."""
    whisper = (config or {}).get("whisper") or {}
    if str(whisper.get("device") or "auto") != "auto":
        return False, ""
    if str(whisper.get("model") or "auto") not in ("auto", "large-v3-turbo"):
        return False, ""
    try:
        from core import gpu

        kind, reason, _index = gpu.gpu_backend(config)
        if kind != "directml":
            return False, ""
        forced = gpu.backend_preference(config) == "directml"
    except Exception:
        return False, ""
    if not forced and "nvidia" in str(reason).lower():
        return False, ""
    return True, str(reason)


def _custom_folder(config: dict | None) -> Path | None:
    """The folder the transcriber reads when someone set their own
    (CLIPS_KITTY_WHISPER_ONNX_DIR or whisper.onnx_dir), else None."""
    from transcription import dml_whisper

    folder = dml_whisper.onnx_dir(config)
    return None if folder == target_dir(config) else folder


# ---- one file ---------------------------------------------------------------------


class _HttpsOnly(urllib.request.HTTPRedirectHandler):
    """Hugging Face sends file downloads on to its CDN: followed only to https."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl).scheme != "https":
            raise urllib.error.HTTPError(newurl, code, "refused a redirect away from https", headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url: str, start: int):
    local = urllib.parse.urlsplit(url).scheme == "http"
    opener = urllib.request.build_opener(*([] if local else [_HttpsOnly()]))
    headers = {"User-Agent": "ClipsKitty"}
    if start:
        headers["Range"] = f"bytes={start}-"
    return opener.open(urllib.request.Request(url, headers=headers), timeout=TIMEOUT)


def _open_part(path: Path, mode: str):
    """The .part file (a seam for the tests' full-disk check)."""
    return open(path, mode)


def _hash_existing(part: Path, h, cancel: threading.Event) -> None:
    with open(part, "rb") as f:
        while chunk := f.read(CHUNK):
            if cancel.is_set():
                raise Cancelled()
            h.update(chunk)


def fetch_file(url: str, folder: Path, name: str, size: int, sha: str, *, cancel: threading.Event,
               on_bytes=lambda n: None) -> None:
    """Download one file to folder/name.part, carrying on from what that file
    already has, and move it to folder/name once its size and SHA-256 match.
    on_bytes(n) is told of each n bytes written. Raises Cancelled, or the
    network or disk error as it happened, or DownloadError for a damaged file."""
    part = folder / f"{name}.part"
    final = folder / name
    have = part.stat().st_size if part.exists() else 0
    if have > size:
        part.unlink()
        have = 0
    h = hashlib.sha256()
    if have:
        _hash_existing(part, h, cancel)
        if have == size and h.hexdigest() != sha:
            # A full-size .part that fails its check is junk (an old or broken
            # file): dropped, and the file downloaded again in this same click.
            log.warning("%s.part was full size but damaged; downloading it again", name)
            part.unlink(missing_ok=True)
            on_bytes(-have)
            have = 0
            h = hashlib.sha256()
    if have < size:
        resp = _open(url, have)
        try:
            status = getattr(resp, "status", None) or resp.getcode()
            content_range = resp.headers.get("Content-Range") or ""
            if have and not (status == 206 and content_range.startswith(f"bytes {have}-")):
                # The server sent the whole file, not the rest: start over.
                on_bytes(-have)
                have = 0
                h = hashlib.sha256()
            with _open_part(part, "ab" if have else "wb") as out:
                while True:
                    if cancel.is_set():
                        raise Cancelled()
                    # read1: what has arrived, up to CHUNK, so Cancel and the bar move promptly.
                    chunk = resp.read1(CHUNK)
                    if not chunk:
                        break
                    if have + len(chunk) > size:
                        raise DownloadError(f"{name} is bigger than it should be")
                    out.write(chunk)
                    h.update(chunk)
                    have += len(chunk)
                    on_bytes(len(chunk))
        finally:
            resp.close()
    if have != size:
        # The connection ended early: kept, so the next try carries on.
        raise ConnectionError(f"{name}: the download ended at {have} of {size} bytes")
    if h.hexdigest() != sha:
        part.unlink(missing_ok=True)
        on_bytes(-have)
        raise DownloadError(f"{name} arrived damaged (it didn't match its check), so it was removed. Try again.")
    os.replace(part, final)


# ---- the job ----------------------------------------------------------------------


class Download:
    """The one speech-model download: its thread, its state and its Cancel."""

    def __init__(self):
        self._lock = threading.Lock()
        self._cancel = threading.Event()
        self._thread: threading.Thread | None = None
        self.state = self._fresh("idle")

    @staticmethod
    def _fresh(status: str) -> dict:
        return {"status": status, "completed": 0, "total": TOTAL_BYTES, "file": None, "error": None,
                "done": status not in ("starting", "downloading")}

    def snapshot(self) -> dict:
        with self._lock:
            return dict(self.state)

    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self, folder: Path) -> bool:
        """Start downloading into `folder`; False when one is already running."""
        with self._lock:
            if self.running():
                return False
            self._cancel.clear()
            self.state = self._fresh("starting")
            self._thread = threading.Thread(target=self._run, args=(Path(folder),), name="speech-model-download",
                                            daemon=True)
            self._thread.start()
            return True

    def cancel(self) -> bool:
        if not self.running():
            return False
        self._cancel.set()
        return True

    def wait(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def _set(self, **fields) -> None:
        with self._lock:
            self.state.update(fields)

    def _add(self, n: int) -> None:
        with self._lock:
            self.state["completed"] = max(0, self.state["completed"] + n)

    def _run(self, folder: Path) -> None:
        try:
            self._download(folder)
            self._set(status="done", done=True, file=None, completed=TOTAL_BYTES)
        except Cancelled:
            self._set(status="cancelled", done=True, error=CANCELLED)
        except Exception as e:  # every failure ends in a message, never a stuck bar
            self._set(status="error", done=True, error=failure_message(e))

    def _download(self, folder: Path) -> None:
        url = base_url()
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise _saving(e) from e
        todo = missing(folder)
        # Bytes already here: finished files, and the start of a cut download.
        done = TOTAL_BYTES - bytes_left(folder)
        self._set(status="downloading", done=False, completed=done)
        needed = TOTAL_BYTES - done
        if needed:
            free = shutil.disk_usage(folder).free
            if free < needed + SPARE_BYTES:
                raise DownloadError(
                    f"Not enough free space: the speech model needs {size_text(needed)} more and the drive has "
                    f"{size_text(free)} free. Free up some space and try again.")
        for name, size, sha in todo:
            self._set(file=name)
            try:
                fetch_file(url + urllib.parse.quote(name), folder, name, size, sha, cancel=self._cancel,
                           on_bytes=self._add)
            except (Cancelled, DownloadError):
                raise
            except (OSError, http.client.HTTPException) as e:
                log.warning("Couldn't download %s: %s", name, e)
                raise
        left = missing(folder)
        if left:
            raise DownloadError(f"{left[0][0]} is still missing after the download. {TRY_AGAIN}")


def _saving(error: OSError) -> DownloadError:
    return DownloadError(failure_message(error) if _is_disk_full(error)
                         else f"Couldn't save the speech model in Clips Kitty's model folder. {TRY_AGAIN}")


def _is_disk_full(error: BaseException) -> bool:
    return isinstance(error, OSError) and (error.errno == errno.ENOSPC or getattr(error, "winerror", None) in (39, 112))


def failure_message(error: BaseException) -> str:
    """What went wrong, in words a person can act on. The error's own text
    goes to the log only."""
    if isinstance(error, DownloadError):
        return str(error)
    from plugins import sources

    kind = sources.failure(error)
    if kind == sources.DISK:
        return (f"This PC's disk filled up during the download (the speech model is {size_text(TOTAL_BYTES)}). "
                "Free up some space and try again; it carries on where it stopped.")
    if kind == sources.GONE:
        return NOT_THERE
    if kind == sources.OFFLINE:
        return OFFLINE
    log.warning("Speech model download failed: %r", error)
    return f"The download stopped. {TRY_AGAIN}"


JOB = Download()


def status(config: dict | None = None, job: Download | None = None) -> dict:
    """What the Settings row and the setup wizard show."""
    job = job or JOB
    show, card = offered(config)
    folder = target_dir(config)
    custom = _custom_folder(config)
    left = missing(folder)
    to_fetch = bytes_left(folder) if left else 0
    if custom is not None:
        from transcription import dml_whisper

        # Someone keeps the files in their own folder: nothing to download here.
        installed = not dml_whisper.missing_files(custom)
        show = False
    else:
        installed = not left
    return {
        "offered": bool(show),
        "installed": installed,
        "card": card,
        "folder": str(custom or folder),
        "size_bytes": TOTAL_BYTES,
        "size_text": size_text(TOTAL_BYTES),
        # What a download would still fetch: a cut or cancelled one carries
        # on, so this is less than the full size once it has started.
        "missing_bytes": to_fetch,
        "missing_text": size_text(to_fetch) if to_fetch else "",
        "download": job.snapshot(),
    }


def start(config: dict | None = None, job: Download | None = None) -> dict:
    """The Download button. Refused where it isn't offered (an NVIDIA or
    CPU-only PC), so nothing downloads there by accident."""
    job = job or JOB
    info = status(config, job)
    if not info["offered"]:
        raise DownloadError("This PC doesn't use the graphics-card speech model, so there is nothing to download.")
    if info["installed"]:
        return {"started": False, "installed": True}
    already = not job.start(target_dir(config))
    return {"started": True, "already": already}
