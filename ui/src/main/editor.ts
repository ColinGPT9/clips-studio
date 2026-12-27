// Clips Kitty Editor inside the app window (editor suite step K2, U1).
//
// The editor is a separate program (the fork of Concat, AGPL-3.0-or-later)
// that draws as a child window of this app's window. This file is the only
// place that starts it, talks to it and stops it:
//
// - The engine says where the program is (GET /editor/launch) and where each
//   project lives (GET /editor/projects/<id>). The renderer only ever names a
//   project by its id; no path from the page reaches the command line.
// - The editor's own API (JSON-RPC lines on a loopback port chosen here) is
//   opened with a token made here and given to the editor in its environment
//   only: never on the command line, never logged, never sent to the page or
//   the engine.
// - It is started detached with no pipes, so a crash of this app leaves it
//   free to save and leave by itself (its own watcher notices the host
//   window is gone). It is never killed from here: closing is host.close,
//   which saves first.
// - One editor at a time. Another project is opened with host.open_project;
//   if that fails, the editor is closed and started again on the new one.
// - It reports finished exports in host.state (polled); each one is handed to
//   the engine by file name only, and the engine takes it in (E4).
// - Its Text & Captions > Other languages page asks for its options and for
//   language tabs in host.state.asks (polled the same way); each ask is
//   handed to the page by project id, and the page's answers go back with
//   host.languages (step "langs", ./editorLanguages.ts). Nothing of that work
//   is done here.
//
// The contract is docs/editor-suite/api/k2-editor.md ("The app").
import { app, BrowserWindow, dialog, ipcMain, screen, shell, type IpcMainInvokeEvent } from 'electron'
import { spawn, type ChildProcess } from 'node:child_process'
import { randomBytes } from 'node:crypto'
import { connect, createServer } from 'node:net'
import { dirname, join, win32 } from 'node:path'
import { GIVE_BACK_TRIES_MS, keysReturn, type AppAsk } from './editorFocus'
import { applyShortcutDefaults, EDITOR_IDENTIFIER, editorSettingsPath } from './editorKeys'
import { placeEditorPlatforms } from './editorPlatforms'
import { hasLanguagesPage, isFinal, isStatus, validAsk, validMessage, type HostAsk } from './editorLanguages'
import { hasAnimationsPage, isAnimStatus, validAnimAsk, validAnimMessage, type AnimHostAsk } from './editorAnimations'
import {
  forVoicePane,
  hasVoicePane,
  hasVoiceRetry,
  isVoiceStatus,
  validVoiceAsk,
  validVoiceMessage,
  type VoiceHostAsk
} from './editorVoice'
import { EDITOR_DATA_ENV } from './storageLocation'
import { answerOf, dropOutsideListing, hasOutside, startLiveBridge, type LiveView } from './editorLive'

const PROJECT_ID = /^[0-9a-f]{32}$/
/** How long a start may take before the editor counts as not starting. */
const START_TIMEOUT_MS = 20000
/** Closed after this long hidden, when it is neither exporting nor saving. */
const IDLE_CLOSE_MS = 10 * 60 * 1000

export interface EditorRect {
  x: number
  y: number
  width: number
  height: number
}

/** What the page is told, on every change. */
export interface EditorPublicState {
  running: boolean
  projectId: string
  visible: boolean
  focused: boolean
  dirty: boolean
  exporting: { fraction: number; stage: string } | null
  software: boolean
  /** '' | 'missing' | 'cannot_start' | 'no_project' */
  error: string
  /** '' | 'unexpected' (it ended by itself) | 'idle' (closed after a while hidden) */
  ended: string
  code: number | null
}

interface HostExport {
  seq: number
  state: 'done' | 'failed' | 'cancelled'
  project: string
  output: string
  error?: string
  /** The tab the export was made from (step KF); an older editor leaves it out. */
  timeline?: string
}

interface HostState {
  hostApi: number
  visible: boolean
  focused: boolean
  graphics?: { software?: boolean }
  /** rev: the editor's revision, which every edit and undo moves (step KL). */
  project: { path: string; name: string; dirty: boolean; rev?: number } | null
  export: { running: boolean; fraction: number; stage: string }
  exports: HostExport[]
  /** The Other languages page's asks (hostApi 3); an older editor has none. */
  asks?: unknown[]
  /** What this editor offers beyond its hostApi: "languages" (hostApi 3). */
  features?: unknown
}

interface Running {
  child: ChildProcess
  /** The editor program it was started from (its config folder is beside
   *  it when portable): where the Phone preview's data is placed. */
  exe: string
  pid: number
  port: number
  token: string
  startedAt: number
  ready: boolean
  closing: boolean
  idleClosing: boolean
  software: boolean
  /** '' while it has no project yet (started by prepare, FL2 F1). */
  projectId: string
  projectDir: string
  /** That project's name, and whether its export is a clip's Save: what the
   *  question before closing calls an export. */
  title: string
  save: boolean
  exportFolder: string
  /** The Export sheet's line the editor was last given (FL2 F4). */
  destination: string
  lastSeq: number
  /** Its host API, and whether it has the Other languages page (step "langs"). */
  hostApi: number
  languagesPage: boolean
  /** Whether it has the Library > Animations page (Animations by hand). */
  animationsPage: boolean
  /** Whether its Text to speech pane speaks with the app's voices (the voice-over tool). */
  voicePane: boolean
  /** Its Try again makes a failed voice-over again (feature "voice-retry"). */
  voiceRetry: boolean
  /** The last ask of its Other languages page handed to the page. */
  lastAskSeq: number
  /** Every project this process has had open, by its folder (normalised):
   *  an export is matched to its project by the folder the editor reports. */
  known: Map<string, { id: string; exportFolder: string }>
  timer: ReturnType<typeof setTimeout> | null
  takeIn: Promise<void>
  /** Its last host.state: what live edits (./editorLive.ts) are told. */
  lastState: HostState | null
}

interface Deps {
  window: () => BrowserWindow | null
  apiPort: number
  secret: string
  /** The bridge secret shared with the engine for live edits (step KL); '' turns them off. */
  bridgeSecret?: string
  /** Where its models, voices and sounds are when they were moved with the
   *  data folder; null for its usual folder (storageMove.ts editorData). */
  editorData?: () => string | null
}

let deps: Deps | null = null
let ed: Running | null = null
let wantVisible = false
let hiddenSince = Date.now()
let bounds: EditorRect | null = null
let lastScale = 0
let pub: EditorPublicState = {
  running: false,
  projectId: '',
  visible: false,
  focused: false,
  dirty: false,
  exporting: null,
  software: false,
  error: '',
  ended: '',
  code: null
}
/** Where the keyboard goes when the window is left and comes back (FL2 D1). */
const keys = keysReturn()
/** Presses in the app's own page (editor:blur), counted so that a give back
 *  in flight yields to one (FL2 D1). */
let pagePresses = 0

// ---- small helpers ----------------------------------------------------------

const sleep = (ms: number): Promise<void> => new Promise((resolve) => setTimeout(resolve, ms))
// An export's report asked again while the engine is busy with the same
// project or can't be reached for a moment (takeIn).
const TAKE_IN_RETRIES = 6
const TAKE_IN_RETRY_MS = 2000

/** A folder as the editor and the engine may each spell it (slashes, case, a
 *  trailing separator), as one key for comparing. */
function folderKey(path: string): string {
  return path.replace(/\//g, '\\').replace(/\\+$/, '').toLowerCase()
}

function send(channel: string, payload: unknown): void {
  const win = deps?.window()
  if (win && !win.isDestroyed()) win.webContents.send(channel, payload)
}

function setPub(patch: Partial<EditorPublicState>): void {
  const next = { ...pub, ...patch }
  if (JSON.stringify(next) === JSON.stringify(pub)) return
  pub = next
  send('editor:state', pub)
}

/** Calls run one after another: a second "show" while the first is still
 *  starting the editor waits for it instead of starting a second editor. */
let chain: Promise<unknown> = Promise.resolve()
function serial<T>(fn: () => Promise<T>): Promise<T> {
  const next = chain.then(fn, fn)
  chain = next.catch(() => undefined)
  return next
}

/** Only this app's own window may drive the editor. */
function ownFrame(event: IpcMainInvokeEvent): boolean {
  const win = deps?.window()
  if (!win || win.isDestroyed() || event.sender !== win.webContents) return false
  const url = event.senderFrame?.url ?? ''
  return (
    url.startsWith('file:') ||
    (!!process.env.ELECTRON_RENDERER_URL && url.startsWith(process.env.ELECTRON_RENDERER_URL))
  )
}

interface EngineAnswer {
  ok: boolean
  status: number
  body: Record<string, unknown> | null
}

/** A call to the engine's editor routes, with the session header. */
async function engine(method: string, route: string, body?: unknown, timeoutMs = 15000): Promise<EngineAnswer> {
  if (!deps) return { ok: false, status: 0, body: null }
  try {
    const res = await fetch(`http://127.0.0.1:${deps.apiPort}${route}`, {
      method,
      headers: { 'Content-Type': 'application/json', 'X-Clips-Kitty-Session': deps.secret },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: AbortSignal.timeout(timeoutMs)
    })
    const parsed = (await res.json().catch(() => null)) as Record<string, unknown> | null
    return { ok: res.ok, status: res.status, body: parsed }
  } catch {
    return { ok: false, status: 0, body: null }
  }
}

/** The plain sentence in an engine refusal, if it has one. */
function engineMessage(answer: EngineAnswer): string {
  const detail = answer.body?.detail as unknown
  if (typeof detail === 'string') return detail
  const message = (detail as { message?: unknown } | undefined)?.message
  return typeof message === 'string' ? message : ''
}

function freePort(): Promise<number> {
  return new Promise((resolve, reject) => {
    const server = createServer()
    server.once('error', reject)
    server.listen(0, '127.0.0.1', () => {
      const address = server.address()
      const port = typeof address === 'object' && address ? address.port : 0
      server.close(() => resolve(port))
    })
  })
}

let nextId = 1
/** One call on the editor's API: auth, then the method, on a fresh
 *  connection (as the stage-1 harness proved). */
function rpc(
  target: Running,
  method: string,
  params: Record<string, unknown> = {},
  timeoutMs = 4000
): Promise<{ result?: unknown; error?: string }> {
  return new Promise((resolve) => {
    const id = nextId++
    const sock = connect(target.port, '127.0.0.1')
    let buffer = ''
    let done = false
    const finish = (value: { result?: unknown; error?: string }): void => {
      if (done) return
      done = true
      clearTimeout(timer)
      sock.destroy()
      resolve(value)
    }
    const timer = setTimeout(() => finish({ error: 'timeout' }), timeoutMs)
    sock.on('connect', () => {
      sock.write(JSON.stringify({ jsonrpc: '2.0', id: 0, method: 'auth', params: { token: target.token } }) + '\n')
      sock.write(JSON.stringify({ jsonrpc: '2.0', id, method, params }) + '\n')
    })
    sock.on('data', (chunk) => {
      buffer += chunk.toString()
      let at: number
      while ((at = buffer.indexOf('\n')) >= 0) {
        const line = buffer.slice(0, at)
        buffer = buffer.slice(at + 1)
        if (!line.trim()) continue
        let message: { id?: unknown; result?: unknown; error?: { message?: unknown } }
        try {
          message = JSON.parse(line)
        } catch {
          continue
        }
        if (message.id === 0 && message.error) finish({ error: 'auth' })
        if (message.id === id) {
          finish(
            message.error
              ? { error: typeof message.error.message === 'string' ? message.error.message : 'error' }
              : { result: message.result }
          )
        }
      }
    })
    sock.on('error', () => finish({ error: 'connection' }))
    sock.on('close', () => finish({ error: 'closed' }))
  })
}

/** An answer to one of the editor's asks (it carries the ask's `re`), sent
 *  to `method`: once more after a moment when the call itself was lost (no
 *  answer in time, or the connection dropped), so a busy moment of a just
 *  started editor does not leave its ask unanswered and its page saying
 *  "Clips Kitty did not answer" (bb:voice-1 V10). A refusal is not sent
 *  again, and the editor takes an answer to the same ask only once. */
async function answerRpc(
  target: Running,
  method: string,
  message: Record<string, unknown>
): Promise<{ result?: unknown; error?: string }> {
  const params = { ...message, project: target.projectDir }
  const first = await rpc(target, method, params, 4000)
  if (!LOST_CALL.has(first.error ?? '') || typeof message.re !== 'number') return first
  await sleep(500)
  if (ed !== target || target.closing) return first
  return rpc(target, method, params, 4000)
}
const LOST_CALL = new Set(['timeout', 'connection', 'closed'])

/** An editor asked to close that had not left when the wait ended (it
 *  leaves by itself once it has saved). */
let lingering = 0
/** The editor program last started, for editorConfigFolders. */
let lastExe: string | null = null

function alive(pid: number): boolean {
  try {
    process.kill(pid, 0) // signal 0 only asks whether it is there; nothing is sent
    return true
  } catch {
    return false
  }
}

async function waitForExit(target: Running, ms: number): Promise<boolean> {
  const end = Date.now() + ms
  while (Date.now() < end) {
    if (target.child.exitCode !== null || !alive(target.pid)) return true
    await sleep(100)
  }
  return false
}

function physicalBounds(): EditorRect {
  if (bounds) return bounds
  const win = deps?.window()
  const size = win && !win.isDestroyed() ? win.getContentSize() : [800, 600]
  const scale = win && !win.isDestroyed() ? screen.getDisplayMatching(win.getBounds()).scaleFactor : 1
  return { x: 0, y: 0, width: Math.max(1, Math.round(size[0] * scale)), height: Math.max(1, Math.round(size[1] * scale)) }
}

// ---- start, switch, close ---------------------------------------------------

interface ProjectPlaces {
  dir: string
  exportDir: string
  exportName: string
  /** A clip whose export saves the edits into the clip in Clips: the
   *  editor's sheet and top bar say Save (host.open_project save). A whole
   *  video, an own file or a deleted clip goes to the export folder and
   *  keeps Export. */
  save: boolean
  title: string
}

/** Whether an editor can say Save for a clip (host.state.features "save").
 *  An older one has no --export-save and refuses the unknown flag, so the
 *  start never passes it: Save is given with host.open_project instead,
 *  which an older editor reads without it. */
export function hasSave(features: unknown): boolean {
  return Array.isArray(features) && features.includes('save')
}

/** The line each project's Export sheet shows under the name (the page's
 *  words, already translated): kept per project, passed at start
 *  (--export-note) and with host.open_project (destination). */
const destinations = new Map<string, string>()

function destinationOf(projectId: string): string {
  return destinations.get(projectId) ?? ''
}

async function projectPlaces(projectId: string): Promise<ProjectPlaces | null> {
  const answer = await engine('GET', `/editor/projects/${projectId}`)
  const body = answer.body
  if (!answer.ok || !body || body.state !== 'ready') return null
  const dir = body.project_dir
  const exportDir = body.export_dir
  const exportName = body.export_name
  if (typeof dir !== 'string' || typeof exportDir !== 'string' || !dir || !exportDir) return null
  return {
    dir,
    exportDir,
    exportName: typeof exportName === 'string' ? exportName : '',
    save: body.kind === 'clip' && body.clip_gone !== true,
    title: typeof body.name === 'string' ? body.name : ''
  }
}

/** Clips Kitty's Ctrl chords laid into the editor's own settings before it
 *  starts (FL2 C1, ui/src/main/editorKeys.ts). Only ever called with no
 *  editor running; a failure never stops the start. */
function shortcutDefaults(exe: string): void {
  try {
    const settings = editorSettingsPath(exe, process.env)
    if (!settings) return
    const outcome = applyShortcutDefaults(settings, join(app.getPath('userData'), 'editor-shortcuts.json'))
    if (outcome === 'unreadable' || outcome === 'failed') {
      console.warn(`the editor's shortcut settings were not written (${outcome}); tried again at its next start`)
    }
  } catch (e) {
    console.warn(`the editor's shortcut settings were not written: ${(e as Error).message}`)
  }
}

/** Start the editor on a project, or with none (`projectId` '': prepared
 *  while a project is made, FL2 F1; hidden, and shown only once show()
 *  has opened a project in it). A prepared start that fails says nothing:
 *  the show() after it starts the editor again and says why if it fails. */
async function start(projectId: string, exportFolder: string): Promise<{ ok: boolean; error?: string }> {
  const prepared = projectId === ''
  const say = (patch: Partial<EditorPublicState>): void => {
    if (!prepared) setPub(patch)
  }
  const launch = await engine('GET', '/editor/launch')
  const exe = launch.body?.exe
  if (!launch.ok || typeof exe !== 'string' || !exe) {
    say({ running: false, projectId, error: 'missing', ended: '', code: null })
    return { ok: false, error: 'missing' }
  }
  const places = prepared ? null : await projectPlaces(projectId)
  if (!prepared && !places) {
    setPub({ running: false, projectId, error: 'no_project', ended: '', code: null })
    return { ok: false, error: 'no_project' }
  }
  const win = deps?.window()
  if (!win || win.isDestroyed()) return { ok: false, error: 'cannot_start' }
  // No editor runs here (one at a time, and this is only reached with none),
  // nor one that was asked to close and had not left yet: its settings file
  // is not being written by it. Otherwise the table waits for the next start.
  lastExe = exe
  if (ed === null && !(lingering && alive(lingering))) shortcutDefaults(exe)
  // The Phone preview's apps and safe zones, as data the editor reads
  // (editorPlatforms.ts), at the same moment; written only when they changed.
  if (ed === null && !(lingering && alive(lingering))) placeEditorPlatforms(exe, process.env)

  const token = randomBytes(32).toString('hex')
  const port = await freePort()
  const hwnd = win.getNativeWindowHandle().readBigUInt64LE(0).toString()
  const r = physicalBounds()
  // CLIPS_KITTY_HOST: the editor takes the app's own changes (kittyPatch) only
  // from a process Clips Kitty started (the fork's PATCHES.md section 16).
  const env: NodeJS.ProcessEnv = { ...process.env, CONCAT_EMBED_TOKEN: token, CLIPS_KITTY_HOST: '1' }
  delete env[EDITOR_DATA_ENV]
  const editorData = deps?.editorData?.()
  if (editorData) env[EDITOR_DATA_ENV] = editorData
  delete env.ELECTRON_RUN_AS_NODE
  delete env.CLIPS_KITTY_SESSION_SECRET // the engine's, not the editor's
  delete env.CLIPS_KITTY_BRIDGE_SECRET // the engine's and this process's only (ED26)
  let child: ChildProcess
  try {
    child = spawn(
      exe,
      [
        '--embed', hwnd,
        '--bounds', `${r.x},${r.y},${r.width},${r.height}`,
        '--api', `127.0.0.1:${port}`,
        ...(places
          ? [
              '--project', places.dir,
              '--export-dir', places.exportDir,
              '--export-name', places.exportName,
              ...(destinationOf(projectId) ? ['--export-note', destinationOf(projectId)] : [])
            ]
          : []),
        '--hidden'
      ],
      { detached: true, stdio: 'ignore', windowsHide: true, cwd: app.getPath('videos'), env }
    )
  } catch {
    say({ running: false, projectId, error: 'cannot_start', ended: '', code: null })
    return { ok: false, error: 'cannot_start' }
  }
  child.unref()
  const target: Running = {
    child,
    exe,
    pid: child.pid ?? 0,
    port,
    token,
    startedAt: Date.now(),
    ready: false,
    closing: false,
    idleClosing: false,
    software: false,
    projectId,
    projectDir: places?.dir ?? '',
    title: places?.title ?? '',
    save: places?.save ?? false,
    exportFolder,
    destination: places ? destinationOf(projectId) : '',
    lastSeq: 0,
    hostApi: 0,
    languagesPage: false,
    animationsPage: false,
    voicePane: false,
    voiceRetry: false,
    lastAskSeq: 0,
    known: new Map(places ? [[folderKey(places.dir), { id: projectId, exportFolder }]] : []),
    timer: null,
    takeIn: Promise.resolve(),
    lastState: null
  }
  ed = target
  child.on('error', () => onExit(target, null))
  child.on('exit', (code) => onExit(target, code))
  setPub({ running: true, projectId, error: '', ended: '', code: null, software: false, dirty: false, exporting: null })

  let state: HostState | null = null
  const deadline = Date.now() + START_TIMEOUT_MS
  while (Date.now() < deadline && ed === target && target.child.exitCode === null) {
    const answer = await rpc(target, 'host.state', {}, 1500)
    if (answer.result) {
      state = answer.result as HostState
      break
    }
    await sleep(100)
  }
  if (ed !== target) return { ok: false, error: pub.error || 'cannot_start' }
  if (!state || !(state.hostApi >= 2)) {
    // Not this app's editor, or it never answered: asked to leave if it
    // answers, otherwise left to end by itself (it is hidden; never killed).
    target.closing = true
    if (state) void rpc(target, 'host.close')
    ed = null
    // It may still be running: until it has gone, the next start leaves its
    // settings file alone (shortcutDefaults), as after a close that timed out.
    if (alive(target.pid)) lingering = target.pid
    if (prepared) setPub({ running: false })
    else setPub({ running: false, error: 'cannot_start', ended: '', code: null })
    return { ok: false, error: 'cannot_start' }
  }
  target.ready = true
  target.lastSeq = Math.max(0, ...(state.exports ?? []).map((e) => e.seq))
  target.hostApi = state.hostApi
  target.languagesPage = hasLanguagesPage(state.hostApi, state.features)
  target.animationsPage = hasAnimationsPage(state.hostApi, state.features)
  target.voicePane = hasVoicePane(state.hostApi, state.features)
  target.voiceRetry = hasVoiceRetry(state.features)
  target.software = state.graphics?.software === true
  // A clip's sheet says Save (the start cannot pass --export-save: an older
  // editor refuses it). Told before it is shown, so Export never shows first.
  if (places?.save && hasSave(state.features)) await retell(target, projectId)
  if (target.software) {
    // It cannot draw on the graphics card here: it stays hidden and the page
    // says so (7.6).
    setPub({ software: true })
  } else {
    await rpc(target, 'host.set_bounds', { ...physicalBounds() })
    // A prepared editor has no project yet: it stays hidden (the person
    // never sees an empty editor) until switchTo has opened one.
    if (wantVisible && !prepared) await rpc(target, 'host.set_visible', { visible: true })
  }
  applyState(target, state)
  schedulePoll(target)
  // Its Other languages page is told whether it is offered for this project,
  // and how a make for it stands (step "langs").
  if (!prepared) await replayLanguages(target, projectId)
  if (!prepared) await replayAnimations(target, projectId)
  if (!prepared) await replayVoice(target, projectId)
  return { ok: true }
}

function onExit(target: Running, code: number | null): void {
  if (target.timer) clearTimeout(target.timer)
  target.timer = null
  // Gone: its number may be another program's one day.
  if (lingering === target.pid) lingering = 0
  if (ed !== target) return
  ed = null
  if (target.closing) {
    setPub({
      running: false,
      visible: false,
      focused: false,
      dirty: false,
      exporting: null,
      software: false,
      ended: target.idleClosing ? 'idle' : '',
      code: null
    })
    return
  }
  if (target.projectId === '') {
    // A prepared editor (no project yet) that ended: nothing to say; the
    // show() for the project starts it again.
    setPub({ running: false, visible: false, focused: false, exporting: null })
    return
  }
  // It ended by itself. Its work is saved as it goes (1.5 s after each change).
  const early = Date.now() - target.startedAt < START_TIMEOUT_MS
  setPub({
    running: false,
    visible: false,
    focused: false,
    exporting: null,
    error: early ? 'cannot_start' : '',
    ended: early ? '' : 'unexpected',
    code
  })
}

async function switchTo(target: Running, projectId: string, exportFolder: string): Promise<{ ok: boolean; error?: string }> {
  const live = await rpc(target, 'host.state', {}, 3000)
  if ((live.result as HostState | undefined)?.export?.running) return { ok: false, error: 'exporting' }
  const places = await projectPlaces(projectId)
  if (!places) return { ok: false, error: 'no_project' }
  // The editor reads the Phone preview's data again at every project open:
  // kept current (unchanged bytes are not written again).
  placeEditorPlatforms(target.exe, process.env)
  const answer = await rpc(
    target,
    'host.open_project',
    {
      path: places.dir,
      exportDir: places.exportDir,
      exportName: places.exportName,
      destination: destinationOf(projectId),
      save: places.save
    },
    30000
  )
  if (answer.error?.startsWith('busy:')) return { ok: false, error: 'exporting' }
  if (answer.error) {
    // The editor could not switch by itself: closed (it saves first) and
    // started again on the new project.
    await closeNow(target)
    return start(projectId, exportFolder)
  }
  const wasPrepared = target.projectId === ''
  target.projectId = projectId
  target.projectDir = places.dir
  target.title = places.title
  target.save = places.save
  target.exportFolder = exportFolder
  target.destination = destinationOf(projectId)
  target.known.set(folderKey(places.dir), { id: projectId, exportFolder })
  setPub({ projectId, dirty: false })
  if (wasPrepared && !target.software) {
    // Started while the project was made: shown now that it has the project.
    await rpc(target, 'host.set_bounds', { ...physicalBounds() })
    if (wantVisible) await rpc(target, 'host.set_visible', { visible: true })
  }
  await replayLanguages(target, projectId)
  await replayAnimations(target, projectId)
  await replayVoice(target, projectId)
  return { ok: true }
}

/** Tell the editor the Export sheet's new line for the project it has open
 *  (FL2 F4): host.open_project on the folder it already has open opens
 *  nothing again (the editor answers at once for its own folder) and only
 *  points the sheet at the new place and line. Refused while it exports;
 *  then it is told at the next show. */
async function retell(target: Running, projectId: string): Promise<void> {
  const places = await projectPlaces(projectId)
  if (!places || ed !== target || target.projectId !== projectId) return
  const destination = destinationOf(projectId)
  const answer = await rpc(
    target,
    'host.open_project',
    { path: target.projectDir, exportDir: places.exportDir, exportName: places.exportName, destination, save: places.save },
    10000
  )
  if (!answer.error) target.destination = destination
}

async function closeNow(target: Running, waitMs = 10000, idle = false): Promise<void> {
  target.closing = true
  target.idleClosing = idle
  if (target.timer) clearTimeout(target.timer)
  target.timer = null
  // Exports that ended since the last poll are asked for once more, then
  // every export reported is taken in first, so nothing is left behind.
  if (target.ready) {
    const last = await rpc(target, 'host.state', {}, 3000)
    if (last.result) {
      queueEnded(target, last.result as HostState)
      // An ask made just before the close (remember) is not lost.
      queueAsks(target, last.result as HostState)
    }
  }
  await Promise.race([target.takeIn, sleep(waitMs)])
  // Outside AI apps (step K6) lose the editor first: its listing goes.
  if (target.ready && hasOutside(target.lastState?.features)) await rpc(target, 'host.set_outside', { on: false }, 3000)
  if (target.ready) await rpc(target, 'host.close', {}, 3000)
  const gone = await waitForExit(target, waitMs)
  // A listing left by an editor that ended without removing it.
  if (gone) dropOutsideListing(process.env.APPDATA ?? '', target.pid)
  if (ed === target) {
    ed = null
    setPub({
      running: false,
      visible: false,
      focused: false,
      dirty: false,
      exporting: null,
      software: false,
      ended: idle ? 'idle' : '',
      code: null
    })
  }
  if (!gone) {
    lingering = target.pid
    console.warn('Clips Kitty Editor did not leave in time; it leaves by itself once it has saved')
  }
}

// ---- while it runs ----------------------------------------------------------

function schedulePoll(target: Running): void {
  if (ed !== target || target.closing) return
  const fast = wantVisible || pub.exporting !== null
  target.timer = setTimeout(() => void poll(target), fast ? 500 : 2000)
}

async function poll(target: Running): Promise<void> {
  if (ed !== target || target.closing || !target.ready) return
  const answer = await rpc(target, 'host.state', {}, 3000)
  if (ed !== target || target.closing) return
  if (answer.result) applyState(target, answer.result as HostState)
  // Counted from its own start too: an editor started (or prepared, with no
  // project, which is never shown) while the page was long hidden is not
  // closed at its first look.
  if (
    (!wantVisible || target.projectId === '') &&
    Date.now() - Math.max(hiddenSince, target.startedAt) > IDLE_CLOSE_MS &&
    pub.exporting === null &&
    !pub.dirty
  ) {
    // Hidden for a long while with nothing to save: its memory goes back to
    // the PC (and to clipping runs). Showing the page starts it again.
    void serial(() => closeNow(target, 10000, true))
    return
  }
  schedulePoll(target)
}

function applyState(target: Running, state: HostState): void {
  target.lastState = state
  const software = state.graphics?.software === true
  if (software && !target.software) {
    target.software = true
    void rpc(target, 'host.set_visible', { visible: false })
  }
  // The editor's fraction starts again at 0 for an export's last step; the
  // page shows the furthest it got, so it never reads "Exporting 0%" at the end.
  const fraction = Number(state.export?.fraction) || 0
  setPub({
    visible: state.visible === true,
    // Not told while the window is in the background or just came back
    // (editorFocus.ts): only the person handing the keys back is.
    focused: keys.shown(state.focused === true, pub.focused, Date.now()),
    dirty: state.project?.dirty === true,
    exporting: state.export?.running
      ? { fraction: Math.max(fraction, pub.exporting?.fraction ?? 0), stage: String(state.export.stage || '') }
      : null,
    software: target.software
  })
  queueEnded(target, state)
  queueAsks(target, state)
}

/** Each export the editor reports as ended, newer than the last one seen,
 *  queued to be taken in (once each, in order). */
function queueEnded(target: Running, state: HostState): void {
  const ended = (state.exports ?? []).filter((e) => e.seq > target.lastSeq).sort((a, b) => a.seq - b.seq)
  for (const entry of ended) {
    target.lastSeq = entry.seq
    target.takeIn = target.takeIn.then(() => takeIn(target, entry))
  }
}

/** A finished export, handed to the engine by its file name only. */
async function takeIn(target: Running, entry: HostExport): Promise<void> {
  const project = target.known.get(folderKey(String(entry.project || '')))
  if (!project) {
    console.warn(`an export of a project this window did not open was ignored (#${entry.seq})`)
    return
  }
  if (entry.state !== 'done') {
    send('editor:export', { project_id: project.id, result: entry.state, error: entry.error ?? '' })
    return
  }
  const file = win32.basename(String(entry.output || ''))
  const body = { file, export_folder: project.exportFolder || null, timeline: entry.timeline || null }
  // The engine waits while a reopen's recover takes this project's exports
  // in, and answers a file it took as it recorded it ("again"): so a 409
  // (still busy after that wait) or an engine that can't be reached for a
  // moment is asked again, never reported as a failed export (K-D17). The
  // engine takes each file in once, whatever the number of asks.
  let answer = await engine(
    'POST',
    `/editor/projects/${project.id}/exports`,
    body,
    10 * 60 * 1000
  )
  for (let attempt = 1; attempt <= TAKE_IN_RETRIES && (answer.status === 0 || answer.status === 409); attempt++) {
    await sleep(TAKE_IN_RETRY_MS)
    answer = await engine(
      'POST',
      `/editor/projects/${project.id}/exports`,
      body,
      10 * 60 * 1000
    )
  }
  if (answer.ok && answer.body) {
    send('editor:export', { ...answer.body, project_id: project.id })
  } else {
    send('editor:export', { project_id: project.id, result: 'failed', error: engineMessage(answer) })
  }
}

// ---- Other languages (step "langs") ----------------------------------------

/** Per project: the last offer and the last status of a make, told again to
 *  an editor started or switched to that project. A final status (done, or a
 *  failure that ends the make) goes once it has been told. */
const langs = new Map<string, { offer?: Record<string, unknown>; status?: Record<string, unknown> }>()
let saidNoLanguagesPage = false

/** Each ask of the Other languages page newer than the last one seen, handed
 *  to the page once each, in order, with its project's id (matched by the
 *  folder the editor reports, as an export is). */
function queueAsks(target: Running, state: HostState): void {
  const raw = Array.isArray(state.asks) ? state.asks : []
  // The Animations page's asks share the list ("animations." kinds).
  const anims = raw.map(validAnimAsk).filter((a): a is AnimHostAsk => a !== null && a.seq > target.lastAskSeq)
  // So do the Text to speech pane's ("voice." kinds, the voice-over tool).
  const voices = raw.map(validVoiceAsk).filter((a): a is VoiceHostAsk => a !== null && a.seq > target.lastAskSeq)
  const asks = raw
    .map(validAsk)
    .filter((a): a is HostAsk => a !== null && a.seq > target.lastAskSeq)
    .sort((a, b) => a.seq - b.seq)
  for (const ask of asks) {
    target.lastAskSeq = ask.seq
    const project = target.known.get(folderKey(ask.project))
    if (!project) {
      console.warn(`an ask of a project this window did not open was ignored (#${ask.seq})`)
      continue
    }
    send('editor:languages-ask', { project_id: project.id, seq: ask.seq, kind: ask.kind, params: ask.params })
  }
  queueAnimationAsks(target, anims)
  queueVoiceAsks(target, voices)
}

/** The Text to speech pane's asks, handed to the page once each, in order,
 *  by project id (the voice-over tool). */
function queueVoiceAsks(target: Running, asks: VoiceHostAsk[]): void {
  for (const ask of asks.sort((a, b) => a.seq - b.seq)) {
    target.lastAskSeq = Math.max(target.lastAskSeq, ask.seq)
    const project = target.known.get(folderKey(ask.project))
    if (!project) {
      console.warn(`an ask of a project this window did not open was ignored (#${ask.seq})`)
      continue
    }
    send('editor:voice-ask', { project_id: project.id, seq: ask.seq, kind: ask.kind, params: ask.params })
  }
}

// ---- The Text to speech pane with the app's voices (the voice-over tool) ---

/** Per project: the last offer and the last status of a make, told again to
 *  an editor started or switched to that project (as for Animations). */
const voiceKept = new Map<string, { offer?: Record<string, unknown>; status?: Record<string, unknown> }>()
let saidNoVoicePane = false

/** One message to the editor's Text to speech pane, when the editor has that
 *  project open and speaks with the app's voices. True when it took it. */
async function tellVoice(
  target: Running | null,
  projectId: string,
  message: Record<string, unknown>
): Promise<boolean> {
  if (!target || !target.ready || target.closing || target.projectId !== projectId || !target.projectDir) return false
  if (!target.voicePane) {
    if (!saidNoVoicePane) {
      saidNoVoicePane = true
      console.warn("this editor's Text to speech pane has no Clips Kitty voices")
    }
    return false
  }
  const answer = await answerRpc(target, 'host.voice', forVoicePane(message, target.voiceRetry))
  return !answer.error
}

async function replayVoice(target: Running, projectId: string): Promise<void> {
  const kept = voiceKept.get(projectId)
  if (!kept) return
  if (kept.offer) await tellVoice(target, projectId, kept.offer)
  const status = kept.status
  if (status && (await tellVoice(target, projectId, status)) && isFinal(status) && kept.status === status) {
    delete kept.status
  }
}

/** The Animations page's asks, handed to the page once each, in order, by
 *  project id (Animations by hand). */
function queueAnimationAsks(target: Running, asks: AnimHostAsk[]): void {
  for (const ask of asks.sort((a, b) => a.seq - b.seq)) {
    target.lastAskSeq = Math.max(target.lastAskSeq, ask.seq)
    const project = target.known.get(folderKey(ask.project))
    if (!project) {
      console.warn(`an ask of a project this window did not open was ignored (#${ask.seq})`)
      continue
    }
    send('editor:animations-ask', { project_id: project.id, seq: ask.seq, kind: ask.kind, params: ask.params })
  }
}

// ---- Library > Animations (Animations by hand) ----------------------------

/** Per project: the last offer and the last status of a make, told again to
 *  an editor started or switched to that project (as for Other languages). */
const anims = new Map<string, { offer?: Record<string, unknown>; status?: Record<string, unknown> }>()
let saidNoAnimationsPage = false

/** One message to the editor's Animations page, when the editor has that
 *  project open and has the page. True when the editor took it. */
async function tellAnimations(
  target: Running | null,
  projectId: string,
  message: Record<string, unknown>
): Promise<boolean> {
  if (!target || !target.ready || target.closing || target.projectId !== projectId || !target.projectDir) return false
  if (!target.animationsPage) {
    if (!saidNoAnimationsPage) {
      saidNoAnimationsPage = true
      console.warn('this editor has no Animations page')
    }
    return false
  }
  const answer = await rpc(target, 'host.animations', { ...message, project: target.projectDir }, 4000)
  return !answer.error
}

async function replayAnimations(target: Running, projectId: string): Promise<void> {
  const kept = anims.get(projectId)
  if (!kept) return
  if (kept.offer) await tellAnimations(target, projectId, kept.offer)
  const status = kept.status
  if (status && (await tellAnimations(target, projectId, status)) && isFinal(status) && kept.status === status) {
    delete kept.status
  }
}

/** One message to the editor's Other languages page, when the editor has
 *  that project open and has the page. The project's folder is set here,
 *  never taken from the page. True when the editor took it. */
async function tellLanguages(
  target: Running | null,
  projectId: string,
  message: Record<string, unknown>
): Promise<boolean> {
  if (!target || !target.ready || target.closing || target.projectId !== projectId || !target.projectDir) return false
  if (!target.languagesPage) {
    if (!saidNoLanguagesPage) {
      saidNoLanguagesPage = true
      console.warn('this editor has no Other languages page')
    }
    return false
  }
  const answer = await answerRpc(target, 'host.languages', message)
  return !answer.error
}

/** The project's offer, then how its make stands, told to an editor that
 *  has just opened it. */
async function replayLanguages(target: Running, projectId: string): Promise<void> {
  const kept = langs.get(projectId)
  if (!kept) return
  if (kept.offer) await tellLanguages(target, projectId, kept.offer)
  const status = kept.status
  if (status && (await tellLanguages(target, projectId, status)) && isFinal(status) && kept.status === status) {
    delete kept.status
  }
}

// ---- what the rest of the main process uses ---------------------------------

/** The folders Clips Kitty Editor may keep its own settings and recent
 *  projects in: %APPDATA%\com.clipskitty.editor, and the portable folder
 *  beside the program last started when it has one (editorKeys.ts). */
export function editorConfigFolders(): string[] {
  const out: string[] = []
  if (process.env.APPDATA) out.push(join(process.env.APPDATA, EDITOR_IDENTIFIER))
  const settings = lastExe ? editorSettingsPath(lastExe, process.env) : null
  if (settings && !out.includes(dirname(settings))) out.push(dirname(settings))
  return out
}

export function editorRunning(): boolean {
  return ed !== null
}

/** Asked fresh, not from the last poll: is this editor exporting right now? */
async function exportingOn(target: Running): Promise<boolean> {
  if (!target.ready) return false
  const answer = await rpc(target, 'host.state', {}, 2000)
  return (answer.result as HostState | undefined)?.export?.running === true
}

/** Asked fresh, not from the last poll: is the editor exporting right now? */
export async function editorExporting(): Promise<boolean> {
  const target = ed
  return target ? exportingOn(target) : false
}

/** The same, with what is being exported (it can't switch projects while it
 *  exports); null when nothing is. */
export async function editorExportNow(): Promise<{ title: string; save: boolean } | null> {
  const target = ed
  return target && (await exportingOn(target)) ? { title: target.title, save: target.save } : null
}

/** Ask the editor to save and leave (host.close), and wait for it at most
 *  `waitMs`, and `longerMs` more while one is still saving (also one asked
 *  to leave before). Never kills it: one whose host window is gone saves and
 *  leaves by itself. True when no editor is left. */
export function closeEditor(waitMs = 10000, longerMs = 0): Promise<boolean> {
  // Which editor is read inside the chain, not before it: a start sent just
  // before (a show or a prepare in its first moments, before it has set
  // `ed`) has finished by then, so "Projects" during an open closes the
  // editor that open started instead of nothing (FL3).
  return serial(async () => {
    const target = ed
    if (target) await closeNow(target, waitMs)
    const until = Date.now() + longerMs
    const still = (): boolean => lingering !== 0 && alive(lingering)
    while (still() && Date.now() < until) await sleep(100)
    return !still()
  })
}

// ---- set up -----------------------------------------------------------------

function validRect(value: unknown): EditorRect | null {
  const r = value as Partial<EditorRect> | null
  if (!r || typeof r !== 'object') return null
  const nums = [r.x, r.y, r.width, r.height]
  if (!nums.every((n) => typeof n === 'number' && Number.isFinite(n) && Math.abs(n) < 100000)) return null
  return {
    x: Math.floor(r.x as number),
    y: Math.floor(r.y as number),
    width: Math.max(1, Math.round(r.width as number)),
    height: Math.max(1, Math.round(r.height as number))
  }
}

let placing: Promise<void> | null = null

/** Moves the editor to `bounds`. One call in flight at a time, the latest
 *  bounds winning: a call while one is in flight only leaves its bounds, and
 *  when the editor answers they are sent once more if they changed. Each
 *  send is its own connection, so two at once could land out of order and
 *  leave the editor at an older size (dragging AI Chat's panel edge
 *  sends about 30 a second). */
function place(): Promise<void> {
  if (placing) return placing
  const run = async (): Promise<void> => {
    for (;;) {
      const target = ed
      const sent = bounds
      if (!target?.ready || target.software || !sent) return
      await rpc(target, 'host.set_bounds', { ...sent })
      if (bounds === sent) return
    }
  }
  // Assigned first, cleared after: a run that returns before its first
  // await (the editor not ready yet) would otherwise clear `placing` before
  // the promise was stored in it, and every later call would send nothing.
  const current: Promise<void> = run().finally(() => {
    if (placing === current) placing = null
  })
  placing = current
  return current
}

function scaleOf(win: BrowserWindow): number {
  return screen.getDisplayMatching(win.getBounds()).scaleFactor
}

/** A child window gets no message when the screen's scale changes, so the
 *  editor is started again on the same project (about 2 s, a rare event). */
async function checkScale(): Promise<void> {
  const win = deps?.window()
  if (!win || win.isDestroyed()) return
  const scale = scaleOf(win)
  if (lastScale === 0 || scale === lastScale) {
    lastScale = scale
    return
  }
  lastScale = scale
  send('editor:measure', null)
  const target = ed
  if (!target || !target.ready) return
  await restartForScale(target)
}

let scaleRestart: Running | null = null
/** Start the editor again for a new screen scale, but never while it
 *  exports: closing it would stop the export, which only the person may do.
 *  Until the export has ended it keeps its old scale and is only re-placed
 *  (editor:measure above). One wait per editor; a second scale change while
 *  it waits is covered by the same restart. */
async function restartForScale(target: Running): Promise<void> {
  if (scaleRestart === target) return
  scaleRestart = target
  try {
    const { projectId } = target
    for (;;) {
      while (ed === target && !target.closing && (await exportingOn(target))) await sleep(1000)
      if (ed !== target || target.closing) return
      // Asked again inside the queue, just before the close: an export may
      // have started while this waited for its turn.
      const done = await serial(async () => {
        if (ed !== target || target.closing) return true
        if (await exportingOn(target)) return false
        const exportFolder = target.exportFolder
        await closeNow(target)
        await start(projectId, exportFolder)
        return true
      })
      if (done) return
    }
  } finally {
    if (scaleRestart === target) scaleRestart = null
  }
}

/** Hook the window's events; call once per window. */
export function watchEditorWindow(win: BrowserWindow): void {
  lastScale = scaleOf(win)
  const measure = (): void => {
    send('editor:measure', null)
    void place()
  }
  for (const name of ['resize', 'maximize', 'unmaximize', 'restore', 'enter-full-screen', 'leave-full-screen'] as const) {
    win.on(name as 'resize', measure)
  }
  win.on('moved', () => void checkScale())
  // The window left and activated again (Alt+Tab, the taskbar, its title
  // bar): the keys go back to the editor when it had them (FL2 D1). Only
  // this window's own activation; a dialog of the app or another program
  // keeps whatever it has.
  if (!win.isFocused()) keys.left(false)
  win.on('blur', () => keys.left(pub.focused && wantVisible))
  win.on('focus', () => {
    if (keys.back(Date.now())) void giveKeysBack(win)
  })
}

/** The keys to the editor again after the window came back, through the
 *  same call a click in the editor amounts to (host.focus). Tried a few
 *  times: the window's own page takes the focus a moment after it is
 *  activated. Stops as soon as the editor has them, the page asked for
 *  them (a click), or the window left again. */
async function giveKeysBack(win: BrowserWindow): Promise<void> {
  const from = Date.now()
  for (const at of GIVE_BACK_TRIES_MS) {
    const wait = from + at - Date.now()
    if (wait > 0) await sleep(wait)
    const target = ed
    if (
      !keys.givingBack(Date.now()) ||
      !target?.ready ||
      target.closing ||
      target.software ||
      target.projectId === '' ||
      !wantVisible ||
      win.isDestroyed() ||
      !win.isFocused()
    ) {
      return
    }
    const live = await rpc(target, 'host.state', {}, 1000)
    if ((live.result as HostState | undefined)?.focused === true) {
      setPub({ focused: keys.shown(true, pub.focused, Date.now()) })
      return
    }
    if (!keys.givingBack(Date.now()) || !win.isFocused()) return
    const presses = pagePresses
    await rpc(target, 'host.focus')
    if (pagePresses !== presses) {
      // A press in the page arrived while the keys were on their way to the
      // editor: the press wins, as a click in the app always does.
      await rpc(target, 'host.blur')
      if (!win.isDestroyed()) win.webContents.focus()
      setPub({ focused: false })
      return
    }
  }
}

/** What the editor shows, for live edits (./editorLive.ts): null while none
 *  runs, starts or closes. */
function liveView(): LiveView | null {
  const target = ed
  if (!target || !target.ready || target.closing || !target.projectId) return null
  const state = target.lastState
  const rev = state?.project?.rev
  return {
    projectId: target.projectId,
    projectDir: target.projectDir,
    live: Array.isArray(state?.features) && (state.features as unknown[]).includes('live'),
    ready: true,
    rev: typeof rev === 'number' ? rev : null,
    exporting: state?.export?.running === true,
    pid: target.pid,
    outside: hasOutside(state?.features)
  }
}

export function setupEditor(options: Deps): void {
  deps = options
  startLiveBridge({
    apiPort: options.apiPort,
    secret: options.bridgeSecret ?? '',
    view: liveView,
    call: (method, params, timeoutMs) => {
      const target = ed
      return target && target.ready && !target.closing
        ? rpc(target, method, params, timeoutMs)
        : Promise.resolve({ error: 'not_shown: the editor closed' })
    }
  })
  screen.on('display-metrics-changed', (_event, _display, changed) => {
    if (changed.includes('scaleFactor')) void checkScale()
  })

  ipcMain.handle('editor:show', (event, projectId: unknown, opts: unknown) => {
    if (!ownFrame(event)) return { ok: false, error: 'refused' }
    if (typeof projectId !== 'string' || !PROJECT_ID.test(projectId)) return { ok: false, error: 'refused' }
    const folder = (opts as { exportFolder?: unknown } | null)?.exportFolder
    // With no folder in Settings, the one the app's own Export buttons use
    // (lib/exportFolder.ts): Windows' Downloads folder (K-D22).
    const exportFolder =
      typeof folder === 'string' && folder.length < 1024 && win32.isAbsolute(folder) ? folder : app.getPath('downloads')
    const note = (opts as { destination?: unknown } | null)?.destination
    // One line of the page's own words: control characters out, kept short.
    const destination = typeof note === 'string' ? note.replace(/[\u0000-\u001f\u007f]/g, ' ').trim().slice(0, 400) : ''
    destinations.set(projectId, destination)
    return serial(async () => {
      const target = ed
      if (target && target.projectId === projectId) {
        target.exportFolder = exportFolder
        target.known.set(folderKey(target.projectDir), { id: projectId, exportFolder })
        if (target.ready && destination !== target.destination) await retell(target, projectId)
        if (target.ready && !target.software) {
          await rpc(target, 'host.set_bounds', { ...physicalBounds() })
          await rpc(target, 'host.set_visible', { visible: wantVisible })
        }
        return { ok: true }
      }
      if (target) return switchTo(target, projectId, exportFolder)
      return start(projectId, exportFolder)
    })
  })

  ipcMain.handle('editor:setBounds', (event, rect: unknown) => {
    if (!ownFrame(event)) return { ok: false }
    const r = validRect(rect)
    if (!r) return { ok: false }
    bounds = r
    void place()
    return { ok: true }
  })

  ipcMain.handle('editor:setVisible', async (event, visible: unknown) => {
    if (!ownFrame(event)) return { ok: false }
    const show = visible === true
    if (show !== wantVisible) hiddenSince = Date.now()
    wantVisible = show
    if (!show) keys.reset() // hidden: nothing to give back when the window returns
    const target = ed
    // A prepared editor has no project yet and is never shown (FL2 F1).
    if (target?.ready && !target.software && target.projectId !== '') {
      if (show) await rpc(target, 'host.set_bounds', { ...physicalBounds() })
      await rpc(target, 'host.set_visible', { visible: show })
    }
    return { ok: true }
  })

  // Start the editor while a project is made (FL2 F1), so that it is ready
  // when the project is: hidden, with no project. Only when none runs; a
  // running editor opens the next project itself (host.open_project).
  ipcMain.handle('editor:prepare', (event) => {
    if (!ownFrame(event)) return { ok: false }
    return serial(async () => {
      if (ed) return { ok: true }
      return start('', '')
    })
  })

  // The open it was prepared for ended without a project: closed again.
  // Never an editor that has a project.
  ipcMain.handle('editor:unprepare', (event) => {
    if (!ownFrame(event)) return { ok: false }
    return serial(async () => {
      const target = ed
      if (target && target.projectId === '' && !target.closing) await closeNow(target, 3000)
      return { ok: true }
    })
  })

  ipcMain.handle('editor:focus', async (event) => {
    if (!ownFrame(event)) return { ok: false }
    const target = ed
    if (target?.ready && wantVisible && !target.software) await rpc(target, 'host.focus')
    return { ok: true }
  })

  // Ctrl+Z on the app's own page (AI Chat's message box, say): the editor's
  // undo of its last step, with the keys left where they are.
  ipcMain.handle('editor:undo', async (event) => {
    if (!ownFrame(event)) return { ok: false }
    const target = ed
    if (!target?.ready || target.closing || !target.projectId || !wantVisible) return { ok: false }
    const state = (await rpc(target, 'host.state', {}, 2000)).result as HostState | undefined
    const rev = state?.project?.rev
    if (typeof rev !== 'number') return { ok: false }
    return { ok: answerOf(await rpc(target, 'host.live_undo', { path: target.projectDir, rev }, 5000)).ok }
  })

  ipcMain.handle('editor:blur', async (event, why: unknown) => {
    if (!ownFrame(event)) return { ok: false }
    // A press in the page always takes the keys; a focus the page fired only
    // because the window came back does not take them from the editor
    // while they are being given back to it (FL2 D1).
    const kind: AppAsk = why === 'focus' ? 'focus' : 'pointer'
    if (kind === 'pointer') pagePresses++
    if (!keys.appAsked(kind, Date.now())) return { ok: true }
    const target = ed
    if (!target?.ready) return { ok: true }
    // Asked fresh: the last poll can be up to half a second old.
    const live = pub.focused ? null : await rpc(target, 'host.state', {}, 1500)
    if (pub.focused || (live?.result as HostState | undefined)?.focused === true) {
      await rpc(target, 'host.blur')
      const win = deps?.window()
      if (win && !win.isDestroyed()) win.webContents.focus()
      // Said at once: the page took them, so it does not move its focus.
      setPub({ focused: false })
    }
    return { ok: true }
  })

  ipcMain.handle('editor:close', async (event) => {
    if (!ownFrame(event)) return { ok: false }
    await closeEditor()
    // Back to the list: a later start is a fresh one, not a restart after an error.
    setPub({ projectId: '', error: '', ended: '', code: null })
    return { ok: true }
  })

  ipcMain.handle('editor:getState', (event) => (ownFrame(event) ? pub : null))
  // Asked fresh before a change closes the editor on purpose (the Layout
  // picker's fallback, an animation): closing it would stop an export.
  ipcMain.handle('editor:exporting', async (event) => (ownFrame(event) ? editorExporting() : false))

  // An answer or news from the page for the editor's Other languages page
  // (step "langs"). The page names the project by its id; its folder is the
  // one this process opened, never one from the page.
  ipcMain.handle('editor:languages', async (event, projectId: unknown, message: unknown) => {
    if (!ownFrame(event)) return { ok: false, delivered: false }
    if (typeof projectId !== 'string' || !PROJECT_ID.test(projectId)) return { ok: false, delivered: false }
    const checked = validMessage(message)
    if (!checked) return { ok: false, delivered: false }
    const clean: Record<string, unknown> = { ...checked }
    delete clean.project
    const kept = langs.get(projectId) ?? {}
    langs.set(projectId, kept)
    if (clean.kind === 'offer') kept.offer = clean
    if (isStatus(clean)) kept.status = clean
    const delivered = await tellLanguages(ed, projectId, clean)
    if (delivered && isFinal(clean) && kept.status === clean) delete kept.status
    return { ok: true, delivered }
  })

  // An answer or news from the page for the editor's Animations page
  // (Animations by hand), as editor:languages above.
  ipcMain.handle('editor:animations', async (event, projectId: unknown, message: unknown) => {
    if (!ownFrame(event)) return { ok: false, delivered: false }
    if (typeof projectId !== 'string' || !PROJECT_ID.test(projectId)) return { ok: false, delivered: false }
    const checked = validAnimMessage(message)
    if (!checked) return { ok: false, delivered: false }
    const clean: Record<string, unknown> = { ...checked }
    delete clean.project
    const kept = anims.get(projectId) ?? {}
    anims.set(projectId, kept)
    if (clean.kind === 'offer') kept.offer = clean
    if (isAnimStatus(clean)) kept.status = clean
    const delivered = await tellAnimations(ed, projectId, clean)
    if (delivered && isFinal(clean) && kept.status === clean) delete kept.status
    return { ok: true, delivered }
  })

  // An answer or news from the page for the editor's Text to speech pane
  // (the voice-over tool), as editor:animations above.
  ipcMain.handle('editor:voice', async (event, projectId: unknown, message: unknown) => {
    if (!ownFrame(event)) return { ok: false, delivered: false }
    if (typeof projectId !== 'string' || !PROJECT_ID.test(projectId)) return { ok: false, delivered: false }
    const checked = validVoiceMessage(message)
    if (!checked) return { ok: false, delivered: false }
    const clean: Record<string, unknown> = { ...checked }
    delete clean.project
    const kept = voiceKept.get(projectId) ?? {}
    voiceKept.set(projectId, kept)
    if (clean.kind === 'offer') kept.offer = clean
    if (isVoiceStatus(clean)) kept.status = clean
    const delivered = await tellVoice(ed, projectId, clean)
    if (delivered && isFinal(clean) && kept.status === clean) delete kept.status
    return { ok: true, delivered }
  })

  // Show a recorded export of a project in Explorer. The page names the
  // project and which export; the path comes from the engine's record.
  ipcMain.handle('editor:reveal', async (event, projectId: unknown, index: unknown) => {
    if (!ownFrame(event)) return false
    if (typeof projectId !== 'string' || !PROJECT_ID.test(projectId)) return false
    if (typeof index !== 'number' || !Number.isInteger(index)) return false
    const answer = await engine('GET', `/editor/projects/${projectId}`)
    const exports = answer.body?.exports
    if (!answer.ok || !Array.isArray(exports) || exports.length === 0) return false
    const entry = exports[index < 0 ? exports.length + index : index] as { path?: unknown } | undefined
    const path = entry?.path
    if (typeof path !== 'string' || !win32.isAbsolute(path)) return false
    shell.showItemInFolder(path)
    return true
  })

  // A native question for the Editor page (a native window is drawn above
  // the editor, which an in-page dialog would not be). The page gives the
  // words, already translated.
  ipcMain.handle('editor:ask', async (event, question: unknown) => {
    if (!ownFrame(event)) return -1
    const q = question as { message?: unknown; detail?: unknown; buttons?: unknown; defaultId?: unknown; cancelId?: unknown }
    if (typeof q?.message !== 'string' || !Array.isArray(q.buttons)) return -1
    const buttons = q.buttons.filter((b): b is string => typeof b === 'string').slice(0, 3).map((b) => b.slice(0, 80))
    if (buttons.length === 0) return -1
    const pick = (n: unknown, fallback: number): number =>
      typeof n === 'number' && Number.isInteger(n) && n >= 0 && n < buttons.length ? n : fallback
    const win = deps?.window()
    const options = {
      type: 'question' as const,
      title: 'Clips Kitty',
      message: q.message.slice(0, 400),
      detail: typeof q.detail === 'string' ? q.detail.slice(0, 800) : undefined,
      buttons,
      defaultId: pick(q.defaultId, 0),
      cancelId: pick(q.cancelId, buttons.length - 1),
      noLink: true
    }
    const answer = win && !win.isDestroyed() ? await dialog.showMessageBox(win, options) : await dialog.showMessageBox(options)
    return answer.response
  })
}
