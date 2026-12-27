/** Tiny UI translation layer.
 *
 *  - Dictionaries are keyed by the ENGLISH source string, so untranslated
 *    strings simply render in English (partial coverage degrades gracefully
 *    and `t()` calls keep the code readable).
 *  - The language defaults to the WINDOWS display language (Electron's
 *    navigator.language reflects the OS locale) and can be overridden in
 *    Settings. Switching swaps the dictionary in place and App re-renders the
 *    tree, so anything read during render (t(), languageLabel(),
 *    appLanguages()) follows at once.
 */
import ar from '../locales/ar.json'
import bn from '../locales/bn.json'
import de from '../locales/de.json'
import es from '../locales/es.json'
import fr from '../locales/fr.json'
import hi from '../locales/hi.json'
import hu from '../locales/hu.json'
import id from '../locales/id.json'
import it from '../locales/it.json'
import ja from '../locales/ja.json'
import ko from '../locales/ko.json'
import pt from '../locales/pt.json'
import ru from '../locales/ru.json'
import th from '../locales/th.json'
import tl from '../locales/tl.json'
import tr from '../locales/tr.json'
import ur from '../locales/ur.json'
import vi from '../locales/vi.json'
import zh from '../locales/zh.json'
import { languageLabel as labelIn, sortByShown } from './languageNames'

const LOCALES: Record<string, Record<string, string>> = {
  es, pt, hi, id, ja, ar, ru, de, fr, zh, vi, tl, tr, ur, bn, th, ko, it, hu
}

export { LANGUAGE_NAMES } from './languageNames'

/** A language as every list shows it: its name in the interface language,
 *  then its own name in brackets ("Chinese (中文)" in English, "英语 (English)"
 *  in Chinese), once when the two are the same. Read at each call, so it
 *  follows a language change. See lib/languageNames.ts. */
export function languageLabel(code: string): string {
  return labelIn(code, activeLocale())
}

/** Codes in the order of their shown names in the interface language. */
export function sortByLabel(codes: string[]): string[] {
  return sortByShown(codes, (c) => c, activeLocale())
}

/** Interface languages: "System (Windows) language" first, then English
 *  and every locale with a dictionary, named and sorted in the interface
 *  language. A function, called in render: a list built once at load would
 *  stay in the language the app started in. */
export function appLanguages(): [string, string][] {
  return [
    ['system', t('System (Windows) language')],
    ...sortByLabel(['en', ...Object.keys(LOCALES)]).map((code): [string, string] => [code, languageLabel(code)])
  ]
}

const STORE_KEY = 'app-language'

export function appLanguageSetting(): string {
  return localStorage.getItem(STORE_KEY) ?? 'system'
}

/** The locale actually in effect (resolving 'system' to the OS language). */
export function activeLocale(): string {
  const setting = appLanguageSetting()
  if (setting !== 'system') return setting
  const sys = (navigator.language || 'en').slice(0, 2).toLowerCase()
  return sys in LOCALES ? sys : 'en'
}

/** Switch language IN PLACE — no reload: the dictionary is swapped and an
 *  event tells App to re-render the tree, so the user stays exactly where
 *  they are (e.g. mid-way through the Settings page). */
export function setAppLanguage(code: string): void {
  localStorage.setItem(STORE_KEY, code)
  dict = LOCALES[activeLocale()]
  window.dispatchEvent(new CustomEvent('app-language-changed'))
}

let dict = LOCALES[activeLocale()]

/** Translate a UI string; falls back to the English source text. */
export function t(s: string): string {
  return (dict && dict[s]) || s
}
