/** The AI Chat panel's place in the window, kept outside any page.
 *
 *  Like a chat view in VS Code's side bar: one panel beside the page on every
 *  page, open or closed; the toggle at the top right of every page brings it
 *  back, as VS Code's chat button does. It docks at the right
 *  edge of the window, or at the left between the sidebar and the page
 *  (Settings → Appearance, "AI Chat side"). The panel, the sidebar's
 *  "AI Chat" button and the toggle at the top right of every page all read
 *  and change it here, and it is remembered across restarts in localStorage.
 *
 *  Also where a page says what it is showing (`where`), so a message sent
 *  from the panel tells the model the page, and the clip that is open there.
 *
 *  No imports, so tests run it with plain Node.
 */

export type PanelMode = 'open' | 'closed'
/** Which edge it docks at: the window's right edge, or the left one beside
 *  the sidebar. */
export type PanelSide = 'right' | 'left'

export interface PanelState {
  mode: PanelMode
  /** The panel's width in pixels, as the person last dragged it. */
  width: number
}

export const MODE_KEY = 'assistantPanel.mode'
export const WIDTH_KEY = 'assistantPanel.width'
export const SIDE_KEY = 'assistantPanel.side'
export const PANEL_MIN = 300
export const PANEL_MAX = 720
export const PANEL_DEFAULT = 380
/** The app's left sidebar (w-52). */
export const SIDEBAR_W = 208
/** What a page keeps when the panel is dragged wide. */
export const PAGE_MIN = 480

const MODES: PanelMode[] = ['open', 'closed']

/** The width to draw: what was chosen, within the limits and within what the
 *  window has room for beside the sidebar and the page. */
export function panelWidth(width: number, windowWidth = 0): number {
  const wanted = Number.isFinite(width) && width > 0 ? Math.round(width) : PANEL_DEFAULT
  const room = windowWidth > 0 ? windowWidth - SIDEBAR_W - PAGE_MIN : PANEL_MAX
  const max = Math.max(PANEL_MIN, Math.min(PANEL_MAX, room))
  return Math.max(PANEL_MIN, Math.min(max, wanted))
}

/** The width while the panel's inner edge is dragged `dx` pixels to the
 *  right of where it started. Docked right the handle is its left edge, so
 *  dragging right makes it narrower; docked left the handle is its right
 *  edge, so dragging right makes it wider. Dragged past the window's edge it
 *  stops at the smallest width, never the default that a width of zero or
 *  less gives. */
export function dragWidth(fromWidth: number, dx: number, windowWidth = 0, side: PanelSide = 'right'): number {
  const grow = side === 'left' ? dx : -dx
  return panelWidth(Math.max(PANEL_MIN, fromWidth + grow), windowWidth)
}

/** The width after an arrow key on the resize handle: the arrow pointing
 *  away from the page grows it, like dragging that way. */
export function keyWidth(width: number, key: string, side: PanelSide = 'right'): number {
  const step = key === 'ArrowLeft' ? -24 : key === 'ArrowRight' ? 24 : 0
  return step ? width + (side === 'left' ? step : -step) : width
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
    // The minimized strip is gone (his click-through, 2026-11-26): a panel
    // left minimized starts closed, out of the way as it was.
    else if (mode === 'minimized') out.mode = 'closed'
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

// ---- which side it docks at ---------------------------------------------------

let side: PanelSide | null = null

/** The side it docks at: what was chosen in Settings, else the right. */
export function readSide(): PanelSide {
  try {
    return storage()?.getItem(SIDE_KEY) === 'left' ? 'left' : 'right'
  } catch {
    return 'right'
  }
}

export function panelSide(): PanelSide {
  if (!side) side = readSide()
  return side
}

/** Docks it at the other side at once. The panel stays mounted, so the
 *  conversation, a half-typed message and its open or closed state are all
 *  as they were. Tells the panel's listeners, so the page and
 *  Clips Kitty Editor's window move with it. */
export function setPanelSide(next: PanelSide): void {
  const value: PanelSide = next === 'left' ? 'left' : 'right'
  if (panelSide() === value) return
  side = value
  try {
    storage()?.setItem(SIDE_KEY, value)
  } catch {
    /* it still moves, it just forgets */
  }
  for (const listener of [...listeners]) listener()
}

/** How much of the window's right edge the panel takes: its width when
 *  open, nothing when closed. */
export function panelTakes(state: PanelState, windowWidth = 0): number {
  if (state.mode !== 'open') return 0
  return panelWidth(state.width, windowWidth)
}

/** How much of the window's right edge the panel takes, for what sits at
 *  the bottom right (the approval cards): nothing while it docks left. */
export function rightEdgeTakes(state: PanelState, at: PanelSide, windowWidth = 0): number {
  return at === 'left' ? 0 : panelTakes(state, windowWidth)
}

/** The sidebar button and the toggle at the top right of every page, like
 *  VS Code's: shows the panel, or hides it when it is already showing. */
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

/** Ctrl+L, while the cursor is in AI Chat, starts a new chat, as in VS Code.
 *  By key position like Ctrl+Alt+I, and never with Shift, Alt or AltGr. */
export function isNewChatShortcut(e: {
  ctrlKey: boolean
  altKey: boolean
  shiftKey: boolean
  metaKey: boolean
  code: string
  getModifierState?: (key: string) => boolean
}): boolean {
  if (e.getModifierState?.('AltGraph')) return false
  return e.ctrlKey && !e.altKey && !e.shiftKey && !e.metaKey && e.code === 'KeyL'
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
