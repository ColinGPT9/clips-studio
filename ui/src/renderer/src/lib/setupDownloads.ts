/** What setup says about downloads: how big, never how long. No page and no
 *  engine in it, so tests/test_setup_downloads.py runs it under plain Node. */

export interface SetupDownloads {
  /** "about 5 GB", or '' while the engine hasn't said. */
  size: string
  /** The first page's sentence about the AI model. */
  line: string
  /** The other first download, where this copy has one; else ''. */
  also: string
}

export function setupDownloads(
  now: {
    /** An AI model Clips Kitty can use is on this PC. */
    modelThere: boolean
    /** An online AI, or the person's own local server, was chosen. */
    ownAi: boolean
    model?: string
    sizeGb?: number | null
    /** The size of an AMD or Intel card's own speech model, where setup offers it. */
    cardSpeech: string
    /** This copy came without a speech model (an installed one brings it). */
    speechMissing: boolean
  },
  t: (s: string) => string
): SetupDownloads {
  const size = now.sizeGb ? t('about {n} GB').replace('{n}', String(now.sizeGb)) : ''
  const also = now.cardSpeech
    ? t('Speech-to-text for your graphics card is another {size}, unless you untick it on the next page.').replace(
        '{size}',
        now.cardSpeech
      )
    : now.speechMissing
      ? t('The first video also downloads the speech-to-text model, once: up to 3 GB.')
      : ''
  let line = t('The model is a download of several GB. How long that takes depends on your internet connection.')
  if (now.ownAi) {
    line = t('You already chose where your AI runs, so no AI model is downloaded.')
  } else if (now.modelThere) {
    line = also
      ? t('The AI model is already on this PC.')
      : t('The AI model is already on this PC, so nothing big is downloaded.')
  } else if (now.model && size) {
    line = t('This PC downloads the AI model {model}, {size}. How long that takes depends on your internet connection.')
      .replace('{model}', now.model)
      .replace('{size}', size)
  }
  return { size, line, also }
}
