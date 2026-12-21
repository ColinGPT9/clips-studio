// The editor's Text to speech pane with Clips Kitty's voices (the voice-over
// tool): the messages between it and the app, and their checks. Types and
// checks only, as ./editorAnimations.ts is for the Animations page; the work
// (the engine calls, the progress poll) is in the page
// (renderer/src/lib/editorVoice.ts).
//
// The editor puts its asks in host.state.asks (the same list Translate and
// Animations use, told apart by the "voice." prefix); the app answers with
// host.voice (the fork's PATCHES.md, section 22).

/** What the editor may ask for. */
export const VOICE_ASK_KINDS = ['voice.options', 'voice.voices', 'voice.make', 'voice.redo'] as const
export type VoiceAskKind = (typeof VOICE_ASK_KINDS)[number]

/** What the app may answer or tell. */
export const VOICE_MESSAGE_KINDS = [
  'offer',
  'options',
  'voices',
  'line',
  'accepted',
  'progress',
  'done',
  'failed'
] as const
export type VoiceMessageKind = (typeof VOICE_MESSAGE_KINDS)[number]

/** The most lines one voice-over may have, and the longest line. */
export const VOICE_LINES_MAX = 60
export const VOICE_LINE_MAX = 5000
/** Any other string in an ask or an answer, at most this long. */
export const VOICE_STRING_MAX = 2000
/** An ask's params as JSON, at most this long (60 lines of 5000). */
export const VOICE_ASK_PARAMS_MAX = 320 * 1024
/** An answer as JSON, at most this long (300 voices). */
export const VOICE_MESSAGE_MAX = 128 * 1024
/** Items in one list of an answer (the editor's own caps). */
export const VOICE_ENGINES_MAX = 16
export const VOICE_LIST_MAX = 300

/** One ask as the editor puts it in host.state.asks. */
export interface VoiceHostAsk {
  seq: number
  project: string
  kind: VoiceAskKind
  params: Record<string, unknown>
}

function plainObject(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value)
}

function jsonLength(value: unknown): number {
  try {
    return JSON.stringify(value)?.length ?? Infinity
  } catch {
    return Infinity
  }
}

function shortStrings(value: unknown, depth = 0): boolean {
  if (depth > 4) return false
  if (typeof value === 'string') return value.length <= VOICE_STRING_MAX
  if (Array.isArray(value)) return value.length <= VOICE_LIST_MAX && value.every((v) => shortStrings(v, depth + 1))
  if (plainObject(value)) return Object.values(value).every((v) => shortStrings(v, depth + 1))
  return value === null || typeof value === 'number' || typeof value === 'boolean'
}

/** Whether a kind is one of the pane's asks. */
export function isVoiceKind(kind: unknown): boolean {
  return typeof kind === 'string' && (VOICE_ASK_KINDS as readonly string[]).includes(kind)
}

/** An ask's params keep to the rules: a make's lines (at most 60, each at
 *  most 5000 characters) and a redo's text (at most 5000); every other
 *  string at most 2000. */
export function validVoiceParams(kind: VoiceAskKind, params: Record<string, unknown>): boolean {
  if (jsonLength(params) > VOICE_ASK_PARAMS_MAX) return false
  const { lines, text, ...rest } = params
  if (kind === 'voice.make') {
    if (!Array.isArray(lines) || lines.length === 0 || lines.length > VOICE_LINES_MAX) return false
    if (!lines.every((l) => typeof l === 'string' && l.trim() !== '' && l.length <= VOICE_LINE_MAX)) return false
  } else if (lines !== undefined) return false
  if (kind === 'voice.redo') {
    if (typeof text !== 'string' || !text.trim() || text.length > VOICE_LINE_MAX) return false
  } else if (text !== undefined) return false
  return shortStrings(rest)
}

/** One entry of host.state.asks for the pane, checked; null for anything
 *  else (another page's ask included). */
export function validVoiceAsk(value: unknown): VoiceHostAsk | null {
  if (!plainObject(value)) return null
  const { seq, project, kind, params } = value
  if (typeof seq !== 'number' || !Number.isSafeInteger(seq) || seq < 1) return null
  if (typeof project !== 'string' || !project || project.length > 1024) return null
  if (!isVoiceKind(kind)) return null
  if (!plainObject(params) || !validVoiceParams(kind as VoiceAskKind, params)) return null
  return { seq, project, kind: kind as VoiceAskKind, params }
}

/** An answer from the page, checked: a known kind, a plain object, not too
 *  long, lists within the editor's caps. The editor checks each field again. */
export function validVoiceMessage(value: unknown): Record<string, unknown> | null {
  if (!plainObject(value)) return null
  if (typeof value.kind !== 'string' || !(VOICE_MESSAGE_KINDS as readonly string[]).includes(value.kind)) return null
  if (jsonLength(value) > VOICE_MESSAGE_MAX) return null
  const engines = value.engines
  if (engines !== undefined && (!Array.isArray(engines) || engines.length > VOICE_ENGINES_MAX)) return null
  for (const key of ['languages', 'voices']) {
    const list = value[key]
    if (list !== undefined && (!Array.isArray(list) || list.length > VOICE_LIST_MAX)) return null
  }
  if (!shortStrings(value)) return null
  return value
}

/** Kept to tell an editor started later (replay): how a make stands or
 *  ended, not the answers to one ask. */
export function isVoiceStatus(message: Record<string, unknown>): boolean {
  return message.kind === 'progress' || message.kind === 'done' || (message.kind === 'failed' && message.re === undefined)
}

/** Whether this editor has the pane with the app's voices. */
export function hasVoicePane(hostApi: number, features: unknown): boolean {
  return hostApi >= 3 && Array.isArray(features) && features.includes('voice')
}

/** Whether this editor's Try again beside a failed make or redo makes it
 *  again (one press, one ask). An older editor's only reads the voices. */
export function hasVoiceRetry(features: unknown): boolean {
  return Array.isArray(features) && features.includes('voice-retry')
}

/** A message as this editor takes it. The page says `after` ('make' or
 *  'redo') on why one failed; Try again is offered beside it only when the
 *  editor's button really tries again. */
export function forVoicePane(message: Record<string, unknown>, retry: boolean): Record<string, unknown> {
  const { after, ...rest } = message
  if (rest.kind === 'failed' && (after === 'make' || after === 'redo') && !retry) rest.retry = false
  return rest
}
