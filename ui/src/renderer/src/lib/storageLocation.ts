// Where Clips Kitty keeps its files (Settings, #313): the words people see
// and the state of a move, shared by the Settings card and the full-window
// screens in StorageGate. The work is done by the main process
// (ui/src/main/storageMove.ts) and the engine (server/storage_api.py).
import { t } from './i18n'
import type { StorageBusy, StorageCheck } from './api'

export const gb = (bytes: number | null | undefined): string =>
  bytes === null || bytes === undefined ? '' : `${(bytes / 1e9).toFixed(1)} GB`

function fill(text: string, values: Record<string, string>): string {
  return text.replace(/\{(\w+)\}/g, (_m, k: string) => values[k] ?? '')
}

/** The day of a stored time (the engine writes UTC, "2026-12-19T01:05:00+00:00")
 *  as this PC's own date, YYYY-MM-DD. Text that is not a time is cut to its
 *  first 10 characters, as before. */
export function localDay(iso: string | null | undefined): string {
  if (!iso) return ''
  const when = new Date(iso)
  if (Number.isNaN(when.getTime())) return iso.slice(0, 10)
  const two = (n: number): string => String(n).padStart(2, '0')
  return `${when.getFullYear()}-${two(when.getMonth() + 1)}-${two(when.getDate())}`
}

/** "about 9 minutes" style, from the engine's [low, high] seconds. */
export function durationText(seconds: [number, number] | null | undefined): string {
  if (!seconds) return ''
  const [low, high] = seconds.map((s) => Math.max(1, Math.round(s / 60)))
  if (high <= 1) return t('less than a minute')
  if (low === high) return fill(t('about {n} minutes'), { n: String(low) })
  return fill(t('{low} to {high} minutes'), { low: String(low), high: String(high) })
}

/** A folder of the library itself that can't be read: moved without it, its
 *  files would be missing. */
function unreadableText(name: string | undefined): string {
  return fill(
    t('Clips Kitty can\'t read "{name}" in its own folder, so nothing was moved. Check that you can open it in File Explorer, or restart the PC, then try again.'),
    { name: name || '' }
  )
}

/** One plain sentence for a folder the engine refused. */
export function refusalText(answer: StorageCheck): string {
  const drive = answer.drive || t('That drive')
  switch (answer.reason) {
    case 'same':
      return t('Clips Kitty already keeps its files here.')
    case 'nested':
      return t('Pick a folder outside the one Clips Kitty uses now.')
    case 'install':
      return t('That is where Clips Kitty itself is installed. Pick another folder.')
    case 'windows':
      return t('Windows uses that folder. Pick another one.')
    case 'appdata':
      return t('That folder is inside AppData, where Windows keeps app files. Pick a folder outside AppData, for example on another drive.')
    case 'home':
      return t('Clips Kitty keeps its own settings in that folder. Pick a folder outside it, for example on another drive.')
    case 'cloud':
      return t('OneDrive and other synced folders can upload every video and remove files from this PC. Pick a folder outside them.')
    case 'network':
      return t('Network drives are too slow and can damage the library. Pick a drive in or plugged into this PC.')
    case 'fat32':
      return t("That drive can't hold files over 4 GB (FAT32). Pick another drive.")
    case 'not_writable':
      return t("Clips Kitty can't write there. Pick another folder.")
    case 'no_space':
      return fill(t('{drive} needs {need} free and has {free}.'), {
        drive,
        need: gb(answer.need_bytes),
        free: gb(answer.free_bytes)
      })
    case 'not_empty':
      return t('Pick an empty folder.')
    case 'downloads':
      return t('Windows can clean up old files in Downloads by itself. Pick another folder.')
    case 'partial_left':
      return t('An earlier move stopped part way. Carry on with it or remove the partial copy first.')
    case 'unreadable':
      return unreadableText(answer.detail)
    default:
      return t("Clips Kitty can't use that folder. Pick another one.")
  }
}

/** "Wait for these to finish first: ..." */
export function busyText(busy: StorageBusy[]): string {
  const parts = busy.map((b) => {
    const n = String(b.count)
    switch (b.what) {
      case 'jobs':
        return fill(t('{n} video(s) in the queue'), { n })
      case 'voiceover':
        return t('a voice-over being made')
      case 'thumbnail':
        return t('a thumbnail being made')
      case 'animation':
        return t('an animation being made')
      case 'uploads':
        return fill(t('{n} post(s) uploading'), { n })
      case 'campaigns':
        return t('Clipto Mining joining a campaign or putting a link in')
      case 'model_download':
        return t('an AI model downloading')
      case 'speech_download':
        return t('the speech model downloading')
      case 'exports':
        return fill(t('{n} export(s)'), { n })
      case 'elsewhere':
        return t('Clips Kitty is still running somewhere else with these files')
      default:
        return ''
    }
  })
  if (busy.length === 1 && busy[0].what === 'elsewhere') {
    return t('Clips Kitty is still running somewhere else with these files. Close it first.')
  }
  return `${t('Wait for these to finish first:')} ${parts.filter(Boolean).join(', ')}.`
}

/** A copy error that was really a full drive (a journal written before the
 *  mover named it "no_space" on every path). */
export function isNoSpace(detail: string | undefined): boolean {
  return /errno 28|no space left|not enough space|disk is full|winerror 112|winerror 39/i.test(detail || '')
}

/** Why a move stopped, in one sentence. `target` names the drive. */
export function stopText(reason: string | undefined, detail: string | undefined, target: string): string {
  const drive = /^[A-Za-z]:/.test(target) ? target.slice(0, 2) : t('The drive')
  const why = reason === 'copy_error' && isNoSpace(detail) ? 'no_space' : reason
  switch (why) {
    case 'cancelled':
      return t('You stopped the move. Your files are where they were.')
    case 'app_closed':
      return t('Clips Kitty was closed during the move, so it stopped. Your files are where they were.')
    case 'busy':
      return t('A move is already running.')
    case 'partial_left':
      return t('An earlier move stopped part way. Carry on with it or remove the partial copy first.')
    case 'no_space':
      return fill(
        t('{drive} ran out of space. Free up space on it and press Carry on, or remove the partial copy and pick another drive.'),
        { drive }
      )
    case 'unplugged':
      return fill(t('{drive} was unplugged.'), { drive })
    case 'source_unplugged': // the drive the files are on now: `detail` is its folder
      return fill(t('{drive} was unplugged.'), {
        drive: /^[A-Za-z]:/.test(detail || '') ? (detail || '').slice(0, 2) : t('The drive')
      })
    case 'in_use':
      return fill(t('A file was in use: {name}. Close other programs and press Carry on.'), {
        name: (detail || '').split('/').pop() || ''
      })
    case 'in_use_elsewhere':
      return t('Clips Kitty is still running somewhere else with these files. Close it first.')
    case 'exporting':
      return t('Clips Kitty Editor is exporting. Wait for it to finish, then try again.')
    case 'editor_open':
      return t('Clips Kitty Editor is still open, so nothing was moved. Close the editor, then try again.')
    case 'refused':
      return t("Clips Kitty can't use that folder. Pick another one.")
    case 'unreadable':
      return unreadableText(detail)
    case 'verify_failed':
      return t('A copied file did not match the original, so nothing was switched. Your files are where they were.')
    default:
      return t('The move stopped. Your files are where they were.')
  }
}

/** After Carry on: where copied files went whose originals were gone. */
export function keptText(folder: string): string {
  return fill(t('Files that were no longer in your library are kept in {folder}.'), { folder })
}

/** `value` moved from `oldRoot` to `newRoot` when it is inside it (the
 *  export folder, if someone pointed it inside the data folder). */
export function movedPath(value: string, oldRoot: string, newRoot: string): string {
  const norm = (p: string): string => p.replace(/\//g, '\\').replace(/\\+$/, '')
  const v = norm(value)
  const o = norm(oldRoot)
  if (!o) return value
  if (v.toLowerCase() === o.toLowerCase()) return norm(newRoot)
  if (v.toLowerCase().startsWith(`${o.toLowerCase()}\\`)) return norm(newRoot) + v.slice(o.length)
  return value
}

// ---- the move in progress, for StorageGate's full-window screens ----------

export interface MoveState {
  phase: 'idle' | 'moving' | 'done' | 'stopped' | 'went_back'
  source: string
  target: string
  bytes: number
  /** The confirm's [low, high] seconds, so the progress screen can say why
   *  when it takes longer than that. */
  seconds: [number, number] | null
  /** Moving back into the default folder. */
  toDefault: boolean
  progress: Record<string, unknown> | null
  result: StorageMoveResult | null
}

let state: MoveState = {
  phase: 'idle',
  source: '',
  target: '',
  bytes: 0,
  seconds: null,
  toDefault: false,
  progress: null,
  result: null
}
const listeners = new Set<() => void>()

function set(next: Partial<MoveState>): void {
  state = { ...state, ...next }
  listeners.forEach((l) => l())
}

export function moveState(): MoveState {
  return state
}

export function subscribeMove(listener: () => void): () => void {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

/** Start the move: the page must already have had an empty busy list from
 *  /storage/location/prepare. Resolves when it is done, stopped or went back. */
export async function startMove(
  source: string,
  target: string,
  bytes: number,
  more: { seconds?: [number, number] | null; toDefault?: boolean } = {}
): Promise<void> {
  const storage = window.studio.storage
  if (!storage) return
  set({
    phase: 'moving',
    source,
    target,
    bytes,
    seconds: more.seconds ?? null,
    toDefault: !!more.toDefault,
    progress: null,
    result: null
  })
  const off = storage.onProgress((event) => set({ progress: event }))
  try {
    const result = await storage.move(target)
    if (result.result === 'done') {
      // An export folder pointed inside the old folder follows the files.
      const saved = localStorage.getItem('export-folder')
      if (saved) localStorage.setItem('export-folder', movedPath(saved, source, target))
    }
    set({
      phase: result.result === 'done' ? 'done' : result.result === 'went_back' ? 'went_back' : 'stopped',
      result
    })
  } finally {
    off()
  }
}

export function closeMove(): void {
  set({ phase: 'idle', progress: null, result: null })
}

// ---- the way to the Settings card -------------------------------------------

const CARD_KEY = 'storage-location-card'
export const STORAGE_CARD_EVENT = 'open-storage-location'

/** Open Settings at "Where Clips Kitty keeps its files" (the Dashboard's
 *  Storage line, the Storage clean-up card, OK after a move stopped). Kept
 *  in sessionStorage too, so it survives the reload after a move. */
export function openStorageCard(): void {
  try {
    sessionStorage.setItem(CARD_KEY, '1')
  } catch {
    // no sessionStorage: the event below still opens it
  }
  window.dispatchEvent(new Event('open-settings'))
  window.dispatchEvent(new Event(STORAGE_CARD_EVENT))
}

/** Whether the card was asked for (the app starts on Settings then). */
export function storageCardWanted(): boolean {
  try {
    return sessionStorage.getItem(CARD_KEY) === '1'
  } catch {
    return false
  }
}

/** The same, and forget the ask: the card has been shown. */
export function takeStorageCard(): boolean {
  const wanted = storageCardWanted()
  try {
    sessionStorage.removeItem(CARD_KEY)
  } catch {
    // nothing kept
  }
  return wanted
}

/** "1,240 of 12,500 files" for the progress screen. */
export function filesText(done: number, total: number): string {
  const n = (v: number): string => v.toLocaleString()
  return fill(t('{done} of {total} files'), { done: n(done), total: n(total) })
}

/** "about 3 minutes left", or '' when there is no estimate yet. */
export function leftText(seconds: unknown): string {
  if (typeof seconds !== 'number') return ''
  const minutes = Math.max(1, Math.round(seconds / 60))
  if (seconds < 45) return t('less than a minute left')
  return minutes === 1 ? t('about 1 minute left') : fill(t('about {n} minutes left'), { n: String(minutes) })
}
