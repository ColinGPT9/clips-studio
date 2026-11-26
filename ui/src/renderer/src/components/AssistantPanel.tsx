import { useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { chatState, subscribeChat } from '../lib/assistantChat'
import {
  dragWidth,
  isPanelShortcut,
  panelPlace,
  panelState,
  panelWidth,
  PANEL_MAX,
  PANEL_MIN,
  setPanelMode,
  setPanelPlace,
  setPanelWidth,
  subscribePanel,
  subscribePlace
} from '../lib/assistantPanel'
import { t } from '../lib/i18n'
import Assistant from './Assistant'
import { Chat, Close, Minimize } from './icons'

export const PANEL_ID = 'ask-clips-kitty-panel'
/** The sidebar button's tooltip, so the shortcut is said in one place. */
export const SHORTCUT_TIP = 'Ask Clips Kitty (Ctrl+Alt+I)'
/** Where the cursor goes when the panel is opened for typing, in this order:
 *  the message box, else the first model dropdown (no model yet), else
 *  Close. One selector list would take the first in page order instead,
 *  which is the header's Minimize. */
export const PANEL_FOCUS_ORDER = [
  '[data-assistant-input]:not([disabled])',
  'select:not([disabled])',
  'button[data-panel-close]'
]

/** Focus the first element that one of the selectors finds, trying them in
 *  their order. True when something took the focus. */
export function focusFirst(root: ParentNode | null, selectors: string[]): boolean {
  if (!root) return false
  for (const selector of selectors) {
    const el = root.querySelector<HTMLElement>(selector)
    if (el) {
      el.focus()
      return true
    }
  }
  return false
}

/** The one Ask Clips Kitty panel, like a chat view in VS Code's side bar.
 *
 *  Mounted once, in App, docked at the right edge of the window beside the
 *  page: a plain flex sibling of the page area, so the page shrinks to make
 *  room and nothing is covered (the new video editor's native window sizes
 *  itself to the page's area, so an overlay would hide behind it). The same
 *  conversation carries on as pages change.
 *
 *  Minimize leaves a slim strip at the right edge; close hides it. The
 *  sidebar's "Ask Clips Kitty" button or Ctrl+Alt+I brings it back. Its left
 *  edge drags to resize. Open, minimized or closed, and its width, are
 *  remembered (lib/assistantPanel).
 *
 *  On the Editor page, Clips Kitty Editor's native window covers the page's
 *  area and follows it as the panel opens, closes, minimizes or is dragged
 *  (pages/Editor.tsx, lib/editorBounds). So nothing of the panel may reach
 *  left of its own edge: no fixed or portalled popovers; its dropdowns are
 *  native selects, which Chromium draws as popup windows above the editor.
 */
export default function AssistantPanel({ pageWhere }: { pageWhere: string }): JSX.Element | null {
  const { mode, width } = useSyncExternalStore(subscribePanel, panelState)
  const place = useSyncExternalStore(subscribePlace, panelPlace)
  const busy = useSyncExternalStore(subscribeChat, () => chatState().busy)
  const [windowW, setWindowW] = useState(() => window.innerWidth)
  const panelRef = useRef<HTMLElement>(null)
  const dragFrom = useRef<{ x: number; w: number } | null>(null)
  const [dragW, setDragW] = useState<number | null>(null)
  // Set by Ctrl+Alt+I and the strip: once the panel is drawn open, the
  // cursor goes to the message box.
  const wantFocus = useRef(false)

  useEffect(() => {
    const onResize = (): void => setWindowW(window.innerWidth)
    window.addEventListener('resize', onResize)
    return () => window.removeEventListener('resize', onResize)
  }, [])

  // Ctrl+Alt+I, from anywhere in the window: shows the panel and puts the
  // cursor in it.
  useEffect(() => {
    const onKey = (e: KeyboardEvent): void => {
      if (!isPanelShortcut(e)) return
      e.preventDefault()
      wantFocus.current = true
      if (panelState().mode === 'open') focusPanel()
      else setPanelMode('open')
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [])

  // After React has drawn the panel open, not in a bare frame callback.
  useEffect(() => {
    if (mode === 'open' && wantFocus.current) focusPanel()
  }, [mode])

  const focusPanel = (): void => {
    wantFocus.current = false
    const root = document.getElementById(PANEL_ID)
    focusFirst(root, PANEL_FOCUS_ORDER)
  }

  if (mode === 'closed') return null

  const shown = panelWidth(dragW ?? width, windowW)
  const minimized = mode === 'minimized'

  const startDrag = (e: React.PointerEvent<HTMLDivElement>): void => {
    e.preventDefault()
    dragFrom.current = { x: e.clientX, w: shown }
    e.currentTarget.setPointerCapture(e.pointerId)
  }
  const onDrag = (e: React.PointerEvent<HTMLDivElement>): void => {
    const from = dragFrom.current
    if (!from) return
    // The panel grows leftwards from its own left edge.
    setDragW(dragWidth(from.w, e.clientX - from.x, windowW))
  }
  const endDrag = (e: React.PointerEvent<HTMLDivElement>): void => {
    if (!dragFrom.current) return
    dragFrom.current = null
    e.currentTarget.releasePointerCapture(e.pointerId)
    // Remembered on release, not on every move.
    if (dragW !== null) setPanelWidth(dragW, windowW)
    setDragW(null)
  }
  const onDragKey = (e: React.KeyboardEvent<HTMLDivElement>): void => {
    const step = e.key === 'ArrowLeft' ? 24 : e.key === 'ArrowRight' ? -24 : 0
    if (!step) return
    e.preventDefault()
    setPanelWidth(shown + step, windowW)
  }

  return (
    <aside
      id={PANEL_ID}
      ref={panelRef}
      aria-label={t('Ask Clips Kitty')}
      className="shrink-0 h-full flex bg-surface border-l border-raised/60 relative"
      style={{ width: minimized ? undefined : shown }}
    >
      {minimized && (
        <button
          className="w-10 h-full flex flex-col items-center pt-4 gap-2 text-muted hover:text-accent hover:bg-raised transition-colors"
          title={t('Show Ask Clips Kitty')}
          aria-label={t('Show Ask Clips Kitty')}
          aria-expanded={false}
          aria-controls={PANEL_ID}
          onClick={() => {
            wantFocus.current = true
            setPanelMode('open')
          }}
        >
          <Chat size={18} />
          {busy && (
            <span
              className="size-2 rounded-full bg-accent animate-pulse"
              title={t('Working…')}
            />
          )}
        </button>
      )}
      {/* Kept mounted while minimized, so a half-typed message and the
          model list are still there when it opens again. */}
      <div className={minimized ? 'hidden' : 'flex flex-col flex-1 min-w-0 h-full'}>
        {/* The handle sits wholly inside the panel: on the Editor page the
            page's area is Clips Kitty Editor's native window, and half a
            handle over it could not be grabbed. */}
        <div
          role="separator"
          aria-orientation="vertical"
          aria-label={t('Drag to resize Ask Clips Kitty')}
          aria-valuemin={PANEL_MIN}
          aria-valuemax={PANEL_MAX}
          aria-valuenow={shown}
          tabIndex={0}
          title={t('Drag to resize. Arrow keys work too.')}
          onPointerDown={startDrag}
          onPointerMove={onDrag}
          onPointerUp={endDrag}
          onPointerCancel={endDrag}
          onKeyDown={onDragKey}
          className="absolute left-0 top-0 h-full w-2 z-10 cursor-ew-resize hover:bg-accent/60 focus:outline-none focus-visible:bg-accent"
        />
        <div className="shrink-0 flex items-center gap-2 px-3 py-2 border-b border-raised/60">
          <Chat size={14} className="text-accent" />
          <p className="font-semibold text-sm flex-1 truncate">{t('Ask Clips Kitty')}</p>
          <button
            className="p-1 rounded text-muted hover:text-ink hover:bg-raised"
            title={t('Minimize to a strip at the edge')}
            aria-label={t('Minimize Ask Clips Kitty')}
            onClick={() => setPanelMode('minimized')}
          >
            <Minimize size={14} />
          </button>
          <button
            className="p-1 rounded text-muted hover:text-ink hover:bg-raised"
            title={t('Close. Open it again from the sidebar or with Ctrl+Alt+I.')}
            aria-label={t('Close Ask Clips Kitty')}
            data-panel-close
            onClick={() => setPanelMode('closed')}
          >
            <Close size={14} />
          </button>
        </div>
        <div className="flex-1 min-h-0">
          <Assistant where={place?.where || pageWhere} onAnswered={place?.onAnswered} />
        </div>
      </div>
    </aside>
  )
}

/** A page tells the panel what it shows, for as long as it is on screen:
 *  the words for the model, and what to read again after a request did
 *  something. Without it, the panel says which page it is. */
export function useAssistantPlace(where: string, onAnswered?: () => void): void {
  const answered = useRef(onAnswered)
  answered.current = onAnswered
  useEffect(
    () => setPanelPlace({ where, onAnswered: () => answered.current?.() }),
    [where]
  )
}
