// The folder each kind of file picker opened in last time.
//
// Since Electron 43, a file dialog with no defaultPath always opens in the
// Downloads folder instead of the folder Windows remembered. Someone who keeps
// their streams in D:\Videos would otherwise have to walk back there on every
// pick. So each picker remembers the folder of what was chosen, here and in
// userData/picker-folders.json, and opens there next time.
//
// Only folders are kept, never file names. A folder that is gone (or a network
// drive that does not answer quickly) is skipped, and the dialog falls back to
// Electron's own default. Nothing here can stop a picker from opening.
import { app } from 'electron'
import { promises as fsp } from 'node:fs'
import { dirname, isAbsolute, join } from 'node:path'

export type PickerKind = 'video' | 'audio' | 'image' | 'plugin'

const KINDS: readonly PickerKind[] = ['video', 'audio', 'image', 'plugin']
const MAX_PATH_LENGTH = 1024
// fs.promises.stat runs off the main thread, but a disconnected network drive
// can take many seconds to fail. The dialog never waits longer than this.
const STAT_TIMEOUT_MS = 1500

let folders: Partial<Record<PickerKind, string>> | null = null
let writing: Promise<void> = Promise.resolve()
let writeCount = 0

function storePath(): string {
  return join(app.getPath('userData'), 'picker-folders.json')
}

function usable(value: unknown): value is string {
  return typeof value === 'string' && value.length > 0 && value.length <= MAX_PATH_LENGTH && isAbsolute(value)
}

async function load(): Promise<Partial<Record<PickerKind, string>>> {
  if (folders) return folders
  const loaded: Partial<Record<PickerKind, string>> = {}
  try {
    const raw = JSON.parse(await fsp.readFile(storePath(), 'utf8')) as unknown
    if (raw && typeof raw === 'object') {
      for (const kind of KINDS) {
        const value = (raw as Record<string, unknown>)[kind]
        if (usable(value)) loaded[kind] = value
      }
    }
  } catch {
    // Missing or unreadable: start with nothing remembered.
  }
  // A pick may have finished while the file was being read.
  folders = { ...loaded, ...(folders ?? {}) }
  return folders
}

async function isFolder(path: string): Promise<boolean> {
  let timer: NodeJS.Timeout | undefined
  const tooSlow = new Promise<boolean>((resolve) => {
    timer = setTimeout(() => resolve(false), STAT_TIMEOUT_MS)
  })
  try {
    return await Promise.race([
      fsp.stat(path).then(
        (info) => info.isDirectory(),
        () => false
      ),
      tooSlow
    ])
  } finally {
    if (timer) clearTimeout(timer)
  }
}

/** The folder to open the picker in, or undefined for Electron's default. */
export async function lastFolder(kind: PickerKind): Promise<string | undefined> {
  try {
    const folder = (await load())[kind]
    return folder && (await isFolder(folder)) ? folder : undefined
  } catch {
    return undefined
  }
}

/**
 * Remember where `chosen` lives. For a file that is its folder; for a picked
 * folder (the plugin picker) it is the folder around it, so the next pick
 * shows the chosen folder in its parent instead of opening inside it.
 */
export function rememberFolder(kind: PickerKind, chosen: string | null | undefined): void {
  if (!usable(chosen)) return
  const folder = dirname(chosen)
  if (!usable(folder)) return
  void load()
    .then((current) => {
      if (current[kind] === folder) return
      current[kind] = folder
      const snapshot = JSON.stringify(current)
      writing = writing.then(() => save(snapshot)).catch(() => undefined)
    })
    .catch(() => undefined)
}

async function save(text: string): Promise<void> {
  const target = storePath()
  const temp = `${target}.${process.pid}.${++writeCount}.tmp`
  try {
    await fsp.writeFile(temp, text, 'utf8')
    await fsp.rename(temp, target)
  } catch {
    await fsp.rm(temp, { force: true }).catch(() => undefined)
  }
}

/**
 * After the library moved to another folder (Settings > "Where Clips Kitty
 * keeps its files"): every remembered folder that was inside it is moved
 * the same way by `move`, so a picker opens in the new folder, not the old
 * copy. Folders elsewhere are left as they are.
 */
export async function moveRememberedFolders(move: (folder: string) => string): Promise<void> {
  try {
    const current = await load()
    let changed = false
    for (const kind of KINDS) {
      const folder = current[kind]
      if (!folder) continue
      const moved = move(folder)
      if (moved !== folder && usable(moved)) {
        current[kind] = moved
        changed = true
      }
    }
    if (!changed) return
    const snapshot = JSON.stringify(current)
    writing = writing.then(() => save(snapshot)).catch(() => undefined)
    await writing
  } catch {
    // Only a convenience: the picker falls back to its default folder.
  }
}
