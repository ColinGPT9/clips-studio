/** "Set up OpenRouter" from anywhere in the app.
 *
 *  Opens Settings with the AI card showing that provider's setup. It only
 *  opens the setup: nothing is switched on, and nothing is sent anywhere,
 *  until the user pastes their own key and picks a model there.
 */

const HINT = 'ai-setup'

/** The Local server section in Advanced settings, opened and scrolled to
 *  (AI Chat's "Open Settings" for a local-server model). Not the AI card. */
export const LOCAL_SERVER_HINT = 'local-server-open'

/** Fired when the app's AI changes in the Local server section or the AI card,
 *  so the sidebar, AI Chat and each other follow at once. */
export const AI_CHANGED = 'clips-kitty-ai-changed'
/** Opens the Local server section when Settings is already on screen. */
export const OPEN_LOCAL_SERVER = 'clips-kitty-open-local-server'

export function openAISetup(provider = 'openrouter'): void {
  try {
    if (provider === 'local_server') sessionStorage.setItem(LOCAL_SERVER_HINT, '1')
    else sessionStorage.setItem(HINT, provider)
  } catch {
    // storage unavailable: Settings still opens, just without the preselection
  }
  window.dispatchEvent(new Event('open-settings'))
  if (provider === 'local_server') window.dispatchEvent(new Event(OPEN_LOCAL_SERVER))
}

/** The provider to preselect. Read without clearing, because React may run a
 *  state initializer twice (StrictMode does in development), and clearing on
 *  the first read left the second with nothing. Clear it after mounting. */
export function peekAISetupHint(): string {
  try {
    return sessionStorage.getItem(HINT) || ''
  } catch {
    return ''
  }
}

export function clearAISetupHint(): void {
  try {
    sessionStorage.removeItem(HINT)
  } catch {
    // nothing to clear
  }
}
