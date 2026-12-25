/** Asking the engine while it may still be starting.
 *
 *  The window opens before the engine answers, by up to a minute on a busy PC.
 *  What is asked only once at that moment would stay empty until the app is
 *  closed, so it is asked again until there is an answer. */

const SOON_MS = 2000
const LATER_MS = 10_000
const SOON_FOR_MS = 60_000

/** Nobody answered. An error the engine sent back is an answer: it has a
 *  status (the editor's calls say 0 when there was none). */
export function noAnswer(e: unknown): boolean {
  return e instanceof TypeError || (e as { status?: unknown } | null)?.status === 0
}

/** Ask, and while nobody answers ask again: every 2 seconds, after a minute
 *  every 10. `failed` gets an answer that is an error, or the last silence
 *  once `wanted` says no. Call what it gives back to stop: nothing is told
 *  after that. */
export function untilAnswered<T>(
  ask: () => Promise<T>,
  said: (answer: T) => void,
  failed: (e: unknown) => void = () => undefined,
  wanted: () => boolean = () => true
): () => void {
  const since = Date.now()
  let stopped = false
  let timer: ReturnType<typeof setTimeout> | undefined
  const go = (): void => {
    ask().then(
      (answer) => {
        if (!stopped) said(answer)
      },
      (e: unknown) => {
        if (stopped) return
        if (!noAnswer(e) || !wanted()) failed(e)
        else timer = setTimeout(go, Date.now() - since < SOON_FOR_MS ? SOON_MS : LATER_MS)
      }
    )
  }
  go()
  return () => {
    stopped = true
    clearTimeout(timer)
  }
}
