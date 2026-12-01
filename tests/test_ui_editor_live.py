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
                  "Close the open window in the editor first, then try again.",
                  "Finish moving things in the editor first, then try again.",
                  "The editor changed while this was being made. Try again."):
        assert f"t('{words}')" in source, words
    assert "'/editor/projects/${id}/layout/apply_live'" in _read(RENDERER / "lib" / "api.ts").replace("`", "'")
