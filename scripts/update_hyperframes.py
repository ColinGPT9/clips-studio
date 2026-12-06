"""Keep HyperFrames up to date: see when a new version is out, try it, pin it.

Clips Kitty pins one HyperFrames version (VERSION in video/hyperframes.py) and
the sha512 integrity the npm registry published for it (INTEGRITY in
scripts/fetch_hyperframes.py). This script is how that pin moves, the way the
Clips Kitty Editor's weekly upstream check moves the editor to a new Concat:

    python scripts/update_hyperframes.py --check           # is a newer one out?
    python scripts/update_hyperframes.py --try 0.9.100     # install it in a temp
                                                           # folder and render
    python scripts/update_hyperframes.py --apply 0.9.100   # write the new pins

--check  asks the npm registry for the newest version ("latest") and its
         integrity, and says whether an update is waiting.
--try    installs that version into a new temp folder exactly as
         fetch_hyperframes.py would (npm pack, the integrity check, npm
         install, their `browser ensure`), then runs the app's own HyperFrames
         code against it: one catalog block with words in its variables, their
         lint and check, a render through make() to a MOV with alpha, and a
         look at that alpha. vendor/hyperframes is never touched.
--apply  writes the version and its registry integrity into the two pins. It
         installs nothing; it prints what to do next.

Nothing from a downloaded tarball runs before its integrity matches.
.github/workflows/hyperframes-update.yml runs --check and --try every week.
Standard library only, so the workflow needs no pip install.
"""

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HF_MODULE = ROOT / "video" / "hyperframes.py"
FETCH_SCRIPT = ROOT / "scripts" / "fetch_hyperframes.py"

REGISTRY_URL = "https://registry.npmjs.org/hyperframes"
# The short form of the package document: dist-tags and each version's dist.
REGISTRY_ACCEPT = "application/vnd.npm.install-v1+json"

# The block --try renders: a lower third made to sit over footage, with words
# in its variables. Their catalog is live, so if it goes, another block that
# sits over footage is used and the summary says so.
TRY_BLOCK = "lt-neon-border"
TRY_SIZE = (1080, 1920)
TRY_FPS = 30
TRY_TEXT = "Clips Kitty"

_VERSION_TEXT = r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?"
VERSION_RE = re.compile(_VERSION_TEXT)
INTEGRITY_RE = re.compile(r"sha512-[A-Za-z0-9+/]+={0,2}")
_VERSION_PIN = re.compile(rf'^VERSION = "({_VERSION_TEXT})"$', re.M)
_INTEGRITY_PIN = re.compile(r'^(INTEGRITY = \(\s*")(sha512-[^"]*)("\s*\))', re.M)


class UpdateError(Exception):
    """Something this script can't go on from, in plain words."""


# ---- versions ------------------------------------------------------------------


def parse_version(text: str) -> tuple:
    """A version as something that sorts: 0.9.100 after 0.9.94, and a release
    after its own pre-releases (1.0.0 after 1.0.0-beta.2)."""
    if not VERSION_RE.fullmatch(text or ""):
        raise UpdateError(f"{text!r} isn't a version like 0.9.94.")
    core, _, pre = text.partition("-")
    numbers = tuple(int(n) for n in core.split("."))
    if not pre:
        return (numbers, 1, ())
    parts = tuple((0, int(p), "") if p.isdigit() else (1, 0, p) for p in pre.split("."))
    return (numbers, 0, parts)


def is_newer(candidate: str, than: str) -> bool:
    return parse_version(candidate) > parse_version(than)


# ---- the pins ------------------------------------------------------------------


def _files(hf_module: Path | None, fetch_script: Path | None) -> tuple[Path, Path]:
    # Looked up at each call, not bound as defaults, so a test's temp copies
    # stand in for the real files everywhere.
    return Path(hf_module or HF_MODULE), Path(fetch_script or FETCH_SCRIPT)


def read_pins(hf_module: Path | None = None, fetch_script: Path | None = None) -> tuple[str, str]:
    """(VERSION, INTEGRITY) as the two files pin them."""
    hf_module, fetch_script = _files(hf_module, fetch_script)
    v = _VERSION_PIN.search(Path(hf_module).read_text(encoding="utf-8"))
    i = _INTEGRITY_PIN.search(Path(fetch_script).read_text(encoding="utf-8"))
    if not v:
        raise UpdateError(f'No line VERSION = "x.y.z" in {hf_module}.')
    if not i:
        raise UpdateError(f"No INTEGRITY = (\"sha512-...\") in {fetch_script}.")
    return v.group(1), i.group(2)


def write_pins(version: str, integrity: str, hf_module: Path | None = None,
               fetch_script: Path | None = None) -> None:
    """Set both pins. Only the two lines change."""
    if not VERSION_RE.fullmatch(version or ""):
        raise UpdateError(f"{version!r} isn't a version like 0.9.94.")
    if not INTEGRITY_RE.fullmatch(integrity or ""):
        raise UpdateError(f"{integrity!r} isn't a sha512 integrity.")
    hf_module, fetch_script = _files(hf_module, fetch_script)
    read_pins(hf_module, fetch_script)  # both are there before either is written
    text = hf_module.read_text(encoding="utf-8")
    hf_module.write_text(_VERSION_PIN.sub(f'VERSION = "{version}"', text, count=1), encoding="utf-8")
    text = fetch_script.read_text(encoding="utf-8")
    fetch_script.write_text(_INTEGRITY_PIN.sub(lambda m: m.group(1) + integrity + m.group(3), text, count=1),
                            encoding="utf-8")


# ---- the npm registry ----------------------------------------------------------


def _get_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"Accept": REGISTRY_ACCEPT, "User-Agent": "clips-kitty-update-check"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


# Replaced in tests, so no test reaches the network.
get_json = _get_json


def registry() -> dict:
    try:
        return get_json(REGISTRY_URL)
    except Exception as e:
        raise UpdateError(f"The npm registry couldn't be read ({e}).") from e


def integrity_in(doc: dict, version: str) -> str:
    """The integrity the registry published for `version`, checked for shape."""
    dist = ((doc.get("versions") or {}).get(version) or {}).get("dist") or {}
    found = str(dist.get("integrity") or "")
    if not found:
        raise UpdateError(f"The npm registry has no HyperFrames {version}.")
    if not INTEGRITY_RE.fullmatch(found):
        raise UpdateError(f"The npm registry's integrity for HyperFrames {version} isn't a sha512.")
    return found


def check(doc: dict, pinned: str, pinned_integrity: str) -> dict:
    """What the registry says, next to the pins."""
    latest = str((doc.get("dist-tags") or {}).get("latest") or "")
    if not VERSION_RE.fullmatch(latest):
        raise UpdateError(f"The npm registry's newest HyperFrames ({latest!r}) isn't a version.")
    result = {
        "pinned": pinned,
        "latest": latest,
        "latest_integrity": integrity_in(doc, latest),
        "update": is_newer(latest, pinned),
        "problems": [],
    }
    try:
        if integrity_in(doc, pinned) != pinned_integrity:
            result["problems"].append(
                f"The registry's integrity for the pinned HyperFrames {pinned} is not the pinned one. "
                "A published version can't change, so check INTEGRITY in scripts/fetch_hyperframes.py.")
    except UpdateError as e:
        result["problems"].append(str(e))
    return result


# ---- what it says ----------------------------------------------------------------


def next_steps(version: str) -> list[str]:
    """The update, step by step, as the summary and --apply print it."""
    return [
        f"`python scripts/update_hyperframes.py --apply {version}` (writes the version and its integrity)",
        "`python scripts/fetch_hyperframes.py --force` (installs it into vendor/hyperframes)",
        "`python -m pytest tests/test_hyperframes.py tests/test_update_hyperframes.py`, "
        "then add one animation to a clip in the app",
        "for the installer: if their pinned Chrome changed, set CHROME_VERSION in "
        "scripts/fetch_hyperframes.py; run `python scripts/fetch_hyperframes.py --print-pin` "
        "and paste its TREE_SHA256 and TREE_FILES lines there; and change the HyperFrames "
        "and Chrome versions in NOTICE",
        f"open a pull request with the changed files (\"Update HyperFrames to {version}\")",
    ]


def summary_text(result: dict) -> str:
    lines = ["## HyperFrames", ""]
    if result["update"]:
        lines += [
            f"HyperFrames **{result['latest']}** is out. Clips Kitty pins {result['pinned']}.",
            "",
            "To update:",
            "",
            *(f"{n}. {step}" for n, step in enumerate(next_steps(result["latest"]), start=1)),
        ]
    else:
        lines.append(f"HyperFrames {result['pinned']} is the newest.")
        if is_newer(result["pinned"], result["latest"]):
            lines[-1] = (f"HyperFrames {result['pinned']} is pinned, which is newer than the registry's "
                         f"newest ({result['latest']}).")
    for problem in result["problems"]:
        lines += ["", f"**Problem:** {problem}"]
    return "\n".join(lines) + "\n"


def try_summary(version: str, steps: list[dict], label: str = "") -> str:
    title = f"### Tried HyperFrames {version}" + (f" ({label})" if label else "")
    lines = [title, "", "| Step | Result | Detail |", "|---|---|---|"]
    for s in steps:
        detail = str(s.get("detail") or "").replace("|", "/").replace("\n", " ")[:300]
        lines.append(f"| {s['step']} | {'pass' if s['ok'] else 'FAIL'} | {detail} |")
    return "\n".join(lines) + "\n"


def _append(env_name: str, text: str) -> None:
    path = os.environ.get(env_name)
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write(text)


# ---- trying a version ------------------------------------------------------------


def try_version(version: str, integrity: str, block: str = TRY_BLOCK, keep: bool = False) -> list[dict]:
    """Install `version` in a temp folder and make one real animation with it.
    One entry per step; it stops at the first that fails."""
    sys.path.insert(0, str(ROOT))
    from scripts import fetch_hyperframes as fetch
    from video import hyperframes as hf

    temp = Path(tempfile.mkdtemp(prefix="clipskitty-hf-try-"))
    root = temp / "hyperframes"
    # The app's own setting for where HyperFrames is, and its cache beside it,
    # so nothing reaches vendor/hyperframes. Every call below also gets root.
    saved = {k: os.environ.get(k) for k in ("CLIPS_STUDIO_HYPERFRAMES", "CLIPS_STUDIO_HYPERFRAMES_CACHE")}
    os.environ["CLIPS_STUDIO_HYPERFRAMES"] = str(root)
    os.environ.pop("CLIPS_STUDIO_HYPERFRAMES_CACHE", None)
    hf._variables_cache.clear()
    steps: list[dict] = []

    def step(name: str, fn) -> bool:
        try:
            ok, detail = fn()
        except Exception as e:
            ok, detail = False, f"{type(e).__name__}: {e}"
        steps.append({"step": name, "ok": bool(ok), "detail": detail})
        print(f"  [{'pass' if ok else 'FAIL'}] {name}: {detail}")
        return bool(ok)

    state: dict = {"block": block}

    def install():
        rc = fetch.install(root, version, integrity, force=True)
        got = hf.installed_version(root)
        if rc != 0:
            return False, "the install failed (see the log above)"
        return got == version, f"installed {got} in a temp folder, integrity checked, browser ready"

    def pick_block():
        names = [b["name"] for b in hf.catalog(root=root)]
        if state["block"] in names:
            return True, f"{state['block']} is in their live catalog ({len(names)} blocks over footage)"
        for name in names:
            if hf.block_variables(name, root=root):
                was, state["block"] = state["block"], name
                return True, f"{was} is gone from their catalog; using {name}"
        return False, "their catalog has no block over footage with variables"

    def variables():
        declared = hf.block_variables(state["block"], root=root)
        if not declared:
            return False, f"{state['block']} declares no variables"
        texty = [v for v in declared if str(v.get("type") or "string") == "string"] or declared
        state["variables"] = {texty[0]["id"]: TRY_TEXT}
        return True, f"{state['block']} has {', '.join(str(v['id']) for v in declared)}; set {texty[0]['id']}"

    def lint_and_check():
        work = Path(tempfile.mkdtemp(prefix="check-", dir=temp))
        project = hf.new_project(work, TRY_SIZE, root=root)
        info = hf.add_block(project, state["block"], state["variables"], root=root)
        hf.check_variables(state["block"], state["variables"], info["variables"])
        state["duration"] = info["duration"]
        (project / "index.html").write_text(
            hf.block_root(state["block"], info, TRY_SIZE, info["duration"], state["variables"]), encoding="utf-8")
        errors = hf.validate(project, root=root)
        return not errors, "; ".join(errors[:5]) if errors else "their lint and check passed"

    def render():
        made = hf.make({"block": state["block"], "variables": state["variables"], "start": 0},
                       size=TRY_SIZE, fps=TRY_FPS, out_dir=temp / "out", root=root)
        state["mov"] = temp / "out" / made["file"]
        size = state["mov"].stat().st_size
        return size > 0, f"make() rendered {made['file']} ({size // 1024} KB, {made['duration']} s) {made['seconds']}"

    def alpha():
        d = float(state.get("duration") or 2)
        covers = [hf.alpha_cover(state["mov"], d * f) for f in (0.3, 0.5, 0.7)]
        best = max(covers)
        return 0 < best <= 0.97, "alpha cover " + ", ".join(f"{c:.3f}" for c in covers) + " (0 = empty)"

    try:
        for name, fn in (("install", install), ("catalog block", pick_block), ("variables", variables),
                         ("lint and check", lint_and_check), ("render (make)", render), ("alpha", alpha)):
            if not step(name, fn):
                break
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        if keep:
            print(f"  kept {temp}")
        else:
            shutil.rmtree(temp, ignore_errors=True)
    return steps


def passed(steps: list[dict]) -> bool:
    return len(steps) == 6 and all(s["ok"] for s in steps)


# ---- the commands ----------------------------------------------------------------


def cmd_check() -> int:
    pinned, pinned_integrity = read_pins()
    result = check(registry(), pinned, pinned_integrity)
    text = summary_text(result)
    print(text)
    _append("GITHUB_STEP_SUMMARY", text + "\n")
    _append("GITHUB_OUTPUT", f"pinned={pinned}\nlatest={result['latest']}\n"
                             f"update={'true' if result['update'] else 'false'}\n"
                             f"problems={'true' if result['problems'] else 'false'}\n")
    return 0


def cmd_try(version: str, block: str, keep: bool, label: str) -> int:
    if not VERSION_RE.fullmatch(version or ""):
        raise UpdateError(f"{version!r} isn't a version like 0.9.94.")
    pinned, pinned_integrity = read_pins()
    # The pinned version installs against the pinned integrity, as
    # fetch_hyperframes.py does; any other against the registry's.
    integrity = pinned_integrity if version == pinned else integrity_in(registry(), version)
    print(f"Trying HyperFrames {version} in a temp folder")
    steps = try_version(version, integrity, block=block, keep=keep)
    ok = passed(steps)
    _append("GITHUB_STEP_SUMMARY", try_summary(version, steps, label) + "\n")
    print(f"\nHyperFrames {version}: {'every step passed' if ok else 'a step failed'}.")
    return 0 if ok else 1


def cmd_apply(version: str) -> int:
    if not VERSION_RE.fullmatch(version or ""):
        raise UpdateError(f"{version!r} isn't a version like 0.9.94.")
    integrity = integrity_in(registry(), version)
    before, _ = read_pins()
    write_pins(version, integrity)
    print(f"Pinned HyperFrames {version} (was {before}):")
    print(f"  video/hyperframes.py          VERSION = \"{version}\"")
    print(f"  scripts/fetch_hyperframes.py  INTEGRITY = {integrity}")
    print("\nNothing was installed. Next:")
    for n, s in enumerate(next_steps(version)[1:], start=1):
        print(f"  {n}. {s.replace('`', '')}")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    what = ap.add_mutually_exclusive_group(required=True)
    what.add_argument("--check", action="store_true", help="say whether a newer HyperFrames is out")
    what.add_argument("--try", dest="try_version", metavar="VERSION", help="install it in a temp folder and render")
    what.add_argument("--apply", metavar="VERSION", help="write VERSION and its integrity into the pins")
    ap.add_argument("--block", default=TRY_BLOCK, help=f"the catalog block --try renders (default {TRY_BLOCK})")
    ap.add_argument("--keep", action="store_true", help="--try: keep the temp folder")
    ap.add_argument("--label", default="", help="--try: a word for the summary, like 'pinned'")
    args = ap.parse_args(argv)
    try:
        if args.check:
            return cmd_check()
        if args.try_version:
            return cmd_try(args.try_version, args.block, args.keep, args.label)
        return cmd_apply(args.apply)
    except UpdateError as e:
        print(e)
        _append("GITHUB_STEP_SUMMARY", f"**Problem:** {e}\n\n")
        return 1


if __name__ == "__main__":
    sys.exit(main())
