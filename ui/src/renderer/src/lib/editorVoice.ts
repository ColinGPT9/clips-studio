// The editor's Text to speech pane with Clips Kitty's voices (the voice-over
// tool): its asks answered with the engine's voice routes. The pane is
// Concat's own, in the editor (the fork's PATCHES.md, section 22); it lists
// the voices of Settings > Voice (the built-in voice, the person's own
// Voicebox or VoiceStudio or other voice app, ElevenLabs or OpenRouter on
// their own key),
// and the engine speaks the script and puts it on the project as its own
// voice track, one undo step (server/voiceover_api.py).
//
// The messages are checked in the main process (ui/src/main/editorVoice.ts)
// and again by the editor.

import { API_BASE, api, sessionHeaders } from './api'
import { editorStore } from './editor'
import { activeLocale, languageLabel, sortByLabel, t } from './i18n'
import type { VoiceEngine, VoiceList } from './types'

export const VOICE_ASK_KINDS = ['voice.options', 'voice.voices', 'voice.make', 'voice.redo'] as const
export type VoiceAskKind = (typeof VOICE_ASK_KINDS)[number]

export interface VoiceAsk {
  project_id: string
  seq: number
  kind: VoiceAskKind
  params: Record<string, unknown>
}

const PROJECT_ID = /^[A-Za-z0-9_-]{1,80}$/
const LINE_ID = /^[0-9a-f]{32}$/
/** How often a make's progress is read. */
export const POLL_MS = 400
/** The speeds the pane offers, and ElevenLabs' narrower range. */
export const SPEEDS = { min: 0.5, max: 2 }
export const ELEVENLABS_SPEEDS = { min: 0.7, max: 1.2 }
/** The paid-service line, shown under ElevenLabs in the pane and in Settings. */
export const PAID_LINE = 'ElevenLabs is a paid service. It uses your own ElevenLabs account and credits.'

function plainObject(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value)
}

/** An ask as the main process hands it, checked; null for anything else. */
export function validVoiceAsk(value: unknown): VoiceAsk | null {
  if (!plainObject(value)) return null
  const { project_id: id, seq, kind, params } = value
  if (typeof id !== 'string' || !PROJECT_ID.test(id)) return null
  if (typeof seq !== 'number' || !Number.isSafeInteger(seq)) return null
  if (typeof kind !== 'string' || !(VOICE_ASK_KINDS as readonly string[]).includes(kind)) return null
  if (!plainObject(params)) return null
  return { project_id: id, seq, kind: kind as VoiceAskKind, params }
}

// ---- telling the editor -----------------------------------------------------

const queues = new Map<string, Promise<unknown>>()

/** One message at a time per project, in order. */
function tell(projectId: string, message: Record<string, unknown>): Promise<boolean> {
  const bridge = window.studio?.editor
  if (!bridge?.voice) return Promise.resolve(false)
  const send = bridge.voice
  const before = queues.get(projectId) ?? Promise.resolve()
  const next = before.then(
    () => send(projectId, message).then((r) => r.delivered),
    () => send(projectId, message).then((r) => r.delivered)
  )
  const settled = next.catch(() => false)
  queues.set(projectId, settled)
  void settled.then(() => {
    if (queues.get(projectId) === settled) queues.delete(projectId)
  })
  return settled
}

// ---- the engine ---------------------------------------------------------------

export class RouteError extends Error {
  code: string
  constructor(message: string, code = 'failed') {
    super(message)
    this.code = code
  }
}

/** A route's own plain sentence when it refused (its detail's message),
 *  else `fallback`, through t(). */
export function plainError(status: number, body: unknown, fallback: string): RouteError {
  const detail = plainObject(body) ? body.detail : undefined
  if (typeof detail === 'string' && detail.trim()) return new RouteError(t(detail.trim()))
  if (plainObject(detail) && typeof detail.message === 'string' && detail.message.trim()) {
    return new RouteError(t(detail.message.trim()), typeof detail.code === 'string' ? detail.code : 'failed')
  }
  if (status === 0) return new RouteError(t('Clips Kitty did not answer. Try again.'))
  return new RouteError(t(fallback))
}

async function call<T>(path: string, init?: RequestInit, fallback = 'That did not work. Try again.'): Promise<T> {
  let res: Response
  try {
    // The session secret marks the ask as the person's own, from this pane:
    // the engine holds every other ask to the paid-voice limits for apps.
    res = await fetch(`${API_BASE}${path}`, { ...init, headers: await sessionHeaders() })
  } catch {
    throw plainError(0, null, fallback)
  }
  const body = (await res.json().catch(() => null)) as unknown
  if (!res.ok) throw plainError(res.status, body, fallback)
  return body as T
}

function text(value: unknown, max = 2000): string {
  return typeof value === 'string' ? value.slice(0, max) : ''
}

function speedOf(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isFinite(value) ? Math.max(0.5, Math.min(2, value)) : undefined
}

function languageOf(value: unknown): string {
  const code = text(value, 8).toLowerCase()
  return /^[a-z]{2,3}$/.test(code) ? code : ''
}

// ---- the answers -----------------------------------------------------------------

/** Whether the pane speaks with the app's voices for the shown project. */
export async function sendVoiceOffer(): Promise<void> {
  const s = editorStore()
  const id = s.shownId
  if (!id) return
  await tell(id, { kind: 'offer', available: true })
}

/** An engine as the pane lists it: whether it takes a pace, its speeds,
 *  and whether it is paid. One that can't speak now is listed with its
 *  reason; the pane never swaps it for another. */
export function engineRow(e: VoiceEngine): Record<string, unknown> {
  const paid = e.id === 'elevenlabs'
  if (e.id === 'openrouter') {
    // Its chosen voice maker is named, and says itself what it takes. A free
    // one is not called paid.
    return {
      id: e.id,
      name: e.model_name ? `${t(e.name)} · ${e.model_name}` : t(e.name),
      ready: e.ready,
      code: e.code,
      message: e.ready ? '' : t(e.message || 'It cannot speak right now.'),
      paid: e.paid !== false,
      pace: !!e.pace,
      speed: e.speed ?? SPEEDS
    }
  }
  return {
    id: e.id,
    // The same name as Settings > Voice gives it ("Another local voice app").
    name: t(e.name),
    ready: e.ready,
    code: e.code,
    message: e.ready ? '' : t(e.message || 'It cannot speak right now.'),
    paid,
    pace: e.id !== 'voicebox',
    speed: paid ? ELEVENLABS_SPEEDS : SPEEDS
  }
}

/** The languages the pane offers: every language a voice here can speak,
 *  named in the app's language. OpenRouter's voice maker can speak more than
 *  the built-in voice: its languages are there while it is the usual voice. */
export function languageRows(status: { engine?: string; engines: VoiceEngine[] }): { code: string; name: string }[] {
  const builtin = status.engines.find((e) => e.id === 'builtin')
  const openRouter = status.engine === 'openrouter' ? status.engines.find((e) => e.id === 'openrouter') : undefined
  const codes = sortByLabel([
    ...new Set([
      'en',
      ...(builtin?.kokoro?.languages ?? []),
      ...(builtin?.piper?.languages ?? []),
      ...(openRouter?.languages ?? [])
    ])
  ])
  return codes.map((code) => ({ code, name: languageLabel(code) }))
}

async function answerOptions(id: string, re: number): Promise<void> {
  try {
    const status = await api.voice()
    const languages = languageRows(status)
    const mine = activeLocale()
    await tell(id, {
      kind: 'options',
      re,
      engines: status.engines.map(engineRow),
      engine: status.engine,
      languages,
      language: languages.some((l) => l.code === mine) ? mine : 'en',
      speed: SPEEDS
    })
  } catch (e) {
    await tell(id, { kind: 'failed', re, text: (e as Error).message, retry: true })
  }
}

/** A voice as the pane lists it: its name, and a detail line. */
export function voiceRow(v: VoiceList['voices'][number]): Record<string, unknown> {
  const detail = [v.country, v.quality, v.commercial_ok === false && t('not for monetised videos')]
    .filter(Boolean)
    .join(' · ')
  return { id: v.id, label: v.name, detail, ready: v.ready !== false }
}

/** The engine's voices, strictly: a closed Voicebox or VoiceStudio lists
 *  none (with its reason), never the built-in voices in its place. */
async function voicesFor(engine: string, language: string): Promise<VoiceList> {
  return api.voiceList(language, engine, true)
}

/** What the pane says under Voice before anything is made: the app's own
 *  line, else that none of these voices may earn money (the free ones). The
 *  closed choice shows only the voice's name, so the voice's own detail is
 *  not enough. */
export function voicesLine(list: Pick<VoiceList, 'voices' | 'message' | 'engine'>): string {
  if (list.message) return t(list.message)
  if (!list.voices.length || !list.voices.every((v) => v.commercial_ok === false)) return ''
  return list.engine === 'openrouter'
    ? t('Free voices. Not for videos that earn money.')
    : t('These voices are not for videos that earn money.')
}

interface SpokenLine {
  voice?: string
  language?: string
  engine?: string
  voice_name?: string
  maker?: string
  free?: boolean
}

/** The OpenRouter voices this project's voice-over already uses that are not
 *  in the list (another voice maker was chosen since). The pane keeps a
 *  line's voice on a redo only when the list has it: without these, a redo
 *  would quietly speak in the new maker's voice. */
export function usedVoiceRows(
  lines: SpokenLine[],
  listed: { id: string }[],
  language: string
): Record<string, unknown>[] {
  const have = new Set(listed.map((v) => v.id))
  const out: Record<string, unknown>[] = []
  for (const line of lines) {
    if (line.engine !== 'openrouter' || !line.voice || have.has(line.voice)) continue
    if (line.language && line.language !== language) continue
    have.add(line.voice)
    out.push({
      id: line.voice,
      label: line.voice_name || line.voice,
      detail: [line.maker, line.free ? t('not for monetised videos') : t('uses your credit')].filter(Boolean).join(' · '),
      ready: true
    })
  }
  return out
}

async function answerVoices(id: string, re: number, params: Record<string, unknown>): Promise<void> {
  const engine = text(params.engine, 40)
  const language = languageOf(params.language) || 'en'
  try {
    const got = await voicesFor(engine, language)
    const used =
      engine === 'openrouter'
        ? usedVoiceRows(
            (await call<{ lines?: SpokenLine[] }>(`/editor/${id}/voiceover`).catch(() => null))?.lines ?? [],
            got.voices,
            language
          )
        : []
    await tell(id, {
      kind: 'voices',
      re,
      engine,
      language,
      voices: [...got.voices.slice(0, 300 - used.length).map(voiceRow), ...used].slice(0, 300),
      default: got.default ?? '',
      message: voicesLine(got),
      code: got.code ?? 'ok'
    })
  } catch (e) {
    await tell(id, { kind: 'voices', re, engine, language, voices: [], default: '', message: (e as Error).message,
      code: 'failed' })
  }
}

/** The voice to send: the picked one, else the picked engine's default
 *  for the language (an empty pick on another engine than Settings' must
 *  not fall back to the person's usual engine). */
async function voiceToUse(engine: string, voice: string, language: string): Promise<string | undefined> {
  if (voice) return voice
  if (!engine) return undefined
  const got = await voicesFor(engine, language).catch(() => null)
  if (got?.default) return got.default
  throw new RouteError(t(got?.message || 'Pick a voice first.'), got?.code || 'no_voice')
}

const ENGINES = ['builtin', 'voicebox', 'voicestudio', 'custom', 'elevenlabs', 'openrouter']

/** The engine picked in the pane, sent so the engine refuses a voice of
 *  any other (a closed voice app is never spoken for by another). */
function engineOf(params: Record<string, unknown>): string {
  const engine = text(params.engine, 40)
  return ENGINES.includes(engine) ? engine : ''
}

function runId(): string {
  return `page-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`
}

/** Reads a make's progress until it finishes, forwarding each change. */
function pollProgress(id: string, re: number, run: string, lines: number): () => void {
  let stopped = false
  let last = ''
  const tick = async (): Promise<void> => {
    if (stopped) return
    const p = await call<{ text?: string | null; fraction?: number | null; finished?: boolean }>(
      `/editor/voiceover/progress?run=${encodeURIComponent(run)}`
    ).catch(() => null)
    if (stopped) return
    if (p?.text && !p.finished) {
      const said = /^Speaking line (\d+) of (\d+)$/.exec(p.text)
      const stage = said ? 'speaking' : p.text === 'Timing the words' ? 'timing' : p.text === 'Putting it in the editor' ? 'placing' : ''
      const message: Record<string, unknown> = {
        kind: 'progress', re, stage, text: t(p.text), fraction: typeof p.fraction === 'number' ? p.fraction : null,
        ...(said ? { line: Number(said[1]), lines: Number(said[2]) } : { lines })
      }
      const key = JSON.stringify([p.text, message.fraction])
      if (key !== last) {
        last = key
        void tell(id, message)
      }
    }
    setTimeout(() => void tick(), POLL_MS)
  }
  void tick()
  return () => {
    stopped = true
  }
}

/** Why a make or a redo failed. Try again beside it asks for the same once
 *  more, from the form as it is then; the main process takes the button away
 *  for an editor whose Try again would only read the voices
 *  (ui/src/main/editorVoice.ts forVoicePane, which reads `after`). */
function tellNotMade(id: string, re: number, after: 'make' | 'redo', err: RouteError): Promise<boolean> {
  return tell(id, { kind: 'failed', re, text: err.message, code: err.code ?? 'failed', retry: true, after })
}

interface MadeAnswer {
  lines?: { line: string }[]
  start?: number
  notes?: string[]
  voice_name?: string
  engine_name?: string
  moved?: number
  stopped?: number | null
}

function noteOf(got: MadeAnswer): string {
  // The overlap line is the editor's own (done.overlap): not repeated here.
  const notes = (got.notes ?? []).filter((n) => !n.startsWith("Your clip's own captions"))
  return notes.map((n) => t(n)).join(' ')
}

async function answerMake(id: string, re: number, params: Record<string, unknown>): Promise<void> {
  await tell(id, { kind: 'accepted', re })
  const lines = Array.isArray(params.lines)
    ? params.lines.filter((l): l is string => typeof l === 'string' && l.trim() !== '').map((l) => l.slice(0, 5000))
    : []
  const run = runId()
  const stop = pollProgress(id, re, run, lines.length)
  try {
    const language = languageOf(params.language) || 'en'
    const voice = await voiceToUse(text(params.engine, 40), text(params.voice, 300), language)
    const start = typeof params.start === 'number' && Number.isFinite(params.start) && params.start >= 0 ? params.start : 0
    const got = await call<MadeAnswer>(`/editor/${id}/voiceover`, {
      method: 'POST',
      body: JSON.stringify({
        script: lines.join('\n'), ...(voice ? { voice } : {}), ...(engineOf(params) ? { engine: engineOf(params) } : {}),
        language, start,
        captions: params.captions !== false, speed: speedOf(params.speed) ?? 1, progress_id: run
      })
    }, 'The voice-over could not be made.')
    stop()
    const overlap = (got.notes ?? []).some((n) => n.startsWith("Your clip's own captions"))
    await tell(id, {
      kind: 'done', re, action: 'make', lines: got.lines?.length ?? lines.length, start: got.start ?? start,
      note: noteOf(got), overlap
    })
  } catch (e) {
    stop()
    await tellNotMade(id, re, 'make', e as RouteError)
  }
}

async function answerRedo(id: string, re: number, params: Record<string, unknown>): Promise<void> {
  await tell(id, { kind: 'accepted', re })
  const run = runId()
  const stop = pollProgress(id, re, run, 1)
  try {
    const line = text(params.line, 64)
    if (!LINE_ID.test(line)) throw new RouteError(t('That voice-over line is no longer in the project.'))
    const words = text(params.text, 5000).trim()
    const language = languageOf(params.language) || undefined
    const voice = await voiceToUse(text(params.engine, 40), text(params.voice, 300), language ?? 'en')
    const speed = speedOf(params.speed)
    const got = await call<MadeAnswer>(`/editor/${id}/voiceover/${line}/redo`, {
      method: 'POST',
      body: JSON.stringify({
        text: words, ...(voice ? { voice } : {}), ...(engineOf(params) ? { engine: engineOf(params) } : {}),
        ...(language ? { language } : {}),
        ...(speed !== undefined ? { speed } : {}), progress_id: run
      })
    }, 'The line could not be redone.')
    stop()
    await tell(id, { kind: 'done', re, action: 'redo', lines: 1, text: t('Line redone.'), note: noteOf(got) })
  } catch (e) {
    stop()
    await tellNotMade(id, re, 'redo', e as RouteError)
  }
}

/** One ask from the editor's pane, answered. */
export async function onVoiceAsk(ask: VoiceAsk): Promise<void> {
  const { project_id: id, seq, params } = ask
  switch (ask.kind) {
    case 'voice.options':
      return answerOptions(id, seq)
    case 'voice.voices':
      return answerVoices(id, seq, params)
    case 'voice.make':
      return answerMake(id, seq, params)
    case 'voice.redo':
      return answerRedo(id, seq, params)
  }
}

let connected = false
/** Listen to the pane's asks once (App.tsx calls this at start). */
export function connectEditorVoice(): void {
  const bridge = window.studio?.editor
  if (connected || !bridge?.onVoiceAsk) return
  connected = true
  bridge.onVoiceAsk((raw) => {
    const ask = validVoiceAsk(raw)
    if (ask) void onVoiceAsk(ask).catch(() => undefined)
  })
}
