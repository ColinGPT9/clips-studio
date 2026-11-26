/** The Ask Clips Kitty box's model picker, as plain data.
 *
 *  Three dropdowns side by side, in this order: "Ollama" (the models on this
 *  PC), "OpenRouter", and "Provider key" (only the providers with a key or a
 *  sign-in, grouped by provider), from the groups the engine sends
 *  (GET /agent/models). A row that needs a key opens Settings → AI.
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

// ---- the three dropdowns ------------------------------------------------------

export type DropdownId = 'ollama' | 'openrouter' | 'provider'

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
export const ADD_OPENROUTER_KEY = 'Add your OpenRouter key in Settings'
export const ADD_PROVIDER_KEY = 'Add a provider key in Settings'
export const OLLAMA_TIP = 'Models on this PC, through Ollama. Free, and nothing leaves your PC.'
export const OPENROUTER_TIP = 'Models through OpenRouter, on your own OpenRouter key.'
export const PROVIDER_TIP =
  'Models from the providers you added your own key for, or signed in to, in Settings → AI.'

function hasKey(group: PickerGroup): boolean {
  return group.has_key ?? !group.settings
}

export function dropdownOf(spec: string): DropdownId {
  if (spec.startsWith(`${OLLAMA_ID}/`)) return 'ollama'
  if (spec.startsWith(`${OPENROUTER_ID}/`)) return 'openrouter'
  return 'provider'
}

/** The box's three dropdowns, in his order: Ollama, OpenRouter, Provider key. */
export function pickerDropdowns(groups: PickerGroup[], value: string): PickerDropdown[] {
  const local = groups.filter((g) => g.id === OLLAMA_ID)
  const openrouter = groups.find((g) => g.id === OPENROUTER_ID)
  const others = groups.filter((g) => g.id !== OLLAMA_ID && g.id !== OPENROUTER_ID)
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

  return [
    { id: 'ollama', name: 'Ollama', tooltip: OLLAMA_TIP, sections: ollama, chosen: has(ollama) },
    { id: 'openrouter', name: 'OpenRouter', tooltip: OPENROUTER_TIP, sections: router, chosen: has(router) },
    { id: 'provider', name: 'Provider key', tooltip: PROVIDER_TIP, sections: provider, chosen: has(provider) }
  ]
}
