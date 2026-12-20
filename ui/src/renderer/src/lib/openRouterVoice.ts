import { languageLabel, t } from './i18n'
import type { VoiceMakerPrice } from './types'

// OpenRouter's voices in the app's own words: the price of a voice maker, the
// engine's sentences that carry a name (looked up with the name left out, so
// they read in the app's language), and the word between Settings > AI and
// Settings > Voice that their one key changed.

/** About what a one-minute voice-over costs. '' when the price is not known
 *  because OpenRouter could not be reached (the card says that). */
export function priceWords(price: VoiceMakerPrice | null): string {
  if (!price) return ''
  if (price.kind === 'free') return t('Free')
  if (price.kind === 'under_cent') return t('less than 1 cent a minute')
  if (price.kind !== 'cents' || !price.cents) return t('See the price on OpenRouter')
  if (price.cents === 1) return t('about 1 cent a minute')
  if (price.cents < 100) return t('about {n} cents a minute').replace('{n}', String(price.cents))
  return t('about {price} a minute').replace('{price}', `$${(price.cents / 100).toFixed(2)}`)
}

const SENTENCES: [RegExp, string][] = [
  [/^OpenRouter no longer offers (.+)\. Pick another one in Settings > Voice\.$/, 'OpenRouter no longer offers {name}. Pick another one.'],
  [/^(.+) no longer has that voice\. Pick another one in Settings > Voice\.$/, '{name} no longer has that voice. Pick another one.'],
  [/^(.+) does not speak .+\. Pick another voice maker\.$/, '{name} does not speak {language}. Pick another voice maker.'],
  [/^(.+) isn't answering right now\. Try again in a few minutes\.$/, "{name} isn't answering right now. Try again in a few minutes."]
]

/** The engine's line about a key that OpenRouter refused. */
export function keyRefused(line: string): boolean {
  return line.startsWith('OpenRouter did not accept your key')
}

/** The engine's line about OpenRouter as Settings > Voice says it: it points
 *  at the card itself, and reads in the app's language. Any other line is
 *  given back as it is. */
export function openRouterWords(line: string, language: string): string {
  if (keyRefused(line)) return t('OpenRouter did not accept your key. Remove it above and paste it again.')
  for (const [pattern, words] of SENTENCES) {
    const found = pattern.exec(line)
    // "That voice does not speak ..." names no maker and is a line of its own.
    if (found && found[1] !== 'That voice') {
      return t(words).replace('{name}', () => found[1]).replace('{language}', () => languageLabel(language))
    }
  }
  return line
}

/** A key the Voice card's own box was given and OpenRouter refused: the
 *  route's line sends the person to Settings > AI, but the box is here. */
export function keyBoxWords(line: string): string {
  return /^OpenRouter didn't accept the API key\./.test(line)
    ? t('OpenRouter did not accept your key. Paste it again.')
    : line
}

/** Where credits are added to the person's own OpenRouter account. */
export const CREDITS_URL = 'https://openrouter.ai/settings/credits'

/** The engine's line about an OpenRouter account with too few credits. */
export function needsCredits(line: string): boolean {
  return line.startsWith('Your OpenRouter account does not have enough credits')
}

const KEY_CHANGED = 'openrouter-key-changed'
type Card = 'ai' | 'voice'

/** The key was saved or removed on one card: the other one reads it again. */
export function tellKeyChanged(from: Card): void {
  window.dispatchEvent(new CustomEvent(KEY_CHANGED, { detail: from }))
}

/** Calls `then` when the other card changed the key; returns the way to stop. */
export function onKeyChanged(me: Card, then: () => void): () => void {
  const heard = (e: Event): void => {
    if ((e as CustomEvent<Card>).detail !== me) then()
  }
  window.addEventListener(KEY_CHANGED, heard)
  return () => window.removeEventListener(KEY_CHANGED, heard)
}
