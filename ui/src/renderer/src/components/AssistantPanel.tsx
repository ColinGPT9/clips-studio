import { useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { api } from '../lib/api'
import { chatState, newChat, progressView, subscribeChat } from '../lib/assistantChat'
import { attachPath, configureAttach, onJobEvent, runningLine } from '../lib/chatAttach'
import {
  dragWidth,
  isNewChatShortcut,
  isPanelShortcut,
  keyWidth,
  panelPlace,
  panelSide,
  panelState,
  panelWidth,
  PANEL_MAX,
  PANEL_MIN,
  setPanelMode,
  setPanelPlace,
  setPanelWidth,
  subscribePanel,
  subscribePlace,
  togglePanel
} from '../lib/assistantPanel'
import { t } from '../lib/i18n'
import { useEvents } from '../lib/useEvents'
import Assistant from './Assistant'
import { Close, Plus, Sparkle } from './icons'

export const PANEL_ID = 'ai-chat-panel'
/** Its name, wherever a person sees it. */
export const AI_CHAT = 'AI Chat'
/** The sidebar button's first line, so the shortcut is said in one place. */
export const SHORTCUT_TIP = 'AI Chat (Ctrl+Alt+I)'
/** What hovering its name says (the sidebar button, the toggle and the
 *  panel's header): what it is, how it works, and that other AI apps can use
 *  the same tools. */
export const AI_CHAT_ABOUT =
  "AI Chat is an AI you can ask to find, make, edit and post your clips. It works through Clips Kitty's MCP server tools with the model you pick (Ollama on this PC, OpenRouter or your own provider key), and Claude and other AI apps can use the same MCP server."
/** The Close button's tooltip: where to get it back. */
export const CLOSE_TIP =
  'Close. Open it again with the AI Chat button at the top right of every page, the AI Chat button in the sidebar, or Ctrl+Alt+I.'
/** The New chat button's tooltip (VS Code's +), and what it says while a
 *  request is running and it has to wait. */
export const NEW_CHAT_TIP =
  'New chat (Ctrl+L). Clears this conversation and starts over. Nothing AI Chat already did is undone.'
export const NEW_CHAT_WAIT_TIP = 'New chat. Wait for AI Chat to answer first.'

/** The toggle at the top right of every page, like the one for VS Code's
 *  secondary side bar: the same button on every page, there whether the
 *  panel is open or closed, so a closed panel always has a way back. While
 *  the panel is closed and AI Chat is still working, a dot pulses on it.
 *  On the Editor page it sits in the app's strip above Clips Kitty Editor,
 *  never under the editor's window. */
export function PanelToggle({ className = '' }: { className?: string }): JSX.Element {
  const { mode } = useSyncExternalStore(subscribePanel, panelState)
  const busy = useSyncExternalStore(subscribeChat, () => chatState().busy)
  // While an animation is made, the dot's tip says the time left (N7).
  const progress = useSyncExternalStore(subscribeChat, () => chatState().progress)
  const making = progressView(progress, Date.now(), t)
  // A video attached in the chat still being made: its line is the tip.
  const clipping = useSyncExternalStore(subscribeChat, runningLine)
  const open = mode === 'open'
  return (
    <button
      type="button"
      data-panel-toggle
      onClick={togglePanel}
      aria-expanded={open}
      aria-controls={PANEL_ID}
      aria-label={open ? t('Hide AI Chat') : t('Show AI Chat')}
      title={`${open ? t('Hide AI Chat (Ctrl+Alt+I)') : t('Show AI Chat (Ctrl+Alt+I)')}\n${t(AI_CHAT_ABOUT)}`}
      className={`shrink-0 inline-flex items-center gap-1.5 h-7 px-2 rounded-md text-xs transition-colors ${
        open ? 'bg-accent/15 text-accent' : 'text-muted hover:text-ink hover:bg-raised'
      } ${className}`}
    >
      <Sparkle size={15} />
      <span>{t(AI_CHAT)}</span>
      {!open && (busy || clipping !== null) && (
        <span
          className="size-2 rounded-full bg-accent animate-pulse"
          title={busy ? (making ? making.time : t('Working…')) : clipping || t('Working…')}
        />
      )}
    </button>
  )
}
/** Where the cursor goes when the panel is opened for typing, in this order:
 *  the message box, else the first model dropdown (no model yet), else
 *  Close. One selector list would take the first in page order instead,
 *  which is a header button. */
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

/** The one AI Chat panel, like a chat view in VS Code's side bar.
 *
 *  Mounted once, in App, docked beside the page: at the right edge of the
 *  window, or at the left between the sidebar and the page (Settings →
 *  Appearance). A plain flex sibling of the page area, placed by CSS order so
 *  switching sides never remounts it: the page shrinks to make room and
 *  nothing is covered (the new video editor's native window sizes itself to
 *  the page's area, so an overlay would hide behind it). The same
 *  conversation carries on as pages change.
 *
 *  Close (X) hides it; the AI Chat toggle at the top right of every page,
 *  the sidebar's button or Ctrl+Alt+I brings it back, as VS Code's chat
 *  button does (no minimized strip: his click-through, 2026-11-26).
 *  The + beside it, or Ctrl+L in the panel, starts a new chat, as VS Code's
 *  does (his click-through, 2026-11-26).
 *  Closed, it stays mounted but hidden, so a half-typed message and the
 *  model list are still there when it opens again. Its inner edge (the one
 *  beside the page) drags to resize, like VS Code's sash. Open or closed,
 *  its width and its side are remembered (lib/assistantPanel).
 *
 *  On the Editor page, Clips Kitty Editor's native window covers the page's
 *  area and follows it as the panel opens, closes, is dragged or changes
 *  side (pages/Editor.tsx, lib/editorBounds). So nothing of the
 *  panel may reach past its inner edge: no fixed or portalled popovers; its
 *  dropdowns are
 *  native selects, which Chromium draws as popup windows above the editor.
 */
export default function AssistantPanel({ pageWhere }: { pageWhere: string }): JSX.Element | null {
  const { mode, width } = useSyncExternalStore(subscribePanel, panelState)
  const side = useSyncExternalStore(subscribePanel, panelSide)
  const left = side === 'left'
  const place = useSyncExternalStore(subscribePlace, panelPlace)
  const [windowW, setWindowW] = useState(() => window.innerWidth)
  const panelRef = useRef<HTMLElement>(null)
  const dragFrom = useRef<{ x: number; w: number } | null>(null)
  const [dragW, setDragW] = useState<number | null>(null)
  // Set by Ctrl+Alt+I: once the panel is drawn open, the cursor goes to
  // the message box.
  const wantFocus = useRef(false)
  // New chat waits while a request runs: its reply would land in the new
  // chat.
  const busy = useSyncExternalStore(subscribeChat, () => chatState().busy)
  // A file dragged over the panel: the drop box shows inside it. Counted,
  // as entering a child element leaves its parent first.
  const [dropping, setDropping] = useState(false)
  const dragDepth = useRef(0)

  // An attached video's run, watched here (mounted once, in App) so one
  // socket feeds it whichever page is shown and whether the panel is open.
  useEffect(() => {
    configureAttach({
      fetchJob: (id) => api.job(id),
      countShorts: async (videoId) =>
        (await api.clips(videoId)).filter(
          (c) => c.path && !(c.render_opts as { profile?: unknown } | undefined)?.profile
        ).length,
      // A waiting job leaves the queue; one that has started is cancelled,
      // as the Queue page's own buttons do. The line can still say
      // "waiting" after the worker took the job, so a refused removal (409:
      // it runs now) goes on to Cancel.
      stopJob: async (run) => {
        if (run.status === 'queued') {
          const removed = await api.deleteJob(run.jobId).then(
            () => true,
            () => false
          )
          if (removed) return
        }
        await api.cancelProcessing(run.videoId || (await api.job(run.jobId)).video_id || '')
      },
      tr: t
    })
    return () => configureAttach(null)
  }, [])
  useEvents(onJobEvent)

  // A drag that ends anywhere (dropped elsewhere, or Esc) hides the box.
  useEffect(() => {
    const end = (): void => {
      dragDepth.current = 0
      setDropping(false)
    }
    window.addEventListener('dragend', end)
    window.addEventListener('drop', end)
    return () => {
      window.removeEventListener('dragend', end)
      window.removeEventListener('drop', end)
    }
  }, [])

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

  // New chat, from the + or Ctrl+L: the cursor goes back to the message box.
  const startNewChat = (): void => {
    if (newChat()) focusFirst(document.getElementById(PANEL_ID), [PANEL_FOCUS_ORDER[0]])
  }

  const carriesFiles = (e: React.DragEvent): boolean => Array.from(e.dataTransfer?.types ?? []).includes('Files')
  // The box takes a video only when it could be sent: not while AI Chat is
  // answering, and not before a model is ready (its message box is enabled).
  const canAttach = (): boolean => {
    const box = panelRef.current?.querySelector<HTMLInputElement>('[data-assistant-input]')
    return Boolean(box) && !box?.disabled && !chatState().busy
  }
  const onFileDrop = (e: React.DragEvent): void => {
    if (!carriesFiles(e)) return
    e.preventDefault()
    dragDepth.current = 0
    setDropping(false)
    if (!canAttach()) return
    const files = Array.from(e.dataTransfer.files)
    const paths = files.map((f) => window.studio.pathForFile?.(f) ?? '').filter(Boolean)
    if (paths.length === 0) return
    const note = files.length > 1 ? { text: t('One video per message. The first one is attached.'), warn: false } : null
    void attachPath(paths[0], (p) => api.checkAttachment(p), note)
    focusFirst(panelRef.current, [PANEL_FOCUS_ORDER[0]])
  }

  const shown = panelWidth(dragW ?? width, windowW)
  // Closed, it stays mounted and is only hidden (display: none, so it takes
  // no room and nothing in it can be reached): a half-typed message and
  // the model list are still there when it opens again.
  const closed = mode !== 'open'

  const startDrag = (e: React.PointerEvent<HTMLDivElement>): void => {
    e.preventDefault()
    dragFrom.current = { x: e.clientX, w: shown }
    e.currentTarget.setPointerCapture(e.pointerId)
  }
  const onDrag = (e: React.PointerEvent<HTMLDivElement>): void => {
    const from = dragFrom.current
    if (!from) return
    // The panel grows away from the page: leftwards docked right,
    // rightwards docked left.
    setDragW(dragWidth(from.w, e.clientX - from.x, windowW, side))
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
    const next = keyWidth(shown, e.key, side)
    if (next === shown) return
    e.preventDefault()
    setPanelWidth(next, windowW)
  }

  return (
    <aside
      id={PANEL_ID}
      ref={panelRef}
      aria-label={t(AI_CHAT)}
      data-side={side}
      // Ctrl+L while the cursor is anywhere in the panel, as in VS Code.
      onKeyDown={(e) => {
        if (!isNewChatShortcut(e.nativeEvent)) return
        e.preventDefault()
        startNewChat()
      }}
      // AI Chat's "Attach a video" by drag and drop: a video from Explorer
      // dropped anywhere on the panel is attached (its path; nothing is
      // uploaded). The paperclip is the keyboard's way to do the same.
      onDragEnter={(e) => {
        if (!carriesFiles(e)) return
        e.preventDefault()
        dragDepth.current += 1
        setDropping(true)
      }}
      onDragOver={(e) => {
        if (!carriesFiles(e)) return
        e.preventDefault()
        e.dataTransfer.dropEffect = canAttach() ? 'copy' : 'none'
        if (!dropping) setDropping(true)
      }}
      onDragLeave={(e) => {
        if (!carriesFiles(e)) return
        dragDepth.current = Math.max(0, dragDepth.current - 1)
        if (dragDepth.current === 0) setDropping(false)
      }}
      onDrop={onFileDrop}
      className={`shrink-0 h-full ${closed ? 'hidden' : 'flex'} bg-surface border-raised/60 relative ${
        left ? 'order-1 border-r' : 'order-3 border-l'
      }`}
      style={{ width: shown }}
    >
      <div className="flex flex-col flex-1 min-w-0 h-full">
        {/* The handle sits wholly inside the panel: on the Editor page the
            page's area is Clips Kitty Editor's native window, and half a
            handle over it could not be grabbed. */}
        <div
          role="separator"
          aria-orientation="vertical"
          aria-label={t('Drag to resize AI Chat')}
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
          // VS Code's sash: nothing to see until it is pointed at (after a
          // moment, so passing over it does not flash) or dragged, then the
          // accent colour.
          className={`absolute ${left ? 'right-0' : 'left-0'} top-0 h-full w-1.5 z-10 cursor-ew-resize transition-colors duration-150 hover:delay-300 hover:bg-accent focus:outline-none focus-visible:bg-accent ${
            dragW !== null ? 'bg-accent' : 'bg-transparent'
          }`}
        />
        <div className="shrink-0 flex items-center gap-2 px-3 py-2 bg-surface border-b border-raised/60">
          <p className="flex items-center gap-2 flex-1 min-w-0" title={t(AI_CHAT_ABOUT)}>
            <Sparkle size={14} className="text-accent" />
            <span className="font-semibold text-sm truncate">{t(AI_CHAT)}</span>
          </p>
          {/* VS Code's +: a new, empty chat. Greyed while a request runs,
              its tooltip still saying why. */}
          <button
            type="button"
            className="p-1 rounded text-muted hover:text-ink hover:bg-raised aria-disabled:opacity-40 aria-disabled:cursor-not-allowed aria-disabled:hover:bg-transparent aria-disabled:hover:text-muted"
            title={busy ? t(NEW_CHAT_WAIT_TIP) : t(NEW_CHAT_TIP)}
            aria-label={t('New chat')}
            aria-disabled={busy}
            data-panel-new-chat
            onClick={startNewChat}
          >
            <Plus size={14} />
          </button>
          <button
            className="p-1 rounded text-muted hover:text-ink hover:bg-raised"
            title={t(CLOSE_TIP)}
            aria-label={t('Close AI Chat')}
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
      {dropping && (
        /* The drop box, inside the panel's own box: on the Editor page
           nothing of the panel may reach past its inner edge (the editor's
           native window covers the page). Pointer-only by nature, so hidden
           from screen readers: the paperclip is the accessible way. */
        <div
          data-chat-drop-target
          aria-hidden
          className="pointer-events-none absolute inset-2 z-20 rounded-lg border-2 border-dashed border-accent bg-surface/90 flex items-center justify-center p-4 text-center text-sm"
        >
          {busy ? t('Wait for AI Chat to answer first.') : t('Drop a video to attach it')}
        </div>
      )}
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
