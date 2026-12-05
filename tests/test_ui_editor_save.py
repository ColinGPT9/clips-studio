"""The editor says Save for a clip project (the owner's ask, Dec 4).

The fork (kitty/fix-click, PATCHES.md 20) says Save in its sheet and top bar
only when the host asks for it: --export-save at start, or save:true in
host.open_project. An older editor refuses an unknown flag at start, so the
app never passes --export-save; it sends save with host.open_project (an
older editor reads the call without it) and, after a start, tells a clip's
Save before the editor is shown, when host.state lists "save".
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
MAIN = ROOT / "ui" / "src" / "main"


def _source() -> str:
    return (MAIN / "editor.ts").read_text(encoding="utf-8")


def _between(source: str, start: str, end: str) -> str:
    return source[source.index(start):source.index(end, source.index(start))]


def test_save_is_a_clip_whose_export_replaces_the_clip():
    places = _between(_source(), "async function projectPlaces(", "\n}\n")
    # A whole video, an own file or a deleted clip keeps Export.
    assert "save: body.kind === 'clip' && body.clip_gone !== true" in places


def test_the_start_never_passes_the_flag_an_older_editor_refuses():
    start = _between(_source(), "async function start(", "\nfunction onExit(")
    assert "'--export-save'" not in start
    # Told before the editor is shown, and only to an editor that has Save.
    told = "if (places?.save && hasSave(state.features)) await retell(target, projectId)"
    assert told in start
    assert start.index(told) < start.index("'host.set_visible'")


def test_every_open_project_says_whether_it_is_a_clip():
    source = _source()
    switch = _between(source, "async function switchTo(", "\nasync function retell(")
    assert "save: places.save" in switch
    retell = _between(source, "async function retell(", "\nasync function closeNow(")
    assert "save: places.save" in retell
    # Switching from a clip to a whole video sends false, so Save is reset.
    assert source.count("'host.open_project'") == 2


def test_has_save_reads_the_features_list():
    source = _source()
    helper = _between(source, "export function hasSave(", "\n}\n")
    assert "Array.isArray(features) && features.includes('save')" in helper
