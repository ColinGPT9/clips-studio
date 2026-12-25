// The one question Clips Kitty asks before it closes in the middle of work.
//
// What is running comes from the engine (GET /unfinished,
// server/unfinished.py) and, for the editor's own export, from the editor.
// Here that list becomes one box: never two in a row, and none at all when
// nothing is running. No Electron in it, so tests/test_ui_closing.py runs it
// under plain Node.

/** One thing closing now would interrupt, and what then happens to it. */
export interface Unfinished {
  what: string
  title: string
  next: string
}

export interface ClosingQuestion {
  message: string
  detail: string
  /** Keep going first: it is the default, and what Esc does. */
  buttons: [string, string]
}

/** Every sentence of the question, in English. The page sends the same ones
 *  through t() (lib/closingWords.ts), since the main process has no t().
 *  Keys with a title have a twin without one ("video" and "video_"). */
export const CLOSING_WORDS = {
  message: '{thing} Close Clips Kitty anyway?',
  several: 'Some things are not finished. Close Clips Kitty anyway?',
  keep: 'Keep going',
  close: 'Close anyway',
  more: 'And {n} more.',

  video: '“{title}” is not finished.',
  video_: 'Your video is not finished.',
  clip: 'The clip “{title}” is not finished.',
  clip_: 'A clip is not finished.',
  translation: 'The translation of “{title}” is not finished.',
  translation_: 'A translation is not finished.',
  layout: 'The Layout change of “{title}” is not finished.',
  layout_: 'A Layout change is not finished.',
  thumbnail: 'The thumbnail for “{title}” is not finished.',
  thumbnail_: 'A thumbnail is not finished.',
  animation_: 'An animation is not finished.',
  voiceover_: 'A voice-over is not finished.',
  export: 'The export of “{title}” is not finished.',
  export_: 'An export is not finished.',
  editor_export: 'The export of “{title}” in the editor is not finished.',
  editor_export_: 'The export in the editor is not finished.',
  // A clip's export is its Save: the button and the bar say so too.
  editor_save: 'Saving the clip “{title}” in the editor is not finished.',
  editor_save_: 'Saving the clip in the editor is not finished.',
  upload: 'The upload of “{title}” is not finished.',
  upload_: 'An upload is not finished.',
  model: 'The download of the AI model {title} is not finished.',
  model_: 'The download of an AI model is not finished.',
  speech_model_: 'The download of the speech-to-text model is not finished.',
  campaign_join: 'Joining the campaign “{title}” is not finished.',
  campaign_join_: 'Joining a campaign is not finished.',
  campaign_link: 'Putting the link of “{title}” into its campaign is not finished.',
  campaign_link_: 'Putting a link into its campaign is not finished.',

  carries_on: 'Clips Kitty carries on with it the next time you open it.',
  press_start: 'It goes back in the queue. The queue is stopped, so press Start queue to carry on.',
  press_retry: 'It uses a paid voice, so it waits on the Queue page until you press Retry.',
  sends_rest: 'Clips Kitty sends the posts that are left the next time you open it.',
  check_account: 'It is not sent again by itself. Look at your account before you send it again: it may have arrived.',
  make_again: 'Closing stops it, and you would have to start it again.',
  models_page: 'Start it again from the Models page and it carries on where it stopped.',
  settings: 'Start it again in Settings, under Setup, and it carries on where it stopped.',
  joins_next: 'Clips Kitty looks at the campaign the next time you open it, and joins if that did not go through.',
  looks_next: 'The next time you open it, Clips Kitty checks on the site whether the link went in, and says so next to the link when it cannot be sure.'
}

export type ClosingWords = typeof CLOSING_WORDS

/** Lines shown before "And 3 more.": the box stays readable. */
const MOST = 6

/** The words the page sent, checked: known keys only, and a sentence that
 *  lost its {title} on the way keeps its English. */
export function closingWords(sent: unknown): ClosingWords {
  const words = { ...CLOSING_WORDS }
  if (typeof sent !== 'object' || sent === null) return words
  for (const key of Object.keys(words) as (keyof ClosingWords)[]) {
    const text = (sent as Record<string, unknown>)[key]
    if (typeof text !== 'string' || !text.trim() || text.length > 400) continue
    const holes = CLOSING_WORDS[key].match(/\{\w+\}/g) ?? []
    if (holes.every((hole) => text.includes(hole))) words[key] = text
  }
  return words
}

/** The engine's answer as a list. Anything unexpected in it is left out: a
 *  question that can't say what is unfinished must not be asked. */
export function readUnfinished(body: unknown): Unfinished[] {
  const items = (body as { items?: unknown } | null)?.items
  if (!Array.isArray(items)) return []
  return items.flatMap((item: Partial<Unfinished> | null) => {
    if (!item || typeof item.what !== 'string' || typeof item.next !== 'string') return []
    if (!Object.hasOwn(CLOSING_WORDS, `${item.what}_`) || !Object.hasOwn(CLOSING_WORDS, item.next)) return []
    return [{ what: item.what, title: typeof item.title === 'string' ? item.title : '', next: item.next }]
  })
}

/** A title on one line, cut to a length a message box shows whole. */
function short(title: string): string {
  const line = title.replace(/\s+/g, ' ').trim()
  const letters = [...line]
  return letters.length > 70 ? `${letters.slice(0, 69).join('').trimEnd()}…` : line
}

/** The box to show, or null when there is nothing to ask about. */
export function closingQuestion(items: Unfinished[], words: ClosingWords = CLOSING_WORDS): ClosingQuestion | null {
  if (items.length === 0) return null
  const say = (key: string): string => words[key as keyof ClosingWords] ?? ''
  // Functions as replacements: a title may hold "$&", which a string would expand.
  const thing = (item: Unfinished): string => {
    const title = short(item.title)
    const named = title ? say(item.what) : ''
    return named ? named.replace('{title}', () => title) : say(`${item.what}_`)
  }
  const buttons: [string, string] = [words.keep, words.close]
  if (items.length === 1) {
    return { message: words.message.replace('{thing}', () => thing(items[0])), detail: say(items[0].next), buttons }
  }
  const lines = items.slice(0, MOST).map((item) => `${thing(item)} ${say(item.next)}`)
  if (items.length > MOST) lines.push(words.more.replace('{n}', String(items.length - MOST)))
  return { message: words.several, detail: lines.join('\n'), buttons }
}
