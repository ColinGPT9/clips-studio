// Other languages inside Clips Kitty Editor (step "langs"): the messages
// between the editor's Text & Captions > Other languages page and the app.
//
// The editor puts its requests ("asks") in host.state.asks; the main
// process hands each one to the page (editor:languages-ask), which does the
// work with the engine's routes (lib/editorLanguages.ts in the renderer) and
// answers through editor:languages; the main process passes each answer on
// with host.languages. Types and checks only: no work is done here.
//
// The renderer keeps its own copy of the interfaces in
// ui/src/renderer/src/lib/editorLanguages.ts (main and renderer are separate
// tsconfigs). Keep the two copies word for word.
//
// The contract is docs/editor-suite/api/k2-editor.md ("Other languages").

/** What the editor may ask for. */
export const ASK_KINDS = [
  'languages.options',
  'languages.voices',
  'languages.glossary',
  'languages.model',
  'languages.remember',
  'languages.make'
] as const
export type AskKind = (typeof ASK_KINDS)[number]

/** What the app may answer or tell. */
export const MESSAGE_KINDS = [
  'offer',
  'options',
  'voices',
  'glossary',
  'model',
  'accepted',
  'progress',
  'done',
  'failed'
] as const
export type MessageKind = (typeof MESSAGE_KINDS)[number]

/** An ask's params as JSON, at most this long. */
export const ASK_PARAMS_MAX = 16 * 1024
/** An answer as JSON, at most this long. */
export const MESSAGE_MAX = 256 * 1024
/** The editor whose host.state has asks and which takes host.languages. */
export const LANGUAGES_HOST_API = 3

/** One ask as the editor puts it in host.state.asks. */
export interface HostAsk {
  seq: number
  /** The project's folder as the host spelled it. */
  project: string
  kind: AskKind
  params: Record<string, unknown>
}

/** One ask as the page is given it: the project by its id, never a path. */
export interface LanguagesAsk {
  project_id: string
  seq: number
  kind: AskKind
  params: Record<string, unknown>
}

export interface LanguageRow {
  code: string
  /** The English name (an old editor's tooltip). */
  name: string
  /** Its own name, CLDR's (an old editor shows only this). */
  native: string
  /** Its name in the editor's interface language (namesIn), CLDR's. The
   *  editor shows "shown (native)", once when the two are the same. */
  shown: string
  canDub: boolean
}

export interface VoiceRow {
  id: string
  label: string
  ready: boolean
}

export type ModelState =
  | { state: 'using'; model: string }
  | { state: 'qwenInstalled'; model: string }
  | { state: 'suggest'; model: string }
  | { state: 'cloud'; model: string }

export type LanguagesMessage =
  /** tabs: the project's language tabs, timeline id to language code. The
   *  editor saves such a tab as a video of its own, never over the clip. */
  | { kind: 'offer'; available: boolean; tabs?: Record<string, string> }
  | {
      kind: 'options'
      re: number
      /** In the order of their shown names in namesIn. */
      languages: LanguageRow[]
      /** The locale the shown names are in: the one the ask gave, else the app's. */
      namesIn: string
      dubbing: boolean
      /** The remembered "Dub the voice" choice. */
      dub: boolean
      have: string[]
      tabs?: Record<string, string>
      pending: string[]
      picked: string[]
      voices: Record<string, string>
      glossary: { protected: string[]; ignored: string[] } | null
      model: ModelState
      ready: { ok: boolean; text: string }
      busy: { text: string; fraction: number | null } | null
      /** A dub spoken by a paid service (ElevenLabs, OpenRouter) on the person's own key:
       *  its name, and about how many characters one language's dub sends
       *  (the clip's captions). The editor says it beside Make. */
      paid?: { name: string; characters: number } | null
    }
  | { kind: 'voices'; re: number; language: string; voices: VoiceRow[]; default: string | null; message: string }
  | { kind: 'glossary'; re: number; protected: string[]; ignored: string[] }
  | { kind: 'model'; re: number; model: ModelState }
  | { kind: 'accepted'; re: number; languages: string[] }
  | { kind: 'progress'; text: string; fraction: number | null; phase: 'working' | 'reopening' }
  | { kind: 'done'; added: string[]; text: string }
  | { kind: 'failed'; re?: number; text: string; retry: boolean }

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

/** One entry of host.state.asks, checked; null for anything else. */
export function validAsk(value: unknown): HostAsk | null {
  if (!plainObject(value)) return null
  const { seq, project, kind, params } = value
  if (typeof seq !== 'number' || !Number.isSafeInteger(seq) || seq < 1) return null
  if (typeof project !== 'string' || !project || project.length > 1024) return null
  if (typeof kind !== 'string' || !(ASK_KINDS as readonly string[]).includes(kind)) return null
  if (!plainObject(params) || jsonLength(params) > ASK_PARAMS_MAX) return null
  return { seq, project, kind: kind as AskKind, params }
}

/** An answer from the page, checked: a known kind, a plain object, not too
 *  long. The editor checks each field again (it refuses a wrong type). */
export function validMessage(value: unknown): Record<string, unknown> | null {
  if (!plainObject(value)) return null
  if (typeof value.kind !== 'string' || !(MESSAGE_KINDS as readonly string[]).includes(value.kind)) return null
  if (jsonLength(value) > MESSAGE_MAX) return null
  return value
}

/** Kept to tell an editor started later (replay): where a make is, or how
 *  it ended. Not the answers to one ask. */
export function isStatus(message: Record<string, unknown>): boolean {
  const kind = message.kind
  if (kind === 'accepted' || kind === 'progress' || kind === 'done') return true
  return kind === 'failed' && message.re === undefined
}

/** A status told once: "Added: ..." or a failure shows once, never at a later open. */
export function isFinal(message: Record<string, unknown>): boolean {
  return message.kind === 'done' || message.kind === 'failed'
}

/** Whether this editor has the Other languages page. */
export function hasLanguagesPage(hostApi: number, features: unknown): boolean {
  return hostApi >= LANGUAGES_HOST_API && Array.isArray(features) && features.includes('languages')
}
