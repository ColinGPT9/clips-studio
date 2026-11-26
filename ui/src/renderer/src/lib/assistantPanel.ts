/** The Ask Clips Kitty panel's place in the window, kept outside any page.
 *
 *  Like a chat view in VS Code's side bar: one panel at the right edge of the
 *  app on every page, open, minimized to a slim strip, or closed. The panel
 *  and the sidebar's "Ask Clips Kitty" button both read and change it here,
 *  and it is remembered across restarts in localStorage.
 *
 *  Also where a page says what it is showing (`where`), so a message sent
 *  from the panel tells the model the page, and the clip that is open there.
 *
 *  No imports, so tests run it with plain Node.
 */

export type PanelMode = 'open' | 'minimized' | 'closed'

export interface PanelState {
  mode: PanelMode
  /** The panel's width in pixels, as the person last dragged it. */
  width: number
}

export const MODE_KEY = 'assistantPanel.mode'
export const WIDTH_KEY = 'assistantPanel.width'
export const PANEL_MIN = 300
export const PANEL_MAX = 720
export const PANEL_DEFAULT = 380
/** The app's left sidebar (w-52). */
export const SIDEBAR_W = 208
/** What a page keeps when the panel is dragged wide. */
export const PAGE_MIN = 480

const MODES: PanelMode[] = ['open', 'minimized', 'closed']

/** The width to draw: what was chosen, within the limits and within what the
 *  window has room for beside the sidebar and the page. */
export function panelWidth(width: number, windowWidth = 0): number {
  const wanted = Number.isFinite(width) && width > 0 ? Math.round(width) : PANEL_DEFAULT
  const room = windowWidth > 0 ? windowWidth - SIDEBAR_W - PAGE_MIN : PANEL_MAX
  const max = Math.max(PANEL_MIN, Math.min(PANEL_MAX, room))
  return Math.max(PANEL_MIN, Math.min(max, wanted))
}

/** The width while the left edge is dragged `dx` pixels to the right of
 *  where it started. Dragged past the window's right edge it stops at the
 *  smallest width, never the default that a width of zero or less gives. */
export function dragWidth(fromWidth: number, dx: number, windowWidth = 0): number {
  return panelWidth(Math.max(PANEL_MIN, fromWidth - dx), windowWidth)
}

function storage(): Storage | null {
  try {
    return typeof localStorage === 'undefined' ? null : localStorage
  } catch {
    return null
  }
}

/** What was remembered, or open at the default width the first time. */
/** The Dashboard's old box height, from before the panel: forgotten once. */
export const STALE_KEYS = ['dashboard.assistantHeight']

export function readPanel(): PanelState {
  const out: PanelState = { mode: 'open', width: PANEL_DEFAULT }
  try {
    const store = storage()
    if (!store) return out
    for (const key of STALE_KEYS) {
      try {
        store.removeItem(key)
      } catch {
        /* blocked storage: nothing to forget */
      }
    }
    const mode = store.getItem(MODE_KEY)
    if (mode && (MODES as string[]).includes(mode)) out.mode = mode as PanelMode
    const width = Number(store.getItem(WIDTH_KEY))
    if (width > 0) out.width = panelWidth(width)
  } catch {
    /* private window or blocked storage: the defaults */
  }
  return out
}

function remember(next: PanelState): void {
  try {
    const store = storage()
    if (!store) return
    store.setItem(MODE_KEY, next.mode)
    store.setItem(WIDTH_KEY, String(next.width))
  } catch {
    /* the panel still works, it just forgets */
  }
}

let panel: PanelState | null = null
const listeners = new Set<() => void>()

export function panelState(): PanelState {
  if (!panel) panel = readPanel()
  return panel
}

export function subscribePanel(listener: () => void): () => void {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

function setPanel(change: Partial<PanelState>): void {
  const next = { ...panelState(), ...change }
  panel = next
  remember(next)
  for (const listener of [...listeners]) listener()
}

export function setPanelMode(mode: PanelMode): void {
  if (panelState().mode !== mode) setPanel({ mode })
}

export function setPanelWidth(width: number, windowWidth = 0): void {
  const next = panelWidth(width, windowWidth)
  if (panelState().width !== next) setPanel({ width: next })
}

/** The minimized strip's width (w-10). */
export const STRIP_W = 40

/** How much of the window's right edge the panel takes: its width when
 *  open, the strip when minimized, nothing when closed. */
export function panelTakes(state: PanelState, windowWidth = 0): number {
  if (state.mode === 'closed') return 0
  if (state.mode === 'minimized') return STRIP_W
  return panelWidth(state.width, windowWidth)
}

/** The sidebar button, like an activity bar icon: shows the panel, or hides
 *  it when it is already showing. */
export function togglePanel(): void {
  setPanelMode(panelState().mode === 'open' ? 'closed' : 'open')
}

/** Ctrl+Alt+I, as VS Code opens its chat. By key position, so it is the same
 *  key on every keyboard layout; never with Shift, which DevTools uses, and
 *  never AltGr, which types a letter on some layouts (Í on Hungarian). */
export function isPanelShortcut(e: {
  ctrlKey: boolean
  altKey: boolean
  shiftKey: boolean
  metaKey: boolean
  code: string
  getModifierState?: (key: string) => boolean
}): boolean {
  if (e.getModifierState?.('AltGraph')) return false
  return e.ctrlKey && e.altKey && !e.shiftKey && !e.metaKey && e.code === 'KeyI'
}

// ---- where the person is ------------------------------------------------------

export interface PanelPlace {
  /** Words for the model: the page, and the clip that is open there. */
  where: string
  /** Run after a request did something, so the page shows the change. */
  onAnswered?: () => void
}

let place: { token: number; value: PanelPlace } | null = null
let nextToken = 1
const placeListeners = new Set<() => void>()

/** A page says what it shows. Returns the way to take it back, which only
 *  clears it if no other page has said something since. */
export function setPanelPlace(value: PanelPlace): () => void {
  const token = nextToken++
  place = { token, value }
  for (const listener of [...placeListeners]) listener()
  return () => {
    if (place?.token !== token) return
    place = null
    for (const listener of [...placeListeners]) listener()
  }
}

export function panelPlace(): PanelPlace | null {
  return place?.value ?? null
}

export function subscribePlace(listener: () => void): () => void {
  placeListeners.add(listener)
  return () => {
    placeListeners.delete(listener)
  }
}
