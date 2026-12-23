"""Where this install keeps downloads, clips and the database.

Deliberately dependency-free — stdlib only. It lived in main.py, which meant
answering "where does data go?" required importing the entire pipeline:
numpy, OpenCV, PyTorch. That is a heavy question for a simple answer, and it
made the rule impossible to test without a GPU-sized environment.
"""

import json
import os
import re
import shutil
import stat
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent


def _resolve_unmoved(raw: Path) -> Path:
    """The absolute directory for this install's data.

    `data_dir` ships as the relative path "data", and it used to be resolved
    against the CURRENT WORKING DIRECTORY. In a checkout that quietly means
    "wherever you happened to run python from". In an installed copy it is
    worse: Electron spawns the engine without setting a working directory, so
    a creator's videos could land inside Program Files, which is not writable
    without admin — the first download simply fails.

    An absolute path in settings.yaml is always honoured: someone pointing
    data_dir at a big second drive means it. A relative one resolves against
    a stable base instead — per-user app data for an installed build, the
    repo folder for a checkout.
    """
    if raw.is_absolute():
        return raw

    if getattr(sys, "frozen", False):
        # Installed: per-user, writable, and survives reinstalling the app.
        #
        # "Clips Studio" is NOT a leftover. The app was renamed to Clips Kitty
        # in 1.1.3, and this folder deliberately kept the old name: it is where
        # every existing user's library, settings, creator profiles and clips
        # already live. Renaming it makes an upgrade look like a factory reset.
        # No user ever sees this string. Leave it.
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        return base / "Clips Studio" / raw

    # Checkout: next to the code, not next to the terminal.
    return _REPO_ROOT / raw


def resolve_config_file(config: dict, raw: str | Path, settings_path: Path | None = None) -> Path:
    """A path from settings.yaml that names a FILE, resolved the same way
    resolve_data_dir() resolves the data directory.

    Same bug, different value: `upload.client_secret` ships as the relative
    "config/client_secret.json" and was passed straight to Path(), so it
    resolved against the current working directory. Electron does not set one,
    so an installed build looked for the file in whatever directory it happened
    to inherit and reported it missing when it was sitting right there.

    Absolute wins. Otherwise try the places it could sensibly live, and if
    none of them has it, return the data-dir candidate so the "missing file"
    message names somewhere the user can actually write to.
    """
    raw = Path(str(raw))
    if raw.is_absolute():
        return raw

    candidates = []
    if settings_path is not None:
        candidates.append(Path(settings_path).resolve().parent / raw)
    data_candidate = resolve_data_dir(config) / raw
    candidates.append(data_candidate)
    candidates.append(_REPO_ROOT / raw)

    for candidate in candidates:
        if candidate.exists():
            return candidate
    return data_candidate


def user_config_path(bundled: Path) -> Path:
    """The settings.yaml this install should READ AND WRITE.

    `bundled` is the copy that ships with the app. In a checkout that is the
    file in the repo and there is nothing to decide: editing it is the point,
    and it is already under version control.

    An installed build is different. The bundled copy sits inside the
    installation directory, and the app writes to it — switching the model
    rewrites the `model:` line, and saving settings rewrites the file. That
    only works because the NSIS installer happens to install per-user, into a
    directory that happens to be writable. A per-machine install puts it under
    Program Files, and an MSIX package makes it read-only outright; in both
    cases changing the model fails, which looks like the setting not sticking
    rather than a permissions error.

    So an installed build keeps its settings beside its data, in the same
    per-user location resolve_data_dir() already chose for downloads and the
    database. The bundled file becomes what it is packaged as: read-only
    defaults.

    Seeding is what makes this safe to ship into existing installs. On first
    use the bundled copy — which for an already-installed creator is the one
    they have been editing — is copied out rather than ignored, so an upgrade
    carries their settings across instead of silently resetting them.
    """
    if not getattr(sys, "frozen", False):
        return bundled

    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    # Same folder as resolve_data_dir, and kept under the pre-1.1.3 name for
    # the same reason — see the note there before changing it.
    user_copy = base / "Clips Studio" / bundled.name

    if not user_copy.exists():
        try:
            user_copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(bundled, user_copy)
        except OSError:
            # Nothing writable to fall back to, so keep using the bundled file.
            # Reads still work; a write will fail with the error it would have
            # failed with anyway, rather than this function inventing a new one.
            return bundled

    end_card_off_once(user_copy)
    return user_copy


# Beside an installed build's own settings.yaml once its end card has been
# switched off for the new default (end_card_off_once).
END_CARD_OFF_MARKER = "end-card-switched-off.txt"


def end_card_off_once(settings: Path) -> bool:
    """Switch the end card off once in an existing install's own settings.

    The end card is off by default from the release after 2.1.0. An installed
    build reads its own copy of settings.yaml, seeded from the one it first
    shipped with, and copies seeded since 1.2.0 say `outro: true`. The new
    default alone would leave all of them adding the card, so that one value is
    set to false here, once. The marker beside the file records that it was
    done, so turning the card back on in Settings afterwards sticks.

    Only the value changes: comments, line endings and every other setting are
    kept as they are. Returns True when the file was changed. A file that
    can't be read or written is left alone, and tried again at the next start.
    """
    marker = settings.with_name(END_CARD_OFF_MARKER)
    if marker.exists():
        return False
    try:
        text = settings.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError):
        return False
    # Indented: clips.outro, never a top-level key of the same name.
    new, n = re.subn(r"(?im)^([^\S\n]+outro:[^\S\n]*)(?:true|yes|on)\b", r"\g<1>false", text, count=1)
    try:
        if n:
            tmp = settings.with_name(settings.name + ".end-card-off.tmp")
            tmp.write_bytes(new.encode("utf-8"))
            os.replace(tmp, settings)
        marker.write_text(
            "Clips Kitty switched the end card off here once, when it stopped being on by\n"
            "default. Settings > Branding turns it back on, and that choice is kept.\n",
            encoding="utf-8")
    except OSError:
        return False
    return bool(n)


def safe_name(name: str) -> str | None:
    """`name` if it is a plain filename, otherwise None.

    For values that are STORED and later used to build a path — an asset
    filename inside a saved branding profile, a voice id from settings. Those
    are meant to name one file in one folder, and nothing checked that they
    did. `asset_dir / "../../../../Windows/System32/x"` is a perfectly valid
    Path expression, and the result was handed to FFmpeg as an input.

    Rejects, in order of how they bite:

    * separators and NUL — the traversal itself
    * "." and ".." — the same thing, spelled shorter
    * absolute paths, including "C:" drive-relative ones on Windows
    * a leading "-" — not traversal at all, but these names are also passed
      to piper and ffmpeg as arguments, where "-foo" becomes a FLAG rather
      than a filename. Same class of bug, different consequence.

    NOT for paths a user picks in a file dialog: importing any video and
    exporting to any folder are the point of the app, and those are already
    the user's own files. This is for values that arrive as data.
    """
    if not name or name in (".", ".."):
        return None
    if "/" in name or "\\" in name or "\x00" in name:
        return None
    if name.startswith("-"):
        return None
    if os.path.isabs(name) or (len(name) > 1 and name[1] == ":"):
        return None
    return name


def picked_file(
    raw: str, allowed_suffixes: tuple[str, ...]
) -> tuple[Path, str, os.stat_result] | None:
    """A file the user chose in a dialog, or None if the request isn't one.

    The complement to safe_name(). Importing any video from anywhere on your
    own disk is the whole point of the local-file feature, so there is no
    directory to confine these to and no allowlist of names to check against.
    What can be checked is that the request describes an ordinary local file
    of a kind this app can actually open:

    * resolved, so `..` segments are collapsed before anything acts on it
    * a real regular file, not a directory, device or dangling symlink
    * a local path, not a `\\\\server\\share` UNC one — the desktop app's file
      dialog never produces those, and honouring them would let anything that
      can reach the API pull files off the network shares this machine can see
    * one of `allowed_suffixes`, so the endpoint that wants an image cannot be
      talked into probing something else

    Returns everything a caller needs so that none of them has to touch the
    filesystem again with a user-derived value: the resolved path, the
    **suffix constant that matched** — taken from `allowed_suffixes`, not from
    the name on disk, so a filename built from it can only ever end in one of
    the extensions this endpoint accepts — and the stat already taken here.
    An earlier version returned only the path, and every caller went on to
    call .stat(), .resolve() and .suffix for itself; that is how one validated
    path turned into seven separate places handling untrusted input.

    The single os.stat also closes the gap between "does it exist" and "is it
    a regular file", which two calls left open.

    None of this makes an arbitrary path safe in the abstract; it makes these
    endpoints do only the narrow thing they advertise. The rest of the
    guarantee is that the API binds 127.0.0.1 and the path is chosen by a
    native file dialog, not typed by a stranger.
    """
    if not raw or "\x00" in raw:
        return None
    if raw.startswith("\\\\") or raw.startswith("//"):
        return None
    # These two lines are the irreducible part, and CodeQL flags both as
    # py/path-injection: resolving and stat-ing a path that came from the
    # request is precisely what "open the file the user picked" means. They
    # are dismissed in code scanning rather than suppressed here, because
    # GitHub does not honour suppression comments in source.
    try:
        path = Path(raw).resolve()
        st = path.stat()
    except (OSError, ValueError, RuntimeError):
        return None
    if not stat.S_ISREG(st.st_mode):
        return None

    lowered = path.name.lower()
    for suffix in allowed_suffixes:
        if lowered.endswith(suffix):
            return path, suffix, st
    return None


def local_video_id(src: Path, src_stat) -> str:
    """The video id a file on this PC gets, whichever way it comes in (POST
    /videos/local, a watched folder): its resolved path, size and modified
    time (picked_file's), so bringing the same file in again reuses its
    downloads/ entry. AI Chat finds an import's job by it, too.

    usedforsecurity=False because this is a naming scheme, not a defence:
    nothing trusts it, and collisions cost a duplicate import rather than
    anything worse. Saying so explicitly keeps the security scanners from
    reading it as a weak digest."""
    import hashlib

    return "local_" + hashlib.md5(
        f"{src}|{src_stat.st_size}|{int(src_stat.st_mtime)}".encode(),
        usedforsecurity=False,
    ).hexdigest()[:12]


def inside(base, name) -> Path | None:
    """`base` joined with `name`, or None when the result would leave `base`.

    For a name that arrives as data (a route's parameter, a request body) and
    is meant to name one thing in one of the app's own folders. The joined path
    is normalised and then checked to start with `base` (made absolute) plus a
    separator: that guard is the one CodeQL recognises for py/path-injection,
    so the path returned here, and anything built from it, is clean to it. A
    check that
    only answers True or False (within()) leaves the caller's own value
    tainted; use the path this returns instead of the one passed in.
    """
    if name is None:
        return None
    root = os.path.normpath(os.path.abspath(str(base)))
    joined = os.path.normpath(os.path.join(root, str(name)))
    if joined.startswith(root + os.sep):
        return Path(joined)
    return None


def within(base: Path, candidate: Path) -> bool:
    """True when `candidate` really sits inside `base`, symlinks resolved.

    The belt to safe_name()'s braces: it answers the question about the final
    path rather than about the string it was built from, so it still holds if
    a name gets through by some route this file has not thought of.
    """
    try:
        candidate.resolve().relative_to(base.resolve())
        return True
    except (ValueError, OSError):
        return False


# What a downloaded source can be called. yt-dlp names the file with the
# extension it actually produced: "merge_output_format: mp4" only applies when
# separate video and audio streams had to be merged, so a single-file download
# keeps its own container.
_SOURCE_EXTS = (".mp4", ".mkv", ".webm", ".mov", ".m4v", ".flv", ".ts")


def cached_source(downloads: Path, video_id: str | None) -> Path | None:
    """The already-downloaded file for this video, whatever it is called.

    This used to look only for "<id>.mp4". A source that arrived as .webm was
    therefore invisible to it, so reprocessing downloaded the whole video
    again — and since the new file had a different name, the old one stayed
    where it was. Two copies of the same stream, several GB each, from
    pressing the button twice.

    Ordered by _SOURCE_EXTS so an mp4 wins if more than one somehow exists,
    which matches what the rest of the pipeline prefers to decode.
    """
    if not video_id or not downloads.is_dir():
        return None
    found = {
        p.suffix.lower(): p
        for p in downloads.iterdir()
        if p.is_file() and p.stem == video_id and p.suffix.lower() in _SOURCE_EXTS
    }
    for ext in _SOURCE_EXTS:
        if ext in found:
            return found[ext]
    return None


def discard(path: Path | None) -> bool:
    """Delete a scratch file, and never raise. Returns True if it is gone.

    Cleanup is not worth failing an operation over, and on Windows it very
    much can. A `.source.mp4` still held open by a decoder gives
    `PermissionError [WinError 32]`, and `unlink(missing_ok=True)` does NOT
    cover that — `missing_ok` only suppresses FileNotFoundError.

    Issue #74 is what that costs. The scratch cleanup ran inside a `finally`,
    so the PermissionError REPLACED the exception that was already in flight:
    the real reason the render failed was destroyed and every clip reported
    the same misleading "file is being used by another process". Worse, the
    caller treats any exception as a failed render, so clips that had already
    been written to disk were thrown away.

    Leaving the file behind costs nothing by comparison — core/housekeeping.py
    lists the scratch suffixes and sweeps them later.
    """
    if path is None:
        return False
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return True          # already gone: the desired state
    except OSError as e:
        # Worth one line, because a file that will not delete is usually a
        # handle this process failed to close — a bug, just not a fatal one.
        print(f"      (could not remove {path.name}: {e})")
        return False


# ---------------------------------------------------------------------------
# Where the data folder is when the person moved it (Settings > "Where Clips
# Kitty keeps its files", #313). core/storage_move.py does the moving; this is
# only the answer to "where is it now", stdlib only like the rest of this file.
#
# The answer lives in a small pointer file, storage.json, in the app's "home"
# (%LOCALAPPDATA%\Clips Studio for an installed build, where settings.yaml is).
# The data folder itself carries a marker, .clips-kitty-data.json, with the
# library's id, so a drive that comes back under another letter, or an empty
# folder at the old path, is told apart from the real library.
# ---------------------------------------------------------------------------

POINTER_NAME = "storage.json"
MARKER_NAME = ".clips-kitty-data.json"
JOURNAL_NAME = "storage-move.json"
STORAGE_HOME_ENV = "CLIPS_KITTY_STORAGE_HOME"
DATA_DIR_ENV = "CLIPS_STUDIO_DATA_DIR"

# What decided this process's data folder ("env", "settings", "pointer" or
# "default"), set by main.py load_config before it resolves the folder.
ACTIVE_SOURCE: str | None = None
# This process's data folder itself, set by main.py load_config with it.
ACTIVE_DATA_DIR: str | None = None

# Clips Kitty Editor's own large files (its models, voices, sounds). It keeps
# them in %LOCALAPPDATA%\com.clipskitty.editor; once the data folder was moved
# they are in <data>\editor-data, named to it in EDITOR_DATA_ENV. The editor
# finds a project's moved sound by the name "editor-data": don't change it.
EDITOR_DATA = "editor-data"
EDITOR_FOLDER = "com.clipskitty.editor"
EDITOR_DATA_ENV = "CLIPS_KITTY_EDITOR_DATA"

# What `serve` exits with when its data folder can't be used (Electron's
# shouldRestartEngine leaves it alone and shows the "can't find" screen).
STORAGE_EXIT_CODE = 78


def _local_app_data() -> Path:
    return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")


def storage_home() -> Path | None:
    """The folder storage.json, the move journal and (installed) settings.yaml
    live in, or None where the folder can't be moved (a plain checkout).

    CLIPS_KITTY_STORAGE_HOME wins, for checkouts and tests. An installed build
    uses %LOCALAPPDATA%\\Clips Studio: the same folder user_config_path() keeps
    settings.yaml in. On the Store build Windows redirects that path into the
    package's own folder for every process the app starts, so Electron, the
    engine and the mover all see the same file."""
    given = os.environ.get(STORAGE_HOME_ENV)
    if given:
        return Path(given)
    if getattr(sys, "frozen", False):
        return _local_app_data() / "Clips Studio"
    return None


def default_data_dir() -> Path:
    """The data folder when nothing moved or pinned it."""
    given = os.environ.get(STORAGE_HOME_ENV)
    if given:
        return Path(given) / "data"
    if getattr(sys, "frozen", False):
        return _local_app_data() / "Clips Studio" / "data"
    return _REPO_ROOT / "data"


def default_editor_data(home: Path | None = None) -> Path | None:
    """Where the editor keeps its large files when nothing tells it otherwise.
    Found beside the home (%LOCALAPPDATA%\\Clips Studio), never from
    LOCALAPPDATA itself: a home set by CLIPS_KITTY_STORAGE_HOME (a checkout, a
    test) must never reach the real install's files. None in a plain checkout."""
    home = storage_home() if home is None else home
    return Path(home).parent / EDITOR_FOLDER if home is not None else None


def moved_editor_data(data_dir) -> Path | None:
    """<data>\\editor-data when the editor's large files are kept there: the
    data folder is not the default one and a move put the folder there.
    Otherwise None, and the editor uses its usual folder. A library without
    that folder (never moved with the editor's files) keeps the usual one, so
    nothing the editor already has is out of reach or downloaded again.

    ui/src/main/storageLocation.ts editorDataFolder answers the same."""
    if not data_dir:
        return None

    def norm(p) -> str:
        return os.path.normcase(os.path.abspath(str(p))).rstrip("\\/")

    if norm(data_dir) == norm(default_data_dir()):
        return None
    folder = Path(os.path.abspath(str(data_dir))) / EDITOR_DATA
    try:
        return folder if folder.is_dir() else None
    except OSError:
        return None


def editor_env(env: dict) -> dict:
    """`env` for an editor this process starts, saying where its large files
    are when they were moved with the data folder. Changes `env` in place."""
    env.pop(EDITOR_DATA_ENV, None)
    folder = moved_editor_data(ACTIVE_DATA_DIR)
    if folder is not None:
        env[EDITOR_DATA_ENV] = str(folder)
    return env


def read_json(path: Path) -> dict | None:
    """A small JSON object from disk, or None when it is missing or broken."""
    try:
        value = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    return value if isinstance(value, dict) else None


def write_json_atomic(path: Path, value: dict) -> None:
    """Write `value` as JSON through a temp file and os.replace, so a reader
    sees the old file or the new one and never half of one."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(value, f, indent=2)
        f.flush()
        try:
            os.fsync(f.fileno())
        except OSError:
            pass
    os.replace(tmp, path)


def read_pointer(home: Path | None = None) -> dict | None:
    """storage.json as {path, data_id, generation, previous, aliases, ...}, or
    None when there is none. A file that is there but broken counts as none and
    says so on stderr: the default folder is the safe reading of it."""
    home = storage_home() if home is None else home
    if home is None:
        return None
    file = Path(home) / POINTER_NAME
    if not file.exists():
        return None
    value = read_json(file)
    if value is None or not isinstance(value.get("path"), str) or not os.path.isabs(value["path"]):
        print(f"      (ignoring {file.name}: it isn't a valid storage pointer)", file=sys.stderr)
        return None
    value.setdefault("previous", [])
    value.setdefault("aliases", [])
    try:
        value["generation"] = int(value.get("generation") or 0)
    except (TypeError, ValueError):
        value["generation"] = 0
    return value


def resolve_data_dir(config: dict) -> Path:
    """The absolute directory for this install's data (see _resolve_unmoved for
    the rules that came first). Order: CLIPS_STUDIO_DATA_DIR (main.py puts it in
    paths.data_dir) and an absolute paths.data_dir in settings.yaml win, then
    the folder the person moved to in Settings (storage.json), then the
    default. A pointer whose folder is missing is still the answer: falling back
    to the default would start an empty library on C: and new clips would land
    there (storage_status says why the engine won't start instead)."""
    raw = Path(str((config.get("paths") or {}).get("data_dir") or "data"))
    if raw.is_absolute():
        return raw
    if str(raw) in ("data", "data/", "data\\"):
        pointer = read_pointer()
        if pointer is not None:
            return Path(pointer["path"])
        if os.environ.get(STORAGE_HOME_ENV):
            return default_data_dir()
    return _resolve_unmoved(raw)


def data_dir_source(raw_setting, env: dict | None = None) -> str:
    """What decided the data folder: "env", "settings", "pointer" or
    "default". `raw_setting` is paths.data_dir as settings.yaml has it, before
    main.py resolves it. The Settings card shows the folder as pinned for the
    first two."""
    env = os.environ if env is None else env
    if env.get(DATA_DIR_ENV):
        return "env"
    if raw_setting and os.path.isabs(str(raw_setting)):
        return "settings"
    if read_pointer() is not None:
        return "pointer"
    return "default"


def read_marker(data_dir) -> dict | None:
    """The data folder's marker, or None."""
    return read_json(Path(data_dir) / MARKER_NAME)


def marker_generation(marker: dict | None) -> int:
    try:
        return int((marker or {}).get("generation") or 0)
    except (TypeError, ValueError):
        return 0


def storage_status(data_dir, pointer: dict | None = None) -> str:
    """"ok", "missing" (the folder or its drive is gone, or nothing of Clips
    Kitty's is in it), "other_library" (another library's marker) or
    "older_copy" (an older copy of this library, typically a kept old copy).
    Without a pointer there is nothing to check and the answer is "ok"."""
    if pointer is None:
        return "ok"
    folder = Path(data_dir)
    try:
        if not folder.is_dir():
            return "missing"
    except OSError:
        return "missing"
    marker = read_marker(folder)
    want = pointer.get("data_id")
    if marker is None:
        # A pointer without an id is "Start with an empty library": the
        # engine gives the new folder its marker when it starts.
        return "missing" if want else "ok"
    if want and marker.get("data_id") != want:
        return "other_library"
    if marker_generation(marker) < int(pointer.get("generation") or 0):
        return "older_copy"
    return "ok"


def ensure_marker(data_dir, app_version: str = "") -> dict | None:
    """Give a data folder its marker on the first start that finds none.
    Returns the marker, or None when the folder can't be written."""
    folder = Path(data_dir)
    marker = read_marker(folder)
    if marker is not None and marker.get("data_id"):
        return marker
    import datetime
    import uuid

    marker = {
        "data_id": str(uuid.uuid4()),
        "created": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds"),
        "app_version": app_version,
        "generation": 0,
    }
    try:
        folder.mkdir(parents=True, exist_ok=True)
        write_json_atomic(folder / MARKER_NAME, marker)
    except OSError:
        return None
    return marker


# Characters a path can't continue with: anything after the old root that is
# one of these (or the end) means the old root ended there. A letter, digit or
# space does not, so C:\data never matches inside C:\data2 or C:\data old.
_PATH_END = "\\\\/\"'\r\n\t\x00|<>*?"


def _forms(root: str) -> list[tuple[str, str]]:
    """(spelling of a root, its separator) in the forms stored text uses:
    backslashes, forward slashes and JSON-escaped backslashes."""
    plain = root.rstrip("\\/")
    back = plain.replace("/", "\\")
    fwd = plain.replace("\\", "/")
    out = [(back, "\\"), (fwd, "/"), (back.replace("\\", "\\\\"), "\\\\")]
    seen, unique = set(), []
    for form, sep in out:
        if form and form not in seen:
            seen.add(form)
            unique.append((form, sep))
    return unique


def rewrite_prefix(text: str, old: str, new: str, fold_case: bool | None = None) -> str:
    """`text` with every path that starts at the root `old` moved to `new`.

    Boundary-safe (only where `old` ends at a separator, a quote or the end),
    in every slash style and in JSON-escaped form, case-insensitive on Windows.
    Used for the library database, the JSON files under data and settings.yaml,
    so all three agree on what was rewritten."""
    if not text or not old:
        return text
    fold = (os.name == "nt") if fold_case is None else fold_case
    flags = re.IGNORECASE if fold else 0
    new_plain = new.rstrip("\\/")
    for form, sep in _forms(old):
        if sep == "\\\\":
            replacement = new_plain.replace("/", "\\").replace("\\", "\\\\")
        elif sep == "/":
            replacement = new_plain.replace("\\", "/")
        else:
            replacement = new_plain.replace("/", "\\")
        pattern = re.compile(r"(?<![A-Za-z0-9])" + re.escape(form) + "(?=[" + re.escape(_PATH_END) + "]|$)", flags)
        text = pattern.sub(lambda _m, r=replacement: r, text)
    return text


def root_aliases(root) -> list[str]:
    """Every spelling of a folder that stored paths may use: as given, made
    absolute, resolved, Windows' short (8.3) and long names, without a \\\\?\\
    prefix, and on the Store build the package's own LocalCache form (where
    Windows really keeps %LOCALAPPDATA% for the app). Duplicates removed."""
    given = str(root).rstrip("\\/")
    found = [given]

    def add(value):
        if value:
            found.append(str(value).rstrip("\\/"))

    try:
        add(os.path.abspath(given))
    except (OSError, ValueError):
        pass
    try:
        add(os.path.realpath(given))
    except (OSError, ValueError):
        pass
    for value in list(found):
        if value.startswith("\\\\?\\"):
            add(value[4:])
    if os.name == "nt":
        for value in list(found):
            add(_win_path_name(value, short=True))
            add(_win_path_name(value, short=False))
        add(_package_local_form(given))
    seen, out = set(), []
    for value in found:
        key = os.path.normcase(value)
        if key not in seen:
            seen.add(key)
            out.append(value)
    return out


def _win_path_name(path: str, short: bool) -> str | None:  # pragma: no cover - Windows only
    try:
        import ctypes

        fn = ctypes.windll.kernel32.GetShortPathNameW if short else ctypes.windll.kernel32.GetLongPathNameW
        buf = ctypes.create_unicode_buffer(1024)
        n = fn(str(path), buf, 1024)
        return buf.value if 0 < n < 1024 else None
    except Exception:
        return None


def package_family_name() -> str | None:  # pragma: no cover - Windows only
    """The Store package's family name when this process runs packaged."""
    if os.name != "nt":
        return None
    try:
        import ctypes

        length = ctypes.c_uint32(0)
        fn = ctypes.windll.kernel32.GetCurrentPackageFamilyName
        if fn(ctypes.byref(length), None) != 122:  # ERROR_INSUFFICIENT_BUFFER
            return None
        buf = ctypes.create_unicode_buffer(length.value)
        if fn(ctypes.byref(length), buf) != 0:
            return None
        return buf.value or None
    except Exception:
        return None


def _package_local_form(path: str) -> str | None:
    """%LOCALAPPDATA%\\X as the Store package really stores it:
    %LOCALAPPDATA%\\Packages\\<family>\\LocalCache\\Local\\X."""
    family = package_family_name()
    if not family:
        return None
    base = str(_local_app_data()).rstrip("\\/")
    if os.path.normcase(path).startswith(os.path.normcase(base + os.sep)):
        rest = path[len(base) + 1:]
        if not rest.lower().startswith("packages" + os.sep):
            return os.path.join(base, "Packages", family, "LocalCache", "Local", rest)
    return None


def rebase(stored) -> str:
    """A stored absolute path that no longer exists, moved onto the current
    data folder when it starts with a folder the library was moved FROM. For
    anything the move's rewrite missed. Anything else comes back unchanged."""
    if not stored:
        return stored
    text = str(stored)
    try:
        if os.path.exists(text):
            return text
    except (OSError, ValueError):
        return text
    pointer = read_pointer()
    if pointer is None:
        return text
    new_root = pointer["path"]
    for old in list(pointer.get("previous") or []):
        if not isinstance(old, str) or not old:
            continue
        moved = rewrite_prefix(text, old, new_root)
        if moved != text:
            return moved
    return text
