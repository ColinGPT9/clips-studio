/** Language names wherever a language is listed or picked.
 *
 *  The owner, 2026-11-26: "can you say the languages in your native language
 *  you have the app set to and then the text in the other language. i don't
 *  want people to accidentally change it and not be able to get back to it".
 *
 *  So every language is named in the interface language first, then by its
 *  own name in brackets: "Chinese (中文)" in English, "Chino (中文)" in
 *  Spanish, "英语 (English)" in Chinese; once when the two are the same
 *  ("English" in English). Never its own name alone, never English alone.
 *
 *  The names are CLDR's, through the browser's Intl.DisplayNames, never
 *  written by hand; LANGUAGE_NAMES is only the fallback when Intl has none.
 *  Both parts of a label are isolated (U+2068 ... U+2069), so a right-to-left
 *  name sits correctly in left-to-right text and the other way round.
 *
 *  Pure: no imports, so a test can bundle this file alone. */

/** code -> [English name, own name]: the fallback when Intl has no name.
 *  The same set as multilingual/languages.py. */
export const LANGUAGE_NAMES: Record<string, [string, string]> = {
  en: ['English', 'English'],
  es: ['Spanish', 'Español'],
  pt: ['Portuguese', 'Português'],
  fr: ['French', 'Français'],
  de: ['German', 'Deutsch'],
  hi: ['Hindi', 'हिन्दी'],
  id: ['Indonesian', 'Bahasa Indonesia'],
  ja: ['Japanese', '日本語'],
  ru: ['Russian', 'Русский'],
  ar: ['Arabic', 'العربية'],
  zh: ['Chinese (Simplified)', '简体中文'],
  vi: ['Vietnamese', 'Tiếng Việt'],
  tl: ['Filipino', 'Filipino'],
  tr: ['Turkish', 'Türkçe'],
  ur: ['Urdu', 'اردو'],
  bn: ['Bengali', 'বাংলা'],
  th: ['Thai', 'ไทย'],
  ko: ['Korean', '한국어'],
  it: ['Italian', 'Italiano'],
  hu: ['Hungarian', 'Magyar']
}

/** First strong isolate and pop directional isolate. */
export const FSI = '⁨'
export const PDI = '⁩'

/** The code a language is NAMED by, where CLDR needs another: the app's
 *  Chinese is Simplified; Whisper calls Javanese jw. */
const NAMED_AS: Record<string, string> = { zh: 'zh-Hans', jw: 'jv' }
/** The locale a list is written IN, where Intl needs another: the app's
 *  Chinese is Simplified; Filipino's data is under fil. */
const WRITTEN_IN: Record<string, string> = { zh: 'zh-Hans', tl: 'fil' }

function namedAs(code: string): string {
  return NAMED_AS[code] ?? code
}

function writtenIn(ui: string): string {
  return WRITTEN_IN[ui] ?? ui
}

const namers = new Map<string, Intl.DisplayNames | null>()
const collators = new Map<string, Intl.Collator>()

/** One Intl.DisplayNames per locale, or null when there is none. */
function namer(locale: string): Intl.DisplayNames | null {
  if (namers.has(locale)) return namers.get(locale) ?? null
  let made: Intl.DisplayNames | null = null
  try {
    made = new Intl.DisplayNames([locale], { type: 'language', fallback: 'none' })
  } catch {
    // A locale Intl refuses (or no Intl): English's names, else the table.
    if (locale !== 'en') made = namer('en')
  }
  namers.set(locale, made)
  return made
}

function collator(locale: string): Intl.Collator {
  let made = collators.get(locale)
  if (made) return made
  try {
    made = new Intl.Collator([locale])
  } catch {
    made = new Intl.Collator(['en'])
  }
  collators.set(locale, made)
  return made
}

/** CLDR's name of `code` written in `locale`, or '' when it has none. */
function cldr(code: string, locale: string): string {
  try {
    const name = namer(locale)?.of(namedAs(code))
    if (!name || name.toLowerCase() === code.toLowerCase() || name.toLowerCase() === namedAs(code).toLowerCase()) {
      return ''
    }
    return name
  } catch {
    return ''
  }
}

/** CLDR writes names for use mid-sentence ("chino"); a list starts each
 *  with a capital (its uiListOrMenu rule). The first code point only. */
function capitalised(name: string, locale: string): string {
  const [first, ...rest] = [...name]
  if (first === undefined) return name
  let upper = first
  try {
    upper = first.toLocaleUpperCase(locale)
  } catch {
    upper = first.toUpperCase()
  }
  return upper + rest.join('')
}

/** The name of `code` in the interface language `ui`, without marks:
 *  CLDR's, else the table's English name, else the code. */
export function shownName(code: string, ui: string): string {
  const locale = writtenIn(ui)
  const name = cldr(code, locale)
  if (name) return capitalised(name, locale).normalize('NFC')
  return LANGUAGE_NAMES[code]?.[0] ?? code
}

/** Whether Intl has `locale`'s own data, not a fallback to another
 *  language (a locale it lacks quietly resolves to the default one). */
function hasOwnData(locale: string): boolean {
  try {
    const resolved = namer(locale)?.resolvedOptions().locale ?? ''
    return resolved.split('-')[0].toLowerCase() === locale.split('-')[0].toLowerCase()
  } catch {
    return false
  }
}

/** The language's own name, without marks: CLDR's, else the table's, else ''. */
export function ownName(code: string): string {
  const locale = WRITTEN_IN[code] ?? namedAs(code)
  const name = hasOwnData(locale) ? cldr(code, locale) : ''
  if (name) return capitalised(name, locale).normalize('NFC')
  return LANGUAGE_NAMES[code]?.[1] ?? ''
}

/** "Shown (Own)", or "Shown" when the two are the same, without marks
 *  (a tab's name, a comparison). */
export function plainLabel(code: string, ui: string): string {
  const shown = shownName(code, ui)
  const own = ownName(code)
  return !own || own === shown ? shown : `${shown} (${own})`
}

/** Text that keeps its own direction inside any other. */
export function isolate(text: string): string {
  return FSI + text + PDI
}

/** The label a list shows: "Shown (Own)" with both parts isolated, or the
 *  shown name alone when the two are the same. */
export function languageLabel(code: string, ui: string): string {
  const shown = shownName(code, ui)
  const own = ownName(code)
  return !own || own === shown ? isolate(shown) : `${isolate(shown)} (${isolate(own)})`
}

/** Items in the order of their shown names in `ui` (a copy). */
export function sortByShown<T>(items: T[], code: (item: T) => string, ui: string): T[] {
  const order = collator(writtenIn(ui))
  return items
    .map((item) => ({ item, name: shownName(code(item), ui) }))
    .sort((a, b) => order.compare(a.name, b.name))
    .map((x) => x.item)
}

/** A locale the editor said it is in, when it is one: a string Intl
 *  accepts, at most 35 characters. Null for anything else. */
export function validLocale(value: unknown): string | null {
  if (typeof value !== 'string' || !value || value.length > 35) return null
  try {
    return Intl.getCanonicalLocales(value)[0] ?? null
  } catch {
    return null
  }
}

/** A tab name the editor sent for a language: 1-80 characters, no control
 *  characters and no direction marks (the tab stores plain text). */
export function validTabName(value: unknown): value is string {
  return (
    typeof value === 'string' &&
    value.trim().length > 0 &&
    [...value].length <= 80 &&
    // eslint-disable-next-line no-control-regex
    !/[\u0000-\u001f\u007f-\u009f⁦-⁩]/.test(value)
  )
}

/** The tab names for `codes` only, each a valid one; the rest dropped. */
export function tabNames(value: unknown, codes: string[]): Record<string, string> {
  const out: Record<string, string> = {}
  if (!value || typeof value !== 'object' || Array.isArray(value)) return out
  const given = value as Record<string, unknown>
  for (const code of codes) {
    if (Object.prototype.hasOwnProperty.call(given, code) && validTabName(given[code])) {
      out[code] = (given[code] as string).trim()
    }
  }
  return out
}

/** The rows of the editor's Other languages page, named in `locale` and in
 *  the order of those names. */
export function optionRows(
  languages: { code: string; name: string; native?: string; can_dub: boolean }[],
  locale: string
): { code: string; name: string; native: string; shown: string; canDub: boolean }[] {
  return sortByShown(
    languages.map((l) => ({
      code: l.code,
      name: l.name,
      native: ownName(l.code) || l.native || l.name,
      shown: shownName(l.code, locale),
      canDub: l.can_dub
    })),
    (row) => row.code,
    locale
  )
}
