/** The AI Chat box's model picker, as plain data.
 *
 *  Like Settings → AI: first the source, in this order: "Ollama" (the models
 *  on this PC), "OpenRouter", and "Provider key" (the providers with a key or
 *  a sign-in); then one dropdown with only that source's models. For Provider
 *  key, the provider comes in between, and only its models are listed. All
 *  from the groups the engine sends (GET /agent/models). A row that needs a
 *  key opens Settings → AI.
 *
 *  No imports, so tests run it with plain Node. The English words come back
 *  as they are; the component passes each through t().
 */

export interface PickerModel {
  spec: string
  name: string
  tools: boolean
  note: string
}

export interface PickerGroup {
  id: string
  label: string
  settings: boolean
  message: string
  models: PickerModel[]
  /** A key or sign-in is in place. Missing: read from `settings`. */
  has_key?: boolean
}

export interface PickerOption {
  value: string
  name: string
  /** "Uses tools" or "No tools", or a group's message. */
  badge: string
  tooltip: string
  disabled: boolean
}

export interface PickerSection {
  label: string
  options: PickerOption[]
}

/** The value of a row that opens Settings → AI on that provider. */
export const SETTINGS_PREFIX = 'settings:'

export const USES_TOOLS = 'Uses tools'
export const NO_TOOLS = 'No tools'
export const USES_TOOLS_TIP = 'This model can use tools, so it can run Clips Kitty for you from this box.'
export const NO_TOOLS_TIP = "This model can't use tools, so it can't run Clips Kitty from this box. Choose one marked Uses tools."
export const SETTINGS_TIP = 'Opens Settings → AI, where you add your key or sign in.'

export function settingsProvider(value: string): string {
  return value.startsWith(SETTINGS_PREFIX) ? value.slice(SETTINGS_PREFIX.length) : ''
}

export function pickerSections(groups: PickerGroup[]): PickerSection[] {
  return groups.map((group) => {
    if (group.models.length > 0) {
      return {
        label: group.label,
        options: group.models.map((m) => ({
          value: m.spec,
          name: m.name,
          badge: m.tools ? USES_TOOLS : NO_TOOLS,
          tooltip: [m.tools ? USES_TOOLS_TIP : NO_TOOLS_TIP, m.note].filter(Boolean).join(' '),
          disabled: false
        }))
      }
    }
    // One row saying why it is empty. Opens Settings when that is the fix.
    return {
      label: group.label,
      options: [
        {
          value: group.settings ? `${SETTINGS_PREFIX}${group.id}` : `empty:${group.id}`,
          name: '',
          badge: group.message,
          tooltip: group.settings ? SETTINGS_TIP : group.message,
          disabled: !group.settings
        }
      ]
    }
  })
}

/** The short name shown on the closed picker: the model's own name, without
 *  the provider in front ("gemma4:e4b", "Google: Gemma 4 26B A4B"). */
export function shortName(spec: string, groups: PickerGroup[]): string {
  for (const group of groups) {
    const found = group.models.find((m) => m.spec === spec)
    if (found) return found.name
  }
  const slash = spec.indexOf('/')
  return slash >= 0 ? spec.slice(slash + 1) : spec
}

// ---- each source's models -------------------------------------------------------

export type DropdownId = 'ollama' | 'openrouter' | 'provider' | 'server'

export interface PickerDropdown {
  id: DropdownId
  /** The dropdown's own name, shown on it when its model is not the one in use. */
  name: string
  tooltip: string
  /** One section without a label for Ollama and OpenRouter; one per provider
   *  for Provider key. */
  sections: PickerSection[]
  /** The box's model is one of this dropdown's. */
  chosen: boolean
}

export const OLLAMA_ID = 'ollama'
export const OPENROUTER_ID = 'openrouter'
/** The person's own local server (Settings > Advanced settings). No key. */
export const SERVER_ID = 'local_server'
export const ADD_OPENROUTER_KEY = 'Add your OpenRouter key in Settings'
export const ADD_PROVIDER_KEY = 'Add a provider key in Settings'
export const OLLAMA_TIP = 'Models on this PC, through Ollama. Free, and nothing leaves your PC.'
export const OPENROUTER_TIP = 'Models through OpenRouter, on your own OpenRouter key.'
export const SERVER_TIP = 'Models on your own local server, from Settings > Advanced settings.'
export const PROVIDER_TIP =
  'Models from the providers you added your own key for, or signed in to, in Settings → AI.'

function hasKey(group: PickerGroup): boolean {
  return group.has_key ?? !group.settings
}

export function dropdownOf(spec: string): DropdownId {
  if (spec.startsWith(`${OLLAMA_ID}/`)) return 'ollama'
  if (spec.startsWith(`${OPENROUTER_ID}/`)) return 'openrouter'
  if (spec.startsWith(`${SERVER_ID}/`)) return 'server'
  return 'provider'
}

/** Each source's models, in his order: Ollama, OpenRouter, Provider key. The
 *  picker shows one of them at a time (sourceModels). */
export function pickerDropdowns(groups: PickerGroup[], value: string): PickerDropdown[] {
  const local = groups.filter((g) => g.id === OLLAMA_ID)
  const openrouter = groups.find((g) => g.id === OPENROUTER_ID)
  const others = directGroups(groups)
  const keyed = others.filter(hasKey)
  const has = (sections: PickerSection[]): boolean =>
    !!value && sections.some((s) => s.options.some((o) => o.value === value))

  const plain = (sections: PickerSection[]): PickerSection[] =>
    sections.length ? [{ label: '', options: sections.flatMap((s) => s.options) }] : []

  const ollama = plain(pickerSections(local))

  let router: PickerSection[]
  if (openrouter && !hasKey(openrouter)) {
    router = [
      {
        label: '',
        options: [
          {
            value: `${SETTINGS_PREFIX}${OPENROUTER_ID}`,
            name: '',
            badge: ADD_OPENROUTER_KEY,
            tooltip: SETTINGS_TIP,
            disabled: false
          }
        ]
      }
    ]
  } else {
    router = plain(pickerSections(openrouter ? [openrouter] : []))
  }

  let provider: PickerSection[]
  if (groups.length === 0) {
    // Not listed yet: say nothing rather than "add a key".
    provider = []
  } else if (keyed.length) {
    provider = pickerSections(keyed)
  } else {
    // One row. It opens Settings → AI on the first direct provider.
    const first = others.find((g) => g.settings)?.id || 'openai'
    provider = [
      {
        label: '',
        options: [
          {
            value: `${SETTINGS_PREFIX}${first}`,
            name: '',
            badge: ADD_PROVIDER_KEY,
            tooltip: SETTINGS_TIP,
            disabled: false
          }
        ]
      }
    ]
  }

  const server = plain(pickerSections(groups.filter((g) => g.id === SERVER_ID)))
  const own: PickerDropdown[] = hasServer(groups, value)
    ? [{ id: 'server', name: 'Local server', tooltip: SERVER_TIP, sections: server, chosen: has(server) }]
    : []

  return [
    { id: 'ollama', name: 'Ollama', tooltip: OLLAMA_TIP, sections: ollama, chosen: has(ollama) },
    { id: 'openrouter', name: 'OpenRouter', tooltip: OPENROUTER_TIP, sections: router, chosen: has(router) },
    { id: 'provider', name: 'Provider key', tooltip: PROVIDER_TIP, sections: provider, chosen: has(provider) },
    ...own
  ]
}

// ---- source first, then that source's models (like Settings → AI) ---------

/** The picker's first choice, like Settings → AI's: where the model runs.
 *  Only the chosen source's models are listed after it. */
export interface PickerSource {
  id: DropdownId
  name: string
  tooltip: string
}

export const SOURCES: PickerSource[] = [
  { id: 'ollama', name: 'Ollama (this PC)', tooltip: OLLAMA_TIP },
  { id: 'openrouter', name: 'OpenRouter', tooltip: OPENROUTER_TIP },
  { id: 'provider', name: 'Provider key', tooltip: PROVIDER_TIP }
]

const SERVER_SOURCE: PickerSource = { id: 'server', name: 'Local server', tooltip: SERVER_TIP }

function hasServer(groups: PickerGroup[], value: string): boolean {
  return dropdownOf(value) === 'server' || groups.some((g) => g.id === SERVER_ID)
}

/** The sources to offer: the three, and Local server only for someone who set
 *  one up, so nobody else sees a choice they have no use for. */
export function sourcesFor(groups: PickerGroup[], value: string): PickerSource[] {
  return hasServer(groups, value) ? [...SOURCES, SERVER_SOURCE] : SOURCES
}

/** The source the picker starts on: the one the box's model comes from, or
 *  Ollama (this PC) before there is a model. */
export function startSource(value: string): DropdownId {
  return value ? dropdownOf(value) : 'ollama'
}

/** One provider in the Provider key source's provider choice. */
export interface ProviderChoice {
  /** The group's id, or `settings:<id>` for one that opens Settings → AI. */
  value: string
  label: string
  /** "Add your key in Settings", for a provider with no key yet. */
  badge: string
  hasKey: boolean
}

function directGroups(groups: PickerGroup[]): PickerGroup[] {
  return groups.filter((g) => g.id !== OLLAMA_ID && g.id !== OPENROUTER_ID && g.id !== SERVER_ID)
}

/** The Provider key source's providers, as Settings → AI lists them: the ones
 *  with a key or a sign-in first, then the ones that only open Settings to
 *  add one. A provider that has neither and can't be set up is left out. */
export function providerChoices(groups: PickerGroup[]): ProviderChoice[] {
  const others = directGroups(groups)
  const keyed = others.filter(hasKey).map((g) => ({ value: g.id, label: g.label, badge: '', hasKey: true }))
  const unkeyed = others
    .filter((g) => !hasKey(g) && g.settings)
    .map((g) => ({
      value: `${SETTINGS_PREFIX}${g.id}`,
      label: g.label,
      badge: g.message || ADD_PROVIDER_KEY,
      hasKey: false
    }))
  return [...keyed, ...unkeyed]
}

/** The provider the box's model comes from: the group that lists it, else
 *  the part before its first slash. */
export function providerOf(spec: string, groups: PickerGroup[]): string {
  if (!spec) return ''
  const holder = directGroups(groups).find((g) => g.models.some((m) => m.spec === spec))
  if (holder) return holder.id
  const slash = spec.indexOf('/')
  return slash > 0 ? spec.slice(0, slash) : ''
}

/** The provider the Provider key source starts on: the model's own when it
 *  has a key, else the first with a key, else none. */
export function startProvider(groups: PickerGroup[], value: string): string {
  const keyed = providerChoices(groups).filter((c) => c.hasKey)
  const own = dropdownOf(value) === 'provider' ? providerOf(value, groups) : ''
  if (own && keyed.some((c) => c.value === own)) return own
  return keyed[0]?.value ?? ''
}

/** The one model dropdown for a source: only that source's models. For
 *  Provider key, only the chosen provider's, or one row that opens Settings
 *  when no provider has a key. */
export function sourceModels(
  groups: PickerGroup[],
  value: string,
  source: DropdownId,
  provider = ''
): PickerDropdown {
  const all = pickerDropdowns(groups, value)
  // Local server chosen, then taken away: nothing of it is left to list.
  const base = all.find((d) => d.id === source) ?? { ...all[0], sections: [], chosen: false }
  if (source !== 'provider') return base
  const group = directGroups(groups).find((g) => g.id === provider && hasKey(g))
  if (!group) return base
  const sections = plainSections(pickerSections([group]))
  const chosen = !!value && sections.some((s) => s.options.some((o) => o.value === value))
  return { ...base, sections, chosen }
}

function plainSections(sections: PickerSection[]): PickerSection[] {
  return sections.length ? [{ label: '', options: sections.flatMap((s) => s.options) }] : []
}
