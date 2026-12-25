"""Clips Kitty asks before it closes in the middle of work.

Two halves run here under Node: the sentences (ui/src/main/closing.ts), and
the whole way a close takes through ui/src/main/index.ts, with stand-ins for
Electron, the engine's answers and the app's other modules. What the engine
says is running is tests/test_unfinished.py."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
MAIN = ROOT / "ui" / "src" / "main"
LIB = ROOT / "ui" / "src" / "renderer" / "src" / "lib"

VIDEO = {"what": "video", "title": "Friday stream", "next": "carries_on"}
MODEL = {"what": "model", "title": "gemma3:12b", "next": "models_page"}


def _node(*args) -> str:
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node isn't available")
    r = subprocess.run([node, "--experimental-strip-types", "--no-warnings", *args],
                       capture_output=True, text=True, encoding="utf-8", timeout=120)
    if r.returncode != 0 and "strip-types" in r.stderr:
        pytest.skip("this Node can't run TypeScript directly")
    assert r.returncode == 0, r.stderr
    return r.stdout


def _run(tmp_path, cases: list, body: str) -> list:
    """Run `body` (JavaScript: `m` is closing.ts, `c` one case) over the cases."""
    copy = tmp_path / "closing.ts"
    copy.write_text((MAIN / "closing.ts").read_text(encoding="utf-8"), encoding="utf-8")
    script = tmp_path / "run.mjs"
    script.write_text(
        f"import * as m from {json.dumps(copy.as_uri())};"
        f"const cases = {json.dumps(cases)};"
        f"console.log(JSON.stringify(cases.map((c) => {{ {body} }})));", encoding="utf-8")
    return json.loads(_node(str(script)))


# ---- the sentences ------------------------------------------------------------------


def test_one_thing_is_named_with_what_happens_next(tmp_path):
    ask = "return m.closingQuestion(m.readUnfinished({items: c}))"
    video, untitled, none = _run(tmp_path, [[VIDEO], [{**VIDEO, "title": ""}], []], ask)
    assert video == {
        "message": "“Friday stream” is not finished. Close Clips Kitty anyway?",
        "detail": "Clips Kitty carries on with it the next time you open it.",
        "buttons": ["Keep going", "Close anyway"]}
    assert untitled["message"] == "Your video is not finished. Close Clips Kitty anyway?"
    assert none is None


def test_several_things_share_one_box_a_line_each(tmp_path):
    items = [VIDEO, {"what": "layout", "title": "", "next": "carries_on"}, MODEL,
             {"what": "upload", "title": "Big win", "next": "check_account"}]
    many = [{"what": "export", "title": f"clip {i}", "next": "make_again"} for i in range(9)]
    got, long = _run(tmp_path, [items, many], "return m.closingQuestion(m.readUnfinished({items: c}))")
    assert got["message"] == "Some things are not finished. Close Clips Kitty anyway?"
    assert got["detail"].split("\n") == [
        "“Friday stream” is not finished. Clips Kitty carries on with it the next time you open it.",
        "A Layout change is not finished. Clips Kitty carries on with it the next time you open it.",
        "The download of the AI model gemma3:12b is not finished. "
        "Start it again from the Models page and it carries on where it stopped.",
        "The upload of “Big win” is not finished. It is not sent again by itself. "
        "Look at your account before you send it again: it may have arrived."]
    lines = long["detail"].split("\n")
    assert len(lines) == 7 and lines[-1] == "And 3 more."


def test_every_kind_and_every_ending_has_words(tmp_path):
    """What server/unfinished.py can say, the box can say: a kind without
    words would close without a question."""
    from server import unfinished

    source = (ROOT / "server" / "unfinished.py").read_text(encoding="utf-8")
    kinds = set(unfinished._JOBS.values()) | {"upload", "thumbnail", "animation", "voiceover", "export", "model", "speech_model", "editor_export", "editor_save",
                                                  "campaign_join", "campaign_link"}
    assert set(re.findall(r'"what": "(\w+)"', source)) <= kinds
    ends = ["carries_on", "press_start", "press_retry", "sends_rest", "check_account", "make_again",
            "models_page", "settings", "joins_next", "looks_next"]
    assert all(e in source for e in ends)
    cases = [{"what": k, "title": t, "next": e} for k in sorted(kinds) for t in ("", "A title") for e in ends]
    for case, q in zip(cases, _run(tmp_path, cases, "return m.closingQuestion(m.readUnfinished({items: [c]}))"),
                       strict=True):
        assert q and "is not finished." in q["message"] and q["detail"], case
        assert "{" not in q["message"] + q["detail"], case


def test_a_join_and_a_link_on_their_way(tmp_path):
    items = [{"what": "campaign_join", "title": "Example Clipping", "next": "joins_next"},
             {"what": "campaign_link", "title": "Big win", "next": "looks_next"},
             {"what": "campaign_link", "title": "", "next": "carries_on"}]
    [got] = _run(tmp_path, [items], "return m.closingQuestion(m.readUnfinished({items: c}))")
    assert got["detail"].split("\n") == [
        "Joining the campaign “Example Clipping” is not finished. "
        "Clips Kitty looks at the campaign the next time you open it, and joins if that did not go through.",
        "Putting the link of “Big win” into its campaign is not finished. The next time you open it, Clips Kitty "
        "checks on the site whether the link went in, and says so next to the link when it cannot be sure.",
        "Putting a link into its campaign is not finished. Clips Kitty carries on with it the next time you open it."]


def test_titles_are_shown_as_they_are_and_short(tmp_path):
    cases = ["$& and $1 {title}", "two\nlines  here", "x" * 300]
    odd, lines, long = _run(tmp_path, cases, "return m.closingQuestion([{what: 'video', title: c, next: 'carries_on'}]).message")
    assert odd.startswith("“$& and $1 {title}” is not finished.")
    assert lines.startswith("“two lines here”")
    assert len(long) < 130 and "…”" in long


def test_an_answer_that_makes_no_sense_asks_nothing(tmp_path):
    cases = [None, [], {}, {"items": None}, {"items": [None, 5, {"what": "video"}, {"what": "message", "next": "keep"},
                                                       {"what": "video", "next": "toString"}]}]
    assert _run(tmp_path, cases, "return m.closingQuestion(m.readUnfinished(c))") == [None] * len(cases)


def test_the_apps_language_is_used_and_a_broken_sentence_keeps_its_english(tmp_path):
    sent = {"keep": "Weitermachen", "video": "„{title}“ ist nicht fertig.", "clip": "ohne Titel", "close": "",
            "nonsense": "x"}
    words = _run(tmp_path, [sent, None], "return m.closingWords(c)")
    assert words[0]["keep"] == "Weitermachen" and words[0]["video"].startswith("„{title}“")
    assert words[0]["clip"] == words[1]["clip"] and words[0]["close"] == "Close anyway"
    assert "nonsense" not in words[0]


def test_the_page_sends_every_word_through_t():
    pair = re.compile(r"^\s+(\w+): (?:t\()?('.*?')\)?,?$", re.M)
    main = (MAIN / "closing.ts").read_text(encoding="utf-8")
    main = main[main.index("CLOSING_WORDS = {"):main.index("export type ClosingWords")]
    page = (LIB / "closingWords.ts").read_text(encoding="utf-8")
    assert dict(pair.findall(main)) == dict(pair.findall(page)) and len(pair.findall(main)) > 30
    assert page.count(": t('") == len(pair.findall(page))
    assert "addEventListener('app-language-changed', send)" in page
    assert "useEffect(sendClosingWords, [])" in (LIB.parent / "App.tsx").read_text(encoding="utf-8")


# ---- the way a close takes ----------------------------------------------------------

_LOADER = """
const fakes = new Set(['electron', 'node:child_process', './updater', './editor', './storageMove', './mediaPermissions',
  './engineLog', './stalePartials', './pickerFolders', './storageLocation', './campaignBrowser'])
export async function resolve(name, context, next) {
  if (fakes.has(name)) return { url: 'fake:' + name, shortCircuit: true }
  if (name.startsWith('./') && !name.endsWith('.ts')) return next(name + '.ts', context)
  return next(name, context)
}
export async function load(url, context, next) {
  if (!url.startsWith('fake:')) return next(url, context)
  const names = globalThis.names[url.slice(5)]
  const source = names.map((n) => `export const ${n} = globalThis.fakes[${JSON.stringify(url.slice(5))}].${n};`).join('')
  return { format: 'module', source, shortCircuit: true }
}
export function initialize(names) { globalThis.names = names }
"""

# Everything index.ts imports, as small as it can be. `log` is what happened.
_STAGE = """
import { register } from 'node:module'
import { EventEmitter } from 'node:events'
const s = SCENARIO
const log = []
const handlers = {}
let window = null
const tick = (ms) => new Promise((done) => setTimeout(done, ms))
class FakeWindow extends EventEmitter {
  constructor() { super(); window = this; this.shown = true; this.gone = false
    this.webContents = Object.assign(new EventEmitter(), { setWindowOpenHandler() {}, send() {}, on() {}, session: {} }) }
  static getAllWindows() { return window && !window.gone ? [window] : [] }
  static fromWebContents() { return window }
  isDestroyed() { return this.gone } isVisible() { return this.shown } isMinimized() { return false }
  show() { this.shown = true; log.push('show') } hide() { this.shown = false; log.push('hide') }
  focus() {} restore() {} setMenu() {} loadURL() {} loadFile() {} setTitle() {}
  close() { let held = false; this.emit('close', { preventDefault() { held = true } }); if (!held) { this.gone = true; this.emit('closed') } }
}
let left = false
const app = Object.assign(new EventEmitter(), {
  isPackaged: false, requestSingleInstanceLock: () => true, whenReady: async () => undefined,
  getPath: () => DIR, getAppPath: () => DIR, setAppUserModelId() {}, getFileIcon: async () => ({}), getVersion: () => '1',
  quit() {
    let held = false
    app.emit('before-quit', { preventDefault() { held = true } })
    if (!held && !left) { left = true; log.push('left') }
  } })
const boxes = []
const dialog = {
  async showMessageBox(...args) {
    const options = args.at(-1)
    boxes.push({ ...options, onWindow: args.length > 1 })
    log.push('box')
    await tick(30)
    return { response: s.answer ?? 0 }
  }, showErrorBox() {} }
const none = () => undefined
let startChildren = none
let tray = null
class Tray extends EventEmitter { constructor() { super(); tray = this } setToolTip() {} setContextMenu(m) { this.menu = m } destroy() { tray = null } }
class Notification { static isSupported() { return false } }
globalThis.fakes = {
  electron: { app, BrowserWindow: FakeWindow, Menu: { buildFromTemplate: (m) => m }, Notification, Tray, clipboard: {}, dialog,
    ipcMain: { handle: (name, fn) => { handlers[name] = fn }, on: none }, nativeImage: { createEmpty: () => ({}) },
    powerSaveBlocker: { start: () => 1, stop: none }, session: { defaultSession: {} }, shell: {} },
  'node:child_process': { execFileSync: none, spawn: () => new EventEmitter() },
  './updater': { isInstallingUpdate: () => s.updating === true, setupUpdater: none },
  './editor': { closeEditor: async () => { log.push('editor closed') }, editorExporting: async () => !!s.exporting,
    editorExportNow: async () => s.exporting ? { title: '', save: false, ...s.exporting } : null,
    editorRunning: () => s.exporting !== undefined, setupEditor: none, watchEditorWindow: none },
  './storageMove': { currentFolder: none, editorData: none, isMoving: () => s.moving === true, localAppData: () => DIR,
    setupStorageMove: (d) => { startChildren = d.startChildren }, startAtLaunch: () => startChildren(), storageProblem: () => null },
  './mediaPermissions': { setupMediaPermissions: none },
  './engineLog': { GOOD_RUN_MS: 600000, noteEngineLog: none, noteOllamaLog: none, openEngineLog: () => null,
    restartWait: () => null, shouldRestartEngine: () => false },
  './campaignBrowser': { closeCampaignBrowser: async () => { log.push('browser closed') }, setupCampaignBrowser: (d) => { if (s.busy) d.heard({ clipto: true }) } },
  './stalePartials': { dropStalePartials: none },
  './pickerFolders': { lastFolder: none, rememberFolder: none },
  './storageLocation': { modelsFolder: () => DIR, STORAGE_EXIT_CODE: 78 }
}
register('data:text/javascript,' + encodeURIComponent(LOADER), { data:
  Object.fromEntries(Object.entries(globalThis.fakes).map(([k, v]) => [k, Object.keys(v)])) })
const asked = []
globalThis.fetch = async (url, options) => {
  const path = new URL(url).pathname
  asked.push(path)
  if (path === '/automation' && s.busy) throw new Error('timeout')
  if (path === '/automation') return { ok: true, json: async () => ({ enabled: s.watching === true, watching: 1, folders_watching: s.folders ?? 0 }) }
  if (path !== '/unfinished') return { ok: false }
  if (s.engine === 'down') throw new TypeError('fetch failed')
  if (s.engine === 'error') return { ok: false, json: async () => ({}) }
  if (s.engine === 'slow') return new Promise((_ok, no) => options.signal.addEventListener('abort', () => no(options.signal.reason)))
  await tick(20)
  if (s.duringTheAsking === 'session-end') window.emit('session-end')
  return { ok: true, json: async () => ({ items: s.items ?? [] }) }
}
globalThis.__dirname = DIR
if (!s.busy) process.env.BACKEND_EXTERNAL = '1'
await import(INDEX)
await tick(50)
if (s.words) handlers['closing:words']({}, s.words)
if (s.keepInTray) handlers['tray:set']({}, true)
const started = Date.now()
for (const step of s.steps ?? ['close']) {
  if (step === 'close') window.close()
  else if (step === 'quit') app.quit()
  else if (step === 'tray quit') tray.menu.find((m) => /^Quit/.test(m.label ?? '')).click()
  else if (step === 'session-end') window.emit('session-end')
  else await tick(step)
}
const until = Date.now() + 4000
while (!left && Date.now() < until && !(boxes.length && Date.now() - started > 400 + (s.settle ?? 0)) &&
       !(tray && !window.shown && Date.now() - started > 400)) await tick(20)
console.log(JSON.stringify({ log, boxes, left, asked, ms: Date.now() - started, shown: window.shown }))
process.exit(0)
"""


def _close(tmp_path, **scenario) -> dict:
    script = (_STAGE.replace("SCENARIO", json.dumps(scenario)).replace("LOADER", json.dumps(_LOADER))
              .replace("INDEX", json.dumps((MAIN / "index.ts").as_uri())).replace("DIR", json.dumps(str(tmp_path))))
    path = tmp_path / "stage.mjs"
    path.write_text(script, encoding="utf-8")
    return json.loads(_node(str(path)).splitlines()[-1])


def test_a_running_video_asks_and_keep_going_is_the_default(tmp_path):
    got = _close(tmp_path, items=[VIDEO], answer=0)
    [box] = got["boxes"]
    assert box["message"] == "“Friday stream” is not finished. Close Clips Kitty anyway?"
    assert box["buttons"][box["defaultId"]] == "Keep going" and box["cancelId"] == box["defaultId"] == 0
    assert box["onWindow"] and not got["left"] and "editor closed" not in got["log"]


def test_close_anyway_closes(tmp_path):
    got = _close(tmp_path, items=[VIDEO], answer=1)
    assert got["log"] == ["box", "editor closed", "browser closed", "left"]


def test_nothing_running_closes_without_a_question(tmp_path):
    # Videos only waiting, the queue stopped or not: the engine lists nothing.
    got = _close(tmp_path, items=[])
    assert got["left"] and got["boxes"] == []


@pytest.mark.parametrize("engine", ["down", "error", "slow"])
def test_an_engine_that_does_not_answer_never_holds_the_window(tmp_path, engine):
    got = _close(tmp_path, engine=engine, items=[VIDEO])
    assert got["left"] and got["boxes"] == [] and got["ms"] < 3500
    if engine == "slow":
        assert got["ms"] >= 1900


def test_a_video_a_model_and_the_editors_export_share_one_box(tmp_path):
    got = _close(tmp_path, items=[VIDEO, MODEL], exporting={}, answer=1)
    [box] = got["boxes"]
    lines = box["detail"].split("\n")
    assert len(lines) == 3 and lines[2].startswith("The export in the editor is not finished.")
    assert got["left"]


def test_a_clips_save_in_the_editor_is_called_a_save(tmp_path):
    save = _close(tmp_path, items=[], exporting={"title": "Big win", "save": True})
    assert save["boxes"][0]["message"] == \
        "Saving the clip “Big win” in the editor is not finished. Close Clips Kitty anyway?"
    video = _close(tmp_path, items=[], exporting={"title": "Friday stream"})
    assert video["boxes"][0]["message"].startswith("The export of “Friday stream” in the editor is not finished.")


def test_the_editors_export_alone_still_asks_when_the_engine_is_down(tmp_path):
    got = _close(tmp_path, engine="down", exporting={}, answer=0)
    assert [b["message"] for b in got["boxes"]] == ["The export in the editor is not finished. Close Clips Kitty anyway?"]
    assert not got["left"]


def test_pressing_close_twice_shows_one_box(tmp_path):
    got = _close(tmp_path, items=[VIDEO], steps=["close", "close", "quit", 40, "close"], answer=0)
    assert len(got["boxes"]) == 1 and not got["left"]


def test_after_keep_going_the_next_close_asks_again(tmp_path):
    got = _close(tmp_path, items=[VIDEO], steps=["close", 200, "close", 200], answer=0)
    assert len(got["boxes"]) == 2 and not got["left"]


def test_an_update_shutdown_and_a_move_behave_as_before(tmp_path):
    update = _close(tmp_path, items=[VIDEO], updating=True, steps=["quit"])
    assert update["left"] and update["boxes"] == [] and "/unfinished" not in update["asked"]
    shutdown = _close(tmp_path, items=[VIDEO], steps=["session-end", "quit"])
    assert shutdown["left"] and shutdown["boxes"] == []
    late = _close(tmp_path, items=[VIDEO], duringTheAsking="session-end")
    assert late["left"] and late["boxes"] == []
    moving = _close(tmp_path, items=[VIDEO], moving=True, steps=["quit"])
    assert [b["message"] for b in moving["boxes"]] == ["Clips Kitty is moving your files."] and not moving["left"]


def test_a_window_that_only_hides_in_the_tray_asks_nothing(tmp_path):
    got = _close(tmp_path, items=[VIDEO], keepInTray=True, watching=True)
    assert got["boxes"] == [] and not got["left"] and not got["shown"] and "/unfinished" not in got["asked"]


def test_an_engine_too_busy_to_answer_still_keeps_the_app_in_the_tray(tmp_path):
    got = _close(tmp_path, busy=True, keepInTray=True)
    assert not got["left"] and not got["shown"]


def test_a_watched_folder_alone_keeps_the_app_in_the_tray(tmp_path):
    """Watching channels is switched off here; a folder has its own switch."""
    got = _close(tmp_path, keepInTray=True, watching=False, folders=1)
    assert not got["left"] and not got["shown"]
    gone = _close(tmp_path, keepInTray=True, watching=False, folders=0)
    assert gone["left"]


def test_the_trays_quit_asks_and_leaves_the_window_hidden(tmp_path):
    got = _close(tmp_path, items=[VIDEO], keepInTray=True, watching=True, answer=0,
                 steps=["close", 200, "tray quit", 200])
    [box] = got["boxes"]
    assert not box["onWindow"] and not got["shown"] and not got["left"]


def test_a_window_hidden_on_its_way_to_closing_is_shown_for_the_question(tmp_path):
    got = _close(tmp_path, items=[VIDEO], keepInTray=True, watching=False, answer=0)
    assert got["log"] == ["hide", "show", "box"] and got["shown"] and not got["left"]


def test_the_box_is_in_the_apps_language(tmp_path):
    got = _close(tmp_path, items=[VIDEO], words={"keep": "Weitermachen", "message": "{thing} Trotzdem schließen?"})
    assert got["boxes"][0]["buttons"][0] == "Weitermachen"
    assert got["boxes"][0]["message"].endswith("Trotzdem schließen?")
