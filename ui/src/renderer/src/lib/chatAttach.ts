/** AI Chat's "Attach a video": the chip, the status lines and the watch of a
 *  clipping run started from the chat.
 *
 *  A video is attached with the paperclip (the native file dialog) or a drop
 *  on the panel. What is attached is a path on this PC: nothing is uploaded.
 *  The engine checks it (POST /agent/attachment, then again in /agent/chat)
 *  and decides what to do with it (server/attachments.py).
 *
 *  The labels, the placeholder, "Clip this video" for an empty message and
 *  the status lines rewritten in place come from Clips Kitty Fire Kitty, the
 *  web version (hosted/chatRun.ts there): madeLine and sayRunStatus are its
 *  own. The desktop never uploads, so none of its upload code is here.
 *
 *  A clipping run outlives the ask by minutes or tens of minutes, so it is
 *  watched here, outside any page: the job's own WebSocket events (folded
 *  with the processing bar's applyEvent), and GET /jobs/{id} every 5 s while
 *  a run is unfinished, because events can be dropped. New chat empties the
 *  runs, which stops the watch; the job itself goes on in the queue.
 *
 *  No React, no imports but the chat store and the job progress fold, so
 *  tests run it under Node. */
import {
  chatState,
  updateChat,
  type AttachedRun,
  type AttachedVideo,
  type ChatTurn
} from './assistantChat'
import { applyEvent, emptyProgress, etaSeconds } from './jobProgress'
import type { StudioEvent } from './types'

type Tr = (s: string) => string
const same: Tr = (s) => s

/** What the engine says about an attached file (api.checkAttachment). */
export interface AttachCheck {
  name: string
  seconds: number
  width: number
  height: number
}

/** What /agent/chat did with it (api.AttachmentOutcome). */
export interface AttachOutcome {
  state: 'queued' | 'already' | 'inqueue' | 'edit' | 'refused' | 'unused'
  name: string
  seconds: number
  job_id?: number
  video_id?: string
  clips?: number
  shape?: string
  reason?: string
}

/** The calls the watch makes, set once by the panel (tests set fakes). */
export interface AttachDeps {
  /** GET /jobs/{id}. Throws an Error starting "404" when the job is gone. */
  fetchJob: (jobId: number) => Promise<{ status: string; error?: string | null; video_id?: string | null }>
  /** The Shorts a video has (its clips with a file, less 16:9 Longform ones). */
  countShorts?: (videoId: string) => Promise<number>
  /** The Stop button: takes the run's job out of the queue, or cancels
   *  it while it runs (the Queue page's own routes). */
  stopJob?: (run: AttachedRun) => Promise<void>
  /** t(), for the lines. */
  tr?: Tr
}

let deps: AttachDeps | null = null

export function configureAttach(next: AttachDeps | null): void {
  deps = next
}

const tr = (s: string): string => (deps?.tr ?? same)(s)

// ---- the words ------------------------------------------------------------------

/** Whole minutes, at least 1. */
export function minutesOf(seconds: number): number {
  return Math.max(1, Math.round((Number(seconds) || 0) / 60))
}

/** "Made 4 Shorts from a 12-minute video." (one Short reads "1 Short"). */
export function madeLine(shorts: number, minutes: number, t: Tr = same): string {
  const n = Math.max(0, Math.round(Number(shorts) || 0))
  const m = Math.max(1, Math.round(Number(minutes) || 0))
  return (n === 1 ? t('Made 1 Short from a {m}-minute video.') : t('Made {n} Shorts from a {m}-minute video.'))
    .replace('{n}', String(n))
    .replace('{m}', String(m))
}

/** The chip's length: "45 s" under a minute, else "12 min". */
export function lengthLabel(seconds: number, t: Tr = same): string {
  const s = Number(seconds) || 0
  if (s <= 0) return ''
  if (s < 59.5) return t('{n} s').replace('{n}', String(Math.max(1, Math.round(s))))
  return t('{n} min').replace('{n}', String(minutesOf(s)))
}

/** A path's file name (text only). */
export function nameOf(path: string): string {
  return String(path ?? '').split(/[\\/]/).pop() ?? ''
}

/** The first sentence of a job's error, at most 200 characters. */
export function firstSentence(text: string): string {
  const words = String(text ?? '').replace(/\s+/g, ' ').trim()
  const m = /^.*?[.!?](?=\s|$)/.exec(words)
  return (m ? m[0] : words).slice(0, 200)
}

/** What a run's line says now. Running: the stage, the percent and, once
 *  there is an estimate, the time left. */
export function runLine(run: AttachedRun, now: number, t: Tr = same): string {
  const name = run.name
  switch (run.status) {
    case 'queued':
      return t('{name} is waiting in the queue.').replace('{name}', () => name)
    case 'cancelled':
      return t('The run stopped.')
    case 'gone':
      return t('The run stopped. The video is no longer in the queue.')
    case 'failed':
      return `${t('The run failed.')} ${t('Open the Queue page for the details.')}`
    case 'done':
      return madeLine(0, minutesOf(run.seconds), t)
  }
  const p = run.progress
  const pct = Math.floor(Math.min(0.99, Math.max(0, p.fraction)) * 100)
  let line = t('Making Shorts from {name}: {stage}, {pct}%')
    .replace('{stage}', () => t(p.label || 'Starting…'))
    .replace('{pct}', String(pct))
    .replace('{name}', () => name)
  const left = minutesLeft(p, now)
  if (left === 0) line += t(', almost done')
  else if (left !== null) line += t(', about {n} min left').replace('{n}', String(left))
  return line
}

/** The minutes left for a running line: null with no estimate yet, 0 for
 *  "almost done" (under 90 s, and past the middle: early on a short video
 *  the estimate is too rough to promise that). */
function minutesLeft(p: AttachedRun['progress'], now: number): number | null {
  const eta = etaSeconds(p, now)
  if (eta === null) return null
  if (eta < 90 && p.fraction >= 0.6) return 0
  return Math.max(1, Math.ceil(eta / 60))
}

/** The parts of a running line whose change is worth saying: the stage, the
 *  10% step and the minutes left. Everything else waits (screen readers). */
function runKey(run: AttachedRun, now: number): string {
  if (run.status !== 'running') return run.status
  const left = String(minutesLeft(run.progress, now))
  return `running|${run.progress.label}|${Math.floor(Math.min(0.99, run.progress.fraction) * 10)}|${left}`
}

// ---- the status lines ---------------------------------------------------------------

/** One status line in AI Chat, written again in place under the same id. */
export function sayRunStatus(id: string, text: string, extra: Partial<ChatTurn> = {}): void {
  updateChat((now) => {
    const at = now.turns.findIndex((turn) => turn.runStatus === id)
    if (at < 0) return { turns: [...now.turns, { role: 'assistant', text, runStatus: id, ...extra }] }
    const was = now.turns[at]
    if (was.text === text && Object.keys(extra).every((k) => was[k as keyof ChatTurn] === extra[k as keyof ChatTurn]))
      return {}
    const turns = now.turns.slice()
    turns[at] = { ...was, text, ...extra }
    return { turns }
  })
}

/** A video's status line moved under the reply that came with it: the line
 *  is the newest word on the run, so a reply's "I'll let you know" never sits
 *  under "The run stopped." (bb X1). The model reads the turns in this order. */
export function runStatusLast(id: string): void {
  updateChat((now) => {
    const at = now.turns.findIndex((turn) => turn.runStatus === id)
    if (at < 0 || at === now.turns.length - 1) return {}
    const turns = now.turns.slice()
    const [line] = turns.splice(at, 1)
    return { turns: [...turns, line] }
  })
}

/** A status line taken away (the ask failed before the engine answered). */
export function dropRunStatus(id: string): void {
  updateChat((now) => ({ turns: now.turns.filter((turn) => turn.runStatus !== id) }))
}

/** The status lines so far, for tests. */
export function runStatusLines(): string[] {
  return chatState()
    .turns.filter((turn) => turn.runStatus)
    .map((turn) => turn.text)
}

// ---- the chip --------------------------------------------------------------------------

let attachSeq = 0

/** Attach a file: the chip shows it as being checked, then as the engine
 *  read it, or the engine's reason it can't be used. A second attach
 *  replaces the first (one video per message). True when it was attached. */
export async function attachPath(
  path: string,
  check: (path: string) => Promise<AttachCheck>,
  note: { text: string; warn: boolean } | null = null
): Promise<boolean> {
  const seq = ++attachSeq
  const name = nameOf(path)
  const checking: AttachedVideo = { path, name, seconds: 0, width: 0, height: 0, checking: true }
  updateChat({ attached: checking, attachNote: note })
  // Still this attach: not replaced, removed or cleared by New chat meanwhile.
  const current = (): boolean => seq === attachSeq && chatState().attached === checking
  try {
    const got = await check(path)
    if (!current()) return false
    updateChat({
      attached: {
        path,
        name: got.name || name,
        seconds: Number(got.seconds) || 0,
        width: Number(got.width) || 0,
        height: Number(got.height) || 0,
        checking: false
      }
    })
    return true
  } catch (e) {
    if (!current()) return false
    const why = e instanceof Error && e.message ? tr(e.message) : tr('Clips Kitty could not check that file.')
    updateChat({ attached: null, attachNote: { text: why, warn: true } })
    return false
  }
}

/** The chip's ×. */
export function removeAttached(): void {
  attachSeq += 1
  updateChat({ attached: null, attachNote: null })
}

// ---- what the engine did with it -----------------------------------------------------------

let lineSeq = 0

/** A new status line's id, for one send with a video attached. */
export function newLineId(): string {
  lineSeq += 1
  return `attach-${Date.now().toString(36)}-${lineSeq}`
}

/** Under the final line of a video that has Shorts: an example that fills
 *  the box, for effects on them (the animation tools). */
export const EFFECT_EXAMPLE = 'Add a HyperFrames animation to these clips'

/** The engine's answer to a send with a video: the status line, the run
 *  to watch, the chip back when it went unused. `sent` is what was attached.
 *  'edit' is left to the caller, which opens the editor (openEditorLine). */
export function takeOutcome(line: string, sent: AttachedVideo, out: AttachOutcome | undefined): void {
  const name = out?.name || sent.name
  const seconds = Number(out?.seconds) || sent.seconds
  if (!out || out.state === 'unused') {
    // The model only answered. The line says that no run started, so a reply
    // that says one did is not the last word (bb X1: gemma4:e4b wrote "This
    // job is running" with nothing queued). The next message still carries
    // the video.
    sayRunStatus(line, tr('No run was started for {name}.').replace('{name}', () => name))
    if (!chatState().attached) updateChat({ attached: { ...sent, checking: false } })
    return
  }
  if (out.state === 'refused') {
    sayRunStatus(line, tr(out.reason || 'Clips Kitty could not use that file.'))
    return
  }
  if (out.state === 'inqueue') {
    // Sent again while its run waits or goes: nothing new was queued.
    sayRunStatus(line, tr('{name} is already in the queue.').replace('{name}', () => name))
    return
  }
  if (out.state === 'already') {
    const n = Math.max(0, Number(out.clips) || 0)
    const text = (n === 0
      ? tr('Clips Kitty went through this video before and found no Shorts in it.')
      : n === 1
        ? tr('Clips Kitty made 1 Short from this video before. It is in the Library.')
        : tr('Clips Kitty made {n} Shorts from this video before. They are in the Library.')
    ).replace('{n}', String(n))
    sayRunStatus(line, text, {
      action: { kind: 'remake', path: sent.path, name },
      ...(n > 0 ? { suggest: tr(EFFECT_EXAMPLE) } : {})
    })
    if (out.video_id) updateChat({ lastVideo: { video_id: out.video_id, name } })
    return
  }
  if (out.state === 'queued' && typeof out.job_id === 'number') {
    const run: AttachedRun = {
      line,
      jobId: out.job_id,
      videoId: out.video_id || '',
      name,
      seconds,
      status: 'queued',
      finished: false,
      progress: { ...emptyProgress },
      key: 'queued'
    }
    updateChat((now) => ({
      runs: [...now.runs.filter((r) => r.jobId !== run.jobId), run],
      lastVideo: run.videoId ? { video_id: run.videoId, name } : now.lastVideo
    }))
    sayRunStatus(line, runLine(run, Date.now(), tr))
    startPoll()
  }
}

/** Open it in Clips Kitty Editor: the Editor page's own "Edit a file".
 *  `open` resolves to '' when it opened, else why not. */
export async function openEditorLine(
  line: string,
  name: string,
  open: () => Promise<string>
): Promise<void> {
  sayRunStatus(line, tr('Opening {name} in Clips Kitty Editor…').replace('{name}', () => name))
  let why = ''
  try {
    why = await open()
  } catch (e) {
    why = e instanceof Error ? e.message : String(e)
  }
  sayRunStatus(
    line,
    why
      ? `${tr('Could not open it in the editor.')} ${why}`.trim()
      : tr('Opened {name} in Clips Kitty Editor.').replace('{name}', () => name)
  )
}

// ---- watching a run -------------------------------------------------------------------------

function putRun(run: AttachedRun): void {
  updateChat((now) => ({ runs: now.runs.map((r) => (r.jobId === run.jobId ? run : r)) }))
}

/** Write the run's line if what it says changed enough (4c). */
function writeRun(run: AttachedRun, now = Date.now()): AttachedRun {
  const key = runKey(run, now)
  if (key === run.key && run.status === 'running') return run
  const next = { ...run, key }
  putRun(next)
  sayRunStatus(run.line, runLine(next, now, tr))
  return next
}

/** The end of a run: its final line, and for Shorts the effects example. */
async function endRun(
  run: AttachedRun,
  status: 'done' | 'failed' | 'cancelled' | 'gone',
  info: { clips?: number; error?: string | null; videoId?: string | null }
): Promise<void> {
  const videoId = info.videoId || run.videoId
  const ended: AttachedRun = { ...run, status, finished: true, videoId, key: status }
  putRun(ended)
  if (status === 'failed') {
    const why = firstSentence(info.error || '')
    sayRunStatus(run.line, `${tr('The run failed.')} ${why || tr('Open the Queue page for the details.')}`)
    return
  }
  if (status !== 'done') {
    sayRunStatus(run.line, runLine(ended, Date.now(), tr))
    return
  }
  let n = typeof info.clips === 'number' ? info.clips : 0
  if (videoId && deps?.countShorts) {
    try {
      n = await deps.countShorts(videoId)
    } catch {
      /* the event's count stands */
    }
  }
  // New chat meanwhile: the line is gone, and stays gone.
  if (!chatState().runs.some((r) => r.jobId === run.jobId)) return
  sayRunStatus(run.line, madeLine(n, minutesOf(run.seconds), tr), n > 0 ? { suggest: tr(EFFECT_EXAMPLE) } : {})
  if (videoId) updateChat({ lastVideo: { video_id: videoId, name: run.name } })
}

/** The Stop button on a run's line: the run's job leaves the queue (or is
 *  cancelled while it runs). A 200 only asks; the line keeps following the
 *  job and says "The run stopped." once the job really ends cancelled (or
 *  is gone), or the run's normal end line if it finished anyway. */
export async function stopRun(jobId: number): Promise<void> {
  const run = chatState().runs.find((r) => r.jobId === jobId && !r.finished)
  if (!run || !deps?.stopJob) return
  try {
    await deps.stopJob(run)
  } catch {
    sayRunStatus(run.line, tr('Could not stop the run. The Queue page can cancel it.'))
    return
  }
  startPoll()
  await pollOnce()
}

/** One WebSocket event: folded into the run it belongs to, if one is watched. */
export function onJobEvent(e: StudioEvent): void {
  if (e.job_type === 'editor_layout' || typeof e.job_id !== 'number') return
  if (e.type !== 'job' && e.type !== 'progress') return
  const run = chatState().runs.find((r) => r.jobId === e.job_id && !r.finished)
  if (!run) return
  const ev = e as StudioEvent & { clips?: number; error?: string; video_id?: string }
  if (e.type === 'job') {
    if (e.status === 'done' || e.status === 'failed' || e.status === 'cancelled') {
      void endRun(run, e.status, { clips: ev.clips, error: ev.error, videoId: ev.video_id })
      return
    }
    if (e.status === 'running') writeRun({ ...run, status: 'running', progress: applyEvent(run.progress, e) })
    return
  }
  if (e.stage === 'publish' || e.stage === 'done') return
  writeRun({ ...run, status: 'running', progress: applyEvent(run.progress, e) })
}

// The engine's record is the authority (useJobWatch says the same): an end
// event can be dropped, and a restart forgets a run.
export const POLL_MS = 5000
let poll: ReturnType<typeof setInterval> | null = null
let polling = false

export function startPoll(every = POLL_MS): void {
  if (poll !== null) return
  poll = setInterval(() => void pollOnce(), every)
}

export function stopPoll(): void {
  if (poll !== null) clearInterval(poll)
  poll = null
}

export function pollRunning(): boolean {
  return poll !== null
}

/** One look at every unfinished run's job. Stops the poll when none is left. */
export async function pollOnce(): Promise<void> {
  const open = chatState().runs.filter((r) => !r.finished)
  if (open.length === 0) {
    stopPoll()
    return
  }
  if (polling || !deps) return
  polling = true
  try {
    for (const run of open) {
      let job: Awaited<ReturnType<AttachDeps['fetchJob']>>
      try {
        job = await deps.fetchJob(run.jobId)
      } catch (e) {
        if (/^404\b/.test(e instanceof Error ? e.message : String(e))) await endRun(run, 'gone', {})
        continue
      }
      const now = chatState().runs.find((r) => r.jobId === run.jobId)
      if (!now || now.finished) continue
      if (job.status === 'done' || job.status === 'failed' || job.status === 'cancelled') {
        await endRun(now, job.status, { error: job.error, videoId: job.video_id })
      } else if (job.status === 'running' && now.status === 'queued') {
        writeRun({ ...now, status: 'running', progress: { ...emptyProgress, active: true, label: 'Starting…', startedAt: Date.now() } })
      } else if (job.status === 'queued' && now.status === 'running') {
        // The engine restarted and put it back in the queue.
        writeRun({ ...now, status: 'queued', progress: { ...emptyProgress } })
      }
    }
  } finally {
    polling = false
  }
  if (!chatState().runs.some((r) => !r.finished)) stopPoll()
}

/** For the AI Chat toggle's dot: a watched run still going, and its line. */
export function runningLine(): string | null {
  const s = chatState()
  const run = s.runs.find((r) => !r.finished)
  if (!run) return null
  return s.turns.find((turn) => turn.runStatus === run.line)?.text ?? ''
}
