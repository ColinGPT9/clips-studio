import {
  app,
  BrowserWindow,
  Menu,
  Notification,
  Tray,
  clipboard,
  dialog,
  ipcMain,
  nativeImage,
  powerSaveBlocker,
  session,
  shell,
  type IpcMainInvokeEvent
} from 'electron'
import { execFileSync, spawn, type ChildProcess, type StdioOptions } from 'node:child_process'
import { randomBytes } from 'node:crypto'
import {
  closeSync,
  mkdirSync,
  openSync,
  readFileSync,
  renameSync,
  statSync,
  writeFileSync,
  writeSync
} from 'node:fs'
import { basename, join } from 'node:path'
import { isInstallingUpdate, setupUpdater } from './updater'
import { isMicrosoftStore } from './distribution'
import { CLOSING_WORDS, closingQuestion, closingWords, readUnfinished, type Unfinished } from './closing'
import { dropStalePartials } from './stalePartials'
import { lastFolder, rememberFolder } from './pickerFolders'
import {
  closeEditor,
  editorExporting,
  editorExportNow,
  editorRunning,
  setupEditor,
  watchEditorWindow
} from './editor'
import { modelsFolder, STORAGE_EXIT_CODE } from './storageLocation'
import {
  clearStaleCancel,
  currentFolder,
  isMoving,
  localAppData,
  setupStorageMove,
  storageProblem,
  testPendingSwitch
} from './storageMove'
import { GOOD_RUN_MS, noteEngineLog, noteOllamaLog, openEngineLog, restartWait, shouldRestartEngine } from './engineLog'
import { isNeeded, setupAllDay, type AllDay } from './allDay'
import { setupMediaPermissions } from './mediaPermissions'
import { closeCampaignBrowser, setupCampaignBrowser } from './campaignBrowser'

const API_PORT = 8765

// One definition for both routes below: the in-app popup and, for Store
// copies, the system browser. They must not be able to drift apart.
const DONATE_URL = 'https://paypal.me/clipsstudio'

// The bundled Ollama listens here instead of on 11434, its default. A creator
// who already runs Ollama owns that port, and two servers fighting over it
// fails confusingly for both. On a port of our own the two simply coexist.
const OLLAMA_PORT = 11435
const OLLAMA_HOST = `127.0.0.1:${OLLAMA_PORT}`

let backend: ChildProcess | null = null
let ollama: ChildProcess | null = null

// The engine's plugin-manager routes (install, turn on and off, remove) need
// this in an X-Clips-Kitty-Session header, so a web page or a stray script
// can't drive them. New at each start; only this app's own window is given
// it. A developer running the engine separately (BACKEND_EXTERNAL=1) sets the
// same CLIPS_KITTY_SESSION_SECRET in both terminals. It is not a password
// against software already running as the user: see plugins/session.py.
const SESSION_SECRET = process.env.CLIPS_KITTY_SESSION_SECRET || randomBytes(32).toString('hex')
// Live edits on the project the editor shows (step KL, ./editorLive.ts): a
// second secret, shared by this process and the engine only (decision ED26),
// so the engine never holds the editor's token and a script holding the
// session secret can't pose as this process. Never written anywhere; a
// developer with BACKEND_EXTERNAL=1 sets the same CLIPS_KITTY_BRIDGE_SECRET in
// both terminals (without it, changes close and reopen the editor as before).
const BRIDGE_SECRET = process.env.CLIPS_KITTY_BRIDGE_SECRET || randomBytes(32).toString('hex')

// ---- keep watching in the tray (opt-in) ------------------------------------
//
// Off by default, and while it is off nothing below changes anything: closing
// the window quits, exactly as it always has. It exists for people who leave
// Clips Kitty on a spare PC to watch channels (server/automation.py), where
// closing the window must not stop the watching.

let mainWindow: BrowserWindow | null = null
let tray: Tray | null = null
/** True once a real quit is under way: agreed to in before-quit (or with
 *  nothing to ask about), the updater installing, Windows shutting down. Then
 *  closing the window closes it instead of hiding it or asking. */
let quitting = false
let keepInTray = false
let toldAboutTray = false

function trayPrefsPath(): string {
  return join(app.getPath('userData'), 'tray.json')
}

function loadKeepInTray(): boolean {
  try {
    return JSON.parse(readFileSync(trayPrefsPath(), 'utf-8')).keepInTray === true
  } catch {
    return false // never set, or unreadable: the default, which is off
  }
}

function showWindow(): void {
  if (!mainWindow || mainWindow.isDestroyed()) {
    createWindow()
    return
  }
  if (mainWindow.isMinimized()) mainWindow.restore()
  mainWindow.show()
  mainWindow.focus()
}

async function ensureTray(): Promise<void> {
  if (tray) return
  // The app's own icon, taken from the running executable, so there is no
  // separate image to ship or to fall out of step with the installer's.
  const icon = await app
    .getFileIcon(process.execPath, { size: 'small' })
    .catch(() => nativeImage.createEmpty())
  if (tray) return // a second close raced this one
  tray = new Tray(icon)
  tray.setToolTip('Clips Kitty: watching for new videos')
  await refreshTrayMenu()
  if (!tray) return
  trayUpdateTimer = setInterval(() => void refreshTrayMenu(), 30000)
  tray.on('click', showWindow)
}

let trayUpdateTimer: ReturnType<typeof setInterval> | null = null

async function refreshTrayMenu(): Promise<void> {
  let status: { enabled?: boolean; away_from_desk?: boolean; connected?: boolean; test_ok?: boolean } = {}
  try {
    const response = await fetch(`http://127.0.0.1:${API_PORT}/text-updates/status`, {signal: AbortSignal.timeout(3000)})
    if (response.ok) status = await response.json() as typeof status
  } catch { /* The optional feature can be unavailable in an older engine. */ }
  tray?.setContextMenu(
    Menu.buildFromTemplate([
      { label: 'Open Clips Kitty', click: showWindow },
      { label: 'Away from desk', type: 'checkbox', checked: status.away_from_desk === true,
        enabled: status.enabled === true && (status.away_from_desk === true || (status.connected === true && status.test_ok === true)),
        click: async (item) => {
          try {
            const response = await fetch(`http://127.0.0.1:${API_PORT}/text-updates/settings`, {
              method: 'PATCH', headers: {'Content-Type': 'application/json', 'X-Clips-Kitty-Session': SESSION_SECRET},
              body: JSON.stringify({away_from_desk:item.checked}), signal: AbortSignal.timeout(3000)
            })
            if (!response.ok) dialog.showErrorBox('Clip updates', 'Connect the bot and send a successful test before switching Away from desk on.')
          } catch { dialog.showErrorBox('Clip updates', 'The app could not change Away from desk. Check Settings → Clip updates.') }
          await refreshTrayMenu()
        } },
      { type: 'separator' },
      // before-quit asks first when something is unfinished.
      { label: 'Quit Clips Kitty', click: () => app.quit() }
    ])
  )
}

function dropTray(): void {
  if (trayUpdateTimer) clearInterval(trayUpdateTimer)
  trayUpdateTimer = null
  tray?.destroy()
  tray = null
}

/** True only when the engine says watching is switched on with at least one
 *  channel on, that a watched folder is on (those have their own On/Off), or
 *  that posts or links of a campaign are left (Clipto Mining).
 *  An engine that runs but is too busy to answer counts as it last did, and so
 *  does one that is about to be started again because of one of these. Any
 *  other that is down is false: then there is nothing to keep running for. */
async function isWatching(): Promise<boolean> {
  try {
    const res = await fetch(`http://127.0.0.1:${API_PORT}/automation`, {
      signal: AbortSignal.timeout(3000)
    })
    if (!res.ok) return false
    return isNeeded((await res.json()) as Record<string, unknown>)
  } catch {
    return reviving !== null || (backend !== null && allDay?.needed() === true)
  }
}

/** What the engine is working on that closing would interrupt. An engine that
 *  is down or slow to answer counts as nothing: quitting is never held up
 *  waiting for it. */
async function unfinishedWork(): Promise<Unfinished[]> {
  try {
    const res = await fetch(`http://127.0.0.1:${API_PORT}/unfinished`, {
      signal: AbortSignal.timeout(2000)
    })
    return res.ok ? readUnfinished(await res.json()) : []
  } catch {
    return []
  }
}

let words = CLOSING_WORDS

ipcMain.handle('closing:words', (_event, sent: unknown) => {
  words = closingWords(sent)
})

/** Ask before quitting in the middle of work, in one box whatever is
 *  unfinished: a video, a model download (its bar can sit near 100% for
 *  minutes while Ollama checks it, which reads as finished: #148, #150), an
 *  export in the editor. True to quit. */
async function confirmQuit(parent: BrowserWindow | null): Promise<boolean> {
  // Side by side, so the two waits of at most 2 s never add up.
  const [items, exporting] = await Promise.all([
    unfinishedWork(),
    editorRunning() ? editorExportNow().catch(() => null) : null
  ])
  if (exporting) {
    items.push({ what: exporting.save ? 'editor_save' : 'editor_export', title: exporting.title, next: 'make_again' })
  }
  const question = closingQuestion(items, words)
  // Windows ended the session, or an update started, while the engine was asked.
  if (question === null || quitting || isInstallingUpdate()) return true
  const options = {
    type: 'warning' as const,
    title: 'Clips Kitty',
    ...question,
    defaultId: 0,
    cancelId: 0,
    noLink: true
  }
  if (parent && !parent.isDestroyed()) {
    if (!parent.isVisible()) parent.show() // hidden on the way to the tray
    return (await dialog.showMessageBox(parent, options)).response === 1
  }
  return (await dialog.showMessageBox(options)).response === 1
}

ipcMain.handle('tray:get', () => ({ keepInTray }))

ipcMain.handle('tray:set', (_event, on: unknown) => {
  keepInTray = on === true
  try {
    writeFileSync(trayPrefsPath(), JSON.stringify({ keepInTray }))
  } catch {
    // Not saved: it still applies until the app quits.
  }
  if (!keepInTray) dropTray()
  return { keepInTray }
})

// ---- all day (./allDay.ts) ----------------------------------------------------

let allDay: AllDay | null = null

// Settings > Advanced settings: "Keep the PC awake while channels or folders are watched".
ipcMain.handle('awake:get', () => ({ keepAwake: allDay?.keepAwake() ?? true }))
ipcMain.handle('awake:set', (_event, on: unknown) => ({ keepAwake: allDay?.setKeepAwake(on === true) ?? true }))

/** The engine stopped while channels or folders are watched: its next start, and how
 *  often it was started again since it last ran well. */
let reviving: ReturnType<typeof setTimeout> | null = null
let revived = 0

function reviveBackend(seconds: number): void {
  reviving = setTimeout(() => {
    reviving = null
    if (!quitting && !backend) startBackend(true)
  }, seconds * 1000)
}

/** The folder Ollama's log is in, once startOllama has opened it there. */
let ollamaLogDir: string | null = null

/** Open Ollama's log for adding to, or null when it can't be written: the
 *  runtime then starts with its output thrown away, as it always used to.
 *  Ollama writes to the file itself rather than through a pipe this process
 *  reads, so a burst of output can never stall it or the app.
 *
 *  Opened without looking at it first: its size is seen to on the way out
 *  (setAsideBigOllamaLog). Looked at by its name and then opened by that name,
 *  the name can come to mean another file in between, which is what code
 *  scanning flags (js/file-system-race), and Windows won't let a file opened
 *  for adding to be emptied instead. */
function openOllamaLog(dir: string): number | null {
  try {
    mkdirSync(dir, { recursive: true })
    const fd = openSync(join(dir, 'ollama.log'), 'a')
    ollamaLogDir = dir
    try {
      writeSync(fd, `\n--- ${new Date().toISOString()} Clips Kitty started Ollama ---\n`)
    } catch {
      // Only a marker between runs; the log works without it.
    }
    return fd
  } catch {
    return null
  }
}

/** Start the Ollama runtime that ships inside the app.
 *
 *  Packaged builds carry their own copy (see scripts/fetch_ollama.py) so that
 *  installing Clips Kitty installs everything Clips Kitty needs. In a
 *  checkout there is nothing to start: a developer already has Ollama on its
 *  default port, and the engine falls back to that because startBackend only
 *  overrides the host when packaged.
 */
function startOllama(): void {
  if (!app.isPackaged) return

  // PyInstaller puts bundled data under _internal/, which is where the spec
  // places the runtime — the same shape as _internal/ffmpeg.
  const exe = join(process.resourcesPath, 'backend', '_internal', 'ollama', 'ollama.exe')

  // Models are gigabytes, so they live with the creator's other big files
  // rather than in their user profile. This must match how data_dir resolves
  // in core/paths.py, or the engine and the runtime disagree about what is
  // downloaded.
  //
  // The 1.1.3 rename (d708b34) moved this folder to "Clips Kitty" while
  // core/paths.py rightly kept the data folder at "Clips Studio", so the two
  // stopped matching: models from earlier versions were stranded and fetched
  // again. Keep whichever folder already holds models, so 1.1.3 and 1.1.4
  // installs keep theirs; otherwise use the data folder's own name. A folder
  // the person moved in Settings (storage.json) always uses <data>\models:
  // ./storageLocation.ts modelsFolder.
  const dataDir = join(localAppData(), 'Clips Studio', 'data')
  const models = modelsFolder(localAppData(), currentFolder())

  // Unfinished downloads kept for resuming (OLLAMA_NOPRUNE below) that have
  // sat untouched for a week are deleted first, while Ollama isn't running.
  const dropped = dropStalePartials(models)

  // Ollama's own output goes to %LOCALAPPDATA%\Clips Studio\data\logs\ollama.log,
  // the default data folder's logs. A data_dir set in settings.yaml moves the
  // job logs but not this file. It used to go nowhere, so a download that
  // failed inside Ollama left nothing to read.
  const log = openOllamaLog(join(dataDir, 'logs'))
  if (log !== null && dropped.length > 0) {
    try {
      writeSync(log, `Deleted ${dropped.length} file(s) of model downloads untouched for a week\n`)
    } catch {
      // Only a note: why a download given up on long ago starts from nothing.
    }
  }
  const stdio: StdioOptions = log === null ? 'ignore' : ['ignore', log, log]
  ollama = spawn(exe, ['serve'], {
    stdio,
    env: {
      ...process.env,
      OLLAMA_HOST,
      OLLAMA_MODELS: models,
      // When it starts, Ollama deletes the pieces of any download that never
      // got as far as its manifest. Quitting while it checked a model several
      // gigabytes in size, a long silent step, meant fetching all of it again
      // next time (#148, #150). Kept, the download carries on where it stopped.
      // The ones nobody comes back to are cleared by dropStalePartials above.
      OLLAMA_NOPRUNE: '1'
    },
    windowsHide: true
  })
  // The child has its own handle on the file now.
  if (log !== null) closeSync(log)
  // How it failed goes in ollama.log too: an installed app has no console,
  // so these lines used to reach nobody (#341). Not when this app stopped it
  // (stopChildren lets go of it first, and taskkill's exit code means nothing).
  const child = ollama
  const logDir = log === null ? null : join(dataDir, 'logs')
  child.on('error', (e) => {
    console.error(`bundled Ollama could not start: ${e.message}`)
    if (logDir !== null) noteOllamaLog(logDir, `Clips Kitty could not start Ollama: ${e.message}`)
  })
  child.on('exit', (code) => {
    if (code !== 0 && code !== null) {
      console.error(`Ollama exited with code ${code}`)
      if (logDir !== null && ollama === child && !quitting) {
        noteOllamaLog(logDir, `--- Ollama exited with code ${code} ---`)
      }
    }
  })
}

/** Stop a child process and everything it spawned.
 *
 *  Both children have grandchildren that matter: the engine runs FFmpeg, and
 *  Ollama runs model inference in separate runner processes. Killing only the
 *  parent leaves those behind — a stranded FFmpeg writing to a clip nobody is
 *  waiting for, or a runner still holding VRAM, which reads to the creator as
 *  the app leaking their GPU. Windows has no process group to signal, so the
 *  tree has to be taken down by hand.
 */
function killTree(child: ChildProcess | null): void {
  if (!child?.pid) return
  if (process.platform === 'win32') {
    try {
      execFileSync('taskkill', ['/pid', String(child.pid), '/T', '/F'], { stdio: 'ignore' })
      return
    } catch {
      // Already exited, or taskkill is unavailable — fall through to a signal.
    }
  }
  child.kill()
}

/** Shut both children down. Safe to call twice: quitting can arrive by more
 *  than one route, and the updater's quitAndInstall is one of them. */
function stopChildren(): void {
  if (reviving) clearTimeout(reviving)
  reviving = null
  killTree(backend)
  killTree(ollama)
  backend = null
  ollama = null
  setAsideBigOllamaLog()
}

/** Ollama logs every request it serves, so its log would grow for as long as
 *  the app is installed. Past 10 MB it is set aside as ollama.old.log, after
 *  Ollama has been stopped, and the next start begins a new one. Until then
 *  it is added to, so the run before a restart is still in ollama.log, where
 *  anyone looking into a problem would look. */
function setAsideBigOllamaLog(): void {
  if (ollamaLogDir === null) return
  const file = join(ollamaLogDir, 'ollama.log')
  try {
    if (statSync(file).size > 10 * 1024 * 1024) renameSync(file, join(ollamaLogDir, 'ollama.old.log'))
  } catch {
    // No log, or it can't be moved just now: the next quit tries again.
  }
}

/** startBackend: `restart` is true for the one restart after the engine died
 *  on start-up (see shouldRestartEngine), so it is never restarted again,
 *  except while channels or folders are watched (reviveBackend). */
function startBackend(restart = false): void {
  // Windows gives a spawned process the system locale's encoding, which is
  // cp1252 on most Western installs — and printing a title with an emoji in
  // it then throws UnicodeEncodeError and kills the backend. A developer's
  // own terminal usually has UTF-8 configured, so this only shows up once
  // someone else installs the app. The backend forces UTF-8 itself too;
  // this covers it before a single line of Python runs.
  const backendEnv: NodeJS.ProcessEnv = {
    ...process.env,
    PYTHONIOENCODING: 'utf-8',
    PYTHONUTF8: '1',
    CLIPS_KITTY_SESSION_SECRET: SESSION_SECRET,
    CLIPS_KITTY_BRIDGE_SECRET: BRIDGE_SECRET
  }
  // The engine runs a pipeline's Python script when this is set
  // (_clipskitty_script_host.py). Only pipeline processes get it; the engine
  // itself must never start with it.
  delete backendEnv.CLIPSKITTY_SCRIPT_HOST

  // Packaged builds run their own Ollama on a private port, so the engine has
  // to be told where it is — settings.yaml's default 11434 would send it to a
  // system install the creator may not have.
  if (app.isPackaged) backendEnv.CLIPS_STUDIO_OLLAMA_HOST = `http://${OLLAMA_HOST}`

  // Dev: run the repo's Python directly (repo root is one level up from ui/).
  // Packaged: run the frozen backend exe shipped in resources/backend/.
  let engineLogDir: string | null = null
  if (app.isPackaged) {
    const exe = join(process.resourcesPath, 'backend', 'api.exe')
    // Its stderr goes to engine.log beside ollama.log (see openEngineLog), so
    // an engine that dies before it answers leaves the reason behind.
    const logDir = appLogsFolder()
    const log = openEngineLog(logDir, restart)
    if (log !== null) engineLogDir = logDir
    // The backend is built as a console app so its prints have somewhere to
    // go (a windowed build gives it no stdout, and every print() then
    // throws). windowsHide keeps that console from flashing up at the user.
    backend = spawn(exe, ['serve', '--port', String(API_PORT)], {
      stdio: log === null ? 'ignore' : ['ignore', 'ignore', log],
      env: backendEnv,
      windowsHide: true
    })
    // The child has its own handle on the file now.
    if (log !== null) closeSync(log)
  } else if (process.env.BACKEND_EXTERNAL !== '1') {
    const repoRoot = join(app.getAppPath(), '..')
    backend = spawn('python', ['main.py', 'serve', '--port', String(API_PORT)], {
      cwd: repoRoot,
      stdio: 'inherit',
      env: backendEnv
    })
  }
  const child = backend
  const startedAt = Date.now()
  child?.on('error', (e) => {
    console.error(`backend could not start: ${e.message}`)
    if (engineLogDir !== null) noteEngineLog(engineLogDir, `Clips Kitty could not start the engine: ${e.message}`)
  })
  child?.on('exit', (code) => {
    // Stopped by this app: stopChildren lets go of it before taskkill, whose
    // exit code says nothing about the engine.
    const stopping = quitting || backend !== child
    // The folder the person moved to isn't there or isn't theirs (main.py
    // checked before starting): the page shows "can't find its files".
    if (code === STORAGE_EXIT_CODE && !stopping) mainWindow?.webContents.send('storage:problem')
    if (code !== 0 && code !== null) {
      console.error(`backend exited with code ${code}`)
      if (engineLogDir !== null && !stopping) noteEngineLog(engineLogDir, `--- the engine exited with code ${code} ---`)
    }
    // Something is watched, so this PC may stand alone: it is always started
    // again, after a while that grows (./engineLog.ts restartWait).
    const ranMs = Date.now() - startedAt
    const wait = restartWait({ code, ranMs, tries: revived, stopping, needed: allDay?.needed() === true })
    if (wait !== null) {
      revived = ranMs >= GOOD_RUN_MS ? 1 : revived + 1
      if (engineLogDir !== null) {
        noteEngineLog(engineLogDir, `--- it stopped while channels or folders are watched, so Clips Kitty starts it again in ${wait} s ---`)
      }
      backend = null
      reviveBackend(wait)
      return
    }
    // The installed engine dying right after it started is restarted once
    // (#341). Never again after that, so a broken install can't loop.
    if (!app.isPackaged) return
    if (shouldRestartEngine({ code, ranMs, restarted: restart, stopping })) {
      console.error('restarting the engine once')
      if (engineLogDir !== null) {
        noteEngineLog(engineLogDir, '--- it stopped within 30 seconds of starting, so Clips Kitty is starting it once more ---')
      }
      backend = null
      startBackend(true)
    }
  })
}

function createWindow(): void {
  const win = new BrowserWindow({
    width: 1440,
    height: 900,
    minWidth: 1080,
    minHeight: 700,
    backgroundColor: '#0A1628',
    autoHideMenuBar: true,
    webPreferences: {
      preload: join(__dirname, '../preload/index.js'),
      contextIsolation: true,
      nodeIntegration: false
    }
  })

  mainWindow = win
  setupUpdater(win)
  // Clips Kitty Editor draws inside this window (ui/src/main/editor.ts).
  watchEditorWindow(win)

  // With "keep watching" on and channels actually being watched, closing
  // hides the window and the backend keeps running. Otherwise closing quits,
  // by way of before-quit, which asks first when something is unfinished. Once
  // a quit is under way `quitting` is set and the window simply closes.
  let asking = false
  win.on('close', (event) => {
    if (quitting) return
    event.preventDefault()
    if (!keepInTray) {
      app.quit()
      return
    }
    if (asking) return // a second click while the first is still being answered
    asking = true
    win.hide() // at once: asking the engine can take a moment
    void (async () => {
      try {
        if (await isWatching()) {
          if (win.isDestroyed()) return
          void ensureTray()
          if (!toldAboutTray && Notification.isSupported()) {
            toldAboutTray = true
            new Notification({
              title: 'Clips Kitty is still watching',
              body: 'It keeps running in the system tray. Quit it from the tray icon.'
            }).show()
          }
          return
        }
        // Nothing is watched, so the tray has no job left. Dropped before the
        // quit, before-quit shows this hidden window with its question rather
        // than leaving it hidden behind a tray that says it's still watching.
        dropTray()
        app.quit()
      } finally {
        asking = false
      }
    })()
  })
  // Windows logging off or shutting down skips before-quit, so say it here.
  win.on('session-end', () => {
    quitting = true
  })
  win.on('closed', () => {
    if (mainWindow === win) mainWindow = null
  })

  // External links open in the system browser, never inside the app.
  win.webContents.setWindowOpenHandler(({ url }) => {
    shell.openExternal(url)
    return { action: 'deny' }
  })

  // The app's page never navigates away from itself: a file dropped on the
  // window used to replace the app with that file (the renderer guards drops
  // too, in main.tsx). Reloads, dev included, are not navigations.
  win.webContents.on('will-navigate', (e, url) => {
    if (url !== win.webContents.getURL()) e.preventDefault()
  })

  // Electron ships no right-click menu at all — text boxes need one.
  win.webContents.on('context-menu', (_event, params) => {
    if (params.isEditable) {
      Menu.buildFromTemplate([
        { role: 'cut' },
        { role: 'copy' },
        { role: 'paste' },
        { type: 'separator' },
        { role: 'selectAll' }
      ]).popup()
    } else if (params.selectionText) {
      Menu.buildFromTemplate([{ role: 'copy' }]).popup()
    }
  })

  if (process.env.ELECTRON_RENDERER_URL) {
    win.loadURL(process.env.ELECTRON_RENDERER_URL)
  } else {
    win.loadFile(join(__dirname, '../renderer/index.html'))
  }
}

// Native file picker for the editor's music field: returns the real path of
// a local audio file (renderer stays sandboxed, no Node access needed).
ipcMain.handle('pick-audio-file', async () => {
  const result = await dialog.showOpenDialog({
    title: 'Choose background music',
    defaultPath: await lastFolder('audio'),
    properties: ['openFile'],
    filters: [
      { name: 'Audio', extensions: ['mp3', 'wav', 'm4a', 'aac', 'ogg', 'flac'] },
      { name: 'All files', extensions: ['*'] }
    ]
  })
  if (result.canceled) return null
  rememberFolder('audio', result.filePaths[0])
  return result.filePaths[0]
})

// `title`: the caller's own words (already translated), for a use that makes
// no clips (the Editor page's "Edit a file from your PC", FL2 D6).
ipcMain.handle('pick-video-file', async (_event, title?: unknown) => {
  const result = await dialog.showOpenDialog({
    title: typeof title === 'string' && title.trim() && title.length <= 200 ? title : 'Choose a video to make clips from',
    defaultPath: await lastFolder('video'),
    properties: ['openFile'],
    filters: [
      { name: 'Video', extensions: ['mp4', 'mov', 'mkv', 'avi', 'webm', 'm4v', 'ts', 'flv'] },
      { name: 'All files', extensions: ['*'] }
    ]
  })
  if (result.canceled) return null
  rememberFolder('video', result.filePaths[0])
  return result.filePaths[0]
})

ipcMain.handle('pick-video-files', async () => {
  const result = await dialog.showOpenDialog({
    title: 'Choose videos to add to the queue',
    defaultPath: await lastFolder('video'),
    properties: ['openFile', 'multiSelections'],
    filters: [
      { name: 'Video', extensions: ['mp4', 'mov', 'mkv', 'avi', 'webm', 'm4v', 'ts', 'flv'] },
      { name: 'All files', extensions: ['*'] }
    ]
  })
  if (result.canceled) return []
  rememberFolder('video', result.filePaths[0])
  return result.filePaths
})

// Desktop notification for a finished video / finished queue. Text only: no
// path, no URL, no action. The renderer already has this text on screen — this
// puts it somewhere visible while the window is behind something else, which
// is the entire point of being able to walk away from a long batch.
ipcMain.handle('notify', (event, payload: unknown) => {
  if (!Notification.isSupported()) return false
  const { title, body, action } = (payload ?? {}) as { title?: unknown; body?: unknown; action?: unknown }
  if (typeof title !== 'string' || typeof body !== 'string') return false
  const n = new Notification({ title: title.slice(0, 120), body: body.slice(0, 300) })
  n.on('click', () => {
    const w = BrowserWindow.fromWebContents(event.sender)
    w?.show()
    w?.focus()
    if (action === 'clip-approval') w?.webContents.send('open-clip-approval')
  })
  n.show()
  return true
})

// YouTube's thumbnail limit, mirrored from publish/images.py so an oversized
// file is refused before it becomes a base64 string.
const THUMBNAIL_MAX_BYTES = 2 * 1024 * 1024

// Thumbnails come back as DATA, not as a path, and that is the point: this
// process ran the dialog, so it already has the file. Handing the renderer a
// path to POST would mean the backend re-opening an arbitrary path from an
// unauthenticated local endpoint, which is a worse trade than a base64 string
// for an image capped at 2 MB.
ipcMain.handle('pick-thumbnail-image', async () => {
  const result = await dialog.showOpenDialog({
    title: 'Choose a thumbnail',
    defaultPath: await lastFolder('image'),
    properties: ['openFile'],
    // YouTube takes JPEG and PNG. WebP is deliberately absent.
    filters: [{ name: 'Image', extensions: ['png', 'jpg', 'jpeg'] }]
  })
  if (result.canceled || !result.filePaths[0]) return null
  const path = result.filePaths[0]
  rememberFolder('image', path)
  try {
    const { open } = await import('node:fs/promises')
    // One handle for both the size check and the read. Calling stat(path) and
    // then readFile(path) looks equivalent but resolves the name twice, so
    // what gets measured and what gets read are not guaranteed to be the same
    // file — swap it in between and the size limit measures nothing.
    const handle = await open(path, 'r')
    try {
      // Checked here as well as in the backend, so a 40 MB photo is never
      // turned into a 53 MB base64 string and pushed through IPC just to be
      // rejected at the other end.
      const info = await handle.stat()
      if (info.size > THUMBNAIL_MAX_BYTES) return { error: 'too-large' }
      const bytes = await handle.readFile()
      return { name: basename(path), data: bytes.toString('base64') }
    } finally {
      await handle.close()
    }
  } catch {
    return { error: 'unreadable' }
  }
})

ipcMain.handle('pick-image-file', async () => {
  const result = await dialog.showOpenDialog({
    title: 'Choose a logo image',
    defaultPath: await lastFolder('image'),
    properties: ['openFile'],
    filters: [
      { name: 'Image', extensions: ['png', 'jpg', 'jpeg', 'webp'] },
      { name: 'All files', extensions: ['*'] }
    ]
  })
  if (result.canceled) return null
  rememberFolder('image', result.filePaths[0])
  return result.filePaths[0]
})

// Donation popup: PayPal opens in a small in-app window instead of the
// external browser. It is a locked-down Chromium window showing the REAL
// paypal.me page — no Node access, no preload, and any attempt by the page
// to open further windows goes to the system browser instead.
ipcMain.handle('open-donate-window', (event) => {
  // Store policy 10.8.2 permits a third-party payment API and says plainly
  // that "users may be directed to a browser to complete registration or
  // transactions". Taking that route means a Store copy hands PayPal to the
  // system browser rather than hosting a payment page itself, so there is no
  // in-app payment experience for certification to assess.
  if (isMicrosoftStore()) {
    void shell.openExternal(DONATE_URL)
    return
  }

  const parent = BrowserWindow.fromWebContents(event.sender) ?? undefined
  const win = new BrowserWindow({
    width: 480,
    height: 720,
    parent,
    modal: false,
    autoHideMenuBar: true,
    title: 'Donate — paypal.me/clipsstudio',
    webPreferences: {
      nodeIntegration: false,
      contextIsolation: true,
      sandbox: true
    }
  })
  // Keep the popup pinned to PayPal: external links (terms, help, …) go to
  // the system browser rather than navigating the popup somewhere else.
  win.webContents.setWindowOpenHandler(({ url }) => {
    shell.openExternal(url)
    return { action: 'deny' }
  })
  win.webContents.on('will-navigate', (e, url) => {
    if (!/^https:\/\/([\w-]+\.)*paypal\.(com|me)\//.test(url)) {
      e.preventDefault()
      shell.openExternal(url)
    }
  })
  // The page title always shows where the user really is.
  win.on('page-title-updated', (e) => e.preventDefault())
  void win.loadURL(DONATE_URL)
})

// The OS Downloads folder — the default export destination, like other
// video editors.
// Open a link in the user's own browser. Allow-listed rather than open:
// the renderer must never be able to hand an arbitrary URL — or a file://
// or other scheme — to the OS. The setup wizard uses this to send people to
// Ollama, which is deliberately not bundled.
const EXTERNAL_ALLOWED = [
  /^https:\/\/ollama\.com\//,
  // Settings → AI, bring your own key: each cloud provider's key and pricing
  // pages (llm/providers/*.py key_url and pricing_url). A provider added
  // there needs its hosts added here, or its "Get a key" link does nothing.
  /^https:\/\/openrouter\.ai\//,
  /^https:\/\/(platform|developers)\.openai\.com\//,
  /^https:\/\/aistudio\.google\.com\//,
  /^https:\/\/ai\.google\.dev\//,
  /^https:\/\/(console|www)\.anthropic\.com\//,
  /^https:\/\/(console|docs)\.x\.ai\//,
  /^https:\/\/dev\.meta\.ai\//,
  /^https:\/\/(platform|api-docs)\.deepseek\.com\//,
  /^https:\/\/www\.alibabacloud\.com\/help\/en\/model-studio\//,
  // Plans signed in to instead of a key (llm/signin/). The ChatGPT sign-in
  // page Codex hands back is on auth.openai.com, and has to open in the
  // system browser; the plan's usage and what it includes are OpenAI pages.
  // Anthropic's page saying why Claude plans can't be used here.
  /^https:\/\/auth\.openai\.com\//,
  /^https:\/\/chatgpt\.com\/codex\/settings\/usage$/,
  /^https:\/\/learn\.chatgpt\.com\/docs\//,
  /^https:\/\/code\.claude\.com\/docs\//,
  /^https:\/\/github\.com\/ColinGPT9\/clips-studio(\/|$)/,
  // Clipto Mining: a campaign's own page.
  /^https:\/\/contentrewards\.com\/c\/campaigns\//,
  /^https:\/\/reachclipping\.com\//,
  /^https:\/\/vyro\.com\/campaigns\//,
  // YouTube publishing: the setup wizard sends people to Cloud Console and
  // the audit form, and a published clip links to its own watch/Studio page.
  /^https:\/\/console\.cloud\.google\.com\//,
  /^https:\/\/studio\.youtube\.com\//,
  // Google's OAuth consent screen. A provider's "connect YouTube" flow hands
  // back a URL on THIS host, not on the provider's own domain, which is the
  // one thing Google does differently from every other platform here: TikTok,
  // Meta, X, LinkedIn and Pinterest all authorise on a domain already listed
  // below. Missing it made Connect do nothing at all, four clicks in a row,
  // logging "refused to open external url" and showing the user nothing.
  // It must open in the system browser: Google rejects OAuth inside an
  // embedded webview with disallowed_useragent, and offers no way to opt out.
  /^https:\/\/accounts\.google\.com\//,
  /^https:\/\/www\.youtube\.com\/watch\?v=/,
  // A short uploaded straight to YouTube links to its Shorts page.
  /^https:\/\/(www\.|m\.)?youtube\.com\/shorts\/[\w-]{11}$/,
  // Discord: a campaign's submission channel (or a message in it), opened
  // for the user to submit there, and Discord's own sign-in page. Never
  // discord.com/api/: a webhook's URL carries its token.
  /^https:\/\/discord\.com\/channels\/\d{17,20}(\/\d{17,20}){0,2}$/,
  /^https:\/\/discord\.com\/oauth2\/authorize\?/,
  // Public-client device authorization uses the system browser, with the
  // activation page restricted to Twitch's exact host and path, and the
  // developer console page where the Client ID comes from.
  /^https:\/\/www\.twitch\.tv\/activate\/?(?:\?[^#]*)?$/,
  /^https:\/\/dev\.twitch\.tv\/console\/apps$/,
  // A watched channel's videos, opened from the Watch page.
  /^https:\/\/www\.twitch\.tv\/videos\/\d+$/,
  /^https:\/\/kick\.com\/[\w-]+\/videos\/[0-9a-fA-F-]{36}$/,
  /^https:\/\/support\.google\.com\/youtube\//,
  /^https:\/\/developers\.google\.com\/youtube\//,
  // Upload-Post: the hosted page where a user links their social accounts,
  // their dashboard, and the signup link. Subdomains are allowed because the
  // connect flow lives on app.upload-post.com while signup is on www.
  //
  // If an approved affiliate referral URL is ever configured and it points at
  // a DIFFERENT host — Trackdesk hands out links like
  // <name>.trackdesk.com/... — that host has to be added here too, or the
  // button will do nothing at all and log a refusal rather than failing
  // visibly. This is the trap to check first if a referral link seems dead.
  /^https:\/\/([a-z0-9-]+\.)?upload-post\.com(\/|$|\?)/,
  // WoopSocial, the second publishing provider: their site, the dashboard
  // where the API key lives, and the callback each OAuth flow returns to.
  // The consent screen itself is on the platform's own host, not here.
  // Endorsely hosts their affiliate signup and would issue a referral link
  // on that domain, so it is allowed too — otherwise the button is dead.
  /^https:\/\/([a-z0-9-]+\.)?woopsocial\.com(\/|$|\?)/,
  /^https:\/\/([a-z0-9-]+\.)?endorsely\.com(\/|$|\?)/,
  // Where a published clip actually ended up. Upload-Post returns one URL per
  // platform and the publish panel turns each into an "Open" button; without
  // these the buttons are silently inert. Host-restricted, since the path
  // shape differs per platform and changes without notice.
  /^https:\/\/(www\.)?youtu\.be\//,
  /^https:\/\/(www\.)?tiktok\.com\//,
  /^https:\/\/(www\.)?instagram\.com\//,
  /^https:\/\/(www\.|web\.)?facebook\.com\//,
  /^https:\/\/(www\.)?(x|twitter)\.com\//,
  /^https:\/\/(www\.)?threads\.(net|com)\//,
  /^https:\/\/(www\.)?linkedin\.com\//,
  /^https:\/\/([a-z]{2}\.|www\.)?pinterest\.[a-z.]{2,6}\//,
  /^https:\/\/(www\.)?bsky\.app\//,
  /^https:\/\/(www\.)?reddit\.com\//
]

ipcMain.handle('open-external', (_event, url: unknown) => {
  if (typeof url !== 'string') return false
  if (!EXTERNAL_ALLOWED.some((re) => re.test(url))) {
    console.warn(`refused to open external url: ${url}`)
    return false
  }
  void shell.openExternal(url)
  return true
})

// The one fiddly step of bring-your-own-key setup is copying a key off a
// website and getting it back into here. This closes that gap — but it
// deliberately does NOT hand the renderer whatever happens to be on the
// clipboard.
//
// Only something that looks like an API key comes back: one token, no
// whitespace, long enough to be a credential and short enough not to be a
// paragraph. Anything else returns empty, so a password or a private message
// sitting on the clipboard is never readable from the page.
const KEY_SHAPE = /^[A-Za-z0-9_\-.]{20,200}$/

// Electron 44 made the clipboard's readText return a Promise (it was a plain
// string before). Awaiting covers both, so this works on either version.
ipcMain.handle('read-clipboard-key', async () => {
  let text = ''
  try {
    text = String((await clipboard.readText()) ?? '').trim()
  } catch {
    return ''
  }
  return KEY_SHAPE.test(text) ? text : ''
})

ipcMain.handle('get-downloads-path', () => app.getPath('downloads'))

/** The folder engine.log and ollama.log are in: the default data folder's
 *  logs, %LOCALAPPDATA%\Clips Studio\data\logs. */
function appLogsFolder(): string {
  // Stays here when the data folder is moved: it is where to look when the
  // moved folder's drive is missing.
  return join(localAppData(), 'Clips Studio', 'data', 'logs')
}

// Setup's "Open logs folder" when the engine isn't running (#341): the path
// is fixed here, never taken from the page, so nothing else can be opened.
ipcMain.handle('logs-folder', () => appLogsFolder())
ipcMain.handle('open-logs-folder', async () => {
  const dir = appLogsFolder()
  try {
    mkdirSync(dir, { recursive: true })
  } catch {
    // openPath says below whether it can be opened.
  }
  return (await shell.openPath(dir)) === ''
})

// The plugin-manager session secret, for this app's own pages only: the
// window loads the bundled renderer (file:) or, in development, the Vite
// server, and anything else asking gets nothing.
ipcMain.handle('plugin-session', (event) => {
  const url = event.senderFrame?.url ?? ''
  const own =
    url.startsWith('file:') ||
    (!!process.env.ELECTRON_RENDERER_URL && url.startsWith(process.env.ELECTRON_RENDERER_URL))
  return own ? SESSION_SECRET : ''
})

// A pipeline's links come from its developer's manifest, and a catalog entry's
// point at someone else's project, so they get no allow-list entry: each one
// opens only after the user has seen the full address in a native dialog that
// says where it comes from, and agreed. https only, no credentials.
async function openAfterAsking(event: IpcMainInvokeEvent, url: unknown, from: string): Promise<boolean> {
  if (typeof url !== 'string' || url.length > 2000) return false
  let parsed: URL
  try {
    parsed = new URL(url)
  } catch {
    return false
  }
  if (parsed.protocol !== 'https:' || parsed.username || parsed.password || !parsed.hostname) return false
  const options = {
    type: 'question' as const,
    buttons: ['Open in browser', 'Cancel'],
    defaultId: 1,
    cancelId: 1,
    title: 'Open a website?',
    message: `Open ${parsed.host} in your browser?`,
    detail: `${parsed.href}\n\n${from}`
  }
  const parent = BrowserWindow.fromWebContents(event.sender)
  const { response } = parent ? await dialog.showMessageBox(parent, options) : await dialog.showMessageBox(options)
  if (response !== 0) return false
  await shell.openExternal(parsed.href)
  return true
}

ipcMain.handle('open-plugin-link', (event, url: unknown) =>
  openAfterAsking(event, url, "This link comes from the pipeline's developer, not from Clips Kitty.")
)

// An Awesome Clips Kitty entry's download page or home. The renderer says
// whether the entry came from one of Clips Kitty's own lists (the one that
// came with the app or its online copy) or from another list.
ipcMain.handle('open-catalog-link', (event, url: unknown, ours: unknown) =>
  openAfterAsking(
    event,
    url,
    ours === true
      ? "This link is in Clips Kitty's list. It opens a website outside Clips Kitty."
      : "This link is in a list that isn't Clips Kitty's. It opens a website outside Clips Kitty."
  )
)

// Folder picker for installing a plugin from a folder on this PC.
ipcMain.handle('pick-plugin-folder', async () => {
  const result = await dialog.showOpenDialog({
    title: 'Choose the pipeline folder (the one with clipskitty.yaml)',
    defaultPath: await lastFolder('plugin'),
    properties: ['openDirectory']
  })
  if (result.canceled) return null
  rememberFolder('plugin', result.filePaths[0])
  return result.filePaths[0]
})

// Folder picker for choosing where exported clips are saved.
ipcMain.handle('pick-folder', async () => {
  const result = await dialog.showOpenDialog({
    title: 'Choose where to save exported clips',
    defaultPath: app.getPath('downloads'),
    properties: ['openDirectory', 'createDirectory']
  })
  return result.canceled ? null : result.filePaths[0]
})

// Folder picker for a folder of recordings to watch. Opens at Videos, where
// OBS saves unless told otherwise.
ipcMain.handle('pick-recordings-folder', async () => {
  const result = await dialog.showOpenDialog({
    title: 'Choose the folder your recordings are saved in',
    defaultPath: app.getPath('videos'),
    properties: ['openDirectory']
  })
  return result.canceled ? null : result.filePaths[0]
})

// One Clips Kitty at a time. A second launch used to start a second engine
// that could not bind port 8765 and a window talking to the first one's; with
// the window hidden in the tray it would look like the app had not started at
// all. Now it brings the running one forward instead.
if (!app.requestSingleInstanceLock()) {
  // Nothing to ask: a download the engine reports belongs to the Clips Kitty
  // already running, which carries on.
  quitting = true
  app.quit()
} else {
  app.on('second-instance', showWindow)

  app.whenReady().then(() => {
    // Windows shows the AppUserModelID as the notification's app name; without
    // it a toast is attributed to "electron.app.Electron". Must match
    // electron-builder.yml's appId so dev and packaged builds agree.
    app.setAppUserModelId('com.clipsstudio.app')
    keepInTray = loadKeepInTray()
    // Ollama first: it takes a moment to bind its port, and starting it before
    // the engine means the first preflight is more likely to find it up.
    // Not at all while the folder the person moved to is missing (a USB drive
    // unplugged): the page shows "can't find its files" and starts them once
    // the files are found (./storageMove.ts).
    clearStaleCancel()
    setupStorageMove({
      window: () => mainWindow,
      apiPort: API_PORT,
      secret: SESSION_SECRET,
      startChildren: () => {
        startOllama()
        startBackend()
      },
      stopChildren,
      closeEditor,
      editorExporting
    })
    if (!storageProblem()) {
      startOllama()
      startBackend()
      void testPendingSwitch()
    }
    // Only the app's own page may use the microphone (AI Chat), sound only;
    // every other permission a page asks for is refused (./mediaPermissions).
    setupMediaPermissions(session.defaultSession, process.env.ELECTRON_RENDERER_URL)
    setupEditor({ window: () => mainWindow, apiPort: API_PORT, secret: SESSION_SECRET, bridgeSecret: BRIDGE_SECRET })
    allDay = setupAllDay({ folder: app.getPath('userData'), blocker: powerSaveBlocker })
    setupCampaignBrowser({ apiPort: API_PORT, bridgeSecret: BRIDGE_SECRET, heard: allDay.heard })
    createWindow()
    app.on('activate', () => {
      if (BrowserWindow.getAllWindows().length === 0) createWindow()
    })
  })
}

app.on('window-all-closed', () => {
  // Normally the editor has already been asked to save and leave on the way
  // here (before-quit). If not, it is asked now, for at most 3 s.
  void closeEditor(3000).finally(async () => {
    await closeCampaignBrowser()
    stopChildren()
    app.quit()
  })
})

// Every quit comes through here: closing the window, the tray's Quit, File >
// Exit in the menu Alt shows, the updater. Ollama goes down with the app, so a
// quit in the middle of work asks first (#148, #150, ./closing.ts). Two are let
// straight through: the updater's quitAndInstall, whose installer is already
// running and needs the app gone, and Windows ending the session, which sets
// `quitting` from the window's session-end (before-quit is mostly skipped
// then anyway).
let askingToQuit = false
app.on('before-quit', (event) => {
  // Moving the library (Settings > "Where Clips Kitty keeps its files"):
  // not while it runs. Stop is on the moving screen. Windows ending the
  // session still gets through; the mover then stops by itself, saying so,
  // and the old folder is used as before.
  if (!quitting && !isInstallingUpdate() && isMoving()) {
    event.preventDefault()
    const win = mainWindow && !mainWindow.isDestroyed() ? mainWindow : null
    if (win) {
      win.show()
      void dialog.showMessageBox(win, {
        type: 'info',
        message: 'Clips Kitty is moving your files.',
        detail: 'Press Stop on the moving screen first, or wait until the move finishes. Your files stay where they are until the copy has been checked.'
      })
    }
    return
  }
  if (!quitting && !isInstallingUpdate()) {
    event.preventDefault()
    if (askingToQuit) return // quit asked for again while the question is up
    askingToQuit = true
    // A window hidden in the tray stays hidden, and Keep going leaves
    // everything as it was. One hidden on its way to closing is shown with
    // the question, or Keep going would leave nothing on screen.
    const win = mainWindow && !mainWindow.isDestroyed() ? mainWindow : null
    const parent = win && (win.isVisible() || !tray) ? win : null
    // confirmQuit waits at most 2 s for the engine, then quits without asking.
    // Then the editor is asked to save and leave (host.close) before the
    // engine and Ollama are stopped.
    void confirmQuit(parent)
      .catch(() => true)
      .then(async (quit) => {
        if (quit) await closeEditor(10000).catch(() => undefined)
        if (quit) await closeCampaignBrowser()
        askingToQuit = false
        if (!quit) return
        quitting = true
        app.quit()
      })
    return
  }
  // Also covers the routes that skip window-all-closed, notably the updater's
  // quitAndInstall, which must not leave an Ollama holding the install folder
  // open while the installer tries to replace it. It fires before any window
  // is asked to close, so marking the quit here is what lets the updater
  // through a window that would otherwise hide itself in the tray.
  quitting = true
  dropTray()
  allDay?.release()
  stopChildren()
})
