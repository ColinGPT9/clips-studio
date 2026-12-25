"""Live edits on the project the editor shows (editor suite step KL).

Until KL a change made in the app (the Layout picker, an animation from AI
Chat) closed the editor, changed the project file and opened it again: undo
was lost and the editor blinked. Now the change goes into the editor while it
shows the project, as one undo step:

    route (engine) -> Bridge job -> the desktop app's main process (it polls
    /editor/live/bridge/poll with the bridge secret) -> the editor's
    host.live_apply / host.live_read (with its own token, which only the main
    process holds) -> the answer back through /editor/live/bridge/done.

The engine never holds the editor's token (decision ED26): the bridge secret
is a separate one, shared only by the main process and the engine.

`edit()` is the one entry point for structural changes (the Layout picker
now, animations later): read the document with its unsaved edits, transform
a copy, send the difference as one kittyPatch made against the revision it
was read at; on a conflict (the person edited meanwhile) read and transform
again. `act()` sends allow-listed Concat commands as they are.

The manifest's `live` block remembers each structural change, so an undo in
the editor (Ctrl+Z) is noticed when the engine next reads the project
(`reconcile`), and the videos a change left behind are kept until the
project closes in the editor (`settle`).

Standard library only when imported (kitty_editor/__init__.py).
"""

from __future__ import annotations

import copy
import itertools
import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from kitty_editor import doc as docs
from kitty_editor import ops, registry

# Main counts as polling when it asked within this long.
SEEN_S = 30.0
# How long one poll is held when there is nothing to do.
HOLD_S = 25.0
# How many changes the manifest's live block remembers.
KEEP = 20
# Tries of a structural change that met another edit (a conflict). More than a
# few: somebody typing a title in the editor makes one with every letter.
TRIES = 8

REFUSALS = ("export", "sheet", "drag", "conflict", "not_allowed", "path", "busy", "timeout", "failed")
# The plain sentence for each refusal: t() keys in the app (ui/src/renderer).
MESSAGES = {
    "export": "The editor is exporting. Try again when it finishes.",
    "sheet": "Close the editor’s open window first, then try again.",
    "drag": "Finish moving things in the editor first, then try again.",
    "conflict": "The editor changed while this was being made. Try again.",
    "not_allowed": "The editor can't make that change from here.",
    "path": "That file is outside this project's folder.",
    "busy": "The editor is busy with another change. Try again in a moment.",
    "timeout": "The editor didn't answer in time. Try again in a moment.",
    "failed": "The editor could not make that change. Your project is as it was.",
}


# What the editor's window refuses a change for (an export running, one of its
# windows open, a drag), asked before a change is made (Bridge.ready).
WINDOW_REFUSALS = ("export", "sheet", "drag")
# Bridge.ready's change: empty, made for a revision the editor never reaches
# (2**53 - 1, the largest whole number the desktop app's JSON keeps exact).
PROBE = {"op": "kittyPatch"}
PROBE_REV = 2 ** 53 - 1


class NotShown(Exception):
    """The project is not the one on screen, or live edits are off (no
    bridge secret, an editor without them, the main process not polling)."""


class Refused(Exception):
    """The editor (or the engine's own check) said no. `code` is one of
    REFUSALS, the message is plain English, `rev` the editor's current
    revision when it gave one (a conflict)."""

    def __init__(self, code: str, message: str = "", rev: int | None = None, detail: str = ""):
        self.code = code if code in REFUSALS else "failed"
        super().__init__(message or MESSAGES[self.code])
        self.rev = rev
        # The editor's own words (fork kitty_live.rs), for the engine only.
        self.detail = detail


# An animation asked while one of the editor's windows is open (fix-1205b,
# desktop T4): the window named, as the editor names it. A clip project's
# window says Save; a whole video's or an own file's says Export.
WINDOW_NAMED = "Close the {name} window in the editor first, then ask again."
# The editor said only "a window is open" (it doesn't say which): the Save or
# Export window is the one meant almost always, and the others still count.
WINDOW_ANY = "Close the {name} window or any other open window in the editor first, then ask again."
_NAMES_EXPORT = ("export", "save")


def window_name(data_dir, project_id: str) -> str:
    """What the editor's Export window is called for this project: "Save"
    for a clip project, "Export" for a whole video or an own file."""
    try:
        kind = registry.load(data_dir, project_id).get("kind")
    except Exception:
        kind = None
    return "Save" if kind == "clip" else "Export"


def window_sentence(error: Refused, data_dir, project_id: str) -> str:
    """The plain sentence for a refusal of an animation: an open window is
    named (Save for a clip, Export otherwise); any other refusal keeps its own."""
    if error.code != "sheet":
        return str(error) or MESSAGES[error.code]
    name = window_name(data_dir, project_id)
    detail = (error.detail or "").lower()
    named = any(word in detail for word in _NAMES_EXPORT)
    return (WINDOW_NAMED if named else WINDOW_ANY).format(name=name)


@dataclass
class Snapshot:
    # The project in 3.0's shape (kitty_editor/doc.py view), and as the
    # editor keeps it (`raw`, project.concat's own form).
    document: dict | None
    rev: int
    raw: dict | None = None
    playhead: float | None = None
    selection: list = field(default_factory=list)
    ui_micros: int | None = None


@dataclass
class Applied:
    rev_before: int
    rev_after: int
    created_id: str | None = None
    ui_micros: int | None = None
    job: str = ""
    # Filled by edit(): the documents either side (for the manifest's record).
    before: dict | None = None
    after: dict | None = None


class Bridge:
    """The queue between the engine's routes and the desktop app's main
    process. One per engine (server/editor_live_api.py). Thread-safe; at
    most one job per project is in flight."""

    def __init__(self, *, on_closed=None, clock=time.monotonic):
        self._cv = threading.Condition()
        self._clock = clock
        self._view: dict = {"shown": None, "live": False}
        self._seen_at: float | None = None
        self._queue: list[dict] = []
        self._answers: dict[str, dict | None] = {}
        self._late: dict[str, dict] = {}
        self._unknown: dict[str, str] = {}      # project id -> the job that timed out
        self._busy: dict[str, threading.Lock] = {}
        self._ids = itertools.count(1)
        # "Connect AI apps" (step K6): whether the editor shown may serve
        # Concat's MCP to outside apps. Main learns it from the poll's
        # answer and reports what it did (`outside`) in the next poll.
        self._ai_apps = False
        self._outside: dict = {"on": False, "reason": "off"}
        # Called (on the poll's thread) with a project id when main shows
        # another project or none: the project left the editor.
        self.on_closed = on_closed

    # ---- main's side -------------------------------------------------------------------------

    def poll(self, view: dict, hold: float = HOLD_S) -> dict:
        """Main's long poll: what it shows now, and the jobs for it (at once
        when there are some, else after up to `hold` seconds)."""
        shown = view.get("shown") if isinstance(view.get("shown"), dict) else None
        left = None
        with self._cv:
            before = (self._view.get("shown") or {}).get("project_id")
            self._view = {"shown": shown, "live": bool(view.get("live"))}
            self._seen_at = self._clock()
            outside = view.get("outside")
            if isinstance(outside, dict):
                self._outside = {"on": bool(outside.get("on")), "reason": str(outside.get("reason") or "")[:32]}
            # What main last heard of the switch: a change answers at once.
            told = view.get("ai_apps")
            now_id = (shown or {}).get("project_id")
            if before and before != now_id:
                left = before
            end = self._clock() + max(0.0, hold)
            while not self._queue and self._clock() < end and (told is None or bool(told) == self._ai_apps):
                self._cv.wait(timeout=min(1.0, max(0.0, end - self._clock())))
            jobs, self._queue = self._queue, []
            self._seen_at = self._clock()
            ai_apps = self._ai_apps
        if left and self.on_closed is not None:
            threading.Thread(target=self._closed, args=(left,), daemon=True).start()
        return {"jobs": jobs, "ai_apps": ai_apps}

    def set_ai_apps(self, on: bool) -> None:
        """The "Let AI apps edit the open project" switch: a held poll
        answers at once, so main hears it within a second."""
        with self._cv:
            self._ai_apps = bool(on)
            if not on:
                self._outside = {"on": False, "reason": "off"}
            self._cv.notify_all()

    def outside(self) -> dict:
        """The switch, and what main last reported doing with it."""
        with self._cv:
            return {"ai_apps": self._ai_apps, **copy.deepcopy(self._outside)}

    def _closed(self, project_id: str) -> None:
        try:
            self.on_closed(project_id)
        except Exception as e:      # a tidy-up; never stops anything
            print(f"  Editor project {project_id}: tidying up after it closed failed: {e}")

    def done(self, body: dict) -> bool:
        """Main's answer to a job. False for a job nobody waits for any more
        (it timed out): kept as a late answer for the next job's check."""
        job = str(body.get("job") or "")
        with self._cv:
            if job in self._answers and self._answers[job] is None:
                self._answers[job] = body
                self._cv.notify_all()
                return True
            if job:
                self._late[job] = body
                while len(self._late) > 32:
                    self._late.pop(next(iter(self._late)))
            return False

    # ---- what the routes ask ---------------------------------------------------------------------

    def status(self) -> dict:
        with self._cv:
            seen = self._seen_at
            return {**copy.deepcopy(self._view), "seen": seen is not None and self._clock() - seen <= SEEN_S}

    def shown(self, project_id: str) -> bool:
        """Main polled lately, its editor has live edits and shows this
        project, ready."""
        state = self.status()
        shown = state.get("shown") or {}
        return bool(state["seen"] and state.get("live") and shown.get("project_id") == project_id
                    and shown.get("ready", True))

    def _lock(self, project_id: str) -> threading.Lock:
        with self._cv:
            return self._busy.setdefault(project_id, threading.Lock())

    def _call(self, project_id: str, path: str, method: str, params: dict, timeout: float) -> dict:
        if not self.shown(project_id):
            raise NotShown(project_id)
        job = f"j-{next(self._ids)}"
        with self._cv:
            self._answers[job] = None
            self._queue.append({"job": job, "project_id": project_id, "path": path, "method": method, **params})
            self._cv.notify_all()
            end = self._clock() + timeout
            while self._answers[job] is None and self._clock() < end:
                self._cv.wait(timeout=min(1.0, max(0.0, end - self._clock())))
            answer = self._answers.pop(job)
            if answer is None:
                # Never answered: taken off the queue if main had not taken it.
                self._queue = [j for j in self._queue if j["job"] != job]
                if method == "host.live_apply":
                    self._unknown[project_id] = job
                raise Refused("timeout")
        if answer.get("ok"):
            return answer.get("result") if isinstance(answer.get("result"), dict) else {}
        error = answer.get("error") if isinstance(answer.get("error"), dict) else {}
        code = str(error.get("code") or "failed")
        if code == "not_shown":
            raise NotShown(project_id)
        rev = error.get("rev")
        raise Refused(code, MESSAGES.get(code, ""), rev if isinstance(rev, int) else None,
                      detail=str(error.get("message") or ""))

    def read(self, project_id: str, path: str, *, document: bool = True, timeout: float = 5.0,
             wait: float | None = None) -> Snapshot:
        """The shown project as the editor has it. `wait`: at most this long
        for another read or change of it to end (Refused "busy" then);
        None waits for it."""
        what = ["document", "playhead", "selection"] if document else ["playhead", "selection"]
        lock = self._lock(project_id)
        if not lock.acquire(timeout=-1 if wait is None else max(0.0, wait)):
            raise Refused("busy", MESSAGES["busy"])
        try:
            return self._read(project_id, path, what, timeout)
        finally:
            lock.release()

    def _read(self, project_id: str, path: str, what: list, timeout: float) -> Snapshot:
        got = self._call(project_id, path, "host.live_read", {"what": what}, timeout)
        raw = got.get("document")
        if isinstance(raw, str):
            raw = json.loads(raw)
        raw = raw if docs.is_document(raw) else None
        return Snapshot(document=docs.view(raw) if raw is not None else None, raw=raw, rev=int(got.get("rev") or 0),
                        playhead=got.get("playhead"), selection=list(got.get("selection") or ()),
                        ui_micros=got.get("ui_micros"))

    def apply(self, project_id: str, path: str, command: dict, *, rev: int, timeout: float = 15.0) -> Applied:
        """One command (a batch or a kittyPatch) as one undo step, made
        against revision `rev`. Raises NotShown or Refused."""
        with self._lock(project_id):
            unknown = self._unknown.pop(project_id, None)
            if unknown is not None:
                # The last apply timed out: whether it went in is read first.
                # (A stale `rev` is refused as a conflict, so nothing is
                # ever put in twice; nothing is resent here.)
                late = self._late.pop(unknown, None)
                snap = self._read(project_id, path, ["playhead"], 5.0)
                went_in = bool(late and late.get("ok"))
                print(f"  Editor project {project_id}: a change that timed out "
                      f"{'went in' if went_in else 'did not answer'}; the editor is at revision {snap.rev}")
            got = self._call(project_id, path, "host.live_apply", {"rev": int(rev), "command": command}, timeout)
            return Applied(rev_before=int(got.get("rev_before", rev)), rev_after=int(got.get("rev_after", rev + 1)),
                           created_id=got.get("created_id"), ui_micros=got.get("ui_micros"))

    def ready(self, project_id: str, path: str, *, timeout: float = 5.0) -> None:
        """Whether the editor would take a change now, asked before anything
        slow is made for it (fix-1205: AI Chat made an animation for a
        minute, then the open Export window refused it). Raises Refused
        "export", "sheet" or "drag" when it would not; anything else (not
        shown, busy, no answer) is left for the change itself to meet.

        The editor's apply checks the window (an export, a sheet, a drag)
        before the revision, so an empty kittyPatch made for a revision the
        editor can't be at is refused either for the window or as a
        conflict, and nothing is ever applied (fork kitty_live.rs). As with
        any change, words still being typed in a field land first."""
        lock = self._lock(project_id)
        if not lock.acquire(timeout=timeout):
            return
        try:
            with self._cv:
                before = self._unknown.get(project_id)
            try:
                self._call(project_id, path, "host.live_apply", {"rev": PROBE_REV, "command": PROBE}, timeout)
            except Refused as e:
                if e.code in WINDOW_REFUSALS:
                    raise
            except NotShown:
                pass
            finally:
                # A probe that timed out applied nothing: never "a change
                # that timed out" for the next apply to look into.
                with self._cv:
                    if before is None:
                        self._unknown.pop(project_id, None)
                    else:
                        self._unknown[project_id] = before
        finally:
            lock.release()

    def undo(self, project_id: str, path: str, *, rev: int, timeout: float = 15.0) -> Applied:
        """The editor's own undo of its last step, only while it is still at
        revision `rev` (else Refused "conflict"): AI Chat's "undo that"
        (host.live_undo, fork K6)."""
        with self._lock(project_id):
            got = self._call(project_id, path, "host.live_undo", {"rev": int(rev)}, timeout)
            return Applied(rev_before=int(got.get("rev_before", rev)), rev_after=int(got.get("rev_after", rev + 1)),
                           ui_micros=got.get("ui_micros"))


# ---- the engine's entry points -------------------------------------------------------------------

def project_dir(data_dir, project_id: str) -> str:
    manifest = registry.load(data_dir, project_id)
    return str(manifest.get("project_dir") or "")


def roots_of(data_dir, project_id: str) -> list[Path]:
    """Where a live change may name files: the project's own folder and
    Clips Kitty's data folder."""
    return [registry.folder(data_dir, project_id), Path(data_dir)]


def shown(bridge: Bridge | None, project_id: str) -> bool:
    return bridge is not None and bridge.shown(project_id)


def ready(bridge: Bridge | None, data_dir, project_id: str) -> None:
    """Raise Refused ("export", "sheet" or "drag", with its plain sentence)
    when the editor shows this project and would refuse a change to it now.
    Nothing when it is not shown: the change then takes the file path. An
    open window is named (window_sentence)."""
    if bridge is None or not bridge.shown(project_id):
        return
    try:
        bridge.ready(project_id, project_dir(data_dir, project_id))
    except Refused as e:
        if e.code != "sheet":
            raise
        raise Refused(e.code, window_sentence(e, data_dir, project_id), e.rev, detail=e.detail) from e


def edit(bridge: Bridge | None, data_dir, project_id: str, transform, *, kind: str, label: str = "",
         tries: int = TRIES) -> Applied:
    """A structural change of the shown project, as ONE undo step in the
    editor: `transform(document) -> document` (a pure function of the
    document: it may be run again after a conflict) is applied to the
    document as the editor has it (unsaved edits included), and the
    difference goes in as one kittyPatch. Raises NotShown (use the file
    path then) or Refused (the plain reason; nothing changed)."""
    if bridge is None or not bridge.shown(project_id):
        raise NotShown(project_id)
    path = project_dir(data_dir, project_id)
    roots = roots_of(data_dir, project_id)
    for attempt in range(max(1, tries)):
        snap = bridge.read(project_id, path)
        if snap.document is None or snap.raw is None:
            raise Refused("failed")
        try:
            new = ops.settle_links(transform(copy.deepcopy(snap.document)))
            patch = docs.patch(snap.raw, snap.document, new)
            ops.check(patch, kind=kind, roots=roots)
        except (ops.NotAllowed, ops.BadPath) as e:
            raise Refused(e.code, MESSAGES[e.code]) from e
        except (ops.NotExpressible, docs.NotExpressible) as e:
            raise Refused("not_allowed", MESSAGES["not_allowed"]) from e
        if docs.empty(patch):
            return Applied(rev_before=snap.rev, rev_after=snap.rev, before=snap.document, after=new)
        try:
            done = bridge.apply(project_id, path, patch, rev=snap.rev)
        except Refused as e:
            if e.code == "conflict" and attempt + 1 < tries:
                continue
            raise
        done.before, done.after = snap.document, new
        if label:
            print(f"  Editor project {project_id}: {label} put in live (revision {done.rev_after})")
        return done
    raise Refused("conflict")


def act(bridge: Bridge | None, data_dir, project_id: str, commands: list, *, rev: int | None = None,
        kind: str = "panel") -> Applied:
    """Allow-listed Concat commands as ONE undo step (a batch when more than
    one). Without `rev` the editor's current one is read first. Raises
    NotShown or Refused."""
    if bridge is None or not bridge.shown(project_id):
        raise NotShown(project_id)
    if not isinstance(commands, list) or not commands:
        raise Refused("not_allowed")
    command = commands[0] if len(commands) == 1 else {"op": "batch", "commands": commands}
    try:
        ops.check(command, kind=kind, roots=roots_of(data_dir, project_id))
    except (ops.NotAllowed, ops.BadPath) as e:
        raise Refused(e.code, MESSAGES[e.code]) from e
    path = project_dir(data_dir, project_id)
    if rev is None:
        rev = bridge.read(project_id, path, document=False).rev
    return bridge.apply(project_id, path, command, rev=rev)


# ---- the manifest's live block -------------------------------------------------------------------

def fingerprint(document: dict | None) -> str:
    """What tells one layout of a project from another: the roles of its
    picture lanes and the file its main lane plays, on the active tab."""
    if not isinstance(document, dict):
        return ""
    from kitty_editor import sections

    timelines = [t for t in document.get("timelines") or () if isinstance(t, dict)]
    active = next((t for t in timelines if t.get("id") == document.get("activeTimelineId")),
                  timelines[0] if timelines else None)
    if active is None:
        return ""
    roles = sorted(str(t.get(sections.ROLE)) for t in active.get("tracks") or ()
                   if isinstance(t, dict) and t.get(sections.ROLE))
    main = next((str(t.get("id")) for t in active.get("tracks") or ()
                 if isinstance(t, dict) and t.get(sections.ROLE) in sections.MAIN_ROLES), None)
    media = {str(m.get("id")): str(m.get("path") or m.get("$probe") or "") for m in document.get("media") or ()
             if isinstance(m, dict)}
    played = sorted({media.get(str(c.get("mediaId")), "").replace("\\", "/").casefold()
                     for c in active.get("clips") or ()
                     if isinstance(c, dict) and main is not None and str(c.get("trackId")) == main})
    # How each picture lane's pieces sit on the canvas: two gaming layouts
    # can have the same lanes and play the same file (Split and Circle cam),
    # and differ only here. A trim or a cut keeps these; moving the webcam
    # by hand makes the document match no recorded layout (nothing changes).
    lanes = {str(t.get("id")): str(t.get(sections.ROLE)) for t in active.get("tracks") or ()
             if isinstance(t, dict) and t.get(sections.ROLE)}

    def look(c: dict) -> tuple:
        shapes = tuple(sorted(str(((m.get("source") or {}) if isinstance(m, dict) else {}).get("shape") or "")
                              for m in c.get("masks") or ()))
        return tuple(round(float(c.get(k) or 0.0), 3) for k in ("scale", "offsetX", "offsetY")) + shapes

    looks = sorted({(lanes[str(c.get("trackId"))], *look(c)) for c in active.get("clips") or ()
                    if isinstance(c, dict) and str(c.get("trackId")) in lanes}, key=repr)
    return json.dumps([roles, played, looks])


def record(manifest: dict, *, job: str, kind: str, applied: Applied, before: dict, after: dict) -> None:
    """One structural change in the manifest's live block (under the
    project's lock, inside registry.update): `before` and `after` are the
    manifest fields it changed, each with the document's fingerprint."""
    block = manifest.setdefault("live", {"rev": 0, "applied": []})
    block["rev"] = applied.rev_after
    block["applied"] = ([*list(block.get("applied") or ()), {"job": job, "kind": kind, "rev_before": applied.rev_before, "rev_after": applied.rev_after, "before": {**before, "fingerprint": fingerprint(applied.before)}, "after": {**after, "fingerprint": fingerprint(applied.after)}}])[-KEEP:]


def current(bridge: Bridge | None, data_dir, project_id: str, manifest: dict) -> dict | None:
    """The manifest fields as the project shows them now (reconcile): read
    from the editor's window while it shows the project (the saved file
    lags behind until the editor saves), else from the saved project.concat.
    None when nothing is to change, or when the shown project can't be read
    right now (a change of it is going in: the manifest it leaves is the
    right one)."""
    if not ((manifest.get("live") or {}).get("applied")):
        return None
    folder = Path(str(manifest.get("project_dir") or ""))
    if shown(bridge, project_id):
        try:
            document = bridge.read(project_id, str(folder), timeout=2.0, wait=0.5).document
        except Refused:
            return None
        except NotShown:
            document = None
        if document is not None:
            return reconcile(manifest, document)
        if shown(bridge, project_id):
            return None
    from kitty_editor import saved

    document = saved.read(folder)
    if document is None:
        return None
    return reconcile(manifest, document)


def reconcile(manifest: dict, document: dict | None) -> dict | None:
    """The manifest fields as the document shows them after undo or redo in
    the editor: an entry's `before` when the document has its look again
    (undone), its `after` when it has that one (redone). None when nothing
    is to change. Looks at the newest entries first."""
    applied = ((manifest.get("live") or {}).get("applied")) or ()
    mark = fingerprint(document)
    if not mark or not applied:
        return None
    for entry in reversed(applied):
        for side in ("after", "before"):
            fields = entry.get(side) or {}
            if fields.get("fingerprint") == mark:
                change = {k: v for k, v in fields.items() if k != "fingerprint"}
                if all(manifest.get(k) == v for k, v in change.items()):
                    return None
                return change
    return None


def videos_of(manifest: dict) -> list[str]:
    """Every video a live change named (before or after): the ones kept
    until the project closes."""
    found = []
    for entry in ((manifest.get("live") or {}).get("applied")) or ():
        for side in ("before", "after"):
            video = (entry.get(side) or {}).get("video_file")
            if video and video not in found:
                found.append(video)
    return found


def _key(path) -> str:
    return str(path or "").replace("\\", "/").casefold()


def settle(data_dir, project_id: str, drop, *, wait: float = 0.0, exe: str | None = None,
           open_session=None) -> None:
    """The project left the editor: the manifest is brought in line with
    the saved file (an undo the person made), and the videos a live change
    left behind that no piece plays any more go: out of the bin and off the
    disk (`drop(manifest, kept)`, the routes' own careful delete, only ever
    in the project's media folder). Then the live block is cleared. While
    the editor still holds the file (its concat.lock) after `wait` seconds,
    only the manifest is brought in line, and the rest waits for the next
    close."""
    try:
        held_by = Path(str(registry.load(data_dir, project_id).get("project_dir") or "")) / "concat.lock"
    except registry.NotFound:
        return
    end = time.monotonic() + wait
    while held_by.exists() and time.monotonic() < end:
        time.sleep(0.5)
    with registry.project_lock(project_id):
        try:
            manifest = registry.load(data_dir, project_id)
        except registry.NotFound:
            return
        if not (manifest.get("live") or {}).get("applied"):
            return
        folder = Path(str(manifest.get("project_dir") or ""))
        from kitty_editor import saved

        document = saved.read(folder)
        if document is None:
            return
        change = reconcile(manifest, document) or {}
        held = (folder / "concat.lock").exists()
        recorded = videos_of(manifest)

        def tidy(m: dict) -> None:
            m.update(change)
            if not held:
                m.pop("live", None)

        manifest = registry.update(data_dir, project_id, tidy)
        if held:
            return
        kept = manifest.get("video_file")
        media = {str(m.get("id")): m for m in document.get("media") or () if isinstance(m, dict)}
        played = {_key(media[str(c.get("mediaId"))].get("path")) for t in document.get("timelines") or ()
                  if isinstance(t, dict) for c in t.get("clips") or ()
                  if isinstance(c, dict) and str(c.get("mediaId")) in media}
        gone = [v for v in recorded if not registry.same_path(v, kept) and _key(v) not in played]
        if not gone:
            return
        home_media = registry.folder(data_dir, project_id) / "media"
        ours = []
        for video in gone:
            try:
                if Path(str(video)).parent.resolve() == home_media.resolve():
                    ours.append(_key(video))
            except OSError:
                continue
        if ours:
            # Out of the bin through the editor (a headless one: the
            # project has left the window). Kept on the disk when that
            # can't be done, so the bin never names a file that is gone.
            if exe is None:
                from core import binaries

                exe = binaries.editor_exe()

            def unbin(view: dict) -> dict:
                view["media"] = [m for m in view.get("media") or ()
                                 if not (isinstance(m, dict) and _key(m.get("path")) in ours)]
                return view

            try:
                if exe is None:
                    raise saved.Held("no editor")
                saved.change(data_dir, project_id, unbin, exe=str(exe), kind="layout", open_session=open_session)
            except (saved.Held, Refused, OSError, RuntimeError):
                gone = [v for v in gone if _key(v) not in ours]
        for video in gone:
            drop({**manifest, "video_file": video}, Path(str(kept or "")))
