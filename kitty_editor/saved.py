"""A project's saved file, read and changed through the editor (the Concat
update of Clips Kitty Editor).

- read():    the saved project in 3.0's shape (kitty_editor/doc.py view);
- ensure():  an earlier project (Clips Kitty 3.0) converted by the editor's
             own importer, and the ids the manifest keeps moved to the
             converted project's; once per project;
- change():  a structural change of the saved project as one kittyPatch,
             made in a headless editor (open, patch, save, close): the
             same change live.edit puts into the window.

Standard library only when imported (kitty_editor/__init__.py).
"""

from __future__ import annotations

import json
from pathlib import Path

from kitty_editor import doc, registry

# The manifest says its ids are the converted project's.
DOC_MARK = "doc"


class Held(Exception):
    """The editor (or another program) has the project open: nothing
    changed."""


def read(project_dir) -> dict | None:
    """The saved project in 3.0's shape, or None when it has no
    project.concat (not converted yet) or it can't be read."""
    try:
        document = doc.load(project_dir)
    except (OSError, ValueError):
        return None
    return doc.view(document) if document is not None else None


def read_document(project_dir) -> dict | None:
    try:
        return doc.load(project_dir)
    except (OSError, ValueError):
        return None


def mark(project_dir) -> str:
    """What tells whether anything in the project was changed: a fingerprint
    of its saved document, without what the editor writes by itself when it
    opens and closes one (the tab showing, its id counter, what it measured
    of the media). "" when it can't be told: no document, or a save the disk
    held."""
    import hashlib

    folder = Path(project_dir)
    if (folder / doc.PENDING).exists():
        return ""
    document = read_document(folder)
    if document is None:
        return ""
    kept = {k: v for k, v in document.items() if k not in ("mint", "view")}
    kept["media"] = {mid: record.get("path") if isinstance(record, dict) else record
                     for mid, record in document["media"].items()}
    return hashlib.sha256(json.dumps(kept, sort_keys=True).encode("utf-8")).hexdigest()


def untouched(data_dir, manifest: dict) -> bool:
    """Whether a clip's project is still exactly as Clips Kitty made it:
    nothing changed in the editor, nothing exported, nothing waiting to go
    in. False when it can't be told (a project made before the mark was
    kept)."""
    from kitty_editor import animations, languages, relayout

    made = manifest.get("made_mark")
    if not made or manifest.get("state") != "ready" or manifest.get("exports") or manifest.get("languages"):
        return False
    project_id = manifest["id"]
    if any(m.has_pending(data_dir, project_id) for m in (relayout, languages, animations)):
        return False
    out = Path(str(manifest.get("export_dir") or ""))
    try:
        if manifest.get("export_dir") and out.is_dir() and any(out.iterdir()):
            return False            # an export the app has not taken in yet
    except OSError:
        return False
    return mark(manifest["project_dir"]) == made


def remap(manifest: dict, ids: dict[str, str]) -> dict:
    """The manifest with every earlier timeline id it keeps moved to the
    converted project's: the source tab and the language tabs. The live
    block's history names the earlier ids and is dropped (it only lets an
    undo in the editor be matched to a live change of 3.0)."""
    out = dict(manifest)
    source = out.get("source_timeline")
    if isinstance(source, str) and source in ids:
        out["source_timeline"] = ids[source]
    if isinstance(out.get("languages"), dict):
        out["languages"] = {ids.get(str(tab), str(tab)): code for tab, code in out["languages"].items()}
    if isinstance(out.get("live"), dict):
        out["live"] = {**out["live"], "applied": []}
    out[DOC_MARK] = 1
    return out


def _earlier(project_dir: Path) -> dict | None:
    try:
        value = json.loads((project_dir / doc.EARLIER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def ensure(data_dir, project_id: str, *, exe: str | None, open_session=None) -> dict:
    """The project's manifest once its folder is a converted project.

    An earlier project (its concat.json holds the edits, and there is
    neither project.concat nor a held save of one) is opened and closed in a
    headless editor, which converts it with Concat's own importer (keeping
    the original as concat.earlier.json). Then, and also when the editor's
    window or another editor converted it first, the manifest's timeline
    ids are moved to the converted ones (its sequences' kittyWas stamps) and
    the manifest is marked. Held when the editor has the project open (the
    window converts it then, and the next call moves the ids)."""
    with registry.project_lock(project_id):
        manifest = registry.load(data_dir, project_id)
        if manifest.get("damaged") or manifest.get(DOC_MARK) == 1 or not manifest.get("project_dir"):
            return manifest
        project_dir = Path(str(manifest["project_dir"]))
        if doc.needs_conversion(project_dir):
            if not exe:
                return manifest
            if open_session is None:
                from kitty_editor.build import open_session
            from kitty_editor import automation

            home = registry.folder(data_dir, project_id)
            try:
                with open_session(exe, home, [home]) as editor:
                    editor.tool("project_open", path=str(project_dir))
                    editor.tool("project_close", path=str(project_dir), save=True)
            except automation.EditorError as e:
                raise Held(str(e)) from e
        document = read_document(project_dir)
        if document is None:
            return manifest
        ids = doc.earlier_ids(document, _earlier(project_dir))
        return registry.update(data_dir, project_id, lambda m: m.update(remap(m, ids)))


def patch_open(session, project_dir: str, transform, *, kind: str, roots=()) -> dict | None:
    """transform(view) -> view on a project open in headless `session` and
    saved (its file is what the session holds), sent as ONE kittyPatch with
    edit_apply. The patch sent, or None when nothing changed. Raises
    live.Refused (not allowed: nothing changed) or automation.EditorError
    (the editor refused it: nothing changed)."""
    import copy

    from kitty_editor import live, ops

    raw = read_document(project_dir)
    if raw is None:
        raise live.Refused("failed", live.MESSAGES["failed"])
    before = doc.view(raw)
    try:
        after = ops.settle_links(transform(copy.deepcopy(before)))
        command = doc.patch(raw, before, after)
        ops.check(command, kind=kind, roots=[Path(project_dir).parent, *roots])
    except (ops.NotAllowed, ops.BadPath) as e:
        raise live.Refused(e.code, live.MESSAGES[e.code]) from e
    except (ops.NotExpressible, doc.NotExpressible) as e:
        raise live.Refused("not_allowed", live.MESSAGES["not_allowed"]) from e
    if doc.empty(command):
        return None
    session.tool("edit_apply", path=project_dir, command=command)
    return command


def change(data_dir, project_id: str, transform, *, exe: str, kind: str, roots=(), open_session=None) -> dict | None:
    """transform(view) -> view on the SAVED project as one kittyPatch, in a
    headless editor: opened, patched, saved and closed. Held when the
    project is open in the editor (nothing changed); live.Refused or
    automation.EditorError when the change can't be made (nothing changed).
    Returns the patch sent (None when nothing changed)."""
    from kitty_editor import automation

    if open_session is None:
        from kitty_editor.build import open_session
    manifest = ensure(data_dir, project_id, exe=exe, open_session=open_session)
    project_dir = str(manifest.get("project_dir") or "")
    home = registry.folder(data_dir, project_id)
    try:
        context = open_session(exe, home, [home, *roots])
        editor = context.__enter__()
    except automation.EditorError as e:
        raise Held(str(e)) from e
    try:
        try:
            editor.tool("project_open", path=project_dir)
        except automation.EditorError as e:
            raise Held(str(e)) from e
        try:
            sent = patch_open(editor, project_dir, transform, kind=kind, roots=[home, *roots])
            if sent is not None:
                editor.tool("project_save", path=project_dir)
            editor.tool("project_close", path=project_dir, save=sent is not None)
        except BaseException:
            try:
                editor.tool("project_close", path=project_dir, save=False)
            except automation.EditorError:
                pass
            raise
    except BaseException as e:
        context.__exit__(type(e), e, e.__traceback__)
        raise
    context.__exit__(None, None, None)
    return sent
