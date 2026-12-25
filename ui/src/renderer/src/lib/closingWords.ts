/** The words of the question before closing in the middle of work, in the
 *  app's language. The main process asks it and has no t(), so they are sent
 *  there at start and again when the language changes. The English is the
 *  same as ui/src/main/closing.ts (tests/test_ui_closing.py keeps the two
 *  alike). */
import { t } from './i18n'

function closingWords(): Record<string, string> {
  return {
    message: t('{thing} Close Clips Kitty anyway?'),
    several: t('Some things are not finished. Close Clips Kitty anyway?'),
    keep: t('Keep going'),
    close: t('Close anyway'),
    more: t('And {n} more.'),
    video: t('“{title}” is not finished.'),
    video_: t('Your video is not finished.'),
    clip: t('The clip “{title}” is not finished.'),
    clip_: t('A clip is not finished.'),
    translation: t('The translation of “{title}” is not finished.'),
    translation_: t('A translation is not finished.'),
    layout: t('The Layout change of “{title}” is not finished.'),
    layout_: t('A Layout change is not finished.'),
    thumbnail: t('The thumbnail for “{title}” is not finished.'),
    thumbnail_: t('A thumbnail is not finished.'),
    animation_: t('An animation is not finished.'),
    voiceover_: t('A voice-over is not finished.'),
    export: t('The export of “{title}” is not finished.'),
    export_: t('An export is not finished.'),
    editor_export: t('The export of “{title}” in the editor is not finished.'),
    editor_export_: t('The export in the editor is not finished.'),
    editor_save: t('Saving the clip “{title}” in the editor is not finished.'),
    editor_save_: t('Saving the clip in the editor is not finished.'),
    upload: t('The upload of “{title}” is not finished.'),
    upload_: t('An upload is not finished.'),
    model: t('The download of the AI model {title} is not finished.'),
    model_: t('The download of an AI model is not finished.'),
    speech_model_: t('The download of the speech-to-text model is not finished.'),
    campaign_join: t('Joining the campaign “{title}” is not finished.'),
    campaign_join_: t('Joining a campaign is not finished.'),
    campaign_link: t('Putting the link of “{title}” into its campaign is not finished.'),
    campaign_link_: t('Putting a link into its campaign is not finished.'),
    carries_on: t('Clips Kitty carries on with it the next time you open it.'),
    press_start: t('It goes back in the queue. The queue is stopped, so press Start queue to carry on.'),
    press_retry: t('It uses a paid voice, so it waits on the Queue page until you press Retry.'),
    sends_rest: t('Clips Kitty sends the posts that are left the next time you open it.'),
    check_account: t('It is not sent again by itself. Look at your account before you send it again: it may have arrived.'),
    make_again: t('Closing stops it, and you would have to start it again.'),
    models_page: t('Start it again from the Models page and it carries on where it stopped.'),
    settings: t('Start it again in Settings, under Setup, and it carries on where it stopped.'),
    joins_next: t('Clips Kitty looks at the campaign the next time you open it, and joins if that did not go through.'),
    looks_next: t('The next time you open it, Clips Kitty checks on the site whether the link went in, and says so next to the link when it cannot be sure.')
  }
}

let started = false

export function sendClosingWords(): void {
  if (started || !window.studio?.closingWords) return
  started = true
  const send = (): void => void window.studio.closingWords?.(closingWords())
  send()
  window.addEventListener('app-language-changed', send)
}
