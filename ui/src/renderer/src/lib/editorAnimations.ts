// The editor's Library > Animations page ("Animations by hand"): its asks
// answered with the engine's own animation routes. The page picks a
// ready-made block, fills its variables and asks for it at a time; the
// engine renders it with HyperFrames (no AI) and puts it on the editor's
// project as its own layer (one undo step while the editor shows it, step KL).
//
// The messages are checked in the main process (ui/src/main/editorAnimations.ts)
// and again by the editor.

import { api, API_BASE, editorApi } from './api'
import type { EditorProject } from './api'
import { editorStore } from './editor'
import { offerFor } from './editorLanguages'
import { t } from './i18n'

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

export interface AnimationsAsk {
  project_id: string
  seq: number
  kind: AnimAskKind
  params: Record<string, unknown>
}

const PROJECT_ID = /^[A-Za-z0-9_-]{1,80}$/
/** How often a make's progress is read. */
export const POLL_MS = 500
/** The engine's names for a make's stages, as the page words them. */
export const STAGES = ['write', 'check', 'render', 'gate', 'review', 'done'] as const

function plainObject(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value)
}

/** An ask as the main process hands it, checked; null for anything else. */
export function validAnimationsAsk(value: unknown): AnimationsAsk | null {
  if (!plainObject(value)) return null
  const { project_id: id, seq, kind, params } = value
  if (typeof id !== 'string' || !PROJECT_ID.test(id)) return null
  if (typeof seq !== 'number' || !Number.isSafeInteger(seq)) return null
  if (typeof kind !== 'string' || !(ANIM_ASK_KINDS as readonly string[]).includes(kind)) return null
  if (!plainObject(params)) return null
  return { project_id: id, seq, kind: kind as AnimAskKind, params }
}

// ---- telling the editor -----------------------------------------------------

const queues = new Map<string, Promise<unknown>>()

/** One message at a time per project, in order. */
function tell(projectId: string, message: Record<string, unknown>): Promise<boolean> {
  const bridge = window.studio?.editor
  if (!bridge?.animations) return Promise.resolve(false)
  const send = bridge.animations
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

/** A route's own plain sentence when it refused (its detail, or the
 *  detail's message), else `fallback`. */
export function plainError(status: number, body: unknown, fallback: string): string {
  const detail = plainObject(body) ? body.detail : undefined
  if (typeof detail === 'string' && detail.trim()) return t(detail.trim())
  if (plainObject(detail) && typeof detail.message === 'string' && detail.message.trim()) return t(detail.message.trim())
  if (status === 0) return t('Clips Kitty did not answer. Try again.')
  return t(fallback)
}

export class RouteError extends Error {}

/** One call to the engine; a refusal throws a RouteError with its plain line. */
export async function call<T>(path: string, init?: RequestInit, fallback = 'That did not work. Try again.'): Promise<T> {
  let res: Response
  try {
    res = await fetch(`${API_BASE}${path}`, { headers: { 'Content-Type': 'application/json' }, ...init })
  } catch {
    throw new RouteError(plainError(0, null, fallback))
  }
  const body = (await res.json().catch(() => null)) as unknown
  if (!res.ok) throw new RouteError(plainError(res.status, body, fallback))
  return body as T
}

async function projectOf(projectId: string): Promise<EditorProject> {
  const s = editorStore()
  if (s.shownId === projectId && s.project?.id === projectId) return s.project
  return editorApi.project(projectId)
}

async function clipOf(projectId: string): Promise<number> {
  const id = (await projectOf(projectId)).clip?.id
  if (typeof id !== 'number') throw new RouteError(t('This clip is no longer in the Library.'))
  return id
}

function text(value: unknown, max = 2000): string {
  return typeof value === 'string' ? value.slice(0, max) : ''
}

function seconds(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? Math.round(value * 1000) / 1000 : undefined
}

function variablesOf(value: unknown): Record<string, unknown> | undefined {
  if (!plainObject(value)) return undefined
  const out: Record<string, unknown> = {}
  for (const [k, v] of Object.entries(value).slice(0, 40)) {
    if (!/^[A-Za-z0-9_-]{1,64}$/.test(k)) continue
    if (typeof v === 'string' || typeof v === 'number' || typeof v === 'boolean') out[k] = typeof v === 'string' ? v.slice(0, 2000) : v
  }
  return out
}

// ---- the answers -----------------------------------------------------------------

/** Whether the page is offered for a project, and whether HyperFrames can
 *  render here (GET /animations/status). */
export async function sendAnimationsOffer(): Promise<void> {
  const s = editorStore()
  const id = s.shownId
  if (!id) return
  const project = s.project?.id === id ? s.project : null
  const available = offerFor(project)
  let ready = { ok: false, text: '' }
  if (available) {
    const status = await call<{ ready: boolean; message?: string }>('/animations/status').catch(() => null)
    ready = status ? { ok: !!status.ready, text: status.ready ? '' : text(status.message, 400) } : { ok: false, text: '' }
  }
  await tell(id, { kind: 'offer', available, ready })
}

async function answerCatalog(id: string, re: number): Promise<void> {
  try {
    const got = await call<{ items: unknown[]; version: string }>('/animations/catalog?all=1', undefined,
      "Couldn't read the animations. Try again.")
    await tell(id, { kind: 'catalog', re, version: got.version, items: got.items })
  } catch (e) {
    await tell(id, { kind: 'failed', re, text: (e as Error).message })
  }
}

async function answerPreview(id: string, re: number, params: Record<string, unknown>): Promise<void> {
  const name = text(params.name, 80)
  const got = await call<{ poster?: string; frames?: string[]; error?: string }>(
    `/animations/preview?name=${encodeURIComponent(name)}`
  ).catch((e: Error) => ({ error: e.message }) as { poster?: string; frames?: string[]; error?: string })
  if (got.error) await tell(id, { kind: 'preview', re, name, error: got.error })
  else await tell(id, { kind: 'preview', re, name, poster: got.poster ?? '', frames: got.frames ?? [] })
}

async function answerEffect(id: string, re: number, params: Record<string, unknown>): Promise<void> {
  const name = text(params.name, 80)
  try {
    const got = await call<{ name: string; variables: unknown[]; duration: unknown; default_length: unknown }>(
      `/animations/effect?name=${encodeURIComponent(name)}`
    )
    await tell(id, {
      kind: 'effect', re, name: got.name, variables: got.variables ?? [], duration: got.duration ?? null,
      default_length: got.default_length ?? null
    })
  } catch (e) {
    await tell(id, { kind: 'failed', re, text: (e as Error).message })
  }
}

/** The settings of one layer, for the page to edit: from the layer's record
 *  (what it was made from) and the block's typed variables. A layer written
 *  by AI Chat (no effect) is not editable here: it can still be moved,
 *  trimmed or deleted. */
async function answerLayer(id: string, re: number, params: Record<string, unknown>): Promise<void> {
  const file = text(params.file, 200)
  try {
    const record = await call<Record<string, unknown>>(`/animations/record?file=${encodeURIComponent(file)}`)
    const effect = typeof record.effect === 'string' ? record.effect : ''
    const editable = !!effect && (record.kind === 'block' || record.kind === 'template')
    let variables: unknown[] = []
    let title = text(record.label, 200)
    if (editable) {
      const got = await call<{ title?: string; variables?: unknown[] }>(
        `/animations/effect?name=${encodeURIComponent(effect)}`
      ).catch(() => null)
      variables = got?.variables ?? []
      title = got?.title || title
    }
    await tell(id, {
      kind: 'layer', re, file, editable, effect, title, values: record.variables ?? {}, variables,
      start: record.start ?? 0, duration: record.duration ?? 0, hyperframes: record.hyperframes ?? '',
      by: record.by ?? ''
    })
  } catch (e) {
    await tell(id, { kind: 'failed', re, text: (e as Error).message })
  }
}

/** Reads a make's progress until it finishes, forwarding each change. */
function pollProgress(id: string, re: number, run: string): () => void {
  let stopped = false
  let last = ''
  const tick = async (): Promise<void> => {
    if (stopped) return
    const p = await api.animationProgress(run).catch(() => null)
    if (stopped) return
    if (p && p.stage) {
      const fraction = typeof p.pct === 'number' ? Math.max(0, Math.min(1, p.pct / 100)) : null
      const message = { kind: 'progress', re, stage: p.stage, fraction, eta_s: p.eta_s ?? null }
      const key = JSON.stringify([p.stage, fraction === null ? null : Math.round(fraction * 50), p.eta_s ? Math.round(p.eta_s) : null])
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

function runId(): string {
  return `page-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`
}

/** Add or Update: accepted at once, then progress, then done or failed. */
async function answerMake(id: string, re: number, params: Record<string, unknown>, action: 'add' | 'update'): Promise<void> {
  await tell(id, { kind: 'accepted', re })
  const run = runId()
  const stop = pollProgress(id, re, run)
  try {
    const clip = await clipOf(id)
    const start = seconds(params.start)
    const duration = seconds(params.duration)
    const variables = variablesOf(params.variables)
    let got: Record<string, unknown>
    if (action === 'add') {
      got = await call<Record<string, unknown>>(`/clips/${clip}/animations`, {
        method: 'POST',
        body: JSON.stringify({
          effect: text(params.effect, 80), variables: variables ?? {}, start: start ?? 0,
          ...(duration !== undefined ? { duration } : {}), ...(params.until_end === true ? { until_end: true } : {}),
          project_id: id, progress_id: run, source: 'page'
        })
      }, 'The animation could not be made.')
    } else {
      got = await call<Record<string, unknown>>(`/clips/${clip}/animations`, {
        method: 'PATCH',
        body: JSON.stringify({
          which: text(params.file, 200), ...(start !== undefined ? { start } : {}),
          ...(duration !== undefined ? { duration } : {}), ...(variables ? { variables } : {}),
          project_id: id, progress_id: run, source: 'page'
        })
      }, 'The animation could not be changed.')
    }
    stop()
    if (got.mode === 'same' && action === 'add') {
      await tell(id, { kind: 'failed', re, text: t('That animation is already there at that time.') })
      return
    }
    const overlay = plainObject(got.overlay) ? got.overlay : {}
    const file = typeof overlay.file === 'string' ? overlay.file : text(params.file, 200)
    await tell(id, {
      kind: 'done', re, action, file, name: text(got.title ?? overlay.label ?? got.layer, 200),
      start: got.start ?? overlay.start ?? start ?? 0, duration: got.duration ?? overlay.duration ?? duration ?? 0,
      applied: got.applied ?? ''
    })
  } catch (e) {
    stop()
    await tell(id, { kind: 'failed', re, text: (e as Error).message })
  }
}

async function answerDelete(id: string, re: number, params: Record<string, unknown>): Promise<void> {
  const file = text(params.file, 200)
  try {
    const clip = await clipOf(id)
    await call(`/clips/${clip}/animations?project_id=${encodeURIComponent(id)}&which=${encodeURIComponent(file)}`, {
      method: 'DELETE'
    }, 'The animation could not be deleted.')
    await tell(id, { kind: 'done', re, action: 'delete', file })
  } catch (e) {
    await tell(id, { kind: 'failed', re, text: (e as Error).message })
  }
}

/** One ask from the editor's page, answered. */
export async function onAnimationsAsk(ask: AnimationsAsk): Promise<void> {
  const { project_id: id, seq, params } = ask
  switch (ask.kind) {
    case 'animations.catalog':
      return answerCatalog(id, seq)
    case 'animations.preview':
      return answerPreview(id, seq, params)
    case 'animations.effect':
      return answerEffect(id, seq, params)
    case 'animations.layer':
      return answerLayer(id, seq, params)
    case 'animations.add':
      return answerMake(id, seq, params, 'add')
    case 'animations.update':
      return answerMake(id, seq, params, 'update')
    case 'animations.delete':
      return answerDelete(id, seq, params)
  }
}

let connected = false
/** Listen to the page's asks once (App.tsx calls this at start). */
export function connectEditorAnimations(): void {
  const bridge = window.studio?.editor
  if (connected || !bridge?.onAnimationsAsk) return
  connected = true
  bridge.onAnimationsAsk((raw) => {
    const ask = validAnimationsAsk(raw)
    if (ask) void onAnimationsAsk(ask).catch(() => undefined)
  })
}
