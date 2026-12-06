// The editor's Library > Animations page ("Animations by hand"): the messages
// between it and the app, and their checks. Types and checks only, as
// ./editorLanguages.ts is for the Other languages page; the work (the engine
// calls, the progress poll) is in the page (renderer/src/lib/editorAnimations.ts).
//
// The editor puts its asks in host.state.asks (the same list Translate uses,
// told apart by the "animations." prefix); the app answers with
// host.animations. Nothing here uses AI: a block is picked by hand and
// rendered with its variables.

/** What the editor may ask for. */
export const ANIM_ASK_KINDS = [
  'animations.catalog',
  'animations.preview',
  'animations.effect',
  'animations.layer',
  'animations.add',
  'animations.update',
  'animations.delete'
] as const
export type AnimAskKind = (typeof ANIM_ASK_KINDS)[number]

/** What the app may answer or tell. */
export const ANIM_MESSAGE_KINDS = [
  'offer',
  'catalog',
  'preview',
  'effect',
  'layer',
  'accepted',
  'progress',
  'done',
  'failed'
] as const
export type AnimMessageKind = (typeof ANIM_MESSAGE_KINDS)[number]

/** An ask's params as JSON, at most this long. */
export const ANIM_ASK_PARAMS_MAX = 16 * 1024
/** An answer as JSON, at most this long (the catalog is about 85 KB). */
export const ANIM_MESSAGE_MAX = 256 * 1024
/** One string in an ask, at most this long. */
export const ANIM_STRING_MAX = 2000
/** Items in one list (the catalog has about 213). */
export const ANIM_LIST_MAX = 300

/** One ask as the editor puts it in host.state.asks. */
export interface AnimHostAsk {
  seq: number
  project: string
  kind: AnimAskKind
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

/** Whether a value keeps to the size rules: strings at most
 *  ANIM_STRING_MAX, lists at most ANIM_LIST_MAX, nested at most 6 deep. */
export function withinLimits(value: unknown, depth = 0): boolean {
  if (depth > 6) return false
  if (typeof value === 'string') return value.length <= ANIM_STRING_MAX
  if (Array.isArray(value)) return value.length <= ANIM_LIST_MAX && value.every((v) => withinLimits(v, depth + 1))
  if (plainObject(value)) return Object.values(value).every((v) => withinLimits(v, depth + 1))
  return value === null || typeof value === 'number' || typeof value === 'boolean'
}

/** Whether a kind is one of the Animations page's asks. */
export function isAnimationsKind(kind: unknown): boolean {
  return typeof kind === 'string' && (ANIM_ASK_KINDS as readonly string[]).includes(kind)
}

/** One entry of host.state.asks for the Animations page, checked; null for
 *  anything else (another page's ask included). */
export function validAnimAsk(value: unknown): AnimHostAsk | null {
  if (!plainObject(value)) return null
  const { seq, project, kind, params } = value
  if (typeof seq !== 'number' || !Number.isSafeInteger(seq) || seq < 1) return null
  if (typeof project !== 'string' || !project || project.length > 1024) return null
  if (!isAnimationsKind(kind)) return null
  if (!plainObject(params) || jsonLength(params) > ANIM_ASK_PARAMS_MAX || !withinLimits(params)) return null
  return { seq, project, kind: kind as AnimAskKind, params }
}

/** A preview picture path the page may hand the editor: absolute, no "..",
 *  a PNG or JPG in an animations/previews/<name>/ folder (the engine puts
 *  every preview there, templates' too). The editor checks again that it is
 *  inside the data folder it knows. */
export function previewPath(path: unknown): boolean {
  if (typeof path !== 'string' || !path || path.length > 1024) return false
  const p = path.replace(/\\/g, '/')
  if (!/^(?:[A-Za-z]:\/|\/)/.test(p)) return false
  if (p.split('/').includes('..')) return false
  return /\/animations\/previews\/[^/]+\/[^/]+\.(?:png|jpe?g)$/i.test(p)
}

/** An answer from the page, checked: a known kind, a plain object, not too
 *  long, preview pictures only where previews are kept. The editor checks
 *  each field again. */
export function validAnimMessage(value: unknown): Record<string, unknown> | null {
  if (!plainObject(value)) return null
  if (typeof value.kind !== 'string' || !(ANIM_MESSAGE_KINDS as readonly string[]).includes(value.kind)) return null
  if (jsonLength(value) > ANIM_MESSAGE_MAX) return null
  if (value.kind === 'preview') {
    const frames = Array.isArray(value.frames) ? value.frames : []
    const paths = [value.poster, ...frames].filter((p) => p !== '' && p !== undefined && p !== null)
    if (frames.length > 24 || !paths.every(previewPath)) return null
  }
  return value
}

/** Kept to tell an editor started later (replay): where a make is, or how
 *  it ended. Not the answers to one ask. */
export function isAnimStatus(message: Record<string, unknown>): boolean {
  return message.kind === 'progress' || message.kind === 'done' || (message.kind === 'failed' && message.re === undefined)
}

/** Whether this editor has the Animations page. */
export function hasAnimationsPage(hostApi: number, features: unknown): boolean {
  return hostApi >= 3 && Array.isArray(features) && features.includes('animations')
}
