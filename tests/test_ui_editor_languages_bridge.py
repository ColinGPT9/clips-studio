"""Other languages inside Clips Kitty Editor (step "langs").

The owner, 2026-11-25: "did u put subtitles in the new editor and i said i
didnt want it at the top it looks weird not in it but at the top". Subtitles
and dubbing are made on the editor's own Text & Captions > Other languages
page; the work stays in the app:

- the Editor page's strip has no "Other languages..." and no window for it;
  Layout... and Publish stay;
- the editor asks in host.state.asks; the main process hands each ask to the
  page by project id (matched through the folders it opened), and passes the
  page's answers on with host.languages, with the folder set by itself;
- lib/editorLanguages.ts answers with the engine's routes and makes the tabs
  with makeLanguageTabs(), never the routes that make or apply them itself.

Source checks, plus the main process's checks run under Node.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
MAIN = ROOT / "ui" / "src" / "main"
UI = ROOT / "ui" / "src" / "renderer" / "src"
EDITOR_MAIN = MAIN / "editor.ts"
TYPES_MAIN = MAIN / "editorLanguages.ts"
MODULE = UI / "lib" / "editorLanguages.ts"
PAGE = UI / "pages" / "Editor.tsx"


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _next_call_after(call: str, source: str) -> str | None:
    """The first line after `call` that is not blank or a // comment, with
    nothing but a comment after `call` on its own line. Read line by line, not by a nested regex
    (py/redos)."""
    at = source.find(call)
    if at == -1:
        return None
    rest = source[at + len(call):].split("\n")
    if rest[0].strip() and not rest[0].strip().startswith("//"):
        return None
    for line in rest[1:]:
        line = line.strip()
        if line and not line.startswith("//"):
            return line
    return None


def test_next_call_after_reads_a_long_hostile_text_at_once():
    import time

    start = time.monotonic()
    assert _next_call_after("connectEditorBridge()", "connectEditorBridge() " + "//" * 50_000) is None
    assert _next_call_after("a()", "a()\n  // note\n\n  b()\n") == "b()"
    assert time.monotonic() - start < 1


def _flat(text: str) -> str:
    return " ".join(text.split())


def _block(source: str, start: str, end: str = "\n}\n") -> str:
    body = source[source.index(start):]
    return body[:body.index(end) + len(end)]


# ---- the strip -------------------------------------------------------------------------------------


def test_the_strip_has_layout_and_publish_and_no_other_languages():
    page = _read(PAGE)
    view = page[page.index("function ProjectView("):page.index("\nexport default function Editor(")]
    strip = view[view.index("{/* Publish and the project's state"):view.index("{/* An export's start")]
    assert "Other languages" not in strip
    assert "{layout && (" in strip and "{t('Layout…')}" in strip
    assert "{publish !== 'none' && (" in strip and "{t('Publish')}" in strip
    for gone in ("OtherLanguagesDialog", "useEditorCover(languagesOpen)", "languagesButton"):
        assert gone not in page, gone
    # The window and the glossary box only it used are gone, and nothing imports them.
    assert not (UI / "components" / "editor" / "OtherLanguagesDialog.tsx").exists()
    assert not (UI / "components" / "GlossaryEditor.tsx").exists()
    for path in UI.rglob("*.ts*"):
        text = _read(path)
        assert "OtherLanguagesDialog" not in text and "GlossaryEditor" not in text, path


def test_the_edit_tooltip_names_the_new_place():
    clip_editor = _read(UI / "components" / "ClipEditor.tsx")
    assert ("t('Open this clip in Clips Kitty Editor: cut, captions, text, music, colour and more. "
            "Subtitles and dubbing are in the editor’s Text & Captions, under Other languages.')") in clip_editor
    assert "under Other languages there" not in clip_editor


def test_the_page_tells_the_editor_when_the_offer_changes():
    page = _read(PAGE)
    assert "import { offerFor, sendOffer } from '../lib/editorLanguages'" in page
    assert "const languagesOffered = offerFor(shownProject)" in page
    assert re.search(r"useEffect\(\(\) => \{\s+sendOffer\(\)\s+\}, \[store\.shownId, languagesOffered\]\)", page)
    module = _read(MODULE)
    # The rule the strip's button had: a clip project whose clip is there.
    assert "return publishState(project) !== 'none'" in module


def test_the_offer_and_the_options_name_the_language_tabs():
    """A language tab's Export is a video of its own. The editor asks for
    nothing until its Translate page is looked at, so a project closed and
    opened again said Save and "Replaces this clip in the Library" there."""
    module = _flat(_read(MODULE))
    offer = module[module.index("async function tellOffer("):module.index("// ---- a make under way")]
    assert "available ? await editorApi.languages(projectId).catch(() => null) : null" in offer
    assert "{ kind: 'offer', available, tabs: tabMap(found.tabs) } : { kind: 'offer', available }" in offer
    assert offer.index("if (turn !== offers) return") < offer.index("await tell(")
    assert "void tellOffer(id, offerFor(project))" in module
    options = module[module.index("async function answerOptions("):module.index("async function answerVoices(")]
    assert "tabs: tabMap(tabs.tabs)" in options
    # A make that ended: the new tabs before "Added".
    make = module[module.index("async function answerMake("):module.index("export async function onLanguagesAsk(")]
    assert make.index("await tellOffer(projectId, true)") < make.index("kind: 'done'")
    # The main process hands the tabs on as they are, and keeps them for an
    # editor started later.
    assert "tabs?: Record<string, string>" in _read(TYPES_MAIN)


# ---- the main process ------------------------------------------------------------------------------


def test_main_hands_asks_to_the_page_by_project_id():
    source = _read(EDITOR_MAIN)
    queue = _block(source, "function queueAsks(")
    assert ".filter((a): a is HostAsk => a !== null && a.seq > target.lastAskSeq)" in queue
    assert ".sort((a, b) => a.seq - b.seq)" in queue
    assert "target.lastAskSeq = ask.seq" in queue
    assert "target.known.get(folderKey(ask.project))" in queue
    assert ("send('editor:languages-ask', { project_id: project.id, seq: ask.seq, kind: ask.kind, "
            "params: ask.params })") in queue
    assert "project: ask.project" not in queue          # never a path to the page
    # Read at every poll, and once more before a close.
    apply = _block(source, "function applyState(")
    assert "queueAsks(target, state)" in apply
    close = _block(source, "async function closeNow(")
    assert "queueAsks(target, last.result as HostState)" in close
    # Per editor process: a new one starts from 0.
    start = _block(source, "async function start(")
    assert "lastAskSeq: 0," in start


def test_main_passes_answers_on_with_its_own_folder_and_checks_them():
    source = _read(EDITOR_MAIN)
    handler = source[source.index("ipcMain.handle('editor:languages'"):]
    handler = handler[:handler.index("\n  })") + 5]
    assert handler.index("ownFrame(event)") < handler.index("PROJECT_ID.test(projectId)") < handler.index(
        "validMessage(message)")
    assert "delete clean.project" in handler
    tell = _block(source, "async function tellLanguages(")
    assert "target.projectId !== projectId" in tell and "target.ready" in tell
    assert "if (!target.languagesPage)" in tell and "console.warn('this editor has no Other languages page')" in tell
    assert "answerRpc(target, 'host.languages', message)" in tell
    # The folder is set here; an answer to an ask whose call was lost is sent
    # once more (bb:voice-1 V10), a refusal never.
    answer = _block(source, "async function answerRpc(")
    assert "const params = { ...message, project: target.projectDir }" in answer
    assert "rpc(target, method, params, 4000)" in answer
    assert "typeof message.re !== 'number'" in answer and "if (ed !== target || target.closing) return first" in answer
    assert "const LOST_CALL = new Set(['timeout', 'connection', 'closed'])" in source
    assert "answerRpc(target, 'host.voice', forVoicePane(message, target.voiceRetry))" in _block(source, "async function tellVoice(")
    # The version gate: hostApi 3 and the "languages" feature; starting still needs 2.
    assert "target.languagesPage = hasLanguagesPage(state.hostApi, state.features)" in source
    assert "if (!state || !(state.hostApi >= 2))" in source


def test_main_replays_the_offer_and_status_after_a_start_or_switch():
    source = _read(EDITOR_MAIN)
    start = _block(source, "async function start(")
    assert "if (!prepared) await replayLanguages(target, projectId)" in start
    switch = _block(source, "async function switchTo(")
    assert "await replayLanguages(target, projectId)" in switch
    replay = _block(source, "async function replayLanguages(")
    assert replay.index("kept.offer") < replay.index("kept.status")
    assert "isFinal(status)" in replay and "delete kept.status" in replay
    handler = source[source.index("ipcMain.handle('editor:languages'"):]
    handler = handler[:handler.index("\n  })")]
    assert "if (clean.kind === 'offer') kept.offer = clean" in handler
    assert "if (isStatus(clean)) kept.status = clean" in handler
    assert "if (delivered && isFinal(clean) && kept.status === clean) delete kept.status" in handler


def test_the_preload_and_the_page_types_have_the_two_calls():
    preload = _read(ROOT / "ui" / "src" / "preload" / "index.ts")
    assert "ipcRenderer.invoke('editor:languages', projectId, message)" in preload
    assert "ipcRenderer.on('editor:languages-ask', handler)" in preload
    assert "ipcRenderer.removeListener('editor:languages-ask', handler)" in preload
    env = _read(UI / "env.d.ts")
    assert "languages?: (projectId: string, message: Record<string, unknown>) =>" in env
    assert "onLanguagesAsk?: (fn: (ask: Record<string, unknown>) => void) => () => void" in env


def test_the_two_copies_of_the_message_types_are_the_same():
    def types(text: str) -> str:
        part = text[text.index("export interface LanguageRow"):]
        return part[:part.index("\n\n// ") if "\n\n// " in part else part.index("\nfunction ")]

    def kinds(text: str) -> list[str]:
        block = text[text.index("export const ASK_KINDS"):]
        return re.findall(r"'(languages\.\w+)'", block[:block.index("] as const")])

    main, page = _read(TYPES_MAIN), _read(MODULE)
    assert kinds(main) == kinds(page) == [
        "languages.options", "languages.voices", "languages.glossary", "languages.model",
        "languages.remember", "languages.make"]
    assert types(main).strip() == types(page).strip()


# ---- the main process's checks, run --------------------------------------------------------------


def _node() -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node isn't available")
    return node


def _run(tmp_path, body: str):
    copy = tmp_path / TYPES_MAIN.name
    copy.write_text(_read(TYPES_MAIN), encoding="utf-8")
    script = (f"const m = await import({json.dumps(copy.as_uri())});"
              f"console.log(JSON.stringify(await (async () => {{ {body} }})()));")
    r = subprocess.run([_node(), "--experimental-strip-types", "--no-warnings", "--input-type=module", "-e", script],
                       capture_output=True, text=True, timeout=120)
    if r.returncode != 0 and "strip-types" in r.stderr:
        pytest.skip("this Node can't run TypeScript directly")
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_an_ask_is_checked(tmp_path):
    got = _run(tmp_path, """
      const good = { seq: 3, project: 'D:\\\\p', kind: 'languages.make', params: { languages: ['es'] } }
      return [
        m.validAsk(good),
        m.validAsk({ ...good, kind: 'languages.delete' }),
        m.validAsk({ ...good, seq: 0 }),
        m.validAsk({ ...good, seq: 1.5 }),
        m.validAsk({ ...good, project: '' }),
        m.validAsk({ ...good, params: [] }),
        m.validAsk({ ...good, params: { big: 'x'.repeat(17000) } }),
        m.validAsk(null),
      ]
    """)
    assert got[0] == {"seq": 3, "project": "D:\\p", "kind": "languages.make", "params": {"languages": ["es"]}}
    assert got[1:] == [None] * 7


def test_an_answer_is_checked_and_sorted_into_status_or_reply(tmp_path):
    got = _run(tmp_path, """
      const kinds = ['offer','options','voices','glossary','model','accepted','progress','done','failed']
      return {
        ok: kinds.map((kind) => m.validMessage({ kind }) !== null),
        unknown: m.validMessage({ kind: 'delete' }),
        array: m.validMessage([]),
        big: m.validMessage({ kind: 'options', x: 'x'.repeat(300000) }),
        status: [{ kind: 'accepted', re: 1 }, { kind: 'progress' }, { kind: 'done' }, { kind: 'failed' },
                 { kind: 'failed', re: 4 }, { kind: 'options', re: 2 }, { kind: 'offer' }].map(m.isStatus),
        final: [{ kind: 'progress' }, { kind: 'done' }, { kind: 'failed' }].map(m.isFinal),
        gate: [m.hasLanguagesPage(3, ['languages']), m.hasLanguagesPage(2, ['languages']),
               m.hasLanguagesPage(3, []), m.hasLanguagesPage(3, undefined)],
      }
    """)
    assert got["ok"] == [True] * 9
    assert got["unknown"] is None and got["array"] is None and got["big"] is None
    assert got["status"] == [True, True, True, True, False, False, False]
    assert got["final"] == [False, True, True]
    assert got["gate"] == [True, False, False, False]


# ---- the page's answers ----------------------------------------------------------------------------


def test_the_module_makes_tabs_only_through_make_language_tabs():
    module = _read(MODULE)
    assert "await makeLanguageTabs(projectId, body," in module
    for route in ("editorApi.makeLanguages", "editorApi.applyLanguages", "applyLanguages(", "/languages/apply"):
        assert route not in module, route
    # Connected once at start beside the editor bridge, and the engine's
    # steps passed on, from App.tsx. lib/editor.ts does not import the module
    # (no import cycle; tests/test_ui_editor_open.py runs lib/editor.ts alone).
    assert "from './editorLanguages'" not in _read(UI / "lib" / "editor.ts")
    app = _read(UI / "App.tsx")
    assert (_next_call_after("connectEditorBridge()", app) or "").startswith("connectEditorLanguages()")
    assert "onEditorLanguagesEvent(e)" in app
    assert "import { connectEditorLanguages, onEditorLanguagesEvent } from './lib/editorLanguages'" in app


def test_the_remembered_choices_use_the_old_keys_inside_try_catch():
    module = _read(MODULE)
    assert "export const REMEMBER = 'multilingual-languages'" in module
    assert "export const VOICES = 'multilingual-voices'" in module
    read = _block(module, "function remembered<T>(")
    assert "try {" in read and "localStorage.getItem(key)" in read and "} catch {" in read
    write = _block(module, "function keep(")
    assert "try {" in write and "localStorage.setItem(key, JSON.stringify(value))" in write and "} catch {" in write
    assert module.count("localStorage.") == 2


def test_options_gather_what_the_old_window_did():
    module = _flat(_read(MODULE))
    options = module[module.index("async function answerOptions("):module.index("async function answerVoices(")]
    for call in ("api.languages()", "editorApi.languages(projectId)", "readiness()", "api.glossary(clipId)"):
        assert call in options, call
    assert "busy: making.get(projectId) ?? null" in options
    ready = module[module.index("async function readiness("):module.index("async function answerOptions(")]
    assert "ai.active.local === false" in ready and "state: 'cloud'" in ready
    assert "(await api.models()).installed.map((m) => m.name)" in ready
    assert "t('Ollama isn’t running, so nothing can be translated. Start Ollama, then press Try again.')" in ready
    assert "t('No AI model is installed. Install one in Settings, then press Try again.')" in ready


def test_a_make_is_checked_before_it_starts_and_ends_with_done_or_failed():
    module = _flat(_read(MODULE))
    make = module[module.index("async function answerMake("):module.index("export async function onLanguagesAsk(")]
    assert make.index("making.has(projectId) || isAddingTabs()") < make.index("s.shownId !== projectId")
    assert make.index("s.shownId !== projectId") < make.index("readiness()") < make.index("kind: 'accepted'")
    assert make.index("kind: 'accepted'") < make.index("makeLanguageTabs(")
    assert "t('Language tabs are already being made for this project.')" in make
    assert "t('Open this project in the editor first.')" in make
    assert "step === reopening ? 'reopening' : 'working'" in make
    assert "kind: 'failed', text: failed, retry: true" in make
    assert "kind: 'done', added: body.languages, text: ''" in make
    # The engine's steps reach the editor only for a make under way.
    event = module[module.index("export function onEditorLanguagesEvent("):]
    event = event[:event.index("// ---- the answers")]
    assert "e.stage !== 'multilingual'" in event and "if (!id || !making.has(id)) return" in event


def test_the_model_ask_installs_only_what_it_offered():
    module = _flat(_read(MODULE))
    model = module[module.index("async function answerModel("):module.index("function remember(")]
    assert "if (model !== RECOMMENDED)" in model
    assert "!installed.includes(model)" in model
    assert "`${t('Install failed')}: ${why}`" in model
    assert "api.patchSettings({ translation_model: '' })" in model


def test_strings_go_through_t_with_no_em_dash():
    module = _read(MODULE)
    assert "—" not in module and "—" not in _read(TYPES_MAIN)
    for text in re.findall(r"text: '([^']+)'", module):
        raise AssertionError(f"untranslated text: {text}")


# ---- language names and the dub choice (2026-11-26) ------------------------------------------------


def test_options_name_each_language_in_the_editors_language():
    module = _flat(_read(MODULE))
    options = module[module.index("async function answerOptions("):module.index("async function answerVoices(")]
    assert "async function answerOptions(projectId: string, re: number, params: Record<string, unknown>)" in options
    # The editor's locale when it gives one Intl accepts, else the app's.
    assert "const namesIn = validLocale(params.locale) ?? activeLocale()" in options
    assert "languages: optionRows(list.languages, namesIn), namesIn," in options
    assert "return answerOptions(id, seq, params)" in module
    for text in (_read(MODULE), _read(TYPES_MAIN)):
        flat = _flat(text)
        assert "shown: string canDub: boolean }" in flat
        assert "namesIn: string dubbing: boolean /** The remembered \"Dub the voice\" choice. */ dub: boolean" in flat


def test_the_dub_choice_is_remembered_like_the_languages():
    module = _read(MODULE)
    assert "export const DUB = 'multilingual-dub'" in module
    flat = _flat(module)
    assert "dub: remembered<boolean>(DUB, false, isBoolean)," in flat
    remember = flat[flat.index("function remember("):flat.index("export function makeBody(")]
    assert "if (isBoolean(params.dub)) keep(DUB, params.dub)" in remember
    make = flat[flat.index("async function answerMake("):flat.index("export async function onLanguagesAsk(")]
    assert make.index("keep(DUB, body.dub)") < make.index("kind: 'accepted'")


def test_a_make_passes_the_tab_names_the_page_showed():
    module = _flat(_read(MODULE))
    body = module[module.index("export function makeBody("):module.index("async function answerMake(")]
    assert "names: tabNames(params.names, codes)" in body
    assert "names?: Record<string, string>" in _read(UI / "lib" / "editor.ts")
    assert "names?: Record<string, string>" in _read(UI / "lib" / "api.ts")
