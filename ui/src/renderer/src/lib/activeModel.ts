import type { AIStatus } from './types'

/** The app's model when it runs in the cloud on the person's own key, as
 *  "OpenRouter · google/gemma-4-26b-a4b-it", or "" when it runs on this PC.
 *  The sidebar switcher and the Dashboard chip both show it, so the two can
 *  never disagree about which model picks the clips. With the person's own
 *  local server, "Local server · <model>". `tr` is lib/i18n's t(), passed
 *  in so this file stays free of imports. */
export function cloudModelLabel(status: AIStatus, tr: (s: string) => string = (s) => s): string {
  if (status.active.local) return ''
  // The person's own server (Settings > Advanced settings > Local server).
  if (status.active.server) return `${tr('Local server')} · ${status.active.model}`
  const label = [...status.providers, ...(status.signin ?? [])].find(
    (p) => p.id === status.active.provider
  )?.label
  return `${label ?? status.active.provider} · ${status.active.model}`
}
