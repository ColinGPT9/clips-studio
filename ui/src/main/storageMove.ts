// Moving the data folder (#313), the main process's part: Settings' "Where
// Clips Kitty keeps its files" card and the "can't find its files" screen.
//
// The engine checks a folder (POST /storage/location/check) and stops new
// work (/prepare); this file then closes the editor, stops the engine and
// Ollama, runs the mover (main.py move-storage, core/storage_move.py) and
// relays its progress, starts everything again from the new folder and checks
// that it really started there. If it didn't, it goes back to the old folder.
// The mover never changes or deletes anything in the old folder.
import { app, BrowserWindow, dialog, ipcMain, powerSaveBlocker, shell } from 'electron'
import { spawn } from 'node:child_process'
import { existsSync, readFileSync, unlinkSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'
import { editorConfigFolders } from './editor'
import { moveRememberedFolders } from './pickerFolders'
import {
  CANCEL_NAME,
  dataFolder,
  editorDataFolder,
  findOnOtherDrivesAsync,
  fork,
  forkedFrom,
  judgeFolder,
  movePending,
  movedPrefix,
  moverRunning,
  olderUnderPartial,
  partialCopyIn,
  readJournal,
  readMarker,
  readPointer,
  repoint,
  rewriteRecents,
  startEmpty,
  storageHome,
  storageStatus,
  type DataFolder,
  type FindResult
} from './storageLocation'

interface Deps {
  window: () => BrowserWindow | null
  apiPort: number
  /** The engine's session secret, for /storage/location/resume. */
  secret: string
  startChildren: () => void
  stopChildren: () => void
  /** False: it is still there after the wait. */
  closeEditor: (waitMs: number, longerMs: number) => Promise<boolean>
  editorExporting: () => Promise<boolean>
}

let deps: Deps | null = null
let moving = false
/** A mover of an earlier Clips Kitty that ended during a move still runs. */
let waiting = false
let lastFound: FindResult | null = null
let lastPicked: string | null = null
/** Set when the app couldn't start from a new folder and went back, or when
 *  what a stopped move had copied was kept in a folder of its own. */
let notice: { kind: 'went_back' | 'kept'; target: string; source: string } | null = null

export function localAppData(): string {
  return process.env.LOCALAPPDATA ?? join(app.getPath('home'), 'AppData', 'Local')
}

export function home(): string | null {
  return storageHome(process.env, app.isPackaged, localAppData())
}

/** settings.yaml the engine reads: the per-user copy when installed, the
 *  repo's in a checkout (core/paths.user_config_path). */
export function settingsPath(): string {
  if (app.isPackaged) return join(localAppData(), 'Clips Studio', 'settings.yaml')
  return join(app.getAppPath(), '..', 'config', 'settings.yaml')
}

export function currentFolder(): DataFolder {
  let settingsText = ''
  try {
    settingsText = readFileSync(settingsPath(), 'utf8')
  } catch {
    // No per-user copy yet (first start): nothing in it can pin the folder.
  }
  return dataFolder({ env: process.env, home: home(), settingsText })
}

/** Where Clips Kitty Editor's own large files are, when they were moved with
 *  the data folder (null: its usual folder). For the editor's environment. */
export function editorData(): string | null {
  return editorDataFolder(currentFolder(), home())
}

/** Why the engine must not start now, or null. Only a moved folder (a
 *  pointer) can be missing: a pinned or default one behaves as it always did. */
export function storageProblem(): { status: string; path: string } | null {
  const folder = currentFolder()
  if (folder.source !== 'pointer' || !folder.path) return null
  const status = storageStatus(folder.path, folder.pointer)
  return status === 'ok' ? null : { status, path: folder.path }
}

function send(channel: string, payload: unknown): void {
  const win = deps?.window()
  if (win && !win.isDestroyed()) win.webContents.send(channel, payload)
}

/** Run the mover (the engine's own executable) with `args`; each JSON line
 *  it prints goes to `onEvent`. Resolves with its exit code. */
function runMover(args: string[], onEvent: (event: Record<string, unknown>) => void): Promise<number> {
  const env: NodeJS.ProcessEnv = { ...process.env, PYTHONIOENCODING: 'utf-8', PYTHONUTF8: '1' }
  delete env.CLIPSKITTY_SCRIPT_HOST
  const child = app.isPackaged
    ? spawn(join(process.resourcesPath, 'backend', 'api.exe'), ['move-storage', ...args], { env, windowsHide: true })
    : spawn('python', ['main.py', 'move-storage', ...args], { cwd: join(app.getAppPath(), '..'), env, windowsHide: true })
  let buffer = ''
  child.stdout?.setEncoding('utf8')
  child.stdout?.on('data', (chunk: string) => {
    buffer += chunk
    let at: number
    while ((at = buffer.indexOf('\n')) >= 0) {
      const line = buffer.slice(0, at).trim()
      buffer = buffer.slice(at + 1)
      if (!line.startsWith('{')) continue
      try {
        onEvent(JSON.parse(line) as Record<string, unknown>)
      } catch {
        // Not one of the mover's lines.
      }
    }
  })
  child.stderr?.on('data', () => undefined)
  return new Promise((resolve) => {
    child.on('error', () => resolve(1))
    child.on('exit', (code) => resolve(code ?? 1))
  })
}

async function getJson(path: string): Promise<Record<string, unknown> | null> {
  try {
    const res = await fetch(`http://127.0.0.1:${deps?.apiPort ?? 8765}${path}`)
    return res.ok ? ((await res.json()) as Record<string, unknown>) : null
  } catch {
    return null
  }
}

/** Let the engine take new work again (the queue, scheduled posts, channel
 *  watch): after a move was called off before the engine stopped, and once
 *  a new folder passed its start test. */
async function resumeEngine(): Promise<void> {
  try {
    await fetch(`http://127.0.0.1:${deps?.apiPort ?? 8765}/storage/location/resume`, {
      method: 'POST',
      headers: { 'X-Clips-Kitty-Session': deps?.secret ?? '' }
    })
  } catch {
    // No engine answering: a new one starts with nothing held.
  }
}

/** After a finished move: what this process and Clips Kitty Editor remember
 *  by path follows the files (the editor's recent projects, the pickers'
 *  last folders), so nothing opens the old copy by mistake. */
async function followTheFiles(source: string, target: string): Promise<void> {
  const olds = [source, ...(readPointer(home())?.previous ?? [])].filter((p) => !sameFolder(p, target))
  for (const folder of editorConfigFolders()) {
    try {
      rewriteRecents(join(folder, 'recents.json'), olds, target)
    } catch {
      // Only a convenience: the editor still lists the project, and the
      // app opens it from the library by id.
    }
  }
  await moveRememberedFolders((folder) => movedPrefix(folder, olds, target))
}

/** A move that switched has passed its start test: the journal says done,
 *  the engine may start new work, and remembered paths follow the files. */
async function confirmSwitch(source: string, target: string): Promise<void> {
  await runMover(['--mark-done'], () => undefined)
  await resumeEngine()
  await followTheFiles(source, target)
}

function sameFolder(a: unknown, b: unknown): boolean {
  if (typeof a !== 'string' || typeof b !== 'string') return false
  const norm = (p: string): string => p.replace(/[\\/]+$/, '').replace(/\//g, '\\').toLowerCase()
  return norm(a) === norm(b)
}

/** After a move: the engine answers, reports the new folder, finds it fine
 *  and sees the same number of clips the mover counted. Up to 3 minutes (a
 *  cold start of the installed engine can take a while). */
async function startTest(target: string, clips: unknown): Promise<boolean> {
  const until = Date.now() + 180_000
  while (Date.now() < until) {
    const health = await getJson('/health')
    if (health) {
      const where = await getJson('/storage/location')
      if (!where) return false
      return (
        sameFolder(where.path, target) &&
        where.status === 'ok' &&
        (clips === null || clips === undefined || where.clips === clips)
      )
    }
    await new Promise((r) => setTimeout(r, 1000))
  }
  return false
}

/** A move that switched before the app was closed (or crashed) gets the
 *  same start test at the next start; on failure it goes back. */
export async function testPendingSwitch(): Promise<void> {
  const journal = readJournal(home())
  if (!movePending(journal, readPointer(home()))) return
  const ok = await startTest(String(journal?.target ?? ''), journal?.clips)
  if (ok) {
    await confirmSwitch(String(journal?.source ?? ''), String(journal?.target ?? ''))
    return
  }
  deps?.stopChildren()
  await runMover(['--undo-switch'], () => undefined)
  notice = { kind: 'went_back', target: String(journal?.target ?? ''), source: String(journal?.source ?? '') }
  deps?.startChildren()
}

/** Ollama and the engine at the app's start. Not while a mover is still
 *  running (the app ended during a move and was opened again): starting on
 *  the old folder then would put new clips and posts there while the mover
 *  switches to the new one. It is asked to stop, the page says so, and the
 *  app starts once it has gone. Not while the moved folder is missing either:
 *  the page shows "can't find its files" and starts them once it is found. */
export function startAtLaunch(): void {
  const h = home()
  if (h && moverRunning(h)) {
    waiting = true
    try {
      writeFileSync(join(h, CANCEL_NAME), 'app_closed', 'utf8')
    } catch {
      // It also stops by itself: it watches the process that started it.
    }
    setTimeout(startAtLaunch, 500)
    return
  }
  clearStaleCancel()
  if (!storageProblem()) {
    deps?.startChildren()
    void testPendingSwitch()
  }
  if (waiting) {
    waiting = false
    send('storage:problem', undefined) // the page asks again how things are
  }
}

/** Why a move can't start now, before the engine is asked to hold new
 *  work: another move is running, or Clips Kitty Editor is exporting. */
async function whyNotNow(): Promise<string | null> {
  if (!deps || moving) return 'busy'
  if (await deps.editorExporting()) return 'exporting'
  return null
}

async function move(target: string): Promise<Record<string, unknown>> {
  // Taken before anything is awaited, so two clicks can't start two moves.
  if (!deps || moving) return { result: 'busy' }
  moving = true
  let blocker: number | null = null
  try {
    if (await deps.editorExporting()) {
      // The engine was told to hold new work (/prepare) and is not being
      // stopped: let it carry on now, or nothing would start until a restart.
      await resumeEngine()
      return { result: 'stopped', reason: 'exporting' }
    }
    blocker = powerSaveBlocker.start('prevent-app-suspension')
    // The editor saves and closes first, then the engine and Ollama stop
    // (they would otherwise hold the files being copied). An editor that is
    // still there could save after its files were copied: nothing is moved.
    clearStaleCancel()
    send('storage:progress', { phase: 'closing' })
    const left = await deps.closeEditor(10000, 60000).catch(() => false)
    const stopped = existsSync(join(home() ?? '', CANCEL_NAME)) // Stop, pressed during the wait
    if (left === false || stopped) {
      clearStaleCancel()
      await resumeEngine()
      return { result: 'stopped', reason: stopped ? 'cancelled' : 'editor_open' }
    }
    send('storage:progress', { phase: 'measure' })
    deps.stopChildren()
    let last: Record<string, unknown> = {}
    // The mover watches this process and stops before switching when it ends.
    const args = ['--to', target, '--parent', String(process.pid)]
    if (app.isPackaged) args.push('--settings', settingsPath())
    const code = await runMover(args, (event) => {
      last = event
      send('storage:progress', event)
    })
    const journal = readJournal(home())
    if (code !== 0 && !movePending(journal, readPointer(home()))) {
      // Stopped before the switch: nothing the app reads changed.
      deps.startChildren()
      return { result: 'stopped', reason: last.reason ?? 'copy_error', detail: last.detail ?? '' }
    }
    send('storage:progress', { phase: 'starting' })
    deps.startChildren()
    const clips = last.clips ?? journal?.clips
    const ok = await startTest(target, clips)
    if (ok) {
      await confirmSwitch(String(readJournal(home())?.source ?? ''), target)
      return { result: 'done', target, clips, not_moved: last.not_moved ?? [], kept: last.kept ?? journal?.kept ?? '' }
    }
    deps.stopChildren()
    await runMover(['--undo-switch'], () => undefined)
    deps.startChildren()
    return { result: 'went_back', target }
  } finally {
    if (blocker !== null) powerSaveBlocker.stop(blocker)
    moving = false
  }
}

/** Before the app starts from `folder` because its own is missing: a move
 *  into `folder` that stopped part way is taken back first, while
 *  storage.json still names the missing folder (core/storage_move.py
 *  forget_partial_in). If that fails, the app still starts: the engine
 *  forgets such a move at its next start (drop_abandoned). */
async function clearPartialCopy(h: string, folder: string): Promise<void> {
  if (!partialCopyIn(readJournal(h), readPointer(h), folder)) return
  moving = true
  try {
    await runMover(['--forget-partial', folder], (event) => {
      if (typeof event.kept === 'string') notice = { kind: 'kept', target: event.kept, source: '' }
    })
  } finally {
    moving = false
  }
}

/** Folders the page may ask to open: only ones the engine or this process
 *  named (the data folder now, a move's target or old folder). */
function openable(path: unknown): boolean {
  if (typeof path !== 'string') return false
  const journal = readJournal(home())
  const allowed = [currentFolder().path, journal?.target, journal?.source].filter(
    (p): p is string => typeof p === 'string'
  )
  return allowed.some((p) => sameFolder(p, path))
}

export function setupStorageMove(options: Deps): void {
  deps = options

  ipcMain.handle('storage:status', async () => {
    const problem = storageProblem()
    const folder = currentFolder()
    if (problem && folder.pointer) {
      lastFound = await findOnOtherDrivesAsync(folder.pointer)
      lastFound.older ??= olderUnderPartial(readJournal(home()), folder.pointer)
    }
    return {
      problem: problem ? { ...problem, found: lastFound?.found ?? null, older: lastFound?.older ?? null } : null,
      notice,
      moving,
      waiting,
      packaged: app.isPackaged
    }
  })

  ipcMain.handle('storage:dismiss-notice', () => {
    notice = null
  })

  ipcMain.handle('storage:pick-folder', async (_event, purpose: unknown) => {
    const title =
      purpose === 'find'
        ? 'Find your Clips Kitty files'
        : purpose === 'existing'
          ? 'Choose your Clips Kitty folder'
          : 'Choose where Clips Kitty keeps its files'
    const result = await dialog.showOpenDialog({ title, properties: ['openDirectory', 'createDirectory'] })
    if (result.canceled || !result.filePaths[0]) return null
    lastPicked = result.filePaths[0]
    return lastPicked
  })

  // Asked before /prepare, so a move that can't start never holds the
  // engine's work in the first place.
  ipcMain.handle('storage:can-move', async () => {
    const why = await whyNotNow()
    return why ? { ok: false, reason: why } : { ok: true }
  })

  ipcMain.handle('storage:move', async (_event, target: unknown) => {
    if (typeof target !== 'string' || !target) return { result: 'stopped', reason: 'copy_error' }
    return move(target)
  })

  ipcMain.handle('storage:stop', () => {
    const h = home()
    if (!h || !moving) return false
    try {
      writeFileSync(join(h, CANCEL_NAME), 'stop', 'utf8')
      return true
    } catch {
      return false
    }
  })

  // After "Use the files in this folder" (the engine wrote the pointer) or
  // "Remove the partial copy": start again from whatever the pointer says.
  ipcMain.handle('storage:restart', async () => {
    if (moving || !deps) return false
    deps.stopChildren()
    deps.startChildren()
    return true
  })

  // The missing screen. Try again: the drive may be back.
  ipcMain.handle('storage:try-again', () => {
    if (storageProblem()) return false
    deps?.startChildren()
    return true
  })

  ipcMain.handle('storage:use-found', async () => {
    const h = home()
    const found = lastFound?.found
    if (!h || !found) return false
    const before = currentFolder().pointer
    repoint(h, before, found, { relocated: true })
    if (storageProblem()) return false
    if (before) await followTheFiles(before.path, found)
    deps?.startChildren()
    return true
  })

  // "Find my files...": a folder the picker just returned. Its marker must
  // be this library's (not an older copy), or another valid library, which
  // the page asks about first ({ confirm: true }).
  ipcMain.handle('storage:use-picked', async (_event, confirmOther: unknown) => {
    const h = home()
    if (!h || !lastPicked) return { ok: false, why: 'none' }
    const verdict = judgeFolder(lastPicked, currentFolder().pointer)
    if (verdict === 'none' || verdict === 'older') return { ok: false, why: verdict }
    if (verdict === 'other' && confirmOther !== true) return { ok: false, why: 'other', path: lastPicked }
    const before = currentFolder().pointer
    const picked = lastPicked
    // The same library under a new path: what it stores follows it.
    repoint(h, before, picked, { relocated: verdict === 'same' })
    if (storageProblem()) return { ok: false, why: 'none' }
    if (before && verdict === 'same') await followTheFiles(before.path, picked)
    deps?.startChildren()
    return { ok: true }
  })

  // The live folder's drive is missing and an older copy of the library is
  // still there (a kept old copy): use it, on the person's word. The newer
  // files on the missing drive are not touched, and Settings can switch
  // back to them when the drive is plugged in again, and here again after
  // that: from now on they are two libraries.
  ipcMain.handle('storage:use-older', async () => {
    const h = home()
    const older = lastFound?.older?.path
    if (!h || !older || moving) return false
    await clearPartialCopy(h, older)
    const pointer = currentFolder().pointer
    const own = forkedFrom(readMarker(older), pointer) && judgeFolder(older, pointer) === 'other'
    if (!own && judgeFolder(older, pointer) !== 'older') return false
    if (!own) fork(older)
    repoint(h, pointer, older)
    if (storageProblem()) return false
    deps?.startChildren()
    return true
  })

  ipcMain.handle('storage:start-empty', async () => {
    const h = home()
    if (!h || moving) return false
    await clearPartialCopy(h, join(h, 'data'))
    startEmpty(h, currentFolder().pointer)
    deps?.startChildren()
    return true
  })

  ipcMain.handle('storage:open-folder', async (_event, path: unknown) => {
    if (!openable(path)) return false
    return (await shell.openPath(String(path))) === ''
  })
}

/** For the quit path: a move in progress is never interrupted by a quit
 *  the app itself starts (the mover keeps the old folder safe either way). */
export function isMoving(): boolean {
  return moving
}

/** The cancel file of an earlier move, if one was left behind. */
function clearStaleCancel(): void {
  const h = home()
  if (!h) return
  const file = join(h, CANCEL_NAME)
  if (existsSync(file)) {
    try {
      unlinkSync(file)
    } catch {
      // The mover removes it at its next start anyway.
    }
  }
}
