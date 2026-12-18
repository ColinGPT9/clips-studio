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
import {
  CANCEL_NAME,
  dataFolder,
  findOnOtherDrives,
  judgeFolder,
  readJournal,
  repoint,
  startEmpty,
  storageHome,
  storageStatus,
  type DataFolder,
  type FindResult
} from './storageLocation'

interface Deps {
  window: () => BrowserWindow | null
  apiPort: number
  startChildren: () => void
  stopChildren: () => void
  closeEditor: (waitMs: number) => Promise<void>
  editorExporting: () => Promise<boolean>
}

let deps: Deps | null = null
let moving = false
let lastFound: FindResult | null = null
let lastPicked: string | null = null
/** Set when the app couldn't start from a new folder and went back. */
let notice: { kind: 'went_back'; target: string; source: string } | null = null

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
  const state = journal?.state
  if (state !== 'switched' && state !== 'settings_applied') return
  const ok = await startTest(String(journal?.target ?? ''), journal?.clips)
  if (ok) {
    await runMover(['--mark-done'], () => undefined)
    return
  }
  deps?.stopChildren()
  await runMover(['--undo-switch'], () => undefined)
  notice = { kind: 'went_back', target: String(journal?.target ?? ''), source: String(journal?.source ?? '') }
  deps?.startChildren()
}

async function move(target: string): Promise<Record<string, unknown>> {
  if (!deps || moving) return { result: 'busy' }
  if (await deps.editorExporting()) return { result: 'stopped', reason: 'exporting' }
  moving = true
  const blocker = powerSaveBlocker.start('prevent-app-suspension')
  try {
    // The editor saves and closes first, then the engine and Ollama stop
    // (they would otherwise hold the files being copied).
    await deps.closeEditor(10000).catch(() => undefined)
    deps.stopChildren()
    let last: Record<string, unknown> = {}
    const args = ['--to', target]
    if (app.isPackaged) args.push('--settings', settingsPath())
    const code = await runMover(args, (event) => {
      last = event
      send('storage:progress', event)
    })
    if (code !== 0) {
      // Stopped before the switch: nothing the app reads changed.
      deps.startChildren()
      return { result: 'stopped', reason: last.reason ?? 'copy_error', detail: last.detail ?? '' }
    }
    send('storage:progress', { phase: 'starting' })
    deps.startChildren()
    const ok = await startTest(target, last.clips)
    if (ok) {
      await runMover(['--mark-done'], () => undefined)
      return { result: 'done', target, clips: last.clips, not_moved: last.not_moved ?? [] }
    }
    deps.stopChildren()
    await runMover(['--undo-switch'], () => undefined)
    deps.startChildren()
    return { result: 'went_back', target }
  } finally {
    powerSaveBlocker.stop(blocker)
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

  ipcMain.handle('storage:status', () => {
    const problem = storageProblem()
    const folder = currentFolder()
    if (problem && folder.pointer) lastFound = findOnOtherDrives(folder.pointer)
    return {
      problem: problem ? { ...problem, found: lastFound?.found ?? null, older: lastFound?.older ?? null } : null,
      notice,
      moving,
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

  ipcMain.handle('storage:use-found', () => {
    const h = home()
    const found = lastFound?.found
    if (!h || !found) return false
    repoint(h, currentFolder().pointer, found)
    if (storageProblem()) return false
    deps?.startChildren()
    return true
  })

  // "Find my files...": a folder the picker just returned. Its marker must
  // be this library's (not an older copy), or another valid library, which
  // the page asks about first ({ confirm: true }).
  ipcMain.handle('storage:use-picked', (_event, confirmOther: unknown) => {
    const h = home()
    if (!h || !lastPicked) return { ok: false, why: 'none' }
    const verdict = judgeFolder(lastPicked, currentFolder().pointer)
    if (verdict === 'none' || verdict === 'older') return { ok: false, why: verdict }
    if (verdict === 'other' && confirmOther !== true) return { ok: false, why: 'other', path: lastPicked }
    repoint(h, currentFolder().pointer, lastPicked)
    if (storageProblem()) return { ok: false, why: 'none' }
    deps?.startChildren()
    return { ok: true }
  })

  ipcMain.handle('storage:start-empty', () => {
    const h = home()
    if (!h) return false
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
export function clearStaleCancel(): void {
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
