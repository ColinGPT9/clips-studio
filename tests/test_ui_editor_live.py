"""Editor suite step KL in the desktop app (read from the TypeScript, as the
other ui tests do): the main process's allow-list mirrors the engine's, the
bridge secret goes to the engine and never to the editor, the page tries a
live change first and falls back to close-and-reopen only on "not_live"."""

import re
from pathlib import Path

from kitty_editor import ops

ROOT = Path(__file__).resolve().parent.parent
MAIN = ROOT / "ui" / "src" / "main"
RENDERER = ROOT / "ui" / "src" / "renderer" / "src"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_the_main_allow_list_mirrors_the_engines():
    source = _read(MAIN / "editorLive.ts")
    block = source[source.index("export const ALLOWED_OPS"):source.index("])", source.index("export const ALLOWED_OPS"))]
    listed = set(re.findall(r"'([A-Za-z]+)'", block))
    assert listed == set(ops.ALLOWED_OPS) | {ops.PATCH}


def test_the_bridge_secret_goes_to_the_engine_only():
    index = _read(MAIN / "index.ts")
    assert "const BRIDGE_SECRET = process.env.CLIPS_KITTY_BRIDGE_SECRET || randomBytes(32).toString('hex')" in index
    assert "CLIPS_KITTY_BRIDGE_SECRET: BRIDGE_SECRET" in index[index.index("const backendEnv"):]
    editor = _read(MAIN / "editor.ts")
    assert "delete env.CLIPS_KITTY_BRIDGE_SECRET" in editor
    live = _read(MAIN / "editorLive.ts")
    # Sent only as the bridge header to the engine's own port; never logged.
    assert "'X-Clips-Kitty-Bridge': deps.secret" in live
    assert not re.search(r"console\.\w+\([^)]*secret", live, re.IGNORECASE)
    # The editor's token never leaves the main process: the engine is never sent it.
    assert ".token" not in live and "CONCAT_EMBED_TOKEN" not in live


def test_each_job_is_checked_again_before_the_editor_is_called():
    live = _read(MAIN / "editorLive.ts")
    run = live[live.index("const run = async"):]
    assert run.index("checkJob(job, view)") < run.index("deps.call(")
    check = live[live.index("export function checkJob"):]
    for part in ("job.project_id !== view.projectId", "folderKey(String(job.path || '')) !== folderKey(view.projectDir)",
                 "allowedCommand(job.command)", "insideRoots(p, roots, resolve)"):
        assert part in check, part
    assert "realpathSync.native" in live


def test_the_layout_picker_tries_live_first():
    source = _read(RENDERER / "lib" / "editor.ts")
    body = source[source.index("export async function changeLayout"):]
    assert body.index("editorApi.applyLayoutLive(projectId)") < body.index("closeApplyReopen(")
    assert "live.reason === 'not_live'" in body
    assert "t('Putting the new layout in.')" in body
    for words in ("The editor is exporting. Try again when it finishes.",
                  "Close the editor’s open window first, then try again.",
                  "Finish moving things in the editor first, then try again.",
                  "The editor changed while this was being made. Try again."):
        assert f"t('{words}')" in source, words
    assert "'/editor/projects/${id}/layout/apply_live'" in _read(RENDERER / "lib" / "api.ts").replace("`", "'")


def test_close_and_reopen_never_stops_an_export():
    """The black-box run of 2026-12-01: a Layout change during an export
    closed the editor through the fallback and the export was lost. The
    fallback asks the editor afresh and refuses while it exports."""
    source = _read(RENDERER / "lib" / "editor.ts")
    body = source[source.index("async function closeApplyReopen"):]
    body = body[:body.index("\n}\n")]
    assert body.index("await exportingNow()") < body.index("bridge?.close()")
    assert "t('The editor is exporting. Try again when it finishes.')" in body
    assert "window.studio?.editor?.exporting" in source
    assert "exporting: (): Promise<boolean> => ipcRenderer.invoke('editor:exporting')" in _read(
        ROOT / "ui" / "src" / "preload" / "index.ts")
    assert "ipcMain.handle('editor:exporting', async (event) => (ownFrame(event) ? editorExporting() : false))" in _read(
        MAIN / "editor.ts")


def test_a_layout_the_person_was_told_did_not_go_in_is_dropped():
    """Black-box run 2 X2: refused during an export, Two boxes went in at the
    clip's next open anyway. The engine drops the layout made on a live
    refusal; the page drops it when it gives up on the close-and-reopen
    route (the editor exporting, a failed reopen) or on any other failure."""
    source = _read(RENDERER / "lib" / "editor.ts")
    body = source[source.index("export async function changeLayout"):]
    body = body[:body.index("\n}\n")]
    assert body.count("await dropLayout(projectId)") == 3
    assert body.index("await exportingNow()") < body.index("closeApplyReopen(")
    assert "'/editor/projects/${id}/layout', { method: 'DELETE' }" in _read(
        RENDERER / "lib" / "api.ts").replace("`", "'")


def test_the_layout_picker_reads_the_editor_before_it_opens():
    """Black-box run 2 X1: after Ctrl+Z took a live Letterbox back, Layout...
    still lit Letterbox and picking it again did nothing (the picker closes
    on the layout it calls current). The shown project is read again (live,
    from the editor's window) before the picker opens."""
    source = _read(RENDERER / "pages" / "Editor.tsx")
    click = source[source.index("ref={layoutButton}"):]
    click = click[:click.index("aria-disabled={layoutBusy}")]
    assert click.index("rereadShownProject(shownProject?.id)") < click.index("setLayoutOpen(true)")


def test_keys_go_to_the_editor_after_a_layout_change():
    """UX check of step KL: after Done in the Layout picker the keys were on
    the app's page, so Ctrl+Z did nothing until a click in the editor. A
    change that went in gives the editor the keys, unless the person put
    them somewhere else since or the app is not the window in use."""
    page = _read(RENDERER / "pages" / "Editor.tsx")
    helper = page[page.index("const giveKeysAfterChange"):]
    helper = helper[:helper.index("\n  }\n")]
    for part in ("active === document.body", "active === layoutButton.current",
                 "area.current?.contains(active)", "document.hasFocus()", "bridge?.focus()"):
        assert part in helper, part
    pick = page[page.index("const pickLayout = async"):]
    pick = pick[:pick.index("\n  }\n")]
    assert pick.index("clearEditorNotice()") < pick.index("giveKeysAfterChange()")
