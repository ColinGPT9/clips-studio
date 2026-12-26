/** The AI Chat conversation, kept outside any page.
 *
 *  The box sits on the Dashboard and on the Clip Editor. Each page mounts its
 *  own copy of the component, so the conversation lives here instead: what
 *  was said, the plan card and whether a request is running carry over when
 *  you change page, and a reply that comes back while you are on another
 *  page still lands in the conversation.
 *
 *  No imports beyond types, so tests run it under Node as it is.
 */
import type { JobProgress } from './jobProgress'
import type { PublishPlanItem } from './types'

export interface ChatStep {
  tool: string
  result: string
  /** The clip it acted on, when the tool named one. */
  clip?: number
}

export interface ChatTurn {
  role: 'user' | 'assistant'
  text: string
  steps?: ChatStep[]
  /** A status line of an attached video (lib/chatAttach), under this id:
   *  written again in place, never one line per update. */
  runStatus?: string
  /** Under a status line: Make clips again for a video made before. */
  action?: { kind: 'remake'; path: string; name: string }
  /** Under a status line: an example that fills the message box. */
  suggest?: string
  /** The engine's note on the plan card this reply made, sent back with the
   *  next message so a change to the plan keeps the rest. Not shown. */
  planNote?: string
  /** Under a reply: the app's own line when an animation it asked for was
   *  not made, with the reason (never sent back to the model). */
  notice?: string
}

/** The video attached to the next message (a path on this PC: nothing is
 *  uploaded), as the engine read it. `checking` while it is being read. */
export interface AttachedVideo {
  path: string
  name: string
  seconds: number
  width: number
  height: number
  checking: boolean
}

/** A clipping run started from AI Chat, watched until it ends. */
export interface AttachedRun {
  /** The status line it writes (ChatTurn.runStatus). */
  line: string
  jobId: number
  videoId: string
  name: string
  seconds: number
  status: 'queued' | 'running' | 'done' | 'failed' | 'cancelled' | 'gone'
  finished: boolean
  progress: JobProgress
  /** What the running line last said, so it is written again only when the
   *  stage, the 10% step or the minutes left change. */
  key: string
}

/** How far an animation make is (GET /animations/progress), with the local
 *  time it arrived (`at`, ms) so the time left counts down between polls. */
export interface AnimProgress {
  stage: string | null
  attempt?: number
  pct: number | null
  done: number | null
  total: number | null
  eta_s: number | null
  elapsed_s: number | null
  finished: boolean
  error: string | null
  at: number
}

/** A connected channel on the plan card, with its tick. */
export interface PlanChannel {
  id: string
  name: string
  ticked: boolean
}

/** A social-platform schedule is a different plan from a YouTube one:
 *  different confirm, different wording. Null means the YouTube kind. */
export interface ChatSchedule {
  platforms: string[]
  every_hours: number
  /** A daily budget. 0 means a flat every_hours gap instead. */
  per_day: number
  gap_hours: number
  /** When the first post goes out, as the plan worked it out. Empty means now. */
  start_at: string
  hashtags: string[]
  /** The account chosen for a platform (its id, or several). A platform left
   *  out goes to every connected account of it. */
  accounts: Record<string, string | string[]>
  /** For the card: the names of the accounts each platform goes to. */
  account_labels: Record<string, string>
  /** The channels to tick, for each platform with several connected. What is
   *  ticked is what gets posted; nothing ticked means pick one first. */
  channels: Record<string, PlanChannel[]>
}

export interface ChatState {
  turns: ChatTurn[]
  busy: boolean
  plan: PublishPlanItem[] | null
  planNote: string
  schedule: ChatSchedule | null
  /** This ask's id, sent with it so the engine can say how far a make is. */
  run: string | null
  /** The latest progress of an animation this ask is making (N7). */
  progress: AnimProgress | null
  /** The video attached to the next message (the chip). */
  attached: AttachedVideo | null
  /** Under the chip: why a file was refused (`warn`), or a note. */
  attachNote: { text: string; warn: boolean } | null
  /** The runs started from this chat, watched until they end. */
  runs: AttachedRun[]
  /** The latest attached video that has (or is getting) clips: later asks
   *  say "these clips" about it. */
  lastVideo: { video_id: string; name: string } | null
}

// New chat (resetChat) clears all of it at once: the chip, its note, the
// watched runs and the last video.
const EMPTY: ChatState = {
  turns: [],
  busy: false,
  plan: null,
  planNote: '',
  schedule: null,
  run: null,
  progress: null,
  attached: null,
  attachNote: null,
  runs: [],
  lastVideo: null
}

let state: ChatState = EMPTY
const listeners = new Set<() => void>()

export function chatState(): ChatState {
  return state
}

export function subscribeChat(listener: () => void): () => void {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

/** Change part of the conversation; every box showing it updates. */
export function updateChat(change: Partial<ChatState> | ((now: ChatState) => Partial<ChatState>)): void {
  state = { ...state, ...(typeof change === 'function' ? change(state) : change) }
  for (const listener of [...listeners]) listener()
}

export function resetChat(): void {
  updateChat(EMPTY)
}

/** New chat: the + in AI Chat's header, or Ctrl+L in the panel, as in
 *  VS Code (his click-through, 2026-11-26). It forgets what was said and
 *  any plan card still waiting for a click, so the next ask starts fresh.
 *  Nothing the chat already did is undone, and a dropped plan card never
 *  posted anything. Not while a request is running, or its reply would land
 *  in the new chat. True when it cleared. */
export function newChat(): boolean {
  if (state.busy) return false
  resetChat()
  return true
}

/** A reply as plain words. The model is told not to use Markdown, but a
 *  small local one still writes it now and then, and the box shows text as
 *  it comes: "**15**" and "*   **[7]**" reached the person as stars. */
export function plainReply(text: string): string {
  return String(text ?? '')
    .split('\n')
    .map((line) => {
      let out = line
        // Headings: "## Your clips" -> "Your clips".
        .replace(/^\s{0,3}#{1,6}\s+/, '')
        // Bullets: "*   item", "- item", "+ item" -> "• item".
        .replace(/^(\s*)[*+-]\s+/, '$1• ')
      out = out
        // Bold and italics with stars or underscores, then inline code.
        .replace(/\*\*(.+?)\*\*/g, '$1')
        .replace(/__(.+?)__/g, '$1')
        .replace(/(^|[\s(])\*(\S(?:.*?\S)?)\*(?=[\s).,:;!?]|$)/g, '$1$2')
        .replace(/`([^`]+)`/g, '$1')
      return out
    })
    .join('\n')
}

/** The line under a reply when an animation was asked for and not made or
 *  changed: the app's own words and the engine's reason, so the person
 *  never has only the model's account of it ("try refreshing the page"). */
export function animationNotice(
  failed: { tool?: string; reason?: string } | null | undefined,
  tr: (s: string) => string
): string {
  const reason = String(failed?.reason ?? '').trim()
  if (!reason) return ''
  const lead = failed?.tool === 'change_animation' ? tr('The animation wasn’t changed:') : tr('The animation wasn’t made:')
  return `${lead} ${tr(reason)}`
}

/** AI Chat's reply when the plan card has channels to tick: the card says
 *  where the posts go, never the model (server/agent.py PLAN_LINE). `before`
 *  is what else that reply did, in the tools' own words. */
export function planLine(before: string, tr: (s: string) => string): string {
  const line = tr(
    'The plan is on the card below. Nothing has been posted yet. It goes to the channels on the card, when you press its button.'
  )
  return [before, line].filter(Boolean).join('\n\n')
}

/** The last line of a reply that edited the open project: how to take it
 *  back in the editor. "" when nothing in the editor changed. */
export function editLine(edit: { steps: number } | null | undefined, tr: (s: string) => string): string {
  const steps = edit?.steps ?? 0
  if (steps < 1) return ''
  return steps === 1
    ? tr('Ctrl+Z takes it back.')
    : tr('Press Ctrl+Z {n} times to take it back.').replace('{n}', String(steps))
}

/** AI Chat's tools for the open project (kitty_editor/chat_tools.py). Their
 *  names are not listed under a reply: its lines say what they did. */
export const EDIT_TOOLS: ReadonlySet<string> = new Set([
  'cut_out', 'clip_update', 'clip_speed', 'title_add', 'title_change', 'title_remove', 'edit_undo'
])

/** A reply the app wrote itself about the open project (server/agent.py
 *  edit_reply): its lines in the window's language. "" when the reply is the
 *  model's own. */
export function editSaid(
  said: { text: string; values?: Record<string, string> }[] | null | undefined,
  tr: (s: string) => string
): string {
  return (said ?? [])
    .map((line) =>
      plainReply(
        tr(line.text).replace(/\{(\w+)\}/g, (whole, key: string) => {
          const value = line.values?.[key]
          return value === undefined ? whole : key === 'color' ? tr(value) : value
        })
      )
    )
    .join('\n')
}

/** The platforms on the card that still need a channel ticked. */
export function openPlatforms(schedule: ChatSchedule | null): string[] {
  return Object.entries(schedule?.channels ?? {})
    .filter(([, group]) => !group.some((c) => c.ticked))
    .map(([platform]) => platform)
}

export function tickChannel(schedule: ChatSchedule, platform: string, id: string, ticked: boolean): ChatSchedule {
  const group = schedule.channels[platform] ?? []
  return {
    ...schedule,
    channels: { ...schedule.channels, [platform]: group.map((c) => (c.id === id ? { ...c, ticked } : c)) }
  }
}

/** The accounts the button sends: exactly the ticked ones. */
export function planAccounts(schedule: ChatSchedule): Record<string, string | string[]> {
  const out = { ...schedule.accounts }
  for (const [platform, group] of Object.entries(schedule.channels)) {
    const ids = group.filter((c) => c.ticked).map((c) => c.id)
    out[platform] = ids.length === 1 ? ids[0] : ids
  }
  return out
}

/** The account names a platform goes to, for the card's first line. */
export function planNames(schedule: ChatSchedule, platform: string): string {
  const group = schedule.channels[platform]
  const names = group
    ? group.filter((c) => c.ticked).map((c) => c.name)
    : [schedule.account_labels[platform]].filter(Boolean)
  return names.map((n) => `@${n.replace(/^@/, '')}`).join(', ')
}

/** After the button was refused: the card's channels as they are connected
 *  now. Where a ticked one is gone, or a platform had no boxes yet, nothing is
 *  ticked: the person picks again. */
export function freshChannels(
  schedule: ChatSchedule,
  connected: { id: string; platform: string; username: string }[]
): ChatSchedule {
  const channels: Record<string, PlanChannel[]> = {}
  const accounts = { ...schedule.accounts }
  for (const platform of schedule.platforms) {
    const now = connected.filter((a) => a.platform === platform)
    const had = schedule.channels[platform]
    const chosen = had ? had.filter((c) => c.ticked).map((c) => c.id) : [accounts[platform] ?? []].flat()
    const gone = chosen.some((id) => !now.some((a) => a.id === id))
    if (!now.length && had) channels[platform] = had // all gone: the send says so
    // One channel, the one this plan was made for: nothing to tick. With
    // none kept (connected since the plan, or not known then), it is ticked
    // by the person first.
    if (!now.length || (!had && now.length < 2 && chosen.length && !gone)) continue
    delete accounts[platform]
    channels[platform] = now.map((a) => ({
      id: a.id,
      name: a.username || a.id,
      ticked: !gone && chosen.includes(a.id)
    }))
  }
  return { ...schedule, accounts, channels }
}

/** What AI Chat says after "Schedule these". A clip that went out on one
 *  platform and was left out on another is one clip, not one sent and one
 *  skipped. */
export function scheduledWords(
  res: {
    started: { clip_id: number }[]
    waiting?: { clip_id: number; reason: string }[]
    skipped: { clip_id: number; reason: string }[]
  },
  named: (id: number) => string,
  tr: (s: string) => string
): string {
  const count = res.started.length
  const parts = [`${tr('Scheduled')} ${count} ${tr(count === 1 ? 'clip' : 'clips')}.`]
  const going = new Set([...res.started, ...(res.waiting ?? [])].map((r) => r.clip_id))
  for (const row of res.waiting ?? []) parts.push(`${tr('Not sent yet')}, ${named(row.clip_id)}: ${tr(row.reason)}`)
  for (const row of res.skipped) {
    const lead = going.has(row.clip_id) ? `${tr('Not on every platform')},` : tr('Skipped')
    parts.push(`${lead} ${named(row.clip_id)}: ${tr(row.reason)}`)
  }
  return parts.join(' ')
}

/** A tool result that says nothing changed: a refusal or a list of effects
 *  to pick from. Mirrors server/agent.py _NOTHING_CHANGED. */
const NOTHING_CHANGED =
  /^(?:That was refused|Already tried in this reply|Not done|Not queued|Nothing was added|Nothing to change|That did not work|There is no tool|No ready-made effect|The AI model on this PC picks|Missing argument|The engine refused|Could not reach|This clip isn't open|That animation was|Clip \d+ has no animations|The animations in this clip came with)/i

/** The plan card was cancelled or sent: no turn carries its note any more,
 *  so the next message never tells the model a card is on the screen. */
export function withoutPlanNotes(turns: ChatTurn[]): ChatTurn[] {
  return turns.map((turn) => {
    if (!turn.planNote) return turn
    const { planNote: _dropped, ...rest } = turn
    return rest
  })
}

/** The earlier turns as the engine wants them: the words, and for each
 *  reply from the model its tool steps (name, whether it did something, the
 *  clip), so AI Chat knows what really changed (N6). Never the raw results. */
export function historyFor(
  turns: ChatTurn[]
): {
  role: string
  content: string
  steps?: { tool: string; ok: boolean; clip?: number }[]
  plan?: string
}[] {
  return turns.map((turn) => {
    if (turn.role !== 'assistant' || !turn.steps) return { role: turn.role, content: turn.text }
    return {
      role: turn.role,
      content: turn.text,
      ...(turn.planNote ? { plan: turn.planNote } : {}),
      steps: turn.steps.map((s) => ({
        tool: s.tool,
        ok: !NOTHING_CHANGED.test(String(s.result ?? '').trim()),
        ...(typeof s.clip === 'number' ? { clip: s.clip } : {})
      }))
    }
  })
}

/** The turns to send with a new attached-video ask: those after the last
 *  run this chat started that was stopped. A stopped run's ask and its reply
 *  ("I have started making your Shorts") made the model treat a new clear
 *  ask as already done (bb X1); a fresh chat queues it every time. */
export function afterStoppedRun(turns: ChatTurn[], runs: AttachedRun[]): ChatTurn[] {
  const stopped = new Set(runs.filter((r) => r.status === 'cancelled').map((r) => r.line))
  let cut = -1
  turns.forEach((turn, i) => {
    if (turn.runStatus && stopped.has(turn.runStatus)) cut = i
  })
  return turns.slice(cut + 1)
}

/** A plain id for one ask (letters, digits and dashes, as the engine takes). */
export function newRunId(): string {
  const c = (globalThis as { crypto?: { randomUUID?: () => string } }).crypto
  if (c?.randomUUID) return c.randomUUID()
  return `run-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`
}

const POLL_MS = 1000
const POLL_LIMIT_MS = 30 * 60 * 1000
let poll: ReturnType<typeof setInterval> | null = null

/** Start the one progress poll for this ask. It lives here, not in a page,
 *  so the panel moving between pages never starts a second one. Errors are
 *  ignored; it stops with stopProgress() or after 30 minutes. */
export function watchProgress(
  run: string,
  fetchProgress: (run: string) => Promise<Partial<AnimProgress> & { stage?: string | null }>,
  every = POLL_MS,
  limit = POLL_LIMIT_MS
): void {
  stopProgress()
  updateChat({ run, progress: null })
  const began = Date.now()
  let asking = false
  poll = setInterval(() => {
    if (Date.now() - began > limit || state.run !== run) {
      stopProgress()
      return
    }
    if (asking) return
    asking = true
    fetchProgress(run)
      .then((p) => {
        if (state.run !== run || !p) return
        updateChat({
          progress: p.stage
            ? {
                stage: p.stage ?? null,
                attempt: p.attempt,
                pct: p.pct ?? null,
                done: p.done ?? null,
                total: p.total ?? null,
                eta_s: p.eta_s ?? null,
                elapsed_s: p.elapsed_s ?? null,
                finished: Boolean(p.finished),
                error: p.error ?? null,
                at: Date.now()
              }
            : null
        })
      })
      .catch(() => undefined)
      .finally(() => {
        asking = false
      })
  }, every)
}

export function stopProgress(): void {
  if (poll !== null) clearInterval(poll)
  poll = null
  if (state.run !== null || state.progress !== null) updateChat({ run: null, progress: null })
}

export interface ProgressView {
  /** "Making the animation: about 40 s left" */
  time: string
  /** "Rendering it: 40 %" */
  stage: string
  /** 0 to 0.99, for the bar; null while there is no estimate yet. */
  fraction: number | null
}

/** What the progress block shows at `now` (ms): the time line counted down
 *  from the last report, the stage line and the bar. Null when nothing is
 *  being made. `tr` is t() (English when left out). */
export function progressView(
  p: AnimProgress | null,
  now: number,
  tr: (s: string) => string = (s) => s
): ProgressView | null {
  if (!p || !p.stage || p.finished || p.stage === 'done') return null
  const stages: Record<string, string> = {
    start: tr('Getting it ready'),
    write: p.attempt && p.attempt > 1 ? tr('Writing it again (the first try had mistakes)') : tr('Writing it'),
    check: tr('Checking it'),
    gate: tr('Checking that it shows'),
    review: tr('Looking over the frames')
  }
  let stage = stages[p.stage] ?? tr('Getting it ready')
  if (p.stage === 'render') {
    // One percent over all of HyperFrames' passes: their frame count
    // started over for each pass, which read as a restart (N7).
    stage =
      p.pct !== null && p.pct !== undefined
        ? tr('Rendering it: {n} %').replace('{n}', String(Math.min(99, Math.floor(p.pct))))
        : tr('Rendering it')
  }
  if (p.eta_s === null || p.eta_s === undefined) {
    return { time: tr('Making the animation…'), stage, fraction: null }
  }
  const left = Math.max(0, p.eta_s - (now - p.at) / 1000)
  const elapsed = Math.max(0, (p.elapsed_s ?? 0) + (now - p.at) / 1000)
  let time: string
  if (left > 90) {
    time = tr('Making the animation: about {n} min left').replace('{n}', String(Math.ceil(left / 60)))
  } else if (left > 0) {
    time = tr('Making the animation: about {n} s left').replace('{n}', String(Math.ceil(left / 5) * 5))
  } else {
    time = tr('Making the animation: almost done…')
  }
  const fraction = Math.min(0.99, elapsed + left > 0 ? elapsed / (elapsed + left) : 0)
  return { time, stage, fraction }
}
