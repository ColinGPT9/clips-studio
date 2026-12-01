// Live edits on the project Clips Kitty Editor shows (editor suite step KL).
//
// The engine plans a change (kitty_editor/live.py) and queues it; this file
// fetches the queue with a long poll (POST /editor/live/bridge/poll) and hands
// each job to the editor's own API (host.live_read, host.live_apply), which
// applies it on its UI thread as ONE undo step. The answer goes back with
// POST /editor/live/bridge/done.
//
// - The bridge secret (CLIPS_KITTY_BRIDGE_SECRET, made by index.ts at each
//   start) is shared by this process and the engine only. It is never written
//   to disk, logged or sent to the page or the editor.
// - The editor's token stays here (ED26): the engine never holds it.
// - Every job is checked again here before the editor is called, since the
//   engine is a separate process: the project must be the one shown, the
//   command on the allow-list, and every file it names inside the project's
//   folder or Clips Kitty's data folder (links and junctions followed).
// - Nothing here interprets an edit, and the page gets no new IPC: the page
//   always goes through the engine.
import { realpathSync } from 'node:fs'
import { isAbsolute, win32 } from 'node:path'

/** What the editor shows, as the main process last read it (host.state). */
export interface LiveView {
  projectId: string
  projectDir: string
  /** The editor offers host.live_* ("live" in host.state.features). */
  live: boolean
  ready: boolean
  rev: number | null
  exporting: boolean
}

export interface LiveJob {
  job: string
  project_id: string
  path: string
  method: string
  rev?: number
  command?: unknown
  what?: unknown
}

export interface LiveRefusal {
  code: string
  message: string
  rev?: number
}

export interface LiveDeps {
  apiPort: number
  /** The bridge secret; '' turns live edits off. */
  secret: string
  /** What the editor shows now, or null when none runs. */
  view: () => LiveView | null
  /** One call on the editor's API, on the editor `view` described. */
  call: (method: string, params: Record<string, unknown>, timeoutMs: number) => Promise<{ result?: unknown; error?: string }>
}

// The allow-list (kitty_editor/ops.py ALLOWED_OPS), and the fork's structural
// command, which the engine only sends for its own layout and animation
// changes.
export const ALLOWED_OPS: ReadonlySet<string> = new Set([
  'addClip', 'addClipAtFirstFree', 'addClipsInSequence', 'moveClips', 'trimClip', 'splitClips', 'removeClips',
  'freezeFrame', 'replaceClipMedia', 'matchClip',
  'addTextClip', 'updateClip', 'styleTextRange', 'clearTextStyles',
  'setClipSpeed', 'setClipSpeedCurve',
  'setClipTransform', 'frameClip',
  'setClipKey', 'clearClipKey', 'clearClipKeys', 'setEffectKey', 'clearEffectKey', 'clearEffectKeys', 'setMaskKey',
  'clearMaskKey', 'clearMaskKeys',
  'addTrack', 'removeTrack', 'setTrackFlag',
  'addFont', 'addMedia',
  'batch',
  'kittyPatch'
])
const METHODS: ReadonlySet<string> = new Set(['host.live_read', 'host.live_apply'])
const CODES: ReadonlySet<string> = new Set([
  'not_shown', 'export', 'sheet', 'drag', 'conflict', 'not_allowed', 'path', 'busy', 'timeout', 'failed'
])
const MAX_DEPTH = 8
/** How long the editor may take to answer one job. */
const CALL_MS = 12000
/** How long the engine holds a poll with no job: short, so a switch to
 *  another project reaches it within a few seconds. */
const HOLD_S = 5
/** A poll's own limit. */
const POLL_MS = 15000
const RETRY_MS = 2000

/** A folder as the editor and the engine may each spell it, as one key. */
export function folderKey(path: string): string {
  return path.replace(/\//g, '\\').replace(/\\+$/, '').toLowerCase()
}

/** Whether a command (and every command of a batch, however deep) is on the
 *  allow-list. */
export function allowedCommand(command: unknown, depth = 0): boolean {
  if (depth > MAX_DEPTH || !command || typeof command !== 'object' || Array.isArray(command)) return false
  const op = (command as { op?: unknown }).op
  if (typeof op !== 'string' || !ALLOWED_OPS.has(op)) return false
  if (op === 'batch') {
    const inner = (command as { commands?: unknown }).commands
    return Array.isArray(inner) && inner.length > 0 && inner.every((c) => allowedCommand(c, depth + 1))
  }
  return true
}

/** Every file path a command names: `path` and `$probe` values at any depth. */
export function commandPaths(command: unknown): string[] {
  const found: string[] = []
  const walk = (value: unknown, key: string): void => {
    if (Array.isArray(value)) value.forEach((v) => walk(v, key))
    else if (value && typeof value === 'object') {
      for (const [k, v] of Object.entries(value as Record<string, unknown>)) walk(v, k)
    } else if (typeof value === 'string' && (key === 'path' || key === '$probe')) found.push(value)
  }
  walk(command, '')
  return found
}

/** Where a project's live changes may name files: its own folder (the
 *  32-hex folder under <data>/editor/projects) and Clips Kitty's data folder
 *  (two levels above that). A project folder elsewhere gets only its parent. */
export function rootsOf(projectDir: string): string[] {
  const parts = win32.normalize(projectDir).split('\\').filter((p, i) => p !== '' || i === 0)
  for (let i = parts.length - 1; i >= 2; i--) {
    if (/^[0-9a-f]{32}$/.test(parts[i]) && parts[i - 1].toLowerCase() === 'projects' && parts[i - 2].toLowerCase() === 'editor') {
      return [parts.slice(0, i + 1).join('\\'), parts.slice(0, i - 2).join('\\')]
    }
  }
  return [win32.dirname(win32.normalize(projectDir))]
}

function real(path: string, resolve: (p: string) => string): string {
  try {
    return folderKey(resolve(path))
  } catch {
    return ''
  }
}

/** Whether `path` (links and junctions followed) is inside one of `roots`. */
export function insideRoots(
  path: string,
  roots: string[],
  resolve: (p: string) => string = (p) => realpathSync.native(p)
): boolean {
  if (!path || (!isAbsolute(path) && !win32.isAbsolute(path))) return false
  const target = real(path, resolve)
  if (!target) return false
  return roots.some((root) => {
    const base = real(root, resolve)
    return base !== '' && (target === base || target.startsWith(base + '\\'))
  })
}

/** The refusal a job gets before the editor is called, or null to call it. */
export function checkJob(
  job: LiveJob,
  view: LiveView | null,
  resolve?: (p: string) => string
): LiveRefusal | null {
  if (!view || !view.ready || !view.live || !view.projectId || job.project_id !== view.projectId ||
      folderKey(String(job.path || '')) !== folderKey(view.projectDir)) {
    return { code: 'not_shown', message: 'The editor is not showing this project.' }
  }
  if (!METHODS.has(job.method)) return { code: 'not_allowed', message: 'That is not a live call.' }
  if (job.method === 'host.live_apply') {
    if (typeof job.rev !== 'number' || !allowedCommand(job.command)) {
      return { code: 'not_allowed', message: 'That change is not allowed.' }
    }
    const roots = rootsOf(view.projectDir)
    if (!commandPaths(job.command).every((p) => insideRoots(p, roots, resolve))) {
      return { code: 'path', message: 'That file is outside this project.' }
    }
  }
  return null
}

function codeOf(raw: string): string {
  const snake = raw.replace(/([a-z])([A-Z])/g, '$1_$2').toLowerCase()
  if (snake === 'not_open') return 'not_shown'
  return CODES.has(snake) ? snake : 'failed'
}

/** The editor's answer as the engine takes it: ok with the result, or a
 *  refusal. The editor refuses either with an error line "<code>: <words>"
 *  (as its busy: and notOpen: answers) or with a result {code, message}. */
export function answerOf(answer: { result?: unknown; error?: string }): { ok: true; result: Record<string, unknown> } | { ok: false; error: LiveRefusal } {
  if (answer.error !== undefined) {
    const error = answer.error
    if (error === 'timeout') return { ok: false, error: { code: 'timeout', message: '' } }
    const at = error.indexOf(':')
    const code = at > 0 && /^[A-Za-z_]+$/.test(error.slice(0, at)) ? codeOf(error.slice(0, at)) : 'failed'
    const words = at > 0 ? error.slice(at + 1).trim() : error
    const rev = /\brev(?:ision)?\D{0,3}(\d+)/i.exec(words)
    return { ok: false, error: { code, message: words, ...(rev ? { rev: Number(rev[1]) } : {}) } }
  }
  const result = answer.result
  if (!result || typeof result !== 'object') return { ok: false, error: { code: 'failed', message: '' } }
  const r = result as Record<string, unknown>
  if (typeof r.code === 'string' && r.rev_after === undefined && r.document === undefined) {
    return {
      ok: false,
      error: {
        code: codeOf(r.code),
        message: typeof r.message === 'string' ? r.message : '',
        ...(typeof r.rev === 'number' ? { rev: r.rev } : {})
      }
    }
  }
  return { ok: true, result: r }
}

const sleep = (ms: number): Promise<void> => new Promise((resolve) => setTimeout(resolve, ms))

/** The long-poll loop. Runs for the life of the app; does nothing without a
 *  secret. While no editor runs it waits, and tells the engine once that
 *  nothing is shown any more (the project left the editor). */
export function startLiveBridge(deps: LiveDeps): { stop: () => void } {
  let stopped = false
  if (!deps.secret) return { stop: () => undefined }
  const post = async (route: string, body: unknown, timeoutMs: number): Promise<Record<string, unknown> | null> => {
    try {
      const res = await fetch(`http://127.0.0.1:${deps.apiPort}${route}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-Clips-Kitty-Bridge': deps.secret },
        body: JSON.stringify(body),
        signal: AbortSignal.timeout(timeoutMs)
      })
      if (!res.ok) return null
      return (await res.json().catch(() => null)) as Record<string, unknown> | null
    } catch {
      return null
    }
  }
  const shownOf = (view: LiveView | null): Record<string, unknown> | null =>
    view && view.projectId && view.ready
      ? { project_id: view.projectId, path: view.projectDir, rev: view.rev, ready: view.ready, exporting: view.exporting }
      : null

  const run = async (job: LiveJob): Promise<void> => {
    const view = deps.view()
    const refused = checkJob(job, view)
    let body: Record<string, unknown>
    if (refused) {
      body = { job: job.job, ok: false, error: refused }
    } else {
      const params: Record<string, unknown> =
        job.method === 'host.live_apply'
          ? { path: view!.projectDir, rev: job.rev, job: job.job, command: job.command }
          : { path: view!.projectDir, what: Array.isArray(job.what) ? job.what : ['document'] }
      const answer = answerOf(await deps.call(job.method, params, CALL_MS))
      body = answer.ok ? { job: job.job, ok: true, result: answer.result } : { job: job.job, ok: false, error: answer.error }
    }
    await post('/editor/live/bridge/done', body, 10000)
  }

  void (async () => {
    let told = false
    while (!stopped) {
      const view = deps.view()
      const shown = shownOf(view)
      if (!shown && told) {
        // Nothing shown now: said once (hold 0), then wait for an editor.
        await sleep(RETRY_MS)
        continue
      }
      const answer = await post(
        '/editor/live/bridge/poll',
        { shown, live: !!view?.live, hold: shown ? HOLD_S : 0 },
        POLL_MS
      )
      if (!answer) {
        await sleep(RETRY_MS)
        continue
      }
      told = !shown
      const jobs = Array.isArray(answer.jobs) ? (answer.jobs as LiveJob[]) : []
      for (const job of jobs) {
        if (stopped) break
        if (job && typeof job.job === 'string') await run(job)
      }
    }
  })()
  return {
    stop: () => {
      stopped = true
    }
  }
}
