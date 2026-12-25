/** Other languages inside Clips Kitty Editor (step "langs").
 *
 *  Subtitles and dubbing are made from the editor's own Text & Captions >
 *  Other languages page, never from a window of the app over the editor. That
 *  page draws and keeps its choices; the work stays here, in the app: this
 *  module answers each of the page's asks (relayed by the main process,
 *  ui/src/main/editor.ts) with the engine's existing routes, and makes the
 *  tabs with makeLanguageTabs() in lib/editor.ts, unchanged.
 *
 *  What it tells the editor (through window.studio.editor.languages):
 *  - offer: whether the page is there for the shown project (a clip project
 *    whose clip is there, as before);
 *  - the answers to options, voices, glossary and model;
 *  - a make's accepted, progress, done or failed.
 *  Strings the person reads are in the app's language (t()). Language names
 *  in the options are in the EDITOR's language (the locale its ask gives):
 *  each row's shown name, with its own name (lib/languageNames.ts).
 *
 *  The contract is docs/editor-suite/api/k2-editor.md ("Other languages"). */
import { api, editorApi, EditorRouteError } from './api'
import { editorStore, isAddingTabs, makeLanguageTabs } from './editor'
import { publishState } from './editorOpening'
import { activeLocale, languageLabel, t } from './i18n'
import { optionRows, tabNames, validLocale } from './languageNames'
import type { EditorProject } from './api'
import type { StudioEvent } from './types'

// ---- the messages (a word-for-word copy of ui/src/main/editorLanguages.ts) ----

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

// ---- small helpers ----------------------------------------------------------

const PROJECT_ID = /^[0-9a-f]{32}$/
const LANGUAGE = /^[a-z]{2,3}(-[A-Za-z0-9]{2,8})?$/
/** The same keys the old Other languages window used, so choices made there carry over. */
export const REMEMBER = 'multilingual-languages'
export const VOICES = 'multilingual-voices'
/** The "Dub the voice" choice, remembered like the languages. */
export const DUB = 'multilingual-dub'
// Translation wants multilingual strength, and Qwen is better at it than
// the clipping model. Offered, never required.
export const RECOMMENDED = 'qwen2.5:7b'
const MAX_LANGUAGES = 64
const MAX_VOICES = 300

function plainObject(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value)
}

function remembered<T>(key: string, fallback: T, valid: (v: unknown) => v is T): T {
  try {
    const value: unknown = JSON.parse(localStorage.getItem(key) ?? '')
    return valid(value) ? value : fallback
  } catch {
    return fallback
  }
}

function keep(key: string, value: unknown): void {
  try {
    localStorage.setItem(key, JSON.stringify(value))
  } catch {
    // Not remembered this time (storage off or full): the choice still works.
  }
}

function isCodes(value: unknown): value is string[] {
  return Array.isArray(value) && value.length <= MAX_LANGUAGES && value.every((c) => typeof c === 'string' && LANGUAGE.test(c))
}

function isBoolean(value: unknown): value is boolean {
  return typeof value === 'boolean'
}

function isVoices(value: unknown): value is Record<string, string> {
  if (!plainObject(value)) return false
  const entries = Object.entries(value)
  return (
    entries.length <= MAX_VOICES &&
    entries.every(([code, id]) => LANGUAGE.test(code) && typeof id === 'string' && id.length <= 200)
  )
}

/** The page's own words for a voice, as the old window showed it. */
export function voiceLabel(v: { name?: string; country?: string; quality?: string; id: string }): string {
  return [v.name, v.country, v.quality].filter(Boolean).join(' · ') || v.id
}

/** Whether the editor's page is there for a project: a clip project whose
 *  clip is there (the rule the strip's button had). */
export function offerFor(project: Parameters<typeof publishState>[0]): boolean {
  return publishState(project) !== 'none'
}

// ---- telling the editor -----------------------------------------------------

/** One message at a time per project, in order (each is its own call). */
const queues = new Map<string, Promise<unknown>>()

function tell(projectId: string, message: LanguagesMessage): Promise<boolean> {
  const bridge = window.studio?.editor
  if (!bridge?.languages) return Promise.resolve(false)
  const send = bridge.languages
  const before = queues.get(projectId) ?? Promise.resolve()
  const next = before.then(
    () => send(projectId, message as unknown as Record<string, unknown>).then((r) => r.delivered),
    () => send(projectId, message as unknown as Record<string, unknown>).then((r) => r.delivered)
  )
  const settled = next.catch(() => false)
  queues.set(projectId, settled)
  void settled.then(() => {
    if (queues.get(projectId) === settled) queues.delete(projectId)
  })
  return settled
}

/** Tell the editor whether its Other languages page is there for the shown
 *  project. The Editor page calls this when the shown project changes. */
export function sendOffer(): void {
  const s = editorStore()
  const id = s.shownId
  if (!id) return
  const project = s.project?.id === id ? s.project : null
  void tellOffer(id, offerFor(project))
}

/** The project's language tabs as the editor takes them. */
export function tabMap(tabs: { timeline: string; language: string }[]): Record<string, string> {
  return Object.fromEntries(tabs.map((x) => [x.timeline, x.language]))
}

let offers = 0
/** The offer with the project's language tabs: the editor asks for nothing
 *  until its page is looked at, and has to know from the start which tabs
 *  are languages (their Export is not the clip's Save). */
async function tellOffer(projectId: string, available: boolean): Promise<void> {
  const turn = ++offers
  const found = available ? await editorApi.languages(projectId).catch(() => null) : null
  // Another offer was made meanwhile: that one is what is true now.
  if (turn !== offers) return
  await tell(projectId, found ? { kind: 'offer', available, tabs: tabMap(found.tabs) } : { kind: 'offer', available })
}

// ---- a make under way, per project ------------------------------------------

const making = new Map<string, { text: string; fraction: number | null }>()

function progress(projectId: string, text: string, fraction: number | null, phase: 'working' | 'reopening'): void {
  const now = making.get(projectId)
  if (!now) return
  // A step said again with nearly the same fraction is not news.
  if (phase === 'working' && now.text === text && fraction !== null && now.fraction !== null && Math.abs(fraction - now.fraction) < 0.02) {
    return
  }
  making.set(projectId, { text, fraction })
  void tell(projectId, { kind: 'progress', text, fraction, phase })
}

/** kitty_editor/languages.py prepare()'s step for one language. */
const TRANSLATING = /^Translating into ([a-z]{2,3}(?:-[A-Za-z0-9]{2,8})?)$/

/** An engine step in the app's language. A language's step names the
 *  language as every list does ("Translating into Spanish (Español)"),
 *  never by its code. */
export function stepText(message: string): string {
  const one = TRANSLATING.exec(message)
  if (one) return t('Translating into {language}').replace('{language}', languageLabel(one[1]))
  return t(message)
}

/** The engine's own step for a make under way ('multilingual' progress
 *  events carry the project's id). App.tsx calls this with every event. */
export function onEditorLanguagesEvent(e: StudioEvent): void {
  if (e.type !== 'progress' || e.stage !== 'multilingual' || !e.message) return
  const id = e.project_id
  if (!id || !making.has(id)) return
  progress(id, stepText(e.message), typeof e.fraction === 'number' && Number.isFinite(e.fraction) ? e.fraction : null, 'working')
}

// ---- the answers ------------------------------------------------------------

/** Why something could not be read or done, in plain words, and whether
 *  Try again makes sense. A project that is gone also takes the page away. */
function failure(projectId: string, e: unknown): { text: string; retry: boolean } {
  if (e instanceof TypeError || (e instanceof EditorRouteError && e.status === 0)) {
    return { text: t('Clips Kitty is still starting. Try again in a moment.'), retry: true }
  }
  if (e instanceof EditorRouteError && e.status === 404) {
    void tell(projectId, { kind: 'offer', available: false })
    return { text: t('That clip or video is no longer in the Library.'), retry: false }
  }
  if (e instanceof EditorRouteError && e.message) return { text: t(e.message), retry: true }
  return { text: t('Clips Kitty could not read the language options. Try again in a moment.'), retry: true }
}

/** The project as the page has it, or read from the engine. */
async function projectOf(projectId: string): Promise<EditorProject> {
  const s = editorStore()
  if (s.shownId === projectId && s.project?.id === projectId) return s.project
  return editorApi.project(projectId)
}

/** Whether a translation can start now, and the translation model line. */
async function readiness(): Promise<{ ready: { ok: boolean; text: string }; model: ModelState }> {
  const [ai, settings] = await Promise.all([api.ai().catch(() => null), api.settings().catch(() => null)])
  if (ai && ai.active.local === false) {
    // A cloud AI translates; the local translation model does not apply.
    return { ready: { ok: true, text: '' }, model: { state: 'cloud', model: ai.active.model || '' } }
  }
  const chosen = settings?.translation_model || ''
  let installed: string[]
  try {
    installed = (await api.models()).installed.map((m) => m.name)
  } catch {
    return {
      ready: { ok: false, text: t('Ollama isn’t running, so nothing can be translated. Start Ollama, then press Try again.') },
      model: chosen ? { state: 'using', model: chosen } : { state: 'suggest', model: RECOMMENDED }
    }
  }
  const qwen = installed.find((n) => n.startsWith('qwen'))
  const model: ModelState = chosen
    ? { state: 'using', model: chosen }
    : qwen
      ? { state: 'qwenInstalled', model: qwen }
      : { state: 'suggest', model: RECOMMENDED }
  if (installed.length === 0) {
    return { ready: { ok: false, text: t('No AI model is installed. Install one in Settings, then press Try again.') }, model }
  }
  return { ready: { ok: true, text: '' }, model }
}

async function answerOptions(projectId: string, re: number, params: Record<string, unknown>): Promise<void> {
  let message: LanguagesMessage
  // The names in the editor's own language; an older editor says none.
  const namesIn = validLocale(params.locale) ?? activeLocale()
  try {
    const project = await projectOf(projectId)
    if (!offerFor(project)) {
      void tell(projectId, { kind: 'offer', available: false })
      return
    }
    const clipId = project.clip?.id
    const [list, tabs, state, glossary, voice] = await Promise.all([
      api.languages(),
      editorApi.languages(projectId),
      readiness(),
      clipId === undefined ? Promise.resolve(null) : api.glossary(clipId).catch(() => null),
      // Who speaks a dub: a paid voice costs the person's own credits, so the
      // editor says about how many characters a make sends.
      api.voice().catch(() => null)
    ])
    // (ElevenLabs, or OpenRouter with a voice maker that is not free.)
    const paidDub = voice?.engines.find((e) => e.id === voice.engine && e.cloud && e.paid && e.has_key)
    message = {
      kind: 'options',
      re,
      languages: optionRows(list.languages, namesIn),
      namesIn,
      dubbing: list.dubbing_available,
      dub: remembered<boolean>(DUB, false, isBoolean),
      have: tabs.tabs.map((x) => x.language),
      tabs: tabMap(tabs.tabs),
      pending: tabs.pending,
      picked: remembered<string[]>(REMEMBER, [], isCodes),
      voices: remembered<Record<string, string>>(VOICES, {}, isVoices),
      glossary: glossary ? { protected: glossary.protected, ignored: glossary.ignored } : null,
      model: state.model,
      ready: state.ready,
      busy: making.get(projectId) ?? null,
      paid: paidDub ? { name: paidDub.name, characters: Math.max(0, Math.round(tabs.characters ?? 0)) } : null
    }
  } catch (e) {
    message = { kind: 'failed', re, ...failure(projectId, e) }
  }
  await tell(projectId, message)
}

async function answerVoices(projectId: string, re: number, params: Record<string, unknown>): Promise<void> {
  const language = params.language
  if (typeof language !== 'string' || !LANGUAGE.test(language)) {
    await tell(projectId, { kind: 'failed', re, text: t('That language is not offered.'), retry: false })
    return
  }
  try {
    const r = await api.voicesFor(language)
    await tell(projectId, {
      kind: 'voices',
      re,
      language,
      voices: r.voices.slice(0, MAX_VOICES).map((v) => ({ id: v.id, label: voiceLabel(v), ready: v.ready !== false })),
      default: r.default,
      message: r.message ? t(r.message) : ''
    })
  } catch (e) {
    await tell(projectId, { kind: 'failed', re, ...failure(projectId, e) })
  }
}

async function answerGlossary(projectId: string, re: number, params: Record<string, unknown>): Promise<void> {
  const term = typeof params.term === 'string' ? params.term.trim() : ''
  const rule = params.rule
  if (!term || term.length > 100 || (rule !== 'protect' && rule !== 'ignore' && rule !== 'auto')) {
    await tell(projectId, { kind: 'failed', re, text: t('That word could not be kept.'), retry: false })
    return
  }
  try {
    const clipId = (await projectOf(projectId)).clip?.id
    if (clipId === undefined) {
      await tell(projectId, { kind: 'failed', re, text: t('That word could not be kept.'), retry: false })
      return
    }
    await api.ruleTerm(clipId, term, rule)
    const g = await api.glossary(clipId)
    await tell(projectId, { kind: 'glossary', re, protected: g.protected, ignored: g.ignored })
  } catch (e) {
    await tell(projectId, { kind: 'failed', re, ...failure(projectId, e) })
  }
}

/** A model tag as Ollama names one ("qwen2.5:7b"), nothing else. */
const MODEL_TAG = /^[A-Za-z0-9][\w.\-/]{0,80}(:[\w.\-]{1,40})?$/

async function answerModel(projectId: string, re: number, params: Record<string, unknown>): Promise<void> {
  const action = params.action
  const model = typeof params.model === 'string' ? params.model : ''
  try {
    if (action === 'clipping') {
      await api.patchSettings({ translation_model: '' })
    } else if (action === 'use') {
      // Only a model that is installed.
      const installed = (await api.models()).installed.map((m) => m.name)
      if (!MODEL_TAG.test(model) || !installed.includes(model)) {
        await tell(projectId, { kind: 'failed', re, text: t('That model is not installed.'), retry: true })
        return
      }
      await api.patchSettings({ translation_model: model })
    } else if (action === 'install') {
      // Only the one the page was offered.
      if (model !== RECOMMENDED) {
        await tell(projectId, { kind: 'failed', re, text: t('That model is not offered here.'), retry: false })
        return
      }
      try {
        await api.pullModel(model)
      } catch (e) {
        const why = e instanceof Error ? e.message : String(e)
        await tell(projectId, { kind: 'failed', re, text: `${t('Install failed')}: ${why}`, retry: true })
        return
      }
      await api.patchSettings({ translation_model: model })
    } else {
      await tell(projectId, { kind: 'failed', re, text: t('The translation model could not be changed.'), retry: false })
      return
    }
  } catch (e) {
    await tell(projectId, { kind: 'failed', re, ...failure(projectId, e) })
    return
  }
  await tell(projectId, { kind: 'model', re, model: (await readiness()).model })
}

function remember(params: Record<string, unknown>): void {
  if (isCodes(params.languages)) keep(REMEMBER, params.languages)
  if (isVoices(params.voices)) keep(VOICES, params.voices)
  if (isBoolean(params.dub)) keep(DUB, params.dub)
}

/** The make's body from the page's params: new languages only (the engine
 *  checks each again), the voices only when dubbing, and the name the page
 *  showed for each (the new tab's name; a bad one is left out). Null when
 *  it is not one. */
export function makeBody(
  params: Record<string, unknown>
): { languages: string[]; dub: boolean; voices: Record<string, string>; names: Record<string, string> } | null {
  const { languages, dub, voices } = params
  if (!isCodes(languages) || languages.length === 0) return null
  if (typeof dub !== 'boolean') return null
  if (voices !== undefined && !isVoices(voices)) return null
  const picked: Record<string, string> = {}
  if (dub && voices) {
    for (const code of languages) if (voices[code]) picked[code] = voices[code]
  }
  const codes = [...new Set(languages)]
  return { languages: codes, dub, voices: picked, names: tabNames(params.names, codes) }
}

async function answerMake(projectId: string, re: number, params: Record<string, unknown>): Promise<void> {
  if (making.has(projectId) || isAddingTabs()) {
    await tell(projectId, { kind: 'failed', re, text: t('Language tabs are already being made for this project.'), retry: false })
    return
  }
  const s = editorStore()
  if (s.shownId !== projectId) {
    await tell(projectId, { kind: 'failed', re, text: t('Open this project in the editor first.'), retry: false })
    return
  }
  if (!offerFor(s.project?.id === projectId ? s.project : null)) {
    await tell(projectId, { kind: 'offer', available: false })
    await tell(projectId, { kind: 'failed', re, text: t('That clip or video is no longer in the Library.'), retry: false })
    return
  }
  const body = makeBody(params)
  if (!body) {
    await tell(projectId, { kind: 'failed', re, text: t('Pick at least one language'), retry: false })
    return
  }
  // Taken before anything is awaited: a second Make while this one is
  // checked is refused, never started twice.
  making.set(projectId, { text: t('Starting…'), fraction: null })
  const state = await readiness()
  if (!state.ready.ok) {
    making.delete(projectId)
    await tell(projectId, { kind: 'failed', re, text: state.ready.text, retry: true })
    return
  }
  // The dub choice is remembered as the languages are: on at the next open.
  keep(DUB, body.dub)
  await tell(projectId, { kind: 'accepted', re, languages: body.languages })
  const reopening = t('The editor reopens with the new tabs in a few seconds.')
  let failed: string
  try {
    failed = await makeLanguageTabs(projectId, body, (step) =>
      progress(projectId, step, step === reopening ? null : (making.get(projectId)?.fraction ?? null), step === reopening ? 'reopening' : 'working')
    )
  } catch (e) {
    failed = e instanceof Error && e.message ? e.message : t('The translation did not finish.')
  } finally {
    making.delete(projectId)
  }
  // A project no longer shown gets its tabs at its next open: the main
  // process keeps this and tells the editor then.
  if (failed) await tell(projectId, { kind: 'failed', text: failed, retry: true })
  else {
    // The new tabs first: they are languages from the moment they show.
    await tellOffer(projectId, true)
    await tell(projectId, { kind: 'done', added: body.languages, text: '' })
  }
}

/** One ask from the editor's page, answered. */
export async function onLanguagesAsk(ask: LanguagesAsk): Promise<void> {
  const { project_id: id, seq, params } = ask
  switch (ask.kind) {
    case 'languages.options':
      return answerOptions(id, seq, params)
    case 'languages.voices':
      return answerVoices(id, seq, params)
    case 'languages.glossary':
      return answerGlossary(id, seq, params)
    case 'languages.model':
      return answerModel(id, seq, params)
    case 'languages.remember':
      remember(params)
      return
    case 'languages.make':
      return answerMake(id, seq, params)
  }
}

/** An ask as the main process hands it, checked; null for anything else. */
export function validAsk(value: unknown): LanguagesAsk | null {
  if (!plainObject(value)) return null
  const { project_id: id, seq, kind, params } = value
  if (typeof id !== 'string' || !PROJECT_ID.test(id)) return null
  if (typeof seq !== 'number' || !Number.isSafeInteger(seq)) return null
  if (typeof kind !== 'string' || !(ASK_KINDS as readonly string[]).includes(kind)) return null
  if (!plainObject(params)) return null
  return { project_id: id, seq, kind: kind as AskKind, params }
}

let connected = false
/** Listen to the editor's asks once (App.tsx calls this at start, beside
 *  connectEditorBridge; lib/editor.ts does not import this module, so the
 *  two do not import each other). */
export function connectEditorLanguages(): void {
  const bridge = window.studio?.editor
  if (connected || !bridge?.onLanguagesAsk) return
  connected = true
  bridge.onLanguagesAsk((raw) => {
    const ask = validAsk(raw)
    if (ask) void onLanguagesAsk(ask).catch(() => undefined)
  })
}
