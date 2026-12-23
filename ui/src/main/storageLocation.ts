// Where Clips Kitty keeps its files (#313), the main process's side.
//
// The engine decides the data folder in core/paths.py; this file answers the
// same question for the parts that run before the engine: Ollama's models
// folder and the "can't find its files" check at start. The rules must match
// core/paths.py exactly (tests/test_ui_storage_location.py runs both on the
// same files):
//
//   CLIPS_STUDIO_DATA_DIR > an absolute paths.data_dir in settings.yaml >
//   storage.json (the folder the person moved to) > the default folder.
//
// Pure functions on node:fs only (no electron import), so the tests can run
// this module under Node directly.
import { randomUUID } from 'node:crypto'
import {
  closeSync,
  existsSync,
  mkdirSync,
  openSync,
  promises as fsp,
  readFileSync,
  readSync,
  renameSync,
  statSync,
  writeFileSync
} from 'node:fs'
import { dirname, isAbsolute, join, win32 } from 'node:path'

export const POINTER_NAME = 'storage.json'
export const MARKER_NAME = '.clips-kitty-data.json'
export const JOURNAL_NAME = 'storage-move.json'
export const CANCEL_NAME = 'storage-move.cancel'
export const LOCK_NAME = 'storage-move.lock'
/** Clips Kitty Editor's own large files (models, voices, sounds) once the data
 *  folder was moved: <data>\editor-data, told to it in this variable. */
export const EDITOR_DATA = 'editor-data'
export const EDITOR_DATA_ENV = 'CLIPS_KITTY_EDITOR_DATA'
/** main.py's exit code when the folder it should use can't be used. */
export const STORAGE_EXIT_CODE = 78

export interface Pointer {
  path: string
  data_id?: string | null
  generation: number
  previous: string[]
  aliases?: string[]
  [key: string]: unknown
}

export interface Marker {
  data_id?: string
  created?: string
  generation?: number
  /** Set when an older copy became a library of its own (fork). */
  forked_from?: { data_id?: string; generation?: number }
}

export type Source = 'env' | 'settings' | 'pointer' | 'default'
export type Status = 'ok' | 'missing' | 'other_library' | 'older_copy'

type Env = Record<string, string | undefined>

function abs(p: string): boolean {
  return isAbsolute(p) || win32.isAbsolute(p)
}

function readJson(file: string): Record<string, unknown> | null {
  try {
    const value = JSON.parse(readFileSync(file, 'utf8')) as unknown
    return value && typeof value === 'object' && !Array.isArray(value) ? (value as Record<string, unknown>) : null
  } catch {
    return null
  }
}

/** The folder storage.json and the move journal live in: CLIPS_KITTY_STORAGE_HOME,
 *  else %LOCALAPPDATA%\Clips Studio for an installed build, else none. */
export function storageHome(env: Env, packaged: boolean, localAppData: string): string | null {
  if (env.CLIPS_KITTY_STORAGE_HOME) return env.CLIPS_KITTY_STORAGE_HOME
  return packaged ? join(localAppData, 'Clips Studio') : null
}

export function readPointer(home: string | null): Pointer | null {
  if (!home) return null
  const value = readJson(join(home, POINTER_NAME))
  if (!value || typeof value.path !== 'string' || !abs(value.path)) return null
  const generation = Number(value.generation ?? 0)
  return {
    ...value,
    path: value.path,
    generation: Number.isFinite(generation) ? generation : 0,
    previous: Array.isArray(value.previous) ? value.previous.filter((p): p is string => typeof p === 'string') : []
  }
}

export function readMarker(folder: string): Marker | null {
  return readJson(join(folder, MARKER_NAME)) as Marker | null
}

export function readJournal(home: string | null): Record<string, unknown> | null {
  return home ? readJson(join(home, JOURNAL_NAME)) : null
}

/** paths.data_dir as settings.yaml writes it, read from its `paths:` block
 *  only (no YAML library in the main process). null when it isn't set. */
export function settingsDataDir(text: string): string | null {
  let inPaths = false
  for (const raw of text.split(/\r?\n/)) {
    if (/^\S/.test(raw)) inPaths = /^paths:\s*(#.*)?$/.test(raw)
    else if (inPaths) {
      const m = /^\s+data_dir:\s*(.*?)\s*(#.*)?$/.exec(raw)
      if (m) {
        let value = m[1]
        if ((value.startsWith('"') && value.endsWith('"')) || (value.startsWith("'") && value.endsWith("'"))) {
          value = value.slice(1, -1)
          if (m[1].startsWith('"')) value = value.replace(/\\\\/g, '\\')
        }
        return value || null
      }
    }
  }
  return null
}

export interface DataFolder {
  path: string | null
  source: Source
  pointer: Pointer | null
}

/** The data folder the engine will use, and what decided it. */
export function dataFolder(opts: { env: Env; home: string | null; settingsText: string }): DataFolder {
  const { env, home, settingsText } = opts
  const pointer = readPointer(home)
  if (env.CLIPS_STUDIO_DATA_DIR) return { path: env.CLIPS_STUDIO_DATA_DIR, source: 'env', pointer }
  const fromSettings = settingsDataDir(settingsText)
  if (fromSettings && abs(fromSettings)) return { path: fromSettings, source: 'settings', pointer }
  if (pointer) return { path: pointer.path, source: 'pointer', pointer }
  return { path: home ? join(home, 'data') : null, source: 'default', pointer }
}

/** Where the bundled Ollama keeps its models. With a pointer (moved, or
 *  moved back): <data>\models, always. Otherwise exactly the rule before the
 *  move existed: the 1.1.3/1.1.4 "Clips Kitty" folder while it holds
 *  manifests, else the default data folder's models. A folder pinned by the
 *  environment or settings.yaml keeps that old rule too, as it always has. */
export function modelsFolder(localAppData: string, folder: DataFolder): string {
  if (folder.source === 'pointer' && folder.path) return join(folder.path, 'models')
  const kittyModels = join(localAppData, 'Clips Kitty', 'data', 'models')
  return existsSync(join(kittyModels, 'manifests')) ? kittyModels : join(localAppData, 'Clips Studio', 'data', 'models')
}

function isDir(p: string): boolean {
  try {
    return statSync(p).isDirectory()
  } catch {
    return false
  }
}

/** The folder to tell the editor to keep its large files in, or null for its
 *  usual one (%LOCALAPPDATA%\com.clipskitty.editor): only when the data
 *  folder is not the default one and a move put <data>\editor-data there.
 *  The same answer as core/paths.moved_editor_data. */
export function editorDataFolder(folder: DataFolder, home: string | null): string | null {
  if (!folder.path || folder.source === 'default') return null
  if (home && sameFolder(folder.path, join(home, 'data'))) return null
  const editor = join(folder.path, EDITOR_DATA)
  return isDir(editor) ? editor : null
}

/** Whether a move switched to its new folder and has not passed its start
 *  test yet. storage.json decides, not only what the journal had time to say:
 *  a stop right after the switch leaves the journal at "copying"
 *  (core/storage_move._settled_journal puts it right). */
export function movePending(journal: Record<string, unknown> | null, pointer: Pointer | null): boolean {
  if (!journal) return false
  if (journal.state === 'switched' || journal.state === 'settings_applied') return true
  return (
    (journal.state === 'copying' || journal.state === 'stopped') &&
    !!pointer &&
    typeof journal.target === 'string' &&
    sameFolder(pointer.path, journal.target) &&
    pointer.data_id === journal.data_id &&
    pointer.generation === Number(journal.generation)
  )
}

/** Whether `folder` holds the partial copy of a move that stopped part way:
 *  the mover's PARTIAL_STATES, not a move that switched. Started from as it
 *  is, it would be a mix of old and half-moved files, and the folder the move
 *  came from could not be picked again. */
export function partialCopyIn(
  journal: Record<string, unknown> | null,
  pointer: Pointer | null,
  folder: string
): boolean {
  return (
    !!journal &&
    ['copying', 'stopped', 'start_failed', 'failed'].includes(String(journal.state)) &&
    !movePending(journal, pointer) &&
    typeof journal.target === 'string' &&
    sameFolder(journal.target, folder)
  )
}

/** The older copy to offer when nothing else was found and a move back was
 *  cut off at its very end: the default folder then carries the new copy's
 *  marker, and the older copy's own is in the journal until the partial copy
 *  is removed. */
export function olderUnderPartial(
  journal: Record<string, unknown> | null,
  pointer: Pointer | null
): { path: string; created?: string } | null {
  const before = journal?.target_marker_before as Marker | undefined
  const target = journal?.target
  if (typeof target !== 'string' || !before || !pointer || !partialCopyIn(journal, pointer, target)) return null
  if (!pointer.data_id || before.data_id !== pointer.data_id || !existsSync(join(target, 'state.db'))) return null
  return { path: target, created: before.created }
}

/** Whether a mover is running for this home: it holds a lock on the first
 *  byte of its lock file for as long as it runs, and Windows then refuses to
 *  read that byte. One is still there when the app ended during a move and
 *  was opened again at once. */
export function moverRunning(home: string | null): boolean {
  if (!home) return false
  let fd: number
  try {
    fd = openSync(join(home, LOCK_NAME), 'r')
  } catch {
    return false // never moved
  }
  try {
    readSync(fd, Buffer.alloc(1), 0, 1, 0)
    return false
  } catch (e) {
    return (e as NodeJS.ErrnoException).code === 'EBUSY'
  } finally {
    closeSync(fd)
  }
}

/** The same answer as core/paths.storage_status. */
export function storageStatus(path: string | null, pointer: Pointer | null): Status {
  if (!pointer || !path) return 'ok'
  if (!isDir(path)) return 'missing'
  const marker = readMarker(path)
  if (!marker) return pointer.data_id ? 'missing' : 'ok'
  if (pointer.data_id && marker.data_id !== pointer.data_id) return 'other_library'
  if (Number(marker.generation ?? 0) < Number(pointer.generation ?? 0)) return 'older_copy'
  return 'ok'
}

function sameFolder(a: string, b: string): boolean {
  const norm = (p: string): string => p.replace(/[\\/]+$/, '').replace(/\//g, '\\').toLowerCase()
  return norm(a) === norm(b)
}

export interface FindResult {
  /** The same library, same generation, on another drive letter. */
  found: string | null
  /** An older copy of this library seen instead (never offered as "Use them"). */
  older: { path: string; created?: string } | null
}

/** An older copy that was used before while the drive was away: it has an id
 *  of its own since (fork), and is offered again the next time. */
export function forkedFrom(marker: Marker | null, pointer: Pointer | null): boolean {
  return !!pointer?.data_id && marker?.forked_from?.data_id === pointer.data_id
}

/** A USB drive that came back under another letter: the same path on every
 *  other letter whose marker has the same data_id AND generation, never one
 *  of the folders the library was moved from. `letters` is for tests. */
export function findOnOtherDrives(pointer: Pointer, letters = 'CDEFGHIJKLMNOPQRSTUVWXYZ'): FindResult {
  const rest = pointer.path.slice(1)
  const candidates: string[] = []
  if (/^[A-Za-z]:/.test(pointer.path)) {
    for (const letter of letters) {
      if (letter.toUpperCase() !== pointer.path[0].toUpperCase()) candidates.push(letter + rest)
    }
  }
  return findAmong(pointer, candidates)
}

/** findOnOtherDrives on a given list of folders (and the pointer's previous
 *  ones, which can only ever be "older"). */
export function findAmong(
  pointer: Pointer,
  candidates: string[],
  markerOf: (folder: string) => Marker | null = readMarker
): FindResult {
  const out: FindResult = { found: null, older: null }
  for (const candidate of [...candidates, ...pointer.previous]) {
    const marker = markerOf(candidate)
    const isPrevious = pointer.previous.some((p) => sameFolder(p, candidate))
    if (marker && isPrevious && !out.older && forkedFrom(marker, pointer)) {
      out.older = { path: candidate, created: marker.created }
      continue
    }
    if (!marker || !pointer.data_id || marker.data_id !== pointer.data_id) continue
    const generation = Number(marker.generation ?? 0)
    if (!isPrevious && generation === pointer.generation && !out.found) out.found = candidate
    else if (generation < pointer.generation && !out.older) out.older = { path: candidate, created: marker.created }
  }
  return out
}

/** Is `folder` a library the person may switch to from the missing screen:
 *  'same' (this library, not older), 'other' (another valid library),
 *  'older' (an older copy of this one) or 'none'. */
export function judgeFolder(folder: string, pointer: Pointer | null): 'same' | 'other' | 'older' | 'none' {
  const marker = readMarker(folder)
  if (!marker || !marker.data_id || !existsSync(join(folder, 'state.db'))) return 'none'
  if (pointer?.data_id && marker.data_id === pointer.data_id) {
    return Number(marker.generation ?? 0) < pointer.generation ? 'older' : 'same'
  }
  return 'other'
}

function writeJsonAtomic(file: string, value: unknown): void {
  mkdirSync(dirname(file), { recursive: true })
  const tmp = `${file}.tmp`
  writeFileSync(tmp, JSON.stringify(value, null, 2), 'utf8')
  renameSync(tmp, file)
}

/** Make the library in `folder` one of its own, as core/storage_move.py
 *  fork_library does. For "Use the older copy": from now on this folder and
 *  the one on the missing drive each get clips the other lacks, so neither is
 *  an older copy that may be copied over, removed or refused. */
export function fork(folder: string): void {
  const marker = readJson(join(folder, MARKER_NAME))
  if (!marker || !marker.data_id) return
  writeJsonAtomic(join(folder, MARKER_NAME), {
    ...marker,
    forked_from: { data_id: marker.data_id, generation: Number(marker.generation ?? 0) },
    data_id: randomUUID(),
    generation: 0
  })
}

/** Point storage.json at `folder` (found on another letter, or picked), the
 *  old path kept in `previous` so it can be found again.
 *
 *  `relocated`: `folder` is this very library under a new path (a renamed
 *  folder, a drive back under another letter), not an older copy or another
 *  library. The old path then also goes in `relocated_from`, and the engine
 *  moves what the library stores (clip paths, editor projects, a kept old
 *  copy's record) onto the new path at its next start
 *  (core/storage_move.settle_relocated). */
export function repoint(
  home: string,
  pointer: Pointer | null,
  folder: string,
  opts: { relocated?: boolean } = {}
): Pointer {
  const marker = readMarker(folder)
  const previous = [...(pointer ? [pointer.path] : []), ...(pointer?.previous ?? [])].filter(
    (p, i, all) => !sameFolder(p, folder) && all.findIndex((q) => sameFolder(q, p)) === i
  )
  const earlier = Array.isArray(pointer?.relocated_from)
    ? (pointer.relocated_from as unknown[]).filter((p): p is string => typeof p === 'string')
    : []
  const relocatedFrom = opts.relocated
    ? [...(pointer ? [pointer.path, ...(pointer.aliases ?? [])] : []), ...earlier].filter(
        (p, i, all) => !sameFolder(p, folder) && all.findIndex((q) => sameFolder(q, p)) === i
      )
    : []
  const next: Pointer = {
    ...(pointer ?? {}),
    version: 1,
    path: folder,
    data_id: marker?.data_id ?? null,
    generation: Number(marker?.generation ?? 0),
    previous,
    aliases: [folder],
    moved_at: new Date().toISOString()
  }
  delete next.relocated_from
  if (relocatedFrom.length) next.relocated_from = relocatedFrom
  writeJsonAtomic(join(home, POINTER_NAME), next)
  return next
}

/** "Start with an empty library": a new folder in the home (the default one
 *  unless it holds an older copy of a library), the missing folder kept in
 *  `previous`. The engine gives it its marker when it starts. */
export function startEmpty(home: string, pointer: Pointer | null, now = new Date()): string {
  let folder = join(home, 'data')
  if (readMarker(folder)) {
    const stamp = now.toISOString().slice(0, 16).replace(/[-:T]/g, '')
    folder = join(home, `library-${stamp}`)
  }
  mkdirSync(folder, { recursive: true })
  const previous = [...(pointer ? [pointer.path] : []), ...(pointer?.previous ?? [])]
  writeJsonAtomic(join(home, POINTER_NAME), {
    version: 1,
    path: folder,
    data_id: null,
    generation: 0,
    previous,
    aliases: [folder],
    moved_at: now.toISOString()
  })
  return folder
}

/** `value` moved onto `newRoot` when it is one of the `olds` folders or
 *  inside one (either slash, any case), else unchanged. The same boundary
 *  rule as core/paths.rewrite_prefix: C:\data never matches C:\data2. */
export function movedPrefix(value: string, olds: string[], newRoot: string): string {
  const norm = (p: string): string => p.replace(/\//g, '\\').replace(/\\+$/, '')
  const v = norm(value)
  const root = norm(newRoot)
  for (const old of olds) {
    const o = norm(old)
    if (!o) continue
    if (v.toLowerCase() === o.toLowerCase()) return root
    if (v.toLowerCase().startsWith(`${o.toLowerCase()}\\`)) return root + v.slice(o.length)
  }
  return value
}

/** Clips Kitty Editor's recent projects (its recents.json: a list of
 *  { path, ... }) moved with the library, so opening one opens the project
 *  in the new folder and not the old copy. Returns how many changed. */
export function rewriteRecents(file: string, olds: string[], newRoot: string): number {
  let list: unknown
  try {
    list = JSON.parse(readFileSync(file, 'utf8'))
  } catch {
    return 0
  }
  if (!Array.isArray(list)) return 0
  let changed = 0
  const next = list.map((entry: unknown) => {
    if (!entry || typeof entry !== 'object') return entry
    const path = (entry as Record<string, unknown>).path
    if (typeof path !== 'string') return entry
    const moved = movedPrefix(path, olds, newRoot)
    if (moved === path) return entry
    changed++
    return { ...(entry as Record<string, unknown>), path: moved }
  })
  if (changed) writeJsonAtomic(file, next)
  return changed
}

/** findOnOtherDrives without ever holding up the window: every marker is
 *  read off the main thread and a drive letter that does not answer within
 *  `timeoutMs` (a disconnected network drive) counts as not there. */
export async function findOnOtherDrivesAsync(
  pointer: Pointer,
  letters = 'CDEFGHIJKLMNOPQRSTUVWXYZ',
  timeoutMs = 1500
): Promise<FindResult> {
  const rest = pointer.path.slice(1)
  const candidates: string[] = []
  if (/^[A-Za-z]:/.test(pointer.path)) {
    for (const letter of letters) {
      if (letter.toUpperCase() !== pointer.path[0].toUpperCase()) candidates.push(letter + rest)
    }
  }
  const all = [...candidates, ...pointer.previous]
  const markers = await Promise.all(
    all.map(async (folder) => {
      let timer: NodeJS.Timeout | undefined
      const late = new Promise<null>((resolve) => {
        timer = setTimeout(() => resolve(null), timeoutMs)
      })
      try {
        const read = fsp.readFile(join(folder, MARKER_NAME), 'utf8').then(
          (text) => {
            const value = JSON.parse(text) as unknown
            return value && typeof value === 'object' ? (value as Marker) : null
          },
          () => null
        )
        return await Promise.race([read, late])
      } catch {
        return null
      } finally {
        if (timer) clearTimeout(timer)
      }
    })
  )
  const known = new Map(all.map((folder, i) => [folder, markers[i]]))
  return findAmong(pointer, candidates, (folder) => known.get(folder) ?? null)
}
