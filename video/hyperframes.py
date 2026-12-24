"""Animations on clips, made with HyperFrames (HeyGen, Apache-2.0), as published.

HyperFrames films an HTML page that holds a paused animation timeline, frame by
frame, in its own pinned headless Chrome. Clips Kitty uses it as it is: their
npm package (scripts/fetch_hyperframes.py), their composition format, their
catalog blocks (`hyperframes add`) and their own `lint`, `check` and `render`.
There is no template system of our own here, only the steps that hand a
composition to their CLI and lay the transparent video it renders over a clip.

What a run does:
  1. a project folder in a temp directory, made by their `init` (blank);
  2. the animation: a catalog block added with `hyperframes add`, or HTML in
     their format (from a model, or from an outside MCP client);
  3. `lint --json` and `check --json`, their own validators;
  4. `render --format mov`: ProRes 4444 with alpha, at the clip's size and fps;
  5. the clip is rendered again with the MOV laid over it (core/pipeline.py,
     render_opts["overlays"]), so the source video is never touched.

Every run gets the same environment (env()): no telemetry, no update check, no
skills or optional installs, the app's own FFmpeg, no keys or session secret
from the engine, and a page that can't reach this PC or its local network.
"""

import contextlib
import json
import logging
import os
import re
import shutil
import subprocess
import time
from html.parser import HTMLParser
from pathlib import Path

from video.colours import FROM_RGB
from video.colours import back as colour_back
from video.colours import mark as colour_mark

log = logging.getLogger(__name__)


def _loggable(value) -> str:
    """A value from a request as one log line: line breaks and other
    control characters become spaces, so it cannot forge a log entry."""
    text = str(value).replace("\r\n", " ").replace("\n", " ").replace("\r", " ")
    return "".join(ch if ch.isprintable() else " " for ch in text)

VERSION = "0.10.33"
# (major, minor): HyperFrames 0.10 runs on undici 8, which needs Node 22.19.
NODE_MIN = (22, 19)

NODE_MESSAGE = (
    "Animations need Node 22.19 or newer on this PC. Install it from https://nodejs.org "
    "(the LTS version), then try again."
)
NOT_INSTALLED = (
    "Animations aren't set up on this PC yet. Run: python scripts/fetch_hyperframes.py"
)
# The installed app carries Node, HyperFrames and its Chrome (resources/node and
# resources/hyperframes), so a missing piece there means a damaged install.
FROZEN_MISSING = (
    "Animations are missing a part of Clips Kitty. Reinstall Clips Kitty, then try again."
)

# Their Windows issue #4058: spawning Chrome or FFmpeg can fail with EBUSY while
# a just-written file is still held. Waiting a moment and running it again works.
EBUSY_ATTEMPTS = 3
EBUSY_WAIT = 2.0

# Replaced in tests, so no test spawns Node or waits.
spawn = subprocess.run
popen = subprocess.Popen
sleep = time.sleep


class HyperFramesError(Exception):
    """A failure in plain words, safe to show to a creator."""


# ---- where things are ----------------------------------------------------------


def _frozen() -> bool:
    import sys

    return bool(getattr(sys, "frozen", False))


def node_message() -> str:
    return FROZEN_MISSING if _frozen() else NODE_MESSAGE


def not_installed_message() -> str:
    return FROZEN_MISSING if _frozen() else NOT_INSTALLED


def _roots() -> list[Path]:
    """CLIPS_STUDIO_HYPERFRAMES, then (installed app) resources/hyperframes,
    then the usual places (core.binaries._search_roots, vendor/ in a checkout)."""
    from core.binaries import _search_roots, hyperframes_dir

    override = os.environ.get("CLIPS_STUDIO_HYPERFRAMES")
    roots = [Path(override)] if override else []
    if _frozen():
        bundled = hyperframes_dir()
        if bundled is not None:
            roots.append(bundled)
    return roots + _search_roots("hyperframes")


def vendor_root() -> Path:
    """The folder scripts/fetch_hyperframes.py installed into (the first that
    has their CLI), else the repo's vendor/hyperframes."""
    roots = _roots()
    for root in roots:
        if cli_script(root).exists():
            return root
    return roots[-1]


def cli_script(root: Path) -> Path:
    return Path(root) / "node_modules" / "hyperframes" / "bin" / "hyperframes.mjs"


def package_dir(root: Path) -> Path:
    return Path(root) / "node_modules" / "hyperframes"


def installed_version(root: Path) -> str:
    try:
        data = json.loads((package_dir(root) / "package.json").read_text(encoding="utf-8"))
        return str(data.get("version") or "")
    except (OSError, ValueError):
        return ""


def cache_dir(root: Path) -> Path:
    """HYPERFRAMES_CACHE_DIR: their registry, fonts and history (and, in a
    checkout, their pinned Chrome) live here.

    CLIPS_STUDIO_HYPERFRAMES_CACHE wins when set. A checkout keeps it beside
    the package (vendor/hyperframes/cache). The installed app's resources are
    read-only (Program Files, WindowsApps), so there it is per user:
    %LOCALAPPDATA%/Clips Studio/hyperframes-cache, the same base core/paths.py
    uses for the app's data. When CLIPS_STUDIO_DATA_DIR moves the data folder
    (main.py's override, resolved the way core/paths.py resolves it), the cache
    moves with it, into <data>/hyperframes-cache, so a copy run with its own
    data folder never writes into the real user's. So does a folder the person
    moved to in Settings (storage.json, core/paths.read_pointer)."""
    override = os.environ.get("CLIPS_STUDIO_HYPERFRAMES_CACHE")
    if override:
        return Path(override)
    if _frozen():
        data_dir = os.environ.get("CLIPS_STUDIO_DATA_DIR")
        if data_dir:
            from core.paths import resolve_data_dir

            return resolve_data_dir({"paths": {"data_dir": data_dir}}) / "hyperframes-cache"
        # Moved in Settings ("Where Clips Kitty keeps its files"): the cache
        # went with the data folder, into <data>/hyperframes-cache.
        from core.paths import read_pointer

        pointer = read_pointer()
        if pointer is not None:
            return Path(pointer["path"]) / "hyperframes-cache"
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
        return base / "Clips Studio" / "hyperframes-cache"
    return Path(root) / "cache"


def browser_path(root: Path) -> Path | None:
    """The chrome-headless-shell carried in root/chrome (the installed layout,
    scripts/fetch_hyperframes.py --stage), or None (a checkout's vendor folder
    keeps it in its cache, where their CLI finds it itself)."""
    exe = Path(root) / "chrome" / ("chrome-headless-shell.exe" if os.name == "nt" else "chrome-headless-shell")
    return exe if exe.is_file() else None


def _ready_script(root: Path) -> Path:
    """Their CLI script under root, or HyperFramesError saying what is missing.

    The installed app never lets HyperFrames download a Chrome of its own
    (nothing is fetched as code after install): without the bundled one it
    stops here and says to reinstall."""
    script = cli_script(root)
    if not script.exists():
        raise HyperFramesError(not_installed_message())
    if _frozen() and browser_path(root) is None and not os.environ.get("HYPERFRAMES_BROWSER_PATH"):
        raise HyperFramesError(FROZEN_MISSING)
    return script


def _version_of(text: str) -> tuple[int, int]:
    """(major, minor) from `node --version` ("v22.19.0"); (0, 0) when unreadable."""
    m = re.match(r"\s*v?(\d+)\.(\d+)", text or "")
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


def find_node() -> tuple[str, tuple[int, int]] | None:
    """(path, (major, minor) version) of the Node to run their CLI with, or None.

    `CLIPS_STUDIO_NODE` names one explicitly, like the other CLIPS_STUDIO_*
    overrides in core/binaries.py; else the one the installed app carries
    (resources/node, core.binaries.node_exe), or a checkout's vendor/node;
    else PATH."""
    from core.binaries import node_exe

    path = node_exe() or shutil.which("node")
    if not path:
        return None
    try:
        out = spawn([path, "--version"], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    return path, _version_of(out.stdout)


def node_or_error() -> str:
    found = find_node()
    if found is None or found[1] < NODE_MIN:
        raise HyperFramesError(node_message())
    return found[0]


_WITHHELD_SUFFIXES = ("_TOKEN", "_KEY", "_SECRET", "_PASSWORD")


def _withheld(name: str) -> bool:
    """True for a variable their CLI must not inherit: the engine's session
    key (plugins/session.py) or anything named like a key or token."""
    upper = name.upper()
    return upper == "CLIPS_KITTY_SESSION_SECRET" or upper.endswith(_WITHHELD_SUFFIXES)


def env(root: Path | None = None, base: dict | None = None) -> dict:
    """The environment every HyperFrames run gets.

    Their CLI reads these (docs/packages/cli.mdx): agent mode (JSON, no
    prompts), no telemetry or usage beacon, no update check, no agent skills
    installed into the project, no optional installs. FFmpeg is the app's own.
    While it renders, a composition's page can't reach this PC or private
    addresses (their restricted mode); public sites stay reachable.
    The engine's session secret and any *_TOKEN, *_KEY, *_SECRET or
    *_PASSWORD variable are left out: their CLI never needs them."""
    from core.binaries import ffmpeg, ffprobe

    root = Path(root) if root is not None else vendor_root()
    out = {name: value for name, value in (os.environ if base is None else base).items()
           if not _withheld(name)}
    out.update({
        "HYPERFRAMES_AGENT": "1",
        "HYPERFRAMES_NO_TELEMETRY": "1",
        "DO_NOT_TRACK": "1",
        "HYPERFRAMES_NO_UPDATE_CHECK": "1",
        "HYPERFRAMES_SKIP_SKILLS": "1",
        "HYPERFRAMES_NO_OPTIONAL_INSTALL": "1",
        "HYPERFRAMES_FFMPEG_PATH": ffmpeg(),
        "HYPERFRAMES_FFPROBE_PATH": ffprobe(),
        "HYPERFRAMES_CACHE_DIR": str(cache_dir(root)),
        "PRODUCER_RESTRICT_PAGE_NETWORK": "true",
    })
    browser = browser_path(root)
    if browser is not None:
        # The installed layout: their pinned Chrome, carried in root/chrome.
        out["HYPERFRAMES_BROWSER_PATH"] = str(browser)
    if browser is not None or _frozen():
        # Their default renders folder is node_modules/renders, inside the
        # read-only install; keep it (and their .debug beside it) per user.
        out["PRODUCER_RENDERS_DIR"] = str(cache_dir(root) / "renders")
    return out


def cli_env(args: list[str], root: Path | None = None) -> dict:
    """env() for one CLI command. For `check`, CI=1 as well: when check's
    output is piped and CI is unset, their CLI starts a detached warm-check
    node (dist/warmCheckClient.js, warmCheckEligible) that lives on for up to
    5 minutes after check returns, holding resources/node/node.exe and the
    project folder in use, so an update or uninstall soon after an animation
    meets a locked file. For check, CI only turns that off, plus colours,
    update notices and desktop hints, which agent mode already silences.
    Every other command gets env() unchanged."""
    out = env(root)
    if args and args[0] == "check":
        out["CI"] = "1"
    return out


# Removing a run's temp folder: Chrome and node can hold files for a moment
# after the CLI exits on Windows, so a few short tries.
TEMP_REMOVE_ATTEMPTS = 5
TEMP_REMOVE_WAIT = 0.2


@contextlib.contextmanager
def _run_temp(env_vars: dict):
    """A temp folder of its own for one CLI run, inside the engine's run
    folder (core/apptemp.py), removed when the run ends. Their render's
    headless Chrome makes a profile in the temp folder each time and leaves
    it, so an engine running for days would otherwise collect them. With no
    run folder (adopt() never ran), nothing changes."""
    from core import apptemp

    mine = apptemp.current()
    folder = None
    if mine is not None:
        try:
            import tempfile

            folder = Path(tempfile.mkdtemp(prefix="hf-", dir=str(mine)))
        except OSError:
            folder = None
    if folder is not None:
        for name in ("TMP", "TEMP", "TMPDIR"):
            env_vars[name] = str(folder)
    try:
        yield env_vars
    finally:
        if folder is not None:
            for attempt in range(1, TEMP_REMOVE_ATTEMPTS + 1):
                shutil.rmtree(folder, ignore_errors=True)
                if not folder.exists() or attempt == TEMP_REMOVE_ATTEMPTS:
                    break
                sleep(TEMP_REMOVE_WAIT * attempt)


def _ebusy(result) -> bool:
    text = f"{getattr(result, 'stderr', '') or ''}\n{getattr(result, 'stdout', '') or ''}"
    return "EBUSY" in text


def run_cli(args: list[str], cwd: Path, root: Path | None = None, timeout: float = 600):
    """Run their CLI once (again on EBUSY, #4058). Returns the CompletedProcess."""
    root = Path(root) if root is not None else vendor_root()
    script = _ready_script(root)
    node = node_or_error()
    cmd = [node, str(script), *args]
    result = None
    for attempt in range(1, EBUSY_ATTEMPTS + 1):
        try:
            with _run_temp(cli_env(args, root)) as run_env:
                result = spawn(cmd, cwd=str(cwd), env=run_env, capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=timeout)
        except subprocess.TimeoutExpired as e:
            raise HyperFramesError(f"HyperFrames took longer than {int(timeout)} seconds and was stopped.") from e
        if result.returncode == 0 or not _ebusy(result) or attempt == EBUSY_ATTEMPTS:
            return result
        sleep(EBUSY_WAIT * attempt)
    return result


# Their render prints `@hf-progress {"code", "done", "total", "pct"}` lines on
# stdout unless --quiet is given (render-W33AEMDZ.js), even when piped.
PROGRESS_MARK = "@hf-progress"
# The other lines a live run keeps, for the error message (_tail).
LIVE_TAIL = 40


def parse_progress(line: str) -> dict | None:
    """One `@hf-progress` line as {code, done, total, pct}; None for any other line."""
    text = (line or "").strip()
    if not text.startswith(PROGRESS_MARK):
        return None
    try:
        data = json.loads(text[len(PROGRESS_MARK):].strip())
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    out = {}
    for key in ("done", "total", "pct"):
        try:
            out[key] = float(data[key]) if key == "pct" else int(data[key])
        except (KeyError, TypeError, ValueError):
            out[key] = None
    out["code"] = str(data.get("code") or "")
    return out


def run_cli_live(args: list[str], cwd: Path, root: Path | None = None, timeout: float = 600,
                 on_line=None):
    """run_cli, reading their output as it comes: each progress line goes to
    `on_line(parsed)`, the other lines are kept for the error message. A
    failing `on_line` is logged and never stops the run."""
    import collections
    import threading

    root = Path(root) if root is not None else vendor_root()
    script = _ready_script(root)
    node = node_or_error()
    cmd = [node, str(script), *args]
    result = None
    for attempt in range(1, EBUSY_ATTEMPTS + 1):
        tail: collections.deque = collections.deque(maxlen=LIVE_TAIL)
        with _run_temp(cli_env(args, root)) as run_env:
            proc = popen(cmd, cwd=str(cwd), env=run_env, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")

            def read(stream=proc.stdout, kept=tail):
                for line in stream or ():
                    parsed = parse_progress(line)
                    if parsed is None:
                        if line.strip():
                            kept.append(line.rstrip("\n"))
                        continue
                    if on_line is not None:
                        try:
                            on_line(parsed)
                        except Exception:
                            log.exception("hyperframes: progress callback failed")

            reader = threading.Thread(target=read, daemon=True)
            reader.start()
            try:
                rc = proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired as e:
                proc.kill()
                raise HyperFramesError(f"HyperFrames took longer than {int(timeout)} seconds and was stopped.") from e
            reader.join(timeout=5)
            result = subprocess.CompletedProcess(cmd, rc, "\n".join(tail), "")
        if result.returncode == 0 or not _ebusy(result) or attempt == EBUSY_ATTEMPTS:
            return result
        sleep(EBUSY_WAIT * attempt)
    return result


# ---- their catalog and guide ---------------------------------------------------

# Their own tags for blocks made to sit over footage. The catalog with no search
# words lists these, so a model isn't handed 200 full-screen scenes; a search
# (`query`) covers the whole catalog.
OVER_FOOTAGE_TAGS = ("overlay", "lower-third", "social", "title-card", "captions")

# Their canvas presets (`init --resolution`), by the clip's size.
PRESETS = {(1080, 1920): "portrait", (1920, 1080): "landscape", (1080, 1080): "square"}

_variables_cache: dict[str, list[dict]] = {}


def _json_out(text: str):
    """The JSON document their CLI printed (`--json`), ignoring log lines."""
    text = text or ""
    for opener in ("{", "["):
        at = text.find(opener)
        while at != -1:
            try:
                return json.loads(text[at:])
            except ValueError:
                at = text.find(opener, at + 1)
    raise HyperFramesError("HyperFrames answered in a way Clips Kitty couldn't read.")


def _scratch() -> Path:
    import tempfile

    return Path(tempfile.mkdtemp(prefix="clipskitty-hf-"))


#   The effects made to cover the whole frame over footage: they fill the
#   picture (cover on 9:16) and last the whole clip by default.
FULL_FRAME_TAGS = ("media-treatment-overlay", "particles", "weather", "ambient", "texture", "light-leak",
                   "loopable")
# Their tags that put a block in the default listing (with OVER_FOOTAGE_TAGS).
LISTED_TAGS = OVER_FOOTAGE_TAGS + FULL_FRAME_TAGS
# The model gets at most this many characters of catalog per page: AI Chat
# cuts a tool result at 4,000 (server/agent.py TOOL_OUTPUT_LIMIT).
PAGE_CHARS = 3600
# An effect's length when nothing says otherwise, and the longest one.
LONGEST_S = 120.0
NETWORK_WORDS = ("ENOTFOUND", "ECONNREFUSED", "ECONNRESET", "ETIMEDOUT", "fetch failed", "getaddrinfo",
                 "EAI_AGAIN", "network")

_catalog_cache: dict[str, dict] = {}
# The shape of a saved listing's items (_item). A change to how items are read
# (2: leak and flash overlays are addable; 3: backgrounds, fixed-words cards
# and NOT_OVER_VIDEO refused, one-shot overlays keep their own length, text
# and native fit marked; 4: a freeze-frame dressing is one-shot too; 5: blocks
# hf_catalog_notes.json measured as covering the screen refused) fetches the
# listing again.
CATALOG_FORMAT = 5

# Blocks that are over-footage by their tags but measured useless over a
# video (check:anim, 2026-12-01): the reason is what the model is told.
NOT_OVER_VIDEO = {
    "starfield": "too faint to see over a video (tiny stars: 0.006 % of the picture even when dense)",
    "editorial-flash-overlay": "only light layers for a cut inside their own scene, so over a clip it "
                               "comes out empty",
}
# Cards whose words are part of the design (a made-up name, another channel's
# name and logo: yt-lower-third shows "HeyGen 82.2K subscribers"): with no
# text setting they would put someone else's words on the person's clip.
FIXED_WORDS_TAGS = ("lower-third", "title-card", "social", "captions", "news", "typography", "handwritten")
FIXED_WORDS = "a card whose words are fixed (a sample name or another channel's), with no setting for yours"
# Their tags for a scene that fills the frame with its own picture (shaders,
# plasma, noise, galaxies): it would hide the clip.
BACKGROUND_TAGS = ("background",)
# Their tags for a scene of its own (3D, GPU shaders, sample pictures): never
# over footage unless also tagged overlay.
SCENE_TAGS = ("webgl", "webgpu", "webgpu-shader", "shader", "3d-motion", "3d-object", "three-js", "gpu", "showcase",
              "images", "hero")
# Full-frame effects made to run on and on: they cover the whole clip by
# default. Others (a light leak or flash "for a beat") keep their own length.
ONGOING_TAGS = ("loopable", "ambient", "weather", "particles", "texture")


def _cli_failed(result, what: str) -> HyperFramesError:
    """Their CLI's failure in plain words: the connection is named only when
    their output says it was the network."""
    text = f"{getattr(result, 'stderr', '') or ''}\n{getattr(result, 'stdout', '') or ''}"
    if any(w.lower() in text.lower() for w in NETWORK_WORDS):
        return HyperFramesError(f"HyperFrames couldn't {what}. Check the internet connection.")
    return HyperFramesError(f"HyperFrames couldn't {what}. " + _tail(result))


def _listing(data) -> list[dict]:
    """Their catalog answer as a list: `results` (0.9.94 with search words),
    `items` (older), or the bare list (no search words)."""
    if isinstance(data, list):
        return [i for i in data if isinstance(i, dict)]
    if isinstance(data, dict):
        for key in ("results", "items"):
            if isinstance(data.get(key), list):
                return [i for i in data[key] if isinstance(i, dict)]
    return []


def registry_dir(root: Path | None = None) -> Path:
    root = Path(root) if root is not None else vendor_root()
    return cache_dir(root) / "registry"


def _registry_revision(root: Path | None = None) -> str:
    try:
        for path in registry_dir(root).glob("*__registry.json"):
            data = json.loads(path.read_text(encoding="utf-8")).get("data") or {}
            art = data.get("catalogArtifact") or {}
            return str(art.get("revision") or art.get("sha") or data.get("version") or path.stat().st_mtime)
    except (OSError, ValueError, AttributeError):
        pass
    return ""


def registry_item(name: str, root: Path | None = None) -> dict:
    """One block's registry entry from their cache (typed variables, preview),
    without running the CLI. {} when it isn't cached."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,80}", name or ""):
        return {}
    try:
        for path in registry_dir(root).glob(f"*__blocks__{name}.json"):
            data = json.loads(path.read_text(encoding="utf-8")).get("data") or {}
            if data.get("name") == name:
                return data
    except (OSError, ValueError, AttributeError):
        pass
    return {}


_LETTER_OR_DIGIT = re.compile(r"[A-Za-z0-9]")


class _TextFinder(HTMLParser):
    """Finds words between two tags outside <head>, <script>, <style> and
    comments, read by the HTML parser, so end tags such as "</script >" or
    "</SCRIPT>" close as a browser closes them (fix:codeql-rest)."""

    _HIDDEN = frozenset({"head", "script", "style"})

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.hidden = 0
        self.after_tag = False
        self.pending = False
        self.found = False

    def _tag(self):
        if self.pending:                    # words count once a tag closes them
            self.found = True
        self.pending = False
        self.after_tag = True

    def handle_starttag(self, tag, attrs):
        self._tag()
        if tag in self._HIDDEN:
            self.hidden += 1

    def handle_startendtag(self, tag, attrs):
        self._tag()

    def handle_endtag(self, tag):
        self._tag()
        if tag in self._HIDDEN and self.hidden:
            self.hidden -= 1

    def handle_comment(self, data):
        self._tag()

    def handle_decl(self, decl):
        self._tag()

    def handle_pi(self, data):
        self._tag()

    def _words(self, text: str):
        if self.after_tag and not self.hidden and _LETTER_OR_DIGIT.search(text):
            self.pending = True

    def handle_data(self, data):
        self._words(data)

    def handle_entityref(self, name):       # "&amp;" counts, as it always did
        self._words(name)

    def handle_charref(self, name):
        self._words(name)


def has_text(html: str) -> bool:
    """Whether a composition draws words (visible text between tags, outside
    its scripts, styles and comments)."""
    finder = _TextFinder()
    try:
        finder.feed(html or "")
    except (AssertionError, ValueError):     # html.parser on a badly broken page
        pass
    return finder.found


def full_frame_guess(item: dict) -> bool:
    """Before it is installed: a template, or a block tagged to cover the
    frame that has no words to set. (make() decides again from the
    composition itself: a HUD with words gets the card fit.)"""
    if item.get("kind") == "template":
        return True
    tags = set(item.get("tags") or ())
    texts = [v for v in item.get("variables") or () if isinstance(v, dict) and v.get("type") == "string"]
    return bool(tags & set(FULL_FRAME_TAGS)) and not texts


def blend_guess(item: dict) -> str:
    tags = set(item.get("tags") or ())
    return "screen" if tags & {"light-leak", "flash"} or "light-leak" in str(item.get("name")) else "normal"


def _item(raw: dict, kind: str, reg: dict) -> dict:
    merged = {**raw, **{k: v for k, v in reg.items() if v not in (None, "", [])}}
    item = {
        "name": merged.get("name"),
        "kind": kind,
        "title": merged.get("title") or merged.get("name"),
        "description": str(merged.get("description") or ""),
        "tags": list(merged.get("tags") or ()),
        "dimensions": merged.get("dimensions") or {},
        "duration": merged.get("duration"),
        "preview": merged.get("preview") or None,
        "variables": [v for v in merged.get("variables") or () if isinstance(v, dict) and v.get("id")],
    }
    tags = set(item["tags"])
    # A 3D or GPU scene, or one built on sample pictures, draws its own world:
    # over footage only when their own tags say overlay (review:anim R1).
    scene = bool(tags & set(SCENE_TAGS)) and not tags & {"overlay", "media-treatment-overlay"}
    item["over_footage"] = bool(tags & set(LISTED_TAGS)) and not scene
    item["text"] = [str(v["id"]) for v in item["variables"] if v.get("type") == "string"]
    if kind == "component":
        # Measured 2026-11-30 (confetti, grain-overlay, vignette): `add` lands a
        # snippet to paste into a composition, not a composition to mount.
        item["addable"] = False
        item["reason"] = "a snippet to paste into a composition, not a layer on its own"
    elif "transition" in tags and not tags & {"overlay", "media-treatment-overlay"}:
        # light-leak (transition, shader) joins two scenes; the leak and flash
        # OVERLAYS are tagged transition too, and do go over footage.
        item["addable"] = False
        item["reason"] = "a transition between two scenes, not an overlay"
    elif tags & set(BACKGROUND_TAGS):
        # falling-lines (tagged rain), plasma, noise: opaque scenes that were
        # refused only after a full render (review:anim R1).
        item["addable"] = False
        item["reason"] = "a background that would hide the clip"
    elif item["name"] in NOT_OVER_VIDEO:
        item["addable"] = False
        item["reason"] = NOT_OVER_VIDEO[item["name"]]
    elif (kind == "block" and tags & set(FIXED_WORDS_TAGS) and "media-treatment-overlay" not in tags
          and not item["text"]):
        item["addable"] = False
        item["reason"] = FIXED_WORDS
    elif kind == "block" and (catalog_notes().get(str(item["name"])) or {}).get("covers") is True:
        # Measured once (video/hf_catalog_notes.json): an opaque scene that
        # make() would refuse only after a full render.
        item["addable"] = False
        item["reason"] = COVERS
    else:
        item["addable"] = True
    item["full_frame"] = full_frame_guess(item)
    item["default_length"] = "whole" if item["full_frame"] and not one_shot(item) else item["duration"]
    item["blend"] = blend_guess(item)
    item["native"] = native_guess(item)
    return item


def one_shot(item: dict) -> bool:
    """A full-frame effect made for one beat (a leak or flash: "Finite ...
    overlay"), which HyperFrames would stretch thin over a whole clip
    (review:anim R7), not one that runs on (snow, rain, grain)."""
    if item.get("kind") == "template":
        return False
    tags = set(item.get("tags") or ())
    if tags & set(ONGOING_TAGS):
        return False
    desc = str(item.get("description") or "").lower()
    # "paper, tape, and flash dressing for a freeze-frame" is one beat too
    # (review:anim-r2 A6).
    return (bool(tags & {"flash", "transition", "light-leak"}) or desc.startswith("finite")
            or bool(re.search(r"\b(?:flash|freeze-frame|stinger|burst)\b", desc)))


def native_guess(item: dict) -> bool:
    """A block that lays itself out at any canvas size (its own words:
    "Responsive", or a HUD): it is hosted at the clip's size instead of
    shrunk as a 16:9 box (check:anim S5: the camcorder HUD at 42 %)."""
    tags = set(item.get("tags") or ())
    return item.get("kind") == "block" and ("hud" in tags or "responsive" in str(
        item.get("description") or "").lower())


def catalog_all(root: Path | None = None, data_dir: Path | None = None) -> list[dict]:
    """Every block and component in their catalog, plus the in-app templates.

    Their CLI is asked once with no search words (`catalog --type block --json`
    and `--type component --json`), so a word like "all" can never make it
    fail; the typed variables and previews come from their registry cache.
    Kept in memory and in <data>/animations/catalog.json, fetched again when
    the registry's revision changes; a failed fetch uses the saved copy."""
    revision = _registry_revision(root)
    key = str(root or "")
    cached = _catalog_cache.get(key)
    if cached and cached.get("revision") == revision and cached.get("format") == CATALOG_FORMAT:
        return templates() + cached["items"]
    disk = Path(data_dir) / "animations" / "catalog.json" if data_dir else None
    saved = None
    if disk is not None:
        try:
            saved = json.loads(disk.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = None
        if (isinstance(saved, dict) and saved.get("revision") == revision and saved.get("format") == CATALOG_FORMAT
                and isinstance(saved.get("items"), list)):
            _catalog_cache[key] = saved
            return templates() + saved["items"]
    items: list[dict] = []
    work = _scratch()
    try:
        for kind in ("block", "component"):
            result = run_cli(["catalog", "--type", kind, "--json"], cwd=work, root=root, timeout=120)
            if result.returncode != 0:
                if isinstance(saved, dict) and isinstance(saved.get("items"), list):
                    log.warning("hyperframes: catalog fetch failed; using the saved copy")
                    _catalog_cache[key] = saved
                    return templates() + saved["items"]
                raise _cli_failed(result, "read its catalog")
            for raw in _listing(_json_out(result.stdout)):
                if raw.get("name"):
                    reg = registry_item(raw["name"], root) if kind == "block" else {}
                    items.append(_item(raw, kind, reg))
    finally:
        shutil.rmtree(work, ignore_errors=True)
    record = {"revision": revision, "format": CATALOG_FORMAT, "fetched_at": int(time.time()), "items": items}
    _catalog_cache[key] = record
    if disk is not None:
        try:
            disk.parent.mkdir(parents=True, exist_ok=True)
            tmp = disk.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(record), encoding="utf-8")
            os.replace(tmp, disk)
        except OSError:
            log.warning("hyperframes: catalog.json couldn't be saved", exc_info=True)
    return templates() + items


# ---- search -----------------------------------------------------------------------

STOP_WORDS = frozenset(
    "a an the to it its this that of on in into over for with and or my me make look looks like video "
    "clip clips animation animations effect effects add put please some can you could would i want "
    "going after they show through throughout whole entire all is are be".split())
# Words that mean the same thing for a search. No "screen" or "camera" for
# lens: "confetti across the screen" or "camera shake" is not rain on glass.
# No "glass" either: "rain on lens" ranked their 3D phone block
# ios26-liquid-glass second (eng:app proof); lens-rain's own tags have glass.
SYNONYMS = {
    **dict.fromkeys(("rain", "rains", "raining", "rainy", "raindrop", "raindrops", "droplet", "droplets",
                     "drop", "drops", "water", "wet", "drizzle", "storm", "stormy", "downpour"), "rain"),
    **dict.fromkeys(("lens", "lense", "lenses", "windshield", "window"), "lens"),
    **dict.fromkeys(("snow", "snowfall", "snowing", "snowy", "flakes", "snowflakes"), "snow"),
    **dict.fromkeys(("sparkle", "sparkles", "glitter", "sparkly"), "sparkle"),
    **dict.fromkeys(("fire", "flame", "flames", "burning"), "fire"),
    **dict.fromkeys(("subscribe", "sub", "subscribers"), "subscribe"),
    **dict.fromkeys(("leak", "leaks", "light-leak"), "leak"),
    **dict.fromkeys(("star", "stars", "starry", "starfield", "space"), "star"),
    **dict.fromkeys(("gg", "ggs", "ggwp", "gj", "wp"), "gg"),
}
ALL_WORDS = ("all", "everything", "*", "any", "list")


def _words(text: str) -> list[str]:
    out = []
    for word in re.findall(r"[a-z0-9*]+", str(text or "").lower()):
        if word in STOP_WORDS:
            continue
        out.append(SYNONYMS.get(word, word))
    return out


def _rank(item: dict) -> int:
    return 0 if item.get("kind") == "template" else 1 if item.get("over_footage") else 2


def default_listing(items: list[dict]) -> list[dict]:
    """With no search words: the templates, then blocks made to sit over
    footage, then components tagged the same way (only addable ones)."""
    listed = [i for i in items if i.get("addable") and (i.get("kind") == "template" or i.get("over_footage"))]
    order = {"template": 0, "block": 1, "component": 2}
    return sorted(listed, key=lambda i: (order.get(i.get("kind"), 3), 0 if i.get("full_frame") else 1,
                                         str(i.get("name"))))


def search(query: str, items: list[dict]) -> list[dict]:
    """The items matching the words, best first: 3 for a word in the name,
    2 in the tags, 1 in the title or description. An item that declares
    `needs` (lens-rain needs rain) scores only when that word is asked.
    Only effects made to go over a video (the templates and the addable
    over-footage blocks): a 3D title scene or a shader on black never comes
    up for "rain on the lens" (review:anim R1)."""
    asked = _words(query)
    if not asked or set(asked) <= set(ALL_WORDS):
        return default_listing(items)
    return [item for _s, item in _scored(asked, [
        i for i in items if i.get("addable", True) and (i.get("kind") == "template" or i.get("over_footage"))])]


def _scored(asked: list[str], items: list[dict]) -> list[tuple[int, dict]]:
    scored = []
    for item in items:
        name = set(_words(str(item.get("name") or "").replace("-", " ")))
        tags = set(_words(" ".join(str(t).replace("-", " ") for t in item.get("tags") or ())))
        text = set(_words(f"{item.get('title') or ''} {item.get('description') or ''}"))
        needs = set(item.get("needs") or ())
        if needs and not needs <= set(asked):
            continue
        score = sum(3 if w in name else 2 if w in tags else 1 if w in text else 0 for w in set(asked))
        # One word somewhere in a description is no match: "black and white"
        # found a lower third's "white headline bar", "rain" its "drop-shadow".
        if score >= 2:
            scored.append((score, item))
    scored.sort(key=lambda s: (-s[0], _rank(s[1]), str(s[1].get("name"))))
    return scored


def catalog(query: str = "", root: Path | None = None, data_dir: Path | None = None) -> list[dict]:
    """Their catalog (blocks and components) and the in-app templates,
    searched in Python (search()). With no search words, or "all": the
    default listing. Components that can't be a layer stay out of it."""
    return search(query, catalog_all(root, data_dir))


def find_effect(name: str, root: Path | None = None, data_dir: Path | None = None,
                fetch: bool = False) -> dict | None:
    """One effect by name, without running their CLI unless `fetch`: a
    template, else the listing already fetched (memory or catalog.json),
    else their registry cache's block. None when it isn't known here (the
    make still tries it: their `add` says whether it exists)."""
    name = str(name or "").strip()
    for item in templates():
        if item["name"] == name:
            return item
    listed = _listed(root, data_dir, fetch)
    for item in listed or ():
        if isinstance(item, dict) and item.get("name") == name:
            return item
    reg = registry_item(name, root)
    if reg:
        return _item(reg, "block", {})
    return by_title(name, [*templates(), *(i for i in listed or () if isinstance(i, dict))])


def _listed(root: Path | None = None, data_dir: Path | None = None, fetch: bool = False) -> list[dict] | None:
    """The catalog listing already fetched (memory, else catalog.json), or
    fetched now with `fetch`; None when there is none."""
    listed = (_catalog_cache.get(str(root or "")) or {}).get("items")
    if listed is None and data_dir is not None:
        try:
            saved = json.loads((Path(data_dir) / "animations" / "catalog.json").read_text(encoding="utf-8"))
            # An older shape's items are read again, never trusted (CATALOG_FORMAT).
            listed = saved["items"] if saved.get("format") == CATALOG_FORMAT else None
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            listed = None
    if listed is None and fetch:
        try:
            listed = [i for i in catalog_all(root, data_dir) if i.get("kind") != "template"]
        except HyperFramesError:
            listed = None
    return listed


def text_effects(root: Path | None = None, data_dir: Path | None = None) -> str:
    """The effects that show the person's own words, for a refusal:
    'lower-third-bild (Lower Third — BILD Style), lt-neon-border (Neon Border)'."""
    found = [i for i in [*templates(), *(_listed(root, data_dir) or ())]
             if isinstance(i, dict) and i.get("addable", True) and i.get("text")
             and (i.get("kind") == "template" or i.get("over_footage"))]
    return ", ".join(f"{i['name']} ({i.get('title') or i['name']})" for i in found[:6])


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")


_BARE_ENDS = ("-overlay", "-effect", "-block", "-animation")


def by_title(name: str, items: list[dict]) -> dict | None:
    """The one effect a model meant when it wrote a title or loose words
    instead of the name ("Snow", "Rain on the lens", "organic light leak":
    3 of 11 asks, check:anim S1): the name or title in any case or
    spelling; else the only one that matches without a trailing "overlay"
    or "effect"; else the only best search hit. None when it is unclear."""
    want = _slug(name)
    if not want:
        return None
    usable = [i for i in items if i.get("addable", True)]
    for item in usable:
        if want in (_slug(item.get("name")), _slug(item.get("title"))):
            return item
    def bare(text: str) -> str:     # "organic-light-leak-overlay" -> "organic-light-leak"
        slug = _slug(text)
        while slug.endswith(_BARE_ENDS):    # a loop, not a regex: linear on any title
            slug = slug[: slug.rindex("-")]
        return slug

    starts = [i for i in usable if bare(want) in (bare(i.get("name")), bare(i.get("title")))]
    if len(starts) == 1:
        return starts[0]
    asked = _words(name)
    if not asked:
        return None
    best = _scored(asked, [i for i in usable if i.get("kind") == "template" or i.get("over_footage")])
    if best and (len(best) == 1 or best[0][0] > best[1][0]) and best[0][0] >= 3:
        return best[0][1]
    return None


def page_lines(items: list[dict], page: int = 1, limit: int = PAGE_CHARS) -> tuple[list[str], int]:
    """The model's lines for one page of items (one line each, at most 110
    characters) and how many pages there are, so a page stays under `limit`."""
    lines = []
    for item in items:
        if not item.get("addable", True):
            continue
        tag = item.get("kind") or "block"
        length = "whole clip" if item.get("default_length") == "whole" else (
            f"{float(item['duration']):g} s" if isinstance(item.get("duration"), (int, float)) else "")
        # "text: name, role" marks the effects that show the person's own
        # words (check:anim S3: the model gave up on a lower third saying GG WP).
        words = item.get("text") or []
        text = f", text: {', '.join(words[:3])}" if words else ""
        head = f"{item.get('name')} [{tag}{', ' + length if length else ''}{text}]: {item.get('title') or ''}"
        desc = str(item.get("description") or "").split(". ")[0]
        line = f"{head} - {desc}" if desc else head
        lines.append(line[:110])
    pages: list[list[str]] = [[]]
    used = 0
    for line in lines:
        if pages[-1] and used + len(line) + 1 > limit:
            pages.append([])
            used = 0
        pages[-1].append(line)
        used += len(line) + 1
    count = len(pages) if lines else 0
    page = max(1, min(int(page or 1), max(1, count)))
    return (pages[page - 1] if lines else []), count


# ---- in-app templates -------------------------------------------------------------

TEMPLATE_DIR = Path(__file__).resolve().parent / "hf_templates"
# What the catalog lacks and his asks needed (2026-11-27: rain hitting the
# lens). Each is a HyperFrames composition whose numbers are typed variables.
TEMPLATES = {
    # Animations by hand (2026-12-01): "like it saying gg after killing
    # someone in GTA". A card, not a full-frame effect: per-template
    # overrides below.
    "gg-pop": {
        "title": "GG pop",
        "description": "A big GG pops in over the game and out again: for a kill, a win or a clutch",
        "tags": ["gg", "gaming", "game", "kill", "win", "victory", "clutch", "text", "pop", "title", "overlay"],
        "full_frame": False, "default_length": 1.6, "duration": 1.6,
    },
    "lens-rain": {
        "title": "Rain on the lens",
        "description": "Drops land on the camera glass all over the frame, some run down in trails, "
                       "and keep landing until the end",
        "tags": ["rain", "lens", "water", "drops", "weather", "glass", "wet", "storm", "overlay"],
        "needs": ["rain"],
        "heavier": {"amount": ["light", "medium", "heavy"], "size": ["small", "medium", "large"]},
    },
    "rain": {
        "title": "Falling rain",
        "description": "Rain streaks fall across the whole frame at varied speeds until the end",
        "tags": ["rain", "water", "weather", "storm", "wet", "overlay"],
        "heavier": {"amount": ["light", "medium", "heavy"]},
    },
}


TEMPLATE_GROUP = "Clips Kitty"


def template_file(name: str) -> Path:
    return TEMPLATE_DIR / f"{name}.html"


def templates() -> list[dict]:
    """The in-app templates as catalog items (kind "template")."""
    out = []
    for name, meta in TEMPLATES.items():
        path = template_file(name)
        try:
            html = path.read_text(encoding="utf-8")
        except OSError:
            continue
        poster = path.with_suffix(".png")
        out.append({
            "name": name, "kind": "template", "title": meta["title"], "description": meta["description"],
            "tags": list(meta["tags"]), "needs": list(meta.get("needs") or ()),
            "dimensions": {"width": 1080, "height": 1920}, "duration": meta.get("duration", 6),
            "preview": {"poster": str(poster)} if poster.exists() else None,
            "variables": declared_variables(html), "over_footage": True, "addable": True,
            "full_frame": meta.get("full_frame", True), "default_length": meta.get("default_length", "whole"),
            "blend": "normal", "native": False, "group": TEMPLATE_GROUP,
            "text": [str(v["id"]) for v in declared_variables(html) if v.get("type") == "string"],
        })
    return out


def template_rev(name: str) -> str:
    """The first 12 hex of a template file's SHA-256 (what a layer was made
    from, so a later change of the template is known)."""
    import hashlib

    try:
        return hashlib.sha256(template_file(name).read_bytes()).hexdigest()[:12]
    except OSError:
        return ""


# ---- the "Animations by hand" page: groups, catalog notes, previews ------------------

GROUPS = ("Clips Kitty", "Over the video", "Text and cards", "Other blocks", "Can't be added")
NOTES_FILE = Path(__file__).resolve().parent / "hf_catalog_notes.json"
COVERS = "a scene that fills the whole screen, so it would hide your video"
_notes_cache: dict = {}


def catalog_notes() -> dict:
    """What one measure found per block (video/hf_catalog_notes.json:
    {"hyperframes", "blocks": {name: {"covers", "share"}}}); {} when the
    file is missing, so a block the notes don't name stays as it is."""
    if "blocks" not in _notes_cache:
        try:
            data = json.loads(NOTES_FILE.read_text(encoding="utf-8"))
            blocks = data.get("blocks") if isinstance(data, dict) else None
        except (OSError, ValueError):
            blocks = None
        _notes_cache["blocks"] = blocks if isinstance(blocks, dict) else {}
    return _notes_cache["blocks"]


def page_group(item: dict) -> str:
    """The page's group for one catalog item (Clips Kitty first)."""
    if item.get("kind") == "template":
        return GROUPS[0]
    if not item.get("addable"):
        return GROUPS[4]
    if item.get("over_footage"):
        return GROUPS[1]
    if item.get("text"):
        return GROUPS[2]
    return GROUPS[3]


def _poster_of(item: dict) -> str:
    preview = item.get("preview") if isinstance(item.get("preview"), dict) else {}
    return str(preview.get("poster") or preview.get("thumbnail") or "")


def page_catalog(items: list[dict]) -> list[dict]:
    """Every template and block (no components) for the page, in group
    order, each with only what the page shows."""
    order = {g: i for i, g in enumerate(GROUPS)}
    out = []
    for item in items:
        if item.get("kind") not in ("template", "block"):
            continue
        preview = item.get("preview") if isinstance(item.get("preview"), dict) else {}
        out.append({
            "name": item.get("name"), "kind": item.get("kind"), "group": page_group(item),
            "title": item.get("title") or item.get("name"), "description": item.get("description") or "",
            "tags": list(item.get("tags") or ())[:12], "duration": item.get("duration"),
            "default_length": item.get("default_length"), "addable": bool(item.get("addable")),
            "reason": item.get("reason") or "", "text": list(item.get("text") or ()),
            "has_preview": any(_preview_urls(str(item.get("name") or ""), preview)) if item.get("kind") == "block"
            else (TEMPLATE_DIR / str(item.get("name")) / "frame-01.png").exists(),
            "poster": _poster_of(item) if item.get("kind") == "block" else "",
        })
    out.sort(key=lambda i: order.get(i["group"], 9))   # stable: templates keep their order (GG pop first)
    return out


PREVIEW_HOST = "static.heygen.ai"
PREVIEW_MAX_BYTES = 25 * 1024 * 1024
PREVIEW_TIMEOUT_S = 20.0
PREVIEW_FRAMES = 12
NO_PREVIEW = "No preview for this one."
PREVIEW_FAILED = "Couldn't get the preview. Check the internet connection."
_SAFE_NAME = re.compile(r"^[a-z0-9][a-z0-9._-]{0,80}$")
# Where their catalog keeps every block's preview (<name>.mp4, <name>.png).
# Most registry entries name these files; about 80 name none, yet their files
# are there all the same, so the page reads them from the same folder.
CATALOG_PREVIEWS = "https://static.heygen.ai/hyperframes-oss/docs/images/catalog/blocks/"


def _preview_url(url) -> str:
    from urllib.parse import urlparse

    url = str(url or "")
    try:
        parsed = urlparse(url)
    except ValueError:
        return ""
    return url if parsed.scheme == "https" and parsed.hostname == PREVIEW_HOST else ""


def _preview_urls(name: str, preview: dict | None) -> tuple[str, str]:
    """(poster URL, video URL) of a block's preview: the ones its registry
    entry names, else the catalog's own files for that name."""
    preview = preview if isinstance(preview, dict) else {}
    if not (preview.get("poster") or preview.get("thumbnail") or preview.get("video")):
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,80}", name or ""):
            return "", ""
        preview = {"poster": f"{CATALOG_PREVIEWS}{name}.png", "video": f"{CATALOG_PREVIEWS}{name}.mp4"}
    return _preview_url(preview.get("poster") or preview.get("thumbnail")), _preview_url(preview.get("video"))


def _missing(error: Exception) -> bool:
    """A preview file their host doesn't have (it answers 403 or 404 then)."""
    import urllib.error

    return isinstance(error, urllib.error.HTTPError) and error.code in (403, 404, 410)


def _download(url: str, dest: Path) -> None:
    """One preview file over IPv4 (IPv6 to some hosts stalls on his PC),
    at most PREVIEW_MAX_BYTES, PREVIEW_TIMEOUT_S."""
    import socket
    import urllib.request

    real = socket.getaddrinfo

    def v4(host, *a, **k):
        return [r for r in real(host, *a, **k) if r[0] == socket.AF_INET] or real(host, *a, **k)

    tmp = dest.with_suffix(dest.suffix + ".part")
    socket.getaddrinfo = v4
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "ClipsKitty"})
        with urllib.request.urlopen(req, timeout=PREVIEW_TIMEOUT_S) as r, open(tmp, "wb") as f:
            if int(r.headers.get("Content-Length") or 0) > PREVIEW_MAX_BYTES:
                raise HyperFramesError("preview too large")
            got = 0
            while True:
                chunk = r.read(65536)
                if not chunk:
                    break
                got += len(chunk)
                if got > PREVIEW_MAX_BYTES:
                    raise HyperFramesError("preview too large")
                f.write(chunk)
        os.replace(tmp, dest)
    finally:
        from core.paths import discard

        socket.getaddrinfo = real
        discard(tmp)


def _frames_from(mp4: Path, folder: Path) -> list[Path]:
    """PREVIEW_FRAMES pictures (360 px wide) spread over a preview MP4, for
    the page to play as a loop (its UI has no video player)."""
    from core.binaries import ffmpeg, ffprobe

    probe = spawn([ffprobe(), "-v", "error", "-show_entries", "format=duration", "-of", "json", str(mp4)],
                  capture_output=True, text=True, timeout=60)
    try:
        seconds = float(json.loads(probe.stdout or "{}")["format"]["duration"])
    except (ValueError, KeyError, TypeError):
        seconds = 4.0
    rate = PREVIEW_FRAMES / max(0.5, seconds)
    for old in folder.glob("frame-*.png"):
        old.unlink(missing_ok=True)
    spawn([ffmpeg(), "-v", "error", "-y", "-i", str(mp4), "-vf", f"fps={rate:.4f},scale=360:-2",
           "-frames:v", str(PREVIEW_FRAMES), str(folder / "frame-%02d.png")],
          capture_output=True, timeout=120, check=True)
    return sorted(folder.glob("frame-*.png"))


def preview_files(name: str, data_dir: Path, root: Path | None = None, download=None) -> dict:
    """The page's preview of one effect: {"poster", "frames"} (paths), or
    {"error": a plain line}.

    Templates answer from video/hf_templates (no download). A catalog block
    uses only the poster and MP4 its registry cache names, https on
    static.heygen.ai, at most 25 MB each: fetched the first time into
    <data>/animations/previews/<name>/, then cut into PREVIEW_FRAMES
    pictures; later calls read the folder. Nothing else is downloaded."""
    name = str(name or "").strip()
    if not _SAFE_NAME.match(name):
        return {"error": NO_PREVIEW}
    from core.paths import inside

    folder = inside(animations_dir(data_dir) / "previews", name)
    if folder is None:
        return {"error": NO_PREVIEW}
    name = folder.name      # the checked folder's own name from here on (py/path-injection)
    if name in TEMPLATES:
        # Copied from the app's own files into the data folder, so the
        # editor shows pictures from one place only.
        own = [template_file(name).with_suffix(".png"), *sorted((TEMPLATE_DIR / name).glob("frame-*.png"))]
        own = [f for f in own if f.exists()]
        if not own:
            return {"error": NO_PREVIEW}
        try:
            folder.mkdir(parents=True, exist_ok=True)
            for f in own:
                dest = folder / ("poster.png" if f.parent == TEMPLATE_DIR else f.name)
                if not dest.exists() or dest.stat().st_size != f.stat().st_size:
                    shutil.copyfile(f, dest)
        except OSError:
            return {"error": NO_PREVIEW}
        poster = folder / "poster.png"
        return {"poster": str(poster) if poster.exists() else "",
                "frames": [str(folder / f.name) for f in own if f.parent != TEMPLATE_DIR]}
    mp4 = folder / "preview.mp4"
    # The poster keeps its own kind (.png or .jpg): the editor reads a
    # picture by its file name's ending.
    poster = next((p for p in (folder / "poster.jpg", folder / "poster.png") if p.exists()), folder / "poster.jpg")
    if (folder / "done").exists() and (poster.exists() or mp4.exists()):
        frames = sorted(folder.glob("frame-*.png"))
        if frames or not mp4.exists():
            return {"poster": str(poster) if poster.exists() else "", "frames": [str(f) for f in frames]}
    item = registry_item(name, root)
    if not item:
        return {"error": NO_PREVIEW}
    poster_url, video_url = _preview_urls(name, item.get("preview"))
    if not poster_url and not video_url:
        return {"error": NO_PREVIEW}
    if poster_url.lower().endswith(".png"):
        poster = folder / "poster.png"
    fetch = download or _download
    failed = False
    try:
        folder.mkdir(parents=True, exist_ok=True)
        # Each file on its own: a poster their host doesn't have (some
        # blocks have only the video) never costs the moving preview.
        for url, dest in ((poster_url, poster), (video_url, mp4)):
            if url and not dest.exists():
                try:
                    fetch(url, dest)
                except (OSError, HyperFramesError) as e:
                    if not _missing(e):
                        failed = True
                    log.warning("hyperframes: preview file %s of %s: %s", dest.name, _loggable(name), _loggable(e))
        frames = _frames_from(mp4, folder) if mp4.exists() else []
        if not failed:
            (folder / "done").write_text("1", encoding="utf-8")
    except (OSError, HyperFramesError, subprocess.SubprocessError, ValueError) as e:
        log.warning("hyperframes: preview of %s failed: %s", _loggable(name), _loggable(e))
        return {"error": PREVIEW_FAILED}
    if not poster.exists() and not frames:
        return {"error": PREVIEW_FAILED if failed else NO_PREVIEW}
    return {"poster": str(poster) if poster.exists() else "", "frames": [str(f) for f in frames]}


_VARIABLES = re.compile(r"data-composition-variables\s*=\s*'([^']*)'", re.S)


def declared_variables(html: str) -> list[dict]:
    """The variables a composition declares (`data-composition-variables`)."""
    m = _VARIABLES.search(html or "")
    if not m:
        return []
    try:
        found = json.loads(m.group(1))
    except ValueError:
        return []
    return [v for v in found if isinstance(v, dict) and v.get("id")] if isinstance(found, list) else []


def new_project(workdir: Path, size: tuple[int, int], root: Path | None = None) -> Path:
    """A blank project from their own `init`, at the clip's canvas."""
    preset = PRESETS.get(tuple(size))
    if preset is None:
        raise HyperFramesError(
            f"Animations work on 1080x1920, 1920x1080 and 1080x1080 clips, not {size[0]}x{size[1]}.")
    result = run_cli(["init", "anim", "--example", "blank", "--non-interactive", "--skip-skills",
                      "--resolution", preset], cwd=workdir, root=root, timeout=120)
    project = Path(workdir) / "anim"
    if result.returncode != 0 or not (project / "index.html").exists():
        raise HyperFramesError("HyperFrames couldn't start a project. " + _tail(result))
    return project


def add_block(project: Path, block: str, variables: dict | None = None, root: Path | None = None) -> dict:
    """Their `hyperframes add <block>`: the block's files go into the project.
    Returns their JSON summary plus the block's size, length and variables."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,80}", block or ""):
        raise HyperFramesError(f"{block!r} isn't a block name from the catalog.")
    args = ["add", block, "--dir", str(project), "--json", "--no-clipboard"]
    if variables:
        args += ["--vars", json.dumps(variables)]
    result = run_cli(args, cwd=project, root=root, timeout=180)
    if result.returncode != 0:
        raise HyperFramesError(f"HyperFrames couldn't add the block {block!r}. "
                               "Check the name with hyperframes_catalog, and the internet connection.")
    out = _json_out(result.stdout)
    if not out.get("ok", True):
        raise HyperFramesError(f"HyperFrames couldn't add the block {block!r}.")
    snippet = str(out.get("snippet") or "")

    def attr(name: str, default: str) -> str:
        m = re.search(rf'{name}="([^"]*)"', snippet)
        return m.group(1) if m and m.group(1) else default

    from core.paths import inside

    comp = inside(Path(project) / "compositions", f"{block}.html")
    html = comp.read_text(encoding="utf-8") if comp is not None and comp.exists() else ""
    return {
        **out,
        "width": int(float(attr("data-width", "1920"))),
        "height": int(float(attr("data-height", "1080"))),
        "duration": float(attr("data-duration", "5")),
        "variables": declared_variables(html),
    }


def known_variables(name: str, root: Path | None = None) -> list[dict] | None:
    """An effect's typed variables when they are known without running their
    CLI (a template's own, their registry cache's, the cached listing's);
    None otherwise."""
    for item in templates():
        if item["name"] == name:
            return item["variables"]
    reg = registry_item(name, root)
    if reg and isinstance(reg.get("variables"), list):
        return [v for v in reg["variables"] if isinstance(v, dict) and v.get("id")]
    cached = _catalog_cache.get(str(root or ""))
    for item in (cached or {}).get("items") or ():
        if item.get("name") == name and item.get("variables"):
            return item["variables"]
    return None


def effect_variables(name: str, root: Path | None = None, data_dir: Path | None = None) -> list[dict]:
    """An effect's typed variables, first hit wins: a template's own; a
    block's from their registry cache; the cached listing's; else the slow
    install (block_variables)."""
    known = known_variables(name, root)
    return known if known is not None else block_variables(name, root)


# Plain colour words a small model writes instead of a hex code.
COLOUR_WORDS = {
    "white": "#ffffff", "black": "#000000", "red": "#e53935", "green": "#43a047", "blue": "#1e88e5",
    "yellow": "#fdd835", "orange": "#fb8c00", "purple": "#8e24aa", "pink": "#ec407a", "cyan": "#00bcd4",
    "teal": "#009688", "gray": "#9e9e9e", "grey": "#9e9e9e", "gold": "#ffc107", "silver": "#c0c0c0",
    "brown": "#6d4c41", "navy": "#1a237e", "lime": "#c0ca33", "magenta": "#d81b60", "light blue": "#90caf9",
}
_HEX = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|[0-9a-fA-F]{8})$")


# A text line left blank on purpose: shows as nothing, never as the sample words.
BLANK_LINE = "\u00a0"


def check_pick(name: str, given: dict | None, declared: list[dict], others=None, page: bool = False) -> dict:
    """The model's variables checked against the effect's own types, as the
    values to render: unknown names are refused with the real ones
    (check_variables); an enum takes its value or label in any case; a
    colour a hex code or a plain colour word; a number is clamped (a small
    model's slip never fails a make); a string is trimmed to 120 characters;
    a missing one gets its default. `page`: asked from the editor's
    Animations page, so an empty text line is worded for a person filling
    in a form, not for a model."""
    check_variables(name, given, declared, others)
    given = dict(given or {})
    texts = [str(v.get("id")) for v in declared if str(v.get("type") or "string") == "string"]
    out: dict = {}
    for var in declared:
        vid = var.get("id")
        kind = str(var.get("type") or "string")
        if vid not in given:
            if kind == "string":
                out[vid] = ""     # never a sample name in the empty line
            elif var.get("default") is not None:
                out[vid] = var["default"]
            continue
        value = given[vid]
        if kind == "enum":
            options = [o for o in var.get("options") or () if isinstance(o, dict)]
            want = str(value).strip().lower()
            hit = next((o["value"] for o in options
                        if str(o.get("value")).lower() == want or str(o.get("label") or "").lower() == want), None)
            if hit is None:
                raise HyperFramesError(f"{vid} is one of: " + ", ".join(str(o.get("value")) for o in options) + ".")
            out[vid] = hit
        elif kind == "color":
            text = str(value).strip().lower()
            text = COLOUR_WORDS.get(text, text)
            if not _HEX.match(text):
                raise HyperFramesError(f"{vid} is a colour: a code like #ffcc00 or a word like red or white.")
            out[vid] = text
        elif kind == "number":
            try:
                number = float(value)
            except (TypeError, ValueError):
                raise HyperFramesError(f"{vid} is a number.") from None
            if var.get("min") is not None:
                number = max(float(var["min"]), number)
            if var.get("max") is not None:
                number = min(float(var["max"]), number)
            out[vid] = int(number) if number == int(number) else number
        elif kind == "boolean":
            out[vid] = value if isinstance(value, bool) else str(value).strip().lower() in ("true", "yes", "1", "on")
        elif value == BLANK_LINE:
            # A line blanked on purpose (below) and sent back unchanged, as
            # the Animations page does on an edit: it stays blank, so the
            # page can re-make an AI Chat "GG" lower third (fix:int-byhand).
            out[vid] = BLANK_LINE
        else:
            out[vid] = " ".join(str(value).split())[:120]
    missing = [t for t in texts if out.get(t) != BLANK_LINE and not str(out.get(t) or "").strip()]
    if missing and page:
        labels = {str(v.get("id")): str(v.get("label") or v.get("id")) for v in declared}
        raise HyperFramesError("Fill in " + " and ".join(labels.get(m, m) for m in missing)
                               + ": an empty line would show the block's sample words.")
    if missing and len(missing) < len(texts):
        # Their words on one line of a two-line block ("a lower third that
        # says GG"): the other lines stay blank. An empty value would show
        # the block's sample words (`vars.TXT_SUB || "Sonderbericht"`), so
        # they get a no-break space, which the block shows as nothing
        # (int:byhand, his click-through of 2026-12-03).
        for vid in missing:
            out[vid] = BLANK_LINE
        missing = []
    if missing:
        # Its sample words ("BILD EXKLUSIV", "Sonderbericht", "Dr. Maya Chen")
        # would go on the person's clip otherwise: some blocks show their
        # sample for an empty line too (fix:anim e2e, lower-third-bild).
        raise HyperFramesError(f"{name} shows words: set {' and '.join(missing)} in variables to the words "
                               "they want (a short second line is fine).")
    return out


def block_variables(block: str, root: Path | None = None) -> list[dict]:
    """A block's variables, from the composition `hyperframes add` installs."""
    if block not in _variables_cache:
        work = _scratch()
        try:
            project = new_project(work, (1920, 1080), root=root)
            _variables_cache[block] = add_block(project, block, root=root)["variables"]
        finally:
            shutil.rmtree(work, ignore_errors=True)
    return _variables_cache[block]


# Their safe band for text on 9:16 (references/types/vertical.md), on 1080x1920.
SAFE_BAND = (120, 288, 768, 960)   # x, y, width, height


def fit_mode(item: dict, html: str, size: tuple[int, int], bsize: tuple[int, int]) -> str:
    """How a block of another shape goes on the clip's canvas:
    "cover" for an effect that fills the frame (no words in it: snow,
    leaks, rain), "box" for a card or title of 16:9 on a 9:16 clip (fitted by
    what it shows into the safe band), "fit" otherwise (today's)."""
    w, h = size
    bw, bh = bsize
    if (bw, bh) == (w, h):
        return "fit"
    if item.get("native") or native_guess(item):
        # Lays itself out at any size (vmin units, inset 0): hosted at the
        # clip's own size, REC in the corner of the 9:16 frame.
        return "native"
    words = has_text(html) if html else not full_frame_guess(item)
    if item.get("kind") == "template" or (not words and full_frame_guess(item)):
        return "cover"
    if h > w and bw > bh:
        return "box"
    return "fit"


def placement(mode: str, size: tuple[int, int], bsize: tuple[int, int], box=None) -> tuple[float, int, int]:
    """(scale, left, top) of a block of size `bsize` on the canvas `size`.

    fit: inside, centred (today). cover: fills, centred, the sides cropped.
    box: the block's visible box (x, y, w, h in its own pixels) as large as
    fits their safe band, never larger than the block's own size, centred
    across, keeping its relative height (a lower third low in the band)."""
    w, h = size
    bw, bh = bsize
    if mode == "native":
        return 1.0, 0, 0
    if mode == "cover":
        scale = max(w / bw, h / bh)
        return scale, round((w - bw * scale) / 2), round((h - bh * scale) / 2)
    if mode == "box" and box:
        bx, by, bwid, bhei = box
        sx, sy, sw, sh = SAFE_BAND
        sx, sw = sx * w / 1080, sw * w / 1080
        sy, sh = sy * h / 1920, sh * h / 1920
        scale = min(sw / max(1, bwid), sh / max(1, bhei), 1.0)
        left = round(w / 2 - (bx + bwid / 2) * scale)
        room = sh - bhei * scale
        rel = by / (bh - bhei) if bh > bhei else 0.5
        top = round(sy + max(0.0, min(1.0, rel)) * max(0.0, room) - by * scale)
        return scale, left, top
    scale = min(w / bw, h / bh)
    return scale, round((w - bw * scale) / 2), round((h - bh * scale) / 2)


def alpha_box(png: Path, threshold: int = 16) -> tuple[int, int, int, int] | None:
    """The bounding box (x, y, w, h) of a picture's pixels with alpha above
    `threshold`, read with the app's FFmpeg; None when it is empty or has no
    alpha to read."""
    from core.binaries import ffmpeg, ffprobe

    try:
        probe = spawn([ffprobe(), "-v", "error", "-select_streams", "v:0", "-show_entries",
                       "stream=width,height", "-of", "json", str(png)], capture_output=True, text=True, timeout=60)
        stream = (json.loads(probe.stdout or "{}").get("streams") or [{}])[0]
        w, h = int(stream["width"]), int(stream["height"])
        out = spawn([ffmpeg(), "-v", "error", "-i", str(png), "-vf", "format=rgba,alphaextract",
                     "-f", "rawvideo", "-pix_fmt", "gray", "-"], capture_output=True, timeout=60)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        return None
    data = out.stdout or b""
    if len(data) < w * h:
        return None
    table = bytes(1 if v > threshold else 0 for v in range(256))
    marks = data[:w * h].translate(table)
    rows = [r for r in range(h) if 1 in marks[r * w:(r + 1) * w]]
    if not rows:
        return None
    left, right = w, -1
    for r in rows:
        row = marks[r * w:(r + 1) * w]
        left = min(left, row.find(1))
        right = max(right, row.rfind(1))
    return left, rows[0], right - left + 1, rows[-1] - rows[0] + 1


def content_box(project: Path, block: str, info: dict, duration: float, variables: dict | None,
                root: Path | None = None) -> tuple[int, int, int, int] | None:
    """What a card shows, in its own pixels: their `snapshot` of the block at
    its own size on a transparent root at 25, 50 and 75 % of its length; the
    union of the pictures' alpha boxes. None when it can't be measured (no
    alpha in the stills, or the snapshot failed): the caller keeps the fit."""
    bw, bh = info["width"], info["height"]
    index = Path(project) / "index.html"
    kept = index.read_text(encoding="utf-8") if index.exists() else ""
    index.write_text(block_root(block, info, (bw, bh), duration, variables), encoding="utf-8")
    snaps = Path(project) / ".snaps"
    try:
        at = ",".join(f"{duration * f:.2f}" for f in (0.25, 0.5, 0.75))
        result = run_cli(["snapshot", "--at", at, "--no-end", "-o", str(snaps), "--json"], cwd=project,
                         root=root, timeout=180)
        if result.returncode != 0:
            return None
        boxes = [b for b in (alpha_box(p) for p in sorted(snaps.glob("*.png"))) if b]
    finally:
        index.write_text(kept, encoding="utf-8")
        shutil.rmtree(snaps, ignore_errors=True)
    if not boxes:
        return None
    x0 = min(b[0] for b in boxes)
    y0 = min(b[1] for b in boxes)
    x1 = max(b[0] + b[2] for b in boxes)
    y1 = max(b[1] + b[3] for b in boxes)
    if (x1 - x0) * (y1 - y0) > 0.95 * bw * bh:
        return None     # an opaque still: nothing to learn from it
    return x0, y0, x1 - x0, y1 - y0


def block_root(block: str, info: dict, size: tuple[int, int], duration: float, variables: dict | None,
               mode: str = "fit", box=None) -> str:
    """index.html hosting one catalog block over a transparent root at the
    clip's size. A block of another shape is placed by `mode` (placement()):
    fitted inside (the default), covering the frame, or fitted by its
    visible box into the safe band."""
    w, h = size
    bw, bh = (w, h) if mode == "native" else (info["width"], info["height"])
    scale, left, top = placement(mode, size, (bw, bh), box)
    values = json.dumps(variables or {}).replace("'", "&#39;")
    return f"""<!doctype html>
<html lang="en">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width={w}, height={h}" />
    <style>
      html, body {{ margin: 0; width: {w}px; height: {h}px; overflow: hidden; background: transparent; }}
      #root {{ position: relative; width: {w}px; height: {h}px; background: transparent; }}
      #fit {{ position: absolute; left: {left}px; top: {top}px; width: {bw}px; height: {bh}px;
              transform: scale({scale:.6f}); transform-origin: 0 0; }}
    </style>
  </head>
  <body>
    <div id="root" data-composition-id="main" data-no-timeline data-start="0" data-duration="{duration:g}"
         data-width="{w}" data-height="{h}">
      <div id="fit">
        <div id="anim" class="clip" data-composition-id="{block}" data-composition-src="compositions/{block}.html"
             data-start="0" data-duration="{duration:g}" data-track-index="0" data-width="{bw}" data-height="{bh}"
             data-variable-values='{values}'></div>
      </div>
    </div>
  </body>
</html>
"""


def _section(text: str, heading: str) -> str:
    m = re.search(rf"^##\s+{re.escape(heading)}\s*$(.*?)(?=^##\s|\Z)", text or "", re.S | re.M)
    return m.group(1).strip() if m else ""


def _read(root: Path, rel: str) -> str:
    try:
        return (package_dir(root) / "dist" / rel).read_text(encoding="utf-8")
    except OSError:
        return ""


def guide(root: Path | None = None) -> str:
    """A short how-to, drawn from their own docs inside the installed package:
    the render contract (skills/hyperframes/SKILL.md), cards over footage
    (references/overlays.md) and variables (docs/compositions.md)."""
    root = Path(root) if root is not None else vendor_root()
    skill = _read(root, "skills/hyperframes/SKILL.md")
    overlays = _read(root, "skills/hyperframes/references/overlays.md")
    comps = _read(root, "docs/compositions.md")
    if not skill:
        raise HyperFramesError(not_installed_message())
    parts = [
        "HyperFrames animation on a Clips Kitty clip, from HyperFrames' own guide.",
        "Write ONE complete index.html. The root element is "
        '<div id="root" data-composition-id="main" data-start="0" data-duration="<seconds>" '
        'data-width="<clip width>" data-height="<clip height>">, and html, body and #root have '
        "background: transparent, or the animation hides the clip. Load GSAP with "
        '<script src="https://cdn.jsdelivr.net/npm/gsap@3.14.2/dist/gsap.min.js"></script>, '
        'build one paused timeline and register it: window.__timelines["main"] = tl.',
        "Their contract:\n" + _section(skill, "Contract"),
        "Cards over footage:\n" + _section(overlays, "Pitfalls"),
        "Variables:\n" + _section(comps, "Variables")[:700],
        "A catalog block instead: hyperframes_catalog lists them, add_animation with block and "
        "variables puts one on the clip.",
    ]
    return "\n\n".join(p for p in parts if p.strip())


# ---- checking and rendering ----------------------------------------------------


def _tail(result) -> str:
    text = (getattr(result, "stderr", "") or getattr(result, "stdout", "") or "").strip()
    return text[-400:]


def _findings(report: dict):
    for part in (report, *(report.get(k) or {} for k in ("lint", "runtime", "layout", "motion", "craft"))):
        if isinstance(part, dict):
            yield from (f for f in part.get("findings") or [] if isinstance(f, dict))


def _errors_in(report: dict, warn_codes=()) -> list[str]:
    """Their errors, plus their warnings whose code is in `warn_codes`."""
    found = []
    for f in _findings(report):
        if f.get("severity") == "error" or f.get("code") in warn_codes:
            hint = f" Fix: {f['fixHint']}" if f.get("fixHint") else ""
            found.append(f"{f.get('code', 'error')}: {f.get('message', '')}{hint}".strip())
    return list(dict.fromkeys(found))


# Their warnings. sweep_static ("nothing on screen moved under seek") is
# counted for written effects, outside html and the in-app templates.
# first_frame_empty is never counted: their check raises it on snow,
# starfield, both leak overlays (review:anim finding 2) and lens-rain, with
# marks on screen at 0 s; the measured gate (visibility) catches empty output.
WARN_STILL = "sweep_static"
WARN_EMPTY_START = "first_frame_empty"
STILL = "That effect came out still: nothing in it moves. Try another effect or other settings."


def validate(project: Path, root: Path | None = None, warn_codes=(), extra=()) -> list[str]:
    """Their `lint --json`, then `check --json` (lint, runtime and layout in
    headless Chrome). The errors, in their words, plus the warnings named in
    `warn_codes`; empty when it passes. Other warnings never stop a render.
    `extra` goes on check's command line (e.g. --safe-zone shorts)."""
    lint = run_cli(["lint", "--json"], cwd=project, root=root, timeout=120)
    errors = _errors_in(_json_out(lint.stdout)) if (lint.stdout or "").strip() else []
    if errors:
        return errors
    passed_over = False
    for attempt in range(2):
        check = run_cli(["check", "--json", *extra], cwd=project, root=root, timeout=600)
        if not (check.stdout or "").strip():
            if check.returncode != 0 and attempt == 0 and "EPERM" in _tail(check):
                continue
            return [f"check failed: {_tail(check)}"] if check.returncode != 0 else []
        report = _json_out(check.stdout)
        errors = _errors_in(report, warn_codes)
        # Their headless browser can fail to close on Windows ("kill EPERM"),
        # most of all with the PC busy: a hiccup of the check, not of the
        # animation. Once more (check:anim M5); if only such failures are
        # left, the animation goes on (the render and its gate still measure
        # what it shows), with a warning in the log (fix-1205).
        content = [e for e in errors if not process_end_failure(e)]
        if errors and not content:
            if attempt == 0:
                continue
            log.warning("HyperFrames' check could not end its own processes (%s); the animation goes on.",
                        " | ".join(errors[:3]))
            print("      HyperFrames' check could not end its own processes; the animation goes on.")
            errors, passed_over = [], True
        else:
            # A real failure stops it, in its own words only.
            errors = content
        break
    if not errors and not passed_over and report.get("ok") is False and check.returncode != 0:
        errors = [f"check failed: {_tail(check)}"]
    return errors


# A part of a check failure that is only about ending a process: Node's
# "kill EPERM" (or ESRCH, EACCES) when their headless browser or its helpers
# can't be stopped. check_cleanup_failure is their code for closing the
# browser after the check went through.
_KILL_FAILED = re.compile(r"^kill E[A-Z]+$")
PROCESS_END_CODES = ("check_cleanup_failure",)


def process_end_failure(error: str) -> bool:
    """Whether one of validate's errors ("code: message[ Fix: hint]") is
    only about ending HyperFrames' own processes, not about the animation:
    check_cleanup_failure, or a check_runtime_failure whose every part is a
    failed kill."""
    code, _, message = str(error or "").partition(":")
    code = code.strip()
    message = message.split(" Fix: ", 1)[0].strip()
    if code in PROCESS_END_CODES:
        return True
    if code != "check_runtime_failure":
        return False
    parts = [p.strip() for p in message.split(";") if p.strip()]
    return bool(parts) and all(_KILL_FAILED.match(p) for p in parts)


def render(project: Path, out: Path, fps: float = 30, root: Path | None = None, timeout: float = 1800,
           on_progress=None) -> Path:
    """Their `render --format mov`: ProRes 4444 with alpha, at the project's
    canvas (the clip's size) and the clip's frame rate.

    With `on_progress`, their progress lines are read live and passed on as
    {"stage": "render", "pct", "done", "total", "code"}; only the log output
    differs, the MOV is the same. Without it, the run is exactly as before
    (--quiet)."""
    fps_arg = str(int(round(fps))) if abs(fps - round(fps)) < 0.01 else f"{fps:.3f}"
    if on_progress is None:
        result = run_cli(["render", "--format", "mov", "--fps", fps_arg, "--quiet", "-o", str(out)],
                         cwd=project, root=root, timeout=timeout)
    else:
        result = run_cli_live(["render", "--format", "mov", "--fps", fps_arg, "-o", str(out)],
                              cwd=project, root=root, timeout=timeout,
                              on_line=lambda p: on_progress({"stage": "render", **p}))
    if result.returncode != 0 or not Path(out).exists():
        raise HyperFramesError("HyperFrames couldn't render the animation. " + _tail(result))
    return Path(out)


SOLID_BOX = 0.9


def alpha_cover(mov: Path, at: float, box=None) -> float:
    """How much of the frame at `at` seconds the animation covers, 0 to 1,
    from its alpha channel (0 = fully transparent, 1 = a solid frame).
    `box` (x, y, w, h in pixels) measures that part of the frame only."""
    from core.binaries import ffmpeg

    crop = ""
    if box:
        x, y, w, h = (max(0, int(round(float(v)))) for v in box)
        if w >= 2 and h >= 2:
            crop = f"crop={w}:{h}:{x}:{y},"
    # rgba first: alphaextract straight off yuva444p12le, then scaled, read
    # about 7/255 on a fully empty frame (review:anim). An area scale: the
    # default bicubic one dithers an empty frame to 1/255 in places.
    out = spawn([ffmpeg(), "-v", "error", "-ss", f"{max(0.0, at):.3f}", "-i", str(mov), "-frames:v", "1",
                 "-vf", f"format=rgba,{crop}alphaextract,scale=64:64:flags=area", "-f", "rawvideo",
                 "-pix_fmt", "gray", "-"],
                capture_output=True, timeout=120)
    data = out.stdout or b""
    return (sum(data) / (255 * len(data))) if data else 0.0


# The output gate (N1): a frame SHOWS when at least SHOWN_SHARE of its pixels
# have alpha above SHOWN_ALPHA, or its mean alpha is at least SHOWN_MEAN (soft
# glows and leaks). Calibrated on 13 real MOVs (review:anim): the faintest good
# one is 3x over the line, both of his rain MOVs read 0.
SHOWN_ALPHA = 96
SHOWN_SHARE = 0.0005
SHOWN_MEAN = 0.02
MOVED_DIFF = 24
MOVED_SHARE = 0.001
INVISIBLE = "The animation came out invisible, so it wasn't added."
TOO_FAINT = "The animation came out too faint to see, so it wasn't added. Try a heavier setting."


def _probe_size(mov: Path) -> tuple[int, int]:
    from core.binaries import ffprobe

    out = spawn([ffprobe(), "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                 "-of", "json", str(mov)], capture_output=True, text=True, timeout=60)
    stream = (json.loads(out.stdout or "{}").get("streams") or [{}])[0]
    return int(stream.get("width") or 0), int(stream.get("height") or 0)


def _alpha_frame(mov: Path, at: float, size: tuple[int, int]) -> bytes:
    from core.binaries import ffmpeg

    out = spawn([ffmpeg(), "-v", "error", "-ss", f"{max(0.0, at):.3f}", "-i", str(mov), "-frames:v", "1",
                 "-vf", "format=rgba,alphaextract", "-f", "rawvideo", "-pix_fmt", "gray", "-"],
                capture_output=True, timeout=120)
    data = out.stdout or b""
    return data[:size[0] * size[1]]


def frame_stats(data: bytes, size: tuple[int, int]) -> dict:
    """One alpha frame's share of clearly drawn pixels and its mean alpha."""
    if not data:
        return {"share": 0.0, "mean": 0.0}
    table = bytes(1 if v > SHOWN_ALPHA else 0 for v in range(256))
    return {"share": data.translate(table).count(1) / len(data), "mean": sum(data) / (255 * len(data))}


def _thin(data: bytes, size: tuple[int, int], step: int = 4) -> bytes:
    w, h = size
    if not data or len(data) < w * h:
        return b""
    return b"".join(data[r * w:(r + 1) * w:step] for r in range(0, h, step))


def visibility(mov: Path, duration: float, size: tuple[int, int] | None = None) -> dict:
    """How visible a finished MOV is: n evenly spread frames (2 a second, 9 to
    24), each read at full size. {frames, shown, peak_share, mean_alpha,
    moved}: `shown` counts frames that show (SHOWN_*), `moved` is True when
    two sampled frames in a row differ in MOVED_SHARE of their pixels."""
    import math

    size = size or _probe_size(mov)
    n = max(9, min(24, math.ceil(max(0.0, duration) * 2)))
    times = [duration * (i + 0.5) / n for i in range(n)]
    shown = 0
    peak = 0.0
    means = []
    moved = False
    previous = b""
    for t in times:
        data = _alpha_frame(mov, t, size)
        stats = frame_stats(data, size)
        if stats["share"] >= SHOWN_SHARE or stats["mean"] >= SHOWN_MEAN:
            shown += 1
        peak = max(peak, stats["share"])
        means.append(stats["mean"])
        small = _thin(data, size)
        if previous and small and len(previous) == len(small):
            changed = sum(1 for a, b in zip(previous, small) if abs(a - b) > MOVED_DIFF)
            if changed >= MOVED_SHARE * len(small):
                moved = True
        previous = small
    return {"frames": n, "shown": shown, "peak_share": round(peak, 6),
            "mean_alpha": round(sum(means) / len(means), 6) if means else 0.0, "moved": moved}


def gate_message(gate: dict, full_frame: bool) -> str:
    """"" when the gate passes, else the plain sentence why not."""
    if not gate.get("shown"):
        return INVISIBLE
    if full_frame and gate["shown"] * 2 < gate.get("frames", 0):
        return TOO_FAINT
    if full_frame and not gate.get("moved"):
        return STILL
    return ""


# ---- the AI writes the composition ------------------------------------------


# Ollama's generate() keeps answers to 1,024 tokens for clip picking; a whole
# composition needs more room.
OLLAMA_ANSWER_TOKENS = 4096


def _ask(llm, prompt: str) -> str:
    """One answer from the app's own provider system (llm/), so an OpenRouter
    request carries the app's attribution headers like every other one."""
    from llm.ollama_backend import OllamaBackend

    if isinstance(llm, OllamaBackend):
        return llm.generate(prompt, max_tokens=OLLAMA_ANSWER_TOKENS)
    return llm.generate(prompt)


def extract_html(text: str) -> str:
    """The HTML document in a model's answer, without code fences or prose."""
    text = text or ""
    fenced = re.search(r"```(?:html)?\s*(.*?)```", text, re.S | re.I)
    if fenced and "<" in fenced.group(1):
        text = fenced.group(1)
    low = text.lower()
    starts = [i for i in (low.find("<!doctype"), low.find("<html")) if i != -1]
    end = low.rfind("</html>")
    if not starts or end == -1:
        return ""
    return text[min(starts):end + len("</html>")].strip()


# What the box says when a written animation still fails after its one retry:
# their raw lint codes sent the model off inventing causes ("audio", "try
# again later"), so it gets one plain sentence instead.
WRITE_FAILED = ("The AI model couldn't write a working animation for that. Try a catalog block, "
                "simpler words, or a stronger model.")


def skeleton(size: tuple[int, int], duration: float) -> str:
    """A minimal composition that passes their checks, for the model to fill:
    a transparent root, one timed element, start values set with gsap.set."""
    w, h = size
    d = f"{duration:g}"
    return f"""<!doctype html>
<html lang="en">
  <head>
    <meta charset="UTF-8" />
    <style>
      html, body {{ margin: 0; width: {w}px; height: {h}px; overflow: hidden; background: transparent; }}
      #root {{ position: relative; width: {w}px; height: {h}px; background: transparent; }}
      #card {{ position: absolute; left: 0; right: 0; bottom: 200px; text-align: center; }}
      #card .box {{ display: inline-block; padding: 24px 48px; border-radius: 24px; background: #e62117;
                    color: #fff; font: 700 64px sans-serif; }}
    </style>
    <script src="https://cdn.jsdelivr.net/npm/gsap@3.14.2/dist/gsap.min.js"></script>
  </head>
  <body>
    <div id="root" data-composition-id="main" data-start="0" data-duration="{d}" data-width="{w}" data-height="{h}">
      <div id="card" class="clip" data-start="0" data-duration="{d}" data-track-index="0">
        <div class="box">SUBSCRIBE</div>
      </div>
    </div>
    <script>
      const tl = gsap.timeline({{ paused: true }});
      gsap.set("#card .box", {{ opacity: 0, scale: 0.6 }});
      tl.to("#card .box", {{ opacity: 1, scale: 1, duration: 0.4, ease: "back.out(2)" }}, 0);
      tl.to("#card .box", {{ opacity: 0, duration: 0.35, ease: "power2.in" }}, {max(0.0, duration - 0.4):g});
      window.__timelines = window.__timelines || {{}};
      window.__timelines["main"] = tl;
    </script>
  </body>
</html>"""


def writing_prompt(request: str, size: tuple[int, int], duration: float, guide_text: str,
                   previous: str = "", errors: list[str] | None = None) -> str:
    w, h = size
    lines = [
        "You write HyperFrames compositions: HTML that HyperFrames renders to video.",
        guide_text,
        f"Make this animation, to lay over a {w}x{h} video clip: {request.strip()}",
        f"The root is {w}x{h} and lasts {duration:g} seconds (data-duration=\"{duration:g}\"). "
        "Everything outside the animation stays transparent: the clip shows through.",
        "Clips Kitty lays the clip UNDERNEATH your animation itself. So: no <video>, <audio> or "
        "<img> of the clip (no media at all), html, body and #root keep background: transparent, "
        "and set every start value (opacity, x, y, scale, rotation) with gsap.set or the timeline, "
        "never with a CSS transform: GSAP animates transforms, and a CSS transform on the same "
        "element fails their checks.",
        # Their format.md: the rain retry built paused child timelines that
        # never played (his 22:55 MOV, max alpha 0).
        "Only the root timeline is paused; timelines nested inside it are NOT paused (no "
        "{paused: true} on a child timeline, or it never plays). Never call tl.play(). Every element "
        "is placed by the root timeline as a function of time, so seeking to any moment is exact.",
        "An overlay can't see, blur or bend the clip under it: no backdrop-filter, no filter or "
        "mix-blend-mode on the root. An effect over the whole picture (rain, snow, dust, light) is "
        "spread over the WHOLE frame and keeps going until the very end. Make every mark clearly "
        "visible on any footage: at least 12 px, opacity of at least 0.5, and a darker 2 px rim or "
        "shadow on light marks. For randomness use a seeded mulberry32 function, never Math.random.",
        "Start from this working file and change only what the request needs (the elements, "
        "their words, colours and tweens). Keep its structure: the root, each timed element with "
        "class=\"clip\", data-start and data-duration, one paused timeline registered as "
        "window.__timelines[\"main\"]:\n" + skeleton(size, duration),
        "Answer with the complete index.html only, from <!doctype html> to </html>.",
    ]
    if h > w:
        vertical = _read_ref("references/types/vertical.md")
        if vertical:
            lines.insert(2, "On this 9:16 clip, their vertical guide:\n" + vertical)
    if previous and errors:
        lines += [
            "Your last answer needs fixing. Fix these and answer with the whole corrected file:",
            "\n".join(f"- {e}" for e in errors[:12]),
            "Your last answer:",
            previous,
        ]
    return "\n\n".join(lines)


def _read_ref(rel: str) -> str:
    """One of their skill's reference files, from the installed package."""
    try:
        return (package_dir(vendor_root()) / "dist" / "skills" / "hyperframes" / rel).read_text(encoding="utf-8")
    except OSError:
        return ""


def check_variables(block: str, given: dict | None, declared: list[dict], others=None) -> None:
    """A block's words only show when they go in its own variables; an unknown
    name is ignored by their renderer and the demo text plays instead. Say
    which names it has, so the model tries again with those. `others()`
    names the effects that do take words, for one that takes none."""
    unknown = [k for k in (given or {}) if k not in {v.get("id") for v in declared}]
    if not unknown:
        return
    names = ", ".join(str(v.get("id")) for v in declared)
    missing = ", ".join(unknown)
    takes_words = any(str(v.get("type") or "string") == "string" for v in declared)
    if not takes_words:
        named = others() if callable(others) else ""
        lead = (f"{block} has no variables, so it has no {missing}: it plays as designed."
                if not names else f"{block} has no {missing}. Its settings are: {names}.")
        tail = (f" It shows no words of theirs; for their own words use one of these, with effect set to "
                f"its name: {named}." if named else " Leave those out, or pick another effect.")
        raise HyperFramesError(lead + tail)
    raise HyperFramesError(f"{block} has no {missing}. Its words go in: {names}. "
                           "Use those names in variables and try again.")


# ---- how long one takes ---------------------------------------------------------

# Measured on the RTX 2060-class test PC (design:fix, 2026-11-27): the model
# writing a request (about 25 s an ask, 50 s with the common lint retry; a
# cloud model is quicker), their check (4.8 s for 4 s, 7.8 s for 21.5 s) and
# their render (20.6 s for 240 frames, 78.5 s for 1291).
WRITE_LOCAL_S = 45.0
WRITE_CLOUD_S = 20.0
STAGES = ("write", "check", "render", "gate", "review")
# The gate reads about 0.3 s a sampled frame; a cloud review round about 15 s;
# a card's content-box snapshot adds about 5 s to its check.
GATE_PER_FRAME_S = 0.3
REVIEW_S = 15.0
BOX_SNAPSHOT_S = 5.0
# The makes the estimate learns from, and how far it may move the defaults.
HISTORY_USED = 10
RATIO_CLAMP = (0.5, 2.0)


def _check_default(seconds: float) -> float:
    return 5.0 + 0.15 * max(0.0, seconds)


def _render_default(frames: int) -> float:
    return 9.0 + 0.055 * max(0, frames)


def _median(values: list[float]) -> float | None:
    values = sorted(values)
    if not values:
        return None
    mid = len(values) // 2
    return values[mid] if len(values) % 2 else (values[mid - 1] + values[mid]) / 2


def _local(model: str) -> bool:
    from llm.spec import on_this_network

    try:
        return on_this_network(model or "")
    except Exception:
        return True


def gate_frames(seconds: float) -> int:
    import math

    return max(9, min(24, math.ceil(max(0.0, seconds) * 2)))


def estimate(kind: str, frames: int, seconds: float, model: str = "", history=None, box: bool = False) -> dict:
    """Seconds each stage should take: {"write", "check", "render", "gate", "review"}.
    Ready-made effects (template, block, component, html) have no write or
    review stage; a written request (a cloud writer) has both.

    The measured defaults, corrected by this PC's own past makes (`history`,
    timings.json): the write time is the median of the last ones of the same
    kind and model, and check and render are scaled by the median of measured
    ÷ default, kept to 0.5-2. Bad or missing history means the defaults."""
    write = (WRITE_LOCAL_S if _local(model) else WRITE_CLOUD_S) if kind == "request" else 0.0
    check = _check_default(seconds)
    render_s = _render_default(frames)
    entries = [h for h in (history if isinstance(history, list) else []) if isinstance(h, dict)][-HISTORY_USED:]

    def num(entry, key):
        try:
            value = float(entry.get(key))
        except (TypeError, ValueError):
            return None
        return value if value >= 0 else None

    if kind == "request":
        same = [num(h, "write_s") for h in entries if h.get("kind") == kind and str(h.get("model") or "") == model]
        median = _median([v for v in same if v is not None])
        if median is not None:
            write = median
    ratios = {"check": [], "render": []}
    for h in entries:
        secs, frs, c, r = num(h, "seconds"), num(h, "frames"), num(h, "check_s"), num(h, "render_s")
        if secs is not None and c is not None:
            ratios["check"].append(c / _check_default(secs))
        if frs is not None and r is not None:
            ratios["render"].append(r / _render_default(int(frs)))
    low, high = RATIO_CLAMP
    for stage in ratios:
        median = _median(ratios[stage])
        if median is not None:
            factor = min(high, max(low, median))
            if stage == "check":
                check *= factor
            else:
                render_s *= factor
    if box:
        check += BOX_SNAPSHOT_S
    gate = GATE_PER_FRAME_S * gate_frames(seconds)
    review = REVIEW_S if kind == "request" and not _local(model) else 0.0
    return {"write": round(write, 1), "check": round(check, 1), "render": round(render_s, 1),
            "gate": round(gate, 1), "review": round(review, 1)}


# Their render runs in passes, all in one pct (chunk-GUB3SLZA.js): set-up to
# 25, the frames captured 25-80, encoded 80-90, the MOV assembled 90-99. The
# passes take very different time per point (rain, 658 frames: 26 s for the
# 55 capture points, 19 s for the 10 encode ones), so their pct is turned into
# the plan's own seconds first: RENDER_SETUP_S of set-up (_render_default),
# then each pass's share of the per-frame part.
RENDER_SETUP_S = 9.0
RENDER_PASSES = ((25.0, 80.0, 0.55), (80.0, 90.0, 0.40), (90.0, 99.0, 0.05))
# How far the measured speed may move the plan (x0.5 to x4). It moves it in
# step with how much of the render is done, so an early, noisy rate barely
# counts and the plan is never replaced at once (ux-anim-round-2 N7).
SPEED_CLAMP = (0.5, 4.0)
# The time left shown never falls faster than the clock, and rises by at most
# (RISE_S - 1) for each second gone by: a make slower than planned holds the
# number almost still rather than climbing back up.
RISE_S = 1.25


def render_share(pct: float | None) -> float:
    """Their render pct as the share (0 to 1) of the per-frame work done,
    weighted by how long each pass takes."""
    if pct is None:
        return 0.0
    done = 0.0
    for low, high, share in RENDER_PASSES:
        done += share * min(1.0, max(0.0, (float(pct) - low) / (high - low)))
    return done


class _Progress:
    """What make() tells `on_progress`: the stage, the seconds left in it and
    the ones after it (eta_s, from estimate()) and the seconds so far. A
    failing callback is logged and never stops a make.

    One time left for the whole make: it counts down once across the stages
    and their render's passes, and the render reports one percent for all of
    its passes (no frame count that starts over)."""

    def __init__(self, callback, t0: float):
        self.callback = callback
        self.t0 = t0
        self.est: dict | None = None
        self.planned: dict | None = None
        self.frames = 0
        self.stage: str | None = None
        self.since = t0
        self.pct: float | None = None
        # The last eta reported and when, for the whole make, so a stage
        # change or a new rate never makes the shown time jump.
        self.last: tuple[float, float] | None = None

    def plan(self, frames: int, est: dict) -> None:
        self.frames = frames
        self.est = dict(est)
        self.planned = dict(est)

    def _render_left(self, spent: float) -> float:
        total = self.est.get("render", 0.0) if self.est else 0.0
        if total <= 0:
            return 0.0
        setup = min(total, RENDER_SETUP_S * total / _render_default(self.frames))
        if self.pct is None or self.pct < RENDER_PASSES[0][0]:
            done = min(spent, setup)
        else:
            done = setup + (total - setup) * render_share(self.pct)
        done = min(done, total)
        if done <= 0:
            return total
        low, high = SPEED_CLAMP
        speed = min(high, max(low, spent / done)) if spent > 0 else 1.0
        speed = 1.0 + (speed - 1.0) * done / total
        return (total - done) * speed

    def left(self, now: float) -> float | None:
        if self.stage == "done":
            return 0.0
        if not self.est or self.stage not in STAGES:
            return None
        i = STAGES.index(self.stage)
        spent = now - self.since
        if self.stage == "render":
            here = self._render_left(spent)
        else:
            here = max(0.0, self.est.get(self.stage, 0.0) - spent)
        return here + sum(self.est.get(s, 0.0) for s in STAGES[i + 1:])

    def again(self, attempt: int = 2) -> None:
        """The model writes it again: the write stage gets half its estimate
        again, so the time left never drops to nothing meanwhile."""
        if self.est:
            spent = time.monotonic() - self.since if self.stage == "write" else 0.0
            self.est["write"] = max(self.est["write"], spent + max(self.est["write"], WRITE_CLOUD_S) / 2)
        self.stage = None
        self.report("write", attempt=attempt)

    def report(self, stage: str, **extra) -> None:
        now = time.monotonic()
        if stage != self.stage:
            self.stage, self.since = stage, now
            self.pct = None
        if stage == "render":
            try:
                pct = float(extra["pct"]) if extra.get("pct") is not None else None
            except (TypeError, ValueError):
                pct = None
            if pct is not None:
                self.pct = max(self.pct or 0.0, pct)
            # One percent for all of their passes; their per-pass frame
            # counts went 658 of 658, then 30 of 658 (ux-anim-round-2 N7).
            extra = {k: v for k, v in extra.items() if k not in ("pct", "done", "total")}
            extra.update(pct=None if self.pct is None else round(100 * render_share(self.pct), 1),
                         done=None, total=None)
        if self.callback is None:
            return
        left = self.left(now)
        if left is not None and self.last is not None and stage != "done":
            dt = max(0.0, now - self.last[1])
            fallen = max(0.0, self.last[0] - dt)
            left = min(max(left, fallen), fallen + RISE_S * dt)
        if left is not None:
            self.last = (left, now)
        try:
            self.callback({"stage": stage, "eta_s": None if left is None else round(left, 1),
                           "elapsed_s": round(now - self.t0, 1), **extra})
        except Exception:
            log.exception("hyperframes: progress callback failed")


# ---- one animation, made and rendered ------------------------------------------


def make(spec: dict, *, size: tuple[int, int], fps: float, out_dir: Path, llm_factory=None,
         root: Path | None = None, on_progress=None, history=None, model: str = "",
         data_dir: Path | None = None) -> dict:
    """Make one animation as a transparent MOV in `out_dir` and describe it.

    `spec` holds one of:
      - `effect` (alias `block`) with `variables`: a ready-made effect, an
        in-app template (video/hf_templates) or a catalog block, its
        variables checked against the effect's own types (check_pick);
      - `html`: a composition in their format (an outside MCP client's);
      - `request`: plain words, written by the model `llm_factory()` returns
        (the API sends a request here only for a cloud writer): checked,
        rendered, gated and reviewed over the clip, at most 2 revisions.
    Plus `start` (seconds into the clip) and `duration`. The app always
    passes the duration (server/animations_api.py: the whole clip for a
    full-frame effect); a request without one still gets 4 s for other
    callers. Optional: `fit` (a re-make's placement), `under` ({"path",
    "offset"}: the clip's video, for the review), `request_text`, `model`.

    Every finished MOV passes the output gate (visibility, gate_message)
    or is deleted and refused in a plain sentence. A record
    (anim-<id>.json) and the composition (anim-<id>.html) are kept next to it.

    `on_progress` hears each stage as it starts (write, check, render with
    their frame counts, gate, review, done), each with eta_s and elapsed_s;
    `history` (timings.json) and `model` tune the estimate.
    """
    import uuid

    start = max(0.0, float(spec.get("start") or 0))
    duration = spec.get("duration")
    duration = float(duration) if duration not in (None, "") else None
    if duration is not None and not 0.2 <= duration <= LONGEST_S:
        raise HyperFramesError("An animation lasts between 0.2 and 120 seconds.")
    timings: dict[str, float] = {}
    t0 = time.monotonic()
    progress = _Progress(on_progress, t0)
    effect = str(spec.get("effect") or spec.get("block") or "").strip()
    by_page = spec.get("source") == "page"
    out_dir = Path(out_dir)
    hexid = uuid.uuid4().hex[:12]
    name = f"anim-{hexid}.mov"
    record: dict = {"id": hexid, "file": name, "start": round(start, 3), "size": list(size), "fps": fps,
                    "model": spec.get("model") or model or "", "request": spec.get("request") or "",
                    "blend": "normal", "fit": {"mode": "fit"}}
    composition = ""

    def plan(kind: str, box: bool = False) -> None:
        frames = int(round(float(duration or 0) * fps))
        progress.plan(frames, estimate(kind, frames, float(duration or 0), model, history, box=box))

    def stamp(stage: str, since: float) -> None:
        timings[stage] = timings.get(stage, 0.0) + (time.monotonic() - since)

    def render_and_gate(project: Path, full_frame: bool, placed=None) -> tuple[Path, dict, str]:
        """Render, refuse a solid background, then measure: (mov, gate, why
        not). `placed` (x, y, w, h on the canvas) is where a block sits: a
        16:9 scene on black fitted into a 9:16 clip is solid there, though
        only a third of the whole frame (review:anim R1: lens-flare)."""
        out_dir.mkdir(parents=True, exist_ok=True)
        progress.report("render")
        t2 = time.monotonic()
        live = None if on_progress is None else (lambda p: progress.report(
            "render", **{k: p.get(k) for k in ("pct", "done", "total")}))
        mov = render(project, out_dir / name, fps=fps, root=root, on_progress=live)
        stamp("render", t2)
        at = min(float(duration or 0) / 2, max(0.0, float(duration or 0) - 0.05))
        if duration and (alpha_cover(mov, at) > 0.97 or (placed and alpha_cover(mov, at, placed) > SOLID_BOX)):
            mov.unlink(missing_ok=True)
            if kind in ("block", "template"):
                raise HyperFramesError(f"{effect} is a scene with its own solid background, so it would hide "
                                       "the clip. Pick an effect made to go over a video.")
            raise HyperFramesError("The animation has a solid background, so it would hide the clip. "
                                   "Its html, body and root need background: transparent.")
        progress.report("gate")
        t3 = time.monotonic()
        gate = visibility(mov, float(duration or 0), size)
        stamp("gate", t3)
        why = gate_message(gate, full_frame)
        if why:
            mov.unlink(missing_ok=True)
        return mov, gate, why

    work = _scratch()
    try:
        project = new_project(work, size, root=root)
        if effect:
            item = find_effect(effect, root, data_dir) if not spec.get("item") else spec["item"]
            if item is not None and item.get("addable") is False:
                raise HyperFramesError(f"{effect} can't go on a clip as a layer: it is {item.get('reason')}. "
                                       "Pick another effect from hyperframes_catalog.")
            if item is not None:
                # The name the model meant ("Snow" is snow, check:anim S1).
                effect = str(item.get("name") or effect)
                record["effect"] = effect

            def others() -> str:
                return text_effects(root, data_dir)

            if item is not None and item.get("kind") == "template":
                kind, label = "template", item["title"]
                values = check_pick(effect, spec.get("variables"), item["variables"], others, page=by_page)
                duration = duration or float(item.get("duration") or 6.0)
                comp_dir = project / "compositions"
                comp_dir.mkdir(exist_ok=True)
                composition = template_file(effect).read_text(encoding="utf-8")
                (comp_dir / f"{effect}.html").write_text(composition, encoding="utf-8")
                info = {"width": size[0], "height": size[1], "duration": duration}
                plan("template")
                # first_frame_empty is not counted: their check raises it on
                # lens-rain too, with drops on screen at 0 s (measured
                # 2026-11-30), as on snow and the leaks. The gate measures.
                # A card template (gg-pop) shows from its first frame: their
                # first_frame_empty counts for it.
                full_frame = item.get("full_frame", True) is not False
                warn = (WARN_STILL,) if full_frame else (WARN_STILL, WARN_EMPTY_START)
                mode, box = "fit", None
            else:
                kind = "block"
                # Typed variables without running their CLI when the registry
                # cache has them; else checked against what `add` installs.
                declared = known_variables(effect, root)
                given = spec.get("variables")
                if declared is not None and (item or {}).get("full_frame") and not spec.get("fit"):
                    given = heaviest_start(declared, given)
                values = check_pick(effect, given, declared, others, page=by_page) if declared is not None else None
                info = add_block(project, effect, (values if values is not None else given) or None, root=root)
                if values is None:
                    if (item or {}).get("full_frame") and not spec.get("fit"):
                        given = heaviest_start(info["variables"], given)
                    values = check_pick(effect, given, info["variables"], others, page=by_page)
                declared = declared if declared is not None else info["variables"]
                duration = duration or info["duration"]
                comp = project / "compositions" / f"{effect}.html"
                composition = comp.read_text(encoding="utf-8") if comp.exists() else ""
                item = item or {"name": effect, "kind": "block", "tags": [], "variables": info["variables"]}
                label = effect
                mode = (spec.get("fit") or {}).get("mode") or fit_mode(item, composition, size,
                                                                        (info["width"], info["height"]))
                box = (spec.get("fit") or {}).get("box")
                full_frame = mode == "cover"
                record["blend"] = blend_of(composition, item)
                plan("block", box=(mode == "box" and not box))
                warn = ()
                if mode == "box" and not box:
                    progress.report("check")
                    t1 = time.monotonic()
                    box = content_box(project, effect, info, duration, values, root=root)
                    stamp("check", t1)
                    if box is None:
                        mode = "fit"
            record["fit"] = {"mode": mode, "box": list(box) if box else None,
                             "scale": round(placement(mode, size, (info["width"], info["height"]), box)[0], 4)}
            record.update({"kind": kind, "effect": effect, "variables": values})

            def write_root(vals: dict) -> None:
                (project / "index.html").write_text(
                    block_root(effect, info, size, duration, vals, mode=mode, box=box), encoding="utf-8")

            write_root(values)
            extra = ["--safe-zone", "shorts"] if mode == "box" and size[1] > size[0] else []
            progress.report("check")
            t1 = time.monotonic()
            errors = validate(project, root=root, warn_codes=warn, extra=extra)
            stamp("check", t1)
            if errors:
                if any(WARN_STILL in e for e in errors):
                    raise HyperFramesError(STILL)
                if any(WARN_EMPTY_START in e for e in errors):
                    raise HyperFramesError(INVISIBLE)
                raise HyperFramesError("The animation didn't pass HyperFrames' checks: " + " | ".join(errors[:5]))
            bw, bh = info["width"], info["height"]
            placed = None
            if kind == "block" and mode == "fit" and (bw, bh) != tuple(size):
                scale, left, top = placement("fit", size, (bw, bh))
                placed = (max(0, left), max(0, top), min(size[0], round(bw * scale)), min(size[1], round(bh * scale)))
            mov, gate, why = render_and_gate(project, full_frame, placed)
            if why in (TOO_FAINT, INVISIBLE) and kind == "block" and full_frame:
                heavier = heavier_values(declared, values)
                if heavier != values:
                    # Once, one step heavier (sparse snow to dense), no model call.
                    values = heavier
                    record["variables"] = values
                    write_root(values)
                    mov, gate, why = render_and_gate(project, full_frame, placed)
            if why == TOO_FAINT and kind == "template":
                heavier = _heavier(effect, values)
                if heavier != values:
                    # Once, one step heavier, with no model call.
                    values = heavier
                    record["variables"] = values
                    write_root(values)
                    mov, gate, why = render_and_gate(project, full_frame)
            if why:
                raise HyperFramesError(why)
        elif spec.get("html"):
            html = str(spec["html"])
            (project / "index.html").write_text(html, encoding="utf-8")
            m = re.search(r'data-duration="([\d.]+)"', html)
            duration = float(m.group(1)) if m else (duration or 0)
            kind, label = "html", "custom"
            record.update({"kind": kind, "effect": None, "variables": {}})
            plan("html")
            progress.report("check")
            t1 = time.monotonic()
            errors = validate(project, root=root, warn_codes=(WARN_STILL,))
            stamp("check", t1)
            if errors:
                raise HyperFramesError("The animation didn't pass HyperFrames' checks: " + " | ".join(errors[:5]))
            mov, gate, why = render_and_gate(project, not has_text(html))
            if why:
                raise HyperFramesError(why)
        elif spec.get("request"):
            if llm_factory is None:
                raise HyperFramesError("No AI model is set up to write the animation.")
            duration = duration or 4.0
            kind, label = "request", str(spec["request"])[:80]
            record.update({"kind": kind, "effect": None, "variables": {}})
            plan("request")
            mov, gate = _write_and_check(spec, project, size, duration, llm_factory, root, progress,
                                         stamp, render_and_gate, record)
        else:
            raise HyperFramesError("Give one of: effect (from the catalog), html (a HyperFrames "
                                   "composition), or request (what the animation should be).")
        index = project / "index.html"
        kept = {"html": index.read_text(encoding="utf-8") if index.exists() else ""}
        if composition and effect:
            kept["comp"] = composition
    finally:
        shutil.rmtree(work, ignore_errors=True)
    rendered = float(duration or 0)
    loop_to = spec.get("loop_to")
    loop_to = min(LONGEST_S, float(loop_to)) if loop_to not in (None, "") else 0.0
    if rendered and loop_to > rendered + 0.05:
        # A one-beat effect asked for over the whole clip: its beat played
        # again and again, not one slow stretched wash (check:anim-r3 S3-A).
        duration = loop_beat(out_dir / name, rendered, loop_to)
        record["loop"] = {"beat": round(rendered, 3)}
    record.update({
        "duration": round(float(duration or 0), 3), "gate": gate, "made_at": int(time.time()),
        "seconds": {k: round(v, 1) for k, v in timings.items()}, "label": label,
        "html_file": f"anim-{hexid}.html",
    })
    try:
        record["hyperframes"] = installed_version(root or vendor_root())
    except (OSError, HyperFramesError, ValueError):
        record["hyperframes"] = ""
    if record.get("kind") == "template" and record.get("effect"):
        record["template_rev"] = template_rev(record["effect"])
    if spec.get("source") in ("page", "chat"):
        # Which made it, for the "Selected layer" band only: nothing counts it.
        record["by"] = spec["source"]
    save_record(out_dir, record, kept)
    progress.report("done")
    return {
        "file": name, "start": round(start, 3), "duration": round(float(duration or 0), 3),
        "kind": kind, "label": label, "seconds": {k: round(v, 1) for k, v in timings.items()},
        "frames": progress.frames, "estimate": progress.planned,
        "total_s": round(time.monotonic() - t0, 1), "blend": record["blend"], "fit": record["fit"],
        "effect": record.get("effect"), "variables": record.get("variables") or {}, "gate": gate,
        "rendered": round(rendered, 3), "loop": record.get("loop"),
    }


def loop_beat(mov: Path, beat: float, length: float) -> float:
    """Play the MOV's `beat` seconds again and again until `length`, in
    place, with no re-encode (ProRes frames stand alone). Returns the new
    length; the MOV is left as it was if FFmpeg fails."""
    from core.binaries import ffmpeg

    mov = Path(mov)
    looped = mov.with_name(mov.stem + "-loop" + mov.suffix)
    repeats = max(1, int(length / max(beat, 0.05)) + 1)
    try:
        out = spawn([ffmpeg(), "-v", "error", "-y", "-stream_loop", str(repeats), "-i", str(mov), "-map", "0",
                     "-t", f"{length:.3f}", "-c", "copy", str(looped)], capture_output=True, timeout=600)
    except (OSError, subprocess.SubprocessError):
        looped.unlink(missing_ok=True)
        return beat
    if out.returncode != 0 or not looped.exists() or looped.stat().st_size == 0:
        looped.unlink(missing_ok=True)
        return beat
    os.replace(looped, mov)
    return round(length, 3)


# A full-frame block's "how much" settings, lightest first (snow's density is
# sparse or dense). Default sparse snow sat under the visibility line over a
# 9:16 clip (check:anim S2), so an unset one starts at its heaviest.
AMOUNT_IDS = ("density", "amount", "intensity", "count", "strength", "opacity")
AMOUNT_ORDER = ("none", "subtle", "sparse", "light", "low", "soft", "medium", "normal", "moderate", "high",
                "heavy", "strong", "dense", "intense", "max")


def _amount_options(var: dict) -> list[str]:
    """An amount enum's values, lightest first, or [] when they don't read
    as amounts."""
    if str(var.get("type")) != "enum" or str(var.get("id") or "").lower() not in AMOUNT_IDS:
        return []
    values = [str(o.get("value")) for o in var.get("options") or () if isinstance(o, dict)]
    if not values or any(v.lower() not in AMOUNT_ORDER for v in values):
        return []
    return sorted(values, key=lambda v: AMOUNT_ORDER.index(v.lower()))


def heaviest_start(declared: list[dict], given: dict | None) -> dict:
    """The model's variables with each amount it left out at its heaviest."""
    out = dict(given or {})
    for var in declared or ():
        options = _amount_options(var)
        if options and var.get("id") not in out:
            out[var["id"]] = options[-1]
    return out


def heavier_values(declared: list[dict], values: dict) -> dict:
    """A block's values with each amount one step heavier (unchanged when
    already the heaviest)."""
    out = dict(values or {})
    for var in declared or ():
        options = _amount_options(var)
        now = str(out.get(var.get("id")))
        if options and now in options and options.index(now) + 1 < len(options):
            out[var["id"]] = options[options.index(now) + 1]
    return out


def _heavier(effect: str, values: dict) -> dict:
    """A template's settings one step heavier (amount, size), for the one
    automatic retry of a too-faint result."""
    steps = (TEMPLATES.get(effect) or {}).get("heavier") or {}
    out = dict(values)
    for key, order in steps.items():
        now = out.get(key)
        if now in order and order.index(now) + 1 < len(order):
            out[key] = order[order.index(now) + 1]
    return out


_BLEND_CSS = re.compile(r"mix-blend-mode\s*:\s*(screen|color-dodge|plus-lighter|lighten|multiply)", re.I)
BLEND_OF_CSS = {"screen": "screen", "color-dodge": "screen", "plus-lighter": "add", "lighten": "lighten",
                "multiply": "multiply"}


def blend_of(composition: str, item: dict | None) -> str:
    """How a block mixes with the picture under it: the blend its own CSS asks
    for (a light leak's mix-blend-mode: screen does nothing over a transparent
    page, so the editor does it instead), else from its tags, else normal."""
    m = _BLEND_CSS.search(re.sub(r"<!--.*?-->", "", composition or "", flags=re.S))
    if m:
        return BLEND_OF_CSS[m.group(1).lower()]
    return blend_guess(item or {})


def record_path(folder: Path, file: str) -> Path:
    return Path(folder) / (Path(str(file)).stem + ".json")


def save_record(folder: Path, record: dict, kept: dict | None = None) -> None:
    """The per-layer record (anim-<id>.json) and the kept composition
    (anim-<id>.html; a block's or template's own file as
    anim-<id>.<effect>.html). A failure is logged, never fails the make."""
    folder = Path(folder)
    stem = Path(record["file"]).stem
    try:
        folder.mkdir(parents=True, exist_ok=True)
        kept = kept or {}
        if kept.get("html"):
            (folder / f"{stem}.html").write_text(kept["html"], encoding="utf-8")
        if kept.get("comp") and record.get("effect"):
            (folder / f"{stem}.{record['effect']}.html").write_text(kept["comp"], encoding="utf-8")
        tmp = folder / f"{stem}.json.tmp"
        tmp.write_text(json.dumps(record, indent=1), encoding="utf-8")
        os.replace(tmp, record_path(folder, record["file"]))
    except OSError:
        log.warning("hyperframes: the animation's record couldn't be saved", exc_info=True)


def read_record(folder: Path, file: str) -> dict | None:
    """The record next to an animation's MOV, or None (an older MOV)."""
    from core.paths import inside

    path = inside(folder, Path(str(file)).stem + ".json")
    if path is None:
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


# ---- a written effect: check, render, gate and review, at most 2 revisions ----------

REVISIONS = 2
REVIEW_PROMPT = ("This is your animation laid over the clip at 3 moments. The request was: {request}. "
                 'Answer JSON {{"ok": true}} if it clearly shows that, or {{"ok": false, "fix": "<one sentence>"}}.')
GATE_FIX = {
    INVISIBLE: "Nothing shows in the rendered video. Make the marks bigger and more opaque, over the whole "
               "frame, and make sure no child timeline is paused.",
    TOO_FAINT: "It is too faint to see in most frames. Make the marks bigger and more opaque, over the "
               "whole frame, until the end.",
    STILL: "Nothing moves. Animate the marks from the root timeline over the whole length.",
}


def _write_and_check(spec, project, size, duration, llm_factory, root, progress, stamp, render_and_gate,
                     record) -> tuple[Path, dict]:
    llm = llm_factory()
    guide_text = guide(root)
    request = str(spec["request"])
    html, fixes, revisions = "", [], 0
    while True:
        progress.report("write") if revisions == 0 else progress.again(revisions + 1)
        tw = time.monotonic()
        answer = _ask(llm, writing_prompt(request, size, duration, guide_text,
                                          previous=html or ("(no HTML)" if fixes else ""), errors=fixes))
        html = extract_html(answer)
        stamp("write", tw)
        if not html:
            fixes = ["The answer had no HTML document in it."]
        else:
            (project / "index.html").write_text(html, encoding="utf-8")
            progress.report("check")
            t1 = time.monotonic()
            fixes = validate(project, root=root, warn_codes=(WARN_STILL,))
            stamp("check", t1)
        if not fixes:
            mov, gate, why = render_and_gate(project, not has_text(html))
            if why:
                fixes = [GATE_FIX.get(why, why)]
            else:
                fix = _review(llm, project, mov, request, size, duration, spec.get("under"), root, progress, stamp)
                if not fix or revisions >= REVISIONS:
                    record["html"] = True
                    return mov, gate
                mov.unlink(missing_ok=True)
                fixes = [fix]
        if revisions >= REVISIONS:
            log.info("hyperframes: written animation still fails: %s", " | ".join(fixes[:5]))
            raise HyperFramesError(WRITE_FAILED)
        revisions += 1


def _review(llm, project, mov, request, size, duration, under, root, progress, stamp) -> str:
    """Their snapshot at 15, 50 and 85 % laid over the clip's own frames, sent
    to the writer: "" when it says ok (or can't look at pictures), else its
    one-sentence fix."""
    ask = getattr(llm, "ask_with_images", None)
    if not callable(ask):
        log.info("hyperframes: this writer can't look at pictures; the review is skipped (the gate ran)")
        return ""
    progress.report("review")
    t = time.monotonic()
    snaps = Path(project) / ".review"
    try:
        at = [duration * f for f in (0.15, 0.5, 0.85)]
        result = run_cli(["snapshot", "--at", ",".join(f"{a:.2f}" for a in at), "--no-end", "-o", str(snaps),
                          "--json"], cwd=project, root=root, timeout=180)
        pngs = sorted(snaps.glob("*.png")) if result.returncode == 0 else []
        shots = [_over_clip(p, under, a, snaps) for p, a in zip(pngs, at)]
        shots = [s for s in shots if s]
        if not shots:
            return ""
        answer = ask(REVIEW_PROMPT.format(request=request), shots)
        m = re.search(r"\{.*\}", answer or "", re.S)
        data = json.loads(m.group(0)) if m else {}
        if isinstance(data, dict) and data.get("ok") is False:
            return str(data.get("fix") or "It doesn't show what was asked yet.")[:300]
        return ""
    except Exception:
        log.warning("hyperframes: the review failed; the animation is kept as the gate passed it", exc_info=True)
        return ""
    finally:
        stamp("review", t)
        shutil.rmtree(snaps, ignore_errors=True)


def _over_clip(png: Path, under, at: float, folder: Path) -> bytes | None:
    """The still laid over the clip's frame at that time, 540x960, as PNG
    bytes; the still alone when there is no clip to lay it on."""
    from core.binaries import ffmpeg

    out = Path(folder) / f"over-{png.stem}.png"
    clip = (under or {}).get("path") if isinstance(under, dict) else None
    try:
        if clip and Path(clip).is_file():
            offset = float((under or {}).get("offset") or 0) + at
            cmd = [ffmpeg(), "-v", "error", "-y", "-ss", f"{offset:.3f}", "-i", str(clip), "-i", str(png),
                   "-filter_complex", "[0:v][1:v]scale2ref[c][o];[c][o]overlay=0:0,scale=540:-2",
                   "-frames:v", "1", str(out)]
        else:
            cmd = [ffmpeg(), "-v", "error", "-y", "-i", str(png), "-vf", "scale=540:-2", str(out)]
        spawn(cmd, capture_output=True, timeout=60)
        return out.read_bytes() if out.exists() else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


# ---- laying the animations over a finished clip --------------------------------


def animations_dir(data_dir: Path) -> Path:
    return Path(data_dir) / "animations"


def _number(value, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def overlay_graph(starts: list, mark: str = "", back: str = FROM_RGB) -> str:
    """Each animation shifted to its start and laid over the clip with its
    alpha; when one ends the clip shows through again (eof_action=pass).

    `mark` (video/colours.py mark) is for a clip that doesn't say which
    colours it uses: a blend mode works on RGB pictures, so FFmpeg has to
    know them to come back to the same ones. `back` (video/colours.py back)
    is the step that does.

    A plain animation ends in yuv420p: left to choose, FFmpeg lays it on RGB
    pictures for an encoder that takes those (NVIDIA's, AMD's), and the clip
    then says it is RGB and holds the numbers of BT.601.

    An item is a start in seconds, or a record entry (a dict). An entry an
    editor export wrote ("in" or "speed", step HF-L) is trimmed to what the
    editor showed: `duration` seconds of the program from `in` seconds into
    the file, at `speed`. A plain start gives today's graph exactly."""
    parts, prev = [], "[0:v]"
    if mark:
        parts, prev = [f"[0:v]{mark}[v0]"], "[v0]"
    for i, item in enumerate(starts, start=1):
        if isinstance(item, dict) and ("in" in item or "speed" in item):
            start = max(0.0, _number(item.get("start"), 0.0))
            skip = max(0.0, _number(item.get("in"), 0.0))
            speed = max(0.1, min(10.0, _number(item.get("speed"), 1.0)))
            shown = _number(item.get("duration"), 0.0)
            span = f":duration={shown * speed:.3f}" if shown > 0 else ""
            parts.append(f"[{i}:v]trim=start={skip:.3f}{span},"
                         f"setpts=(PTS-STARTPTS)/{speed:.4f}+{start:.3f}/TB[a{i}]")
        else:
            start = _number(item.get("start"), 0.0) if isinstance(item, dict) else float(item)
            parts.append(f"[{i}:v]setpts=PTS-STARTPTS+{start:.3f}/TB[a{i}]")
        out = "[vout]" if i == len(starts) else f"[v{i}]"
        mode = BURN_BLEND.get(str(item.get("blend") or "normal")) if isinstance(item, dict) else None
        if mode:
            # Laid over black (white for multiply) at the clip's size and time,
            # then mixed with the picture: screen brightens, never darkens.
            ground = "white" if mode == "multiply" else "black"
            parts.append(f"{prev}split[b{i}][r{i}]")
            parts.append(f"[r{i}]drawbox=c={ground}:t=fill[k{i}]")
            parts.append(f"[k{i}][a{i}]overlay=0:0:eof_action=pass:format=auto,format=gbrp[l{i}]")
            parts.append(f"[b{i}]format=gbrp[g{i}]")
            parts.append(f"[g{i}][l{i}]blend=all_mode={mode},{back}{out}")
        else:
            parts.append(f"{prev}[a{i}]overlay=0:0:eof_action=pass:format=auto,format=yuv420p{out}")
        prev = out
    return ";".join(parts)


# A layer's blend (blend_of) as ffmpeg's blend mode, for the burn path.
BURN_BLEND = {"screen": "screen", "add": "addition", "lighten": "lighten", "multiply": "multiply"}


def apply_overlays(video_path: Path, overlays: list, folder: Path) -> int:
    """Burn the animations into the clip IN PLACE, one extra encode, after the
    image watermark (core/pipeline.py). Returns how many were laid.

    Each entry names a file in the animations folder; a name that isn't a
    plain file there, or a file that's gone, is skipped and said so."""
    from core.binaries import ffmpeg
    from core.paths import discard, inside, safe_name, within
    from video.encoding import final_movflags, video_encoder_args

    folder = Path(folder)
    found: list[tuple[Path, float | dict]] = []
    for item in overlays or []:
        if not isinstance(item, dict):
            continue
        name = safe_name(str(item.get("file") or ""))
        path = inside(folder, name) if name else None
        if path is None or not within(folder, path) or not path.is_file():
            print(f"      (animation {item.get('file')!r} is missing; the clip is made without it)")
            continue
        try:
            start = max(0.0, float(item.get("start") or 0))
        except (TypeError, ValueError):
            start = 0.0
        # An editor export's trim and speed (step HF-L) go with it; a plain
        # entry is laid by its start alone, as before.
        timing = {k: item[k] for k in ("in", "speed", "duration") if k in item and ("in" in item or "speed" in item)}
        if str(item.get("blend") or "normal") in BURN_BLEND:
            timing["blend"] = item["blend"]
        found.append((path, {"start": start, **timing} if timing else start))
    if not found:
        return 0

    tmp = Path(video_path).with_suffix(".anim.mp4")
    cmd = [ffmpeg(), "-y", "-i", str(Path(video_path).resolve())]
    for path, _ in found:
        cmd += ["-i", str(path.resolve())]
    cmd += [
        "-filter_complex", overlay_graph([s for _, s in found], colour_mark(video_path), colour_back(video_path)),
        "-map", "[vout]", "-map", "0:a?",
        *video_encoder_args(),
        "-c:a", "copy",
        *final_movflags(),
        str(tmp.resolve()),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        discard(tmp)
        raise RuntimeError(f"animation overlay failed:\n{result.stderr[-1500:]}")
    from video.outro import _replace_with_retry

    placed = _replace_with_retry(tmp, Path(video_path), label="Animation")
    discard(tmp)
    if not placed:
        raise RuntimeError(f"animation: {Path(video_path).name} is open elsewhere and could not be written")
    return len(found)
