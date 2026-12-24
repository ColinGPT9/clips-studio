import { useEffect, useState, useSyncExternalStore } from 'react'
import Dashboard from './pages/Dashboard'
import ClipStudio from './pages/ClipStudio'
import Creators from './pages/Creators'
import Marketplace from './pages/Marketplace'
import Models from './pages/Models'
import Queue from './pages/Queue'
import Settings from './pages/Settings'
import Watch from './pages/Watch'
import Editor from './pages/Editor'
import ProjectExportPrompt from './components/editor/ProjectExportPrompt'
import AssistantPanel, {
  AI_CHAT,
  AI_CHAT_ABOUT,
  PANEL_ID,
  PanelToggle,
  SHORTCUT_TIP
} from './components/AssistantPanel'
import FeedbackHub from './components/FeedbackHub'
import { Sparkle } from './components/icons'
import ModelSwitcher from './components/ModelSwitcher'
import StorageGate from './components/StorageGate'
import { storageCardWanted } from './lib/storageLocation'
import SetupWizard, { setupDone } from './components/SetupWizard'
import UpdateBanner from './components/UpdateBanner'
import { sendClosingWords } from './lib/closingWords'
import { activeLocale, t } from './lib/i18n'
import { api } from './lib/api'
import type { AutomationStatus, StudioEvent } from './lib/types'
import { useEvents } from './lib/useEvents'
import { applyEvent, progressStore } from './lib/jobProgress'
import { panelSide, panelState, rightEdgeTakes, subscribePanel, togglePanel } from './lib/assistantPanel'
import { useQueueNotifications } from './lib/queueNotifications'
import { ApprovalCards, ClipUpdatesProvider, usePendingApprovals } from './components/ApprovalCard'
import {
  OPEN_EDITOR_PAGE,
  connectEditorBridge,
  noteAppPointer,
  onEditorAnimationsEvent,
  onEditorProjectEvent,
  useEditorStore
} from './lib/editor'
import { useEditorCover } from './lib/editorCover'
import { connectEditorAnimations } from './lib/editorAnimations'
import { connectEditorVoice } from './lib/editorVoice'
import { connectEditorLanguages, onEditorLanguagesEvent } from './lib/editorLanguages'
import { loadEditorStatus, useEditorFound } from './lib/editorStatus'
import { OPEN_MARKETPLACE, checkOnlineListAtStart } from './lib/plugins'
import mascot from './assets/mascot.png'

type Page = 'dashboard' | 'queue' | 'watch' | 'studio' | 'editor' | 'creators' | 'marketplace' | 'models' | 'settings'

const GITHUB_URL = 'https://github.com/ColinGPT9/clips-studio'

const NAV: { id: Page; label: string; icon: string }[] = [
  { id: 'dashboard', label: 'Dashboard', icon: '◧' },
  { id: 'queue', label: 'Queue', icon: '≡' },
  { id: 'watch', label: 'Watched channels', icon: '◎' },
  // "Clips" since step KC (the owner's call): the page lists the clips, and
  // editing happens in the Editor. Named "Clip Editor" from 1.1.3; the label
  // before that matched an existing product closely enough to block the
  // Microsoft Store listing, so never go back to that one.
  { id: 'studio', label: 'Clips', icon: '✂' },
  // Clips Kitty Editor (editor suite K2). Only shown while the engine says
  // the editor is found (lib/editorStatus.ts); otherwise the app is as before.
  { id: 'editor', label: 'Editor', icon: '▶' },
  { id: 'creators', label: 'Creators', icon: '◉' },
  // Community pipelines: browse the registry, install, manage (plugins/).
  { id: 'marketplace', label: 'Marketplace', icon: '⊞' },
  { id: 'models', label: 'Models', icon: '⬢' },
  { id: 'settings', label: 'Settings', icon: '⚙' }
]

// Where the person is, for AI Chat's messages. A page with more to
// say (the clip selected on the Clips page, the clip open in Clips Kitty
// Editor) says it itself (useAssistantPlace).
const PAGE_WHERE: Record<Page, string> = {
  dashboard: 'the Dashboard',
  queue: 'the Queue page',
  watch: 'the Watched channels page',
  studio: 'the Clips page',
  editor: 'the Editor page (Clips Kitty Editor)',
  creators: 'the Creators page',
  marketplace: 'the Marketplace page',
  models: 'the Models page',
  settings: 'the Settings page'
}

export interface StudioTarget {
  videoId: string
  clipId?: number
}

/** Channels (while watching is on) and folders (each has its own switch). */
function watchedNow(s: AutomationStatus): number {
  return (s.enabled ? s.watching : 0) + (s.folders_watching ?? 0)
}

/** The clip-updates provider sits above the shell, so the shell's own hooks
 *  (usePendingApprovals, for the Editor page's strip) read it, not its
 *  empty default. */
export default function App(): JSX.Element {
  // StorageGate: moving the data folder, and a moved folder's drive missing
  // at start (Settings > Where Clips Kitty keeps its files, #313).
  return (
    <StorageGate>
      <ClipUpdatesProvider>
        <Shell />
      </ClipUpdatesProvider>
    </StorageGate>
  )
}

function Shell(): JSX.Element {
  // Asked to open Settings at the storage card before a reload (OK after a
  // move stopped, lib/storageLocation.ts): start there.
  const [page, setPage] = useState<Page>(() => (storageCardWanted() ? 'settings' : 'dashboard'))
  // The AI Chat panel, for the sidebar button's pressed look, and its side,
  // for what sits at the bottom right.
  const assistant = useSyncExternalStore(subscribePanel, panelState)
  const assistantSide = useSyncExternalStore(subscribePanel, panelSide)
  const assistantMode = assistant.mode
  const [studioTarget, setStudioTarget] = useState<StudioTarget | null>(null)
  const [creatorTarget, setCreatorTarget] = useState<number | null>(null)
  // First run: walk the creator through what the installer can't bundle
  // (Ollama, a model) before they hit a video that fails for want of it.
  // Settings can re-open it, so this is not a one-shot.
  const [wizard, setWizard] = useState(!setupDone())
  useEffect(() => {
    const open = (): void => setWizard(true)
    window.addEventListener('open-setup-wizard', open)
    return () => window.removeEventListener('open-setup-wizard', open)
  }, [])
  // Jump to the queue from anywhere (the Generate bar links here after
  // queueing). Same window-event mechanism as the setup wizard above —
  // this app navigates by state, not a router.
  useEffect(() => {
    const open = (): void => setPage('queue')
    window.addEventListener('open-queue', open)
    return () => window.removeEventListener('open-queue', open)
  }, [])
  // Same door for Settings: the editor's YouTube panel sends people here to
  // connect an account, rather than duplicating the setup flow inside a tab.
  useEffect(() => {
    const open = (): void => setPage('settings')
    window.addEventListener('open-settings', open)
    return () => window.removeEventListener('open-settings', open)
  }, [])
  // And Models: Settings → AI links here to manage local models.
  useEffect(() => {
    const open = (): void => setPage('models')
    window.addEventListener('open-models', open)
    return () => window.removeEventListener('open-models', open)
  }, [])
  // And the Marketplace: the Generate bar's Pipeline switch links here.
  useEffect(() => {
    const open = (): void => setPage('marketplace')
    window.addEventListener(OPEN_MARKETPLACE, open)
    return () => window.removeEventListener(OPEN_MARKETPLACE, open)
  }, [])
  // Installed pipelines hear about a blocked version without the Marketplace being opened.
  useEffect(() => checkOnlineListAtStart(), [])
  // Clips Kitty Editor: whether it is there (asked once), its state from the
  // main process, and the ways in that switch to its page.
  const editorFound = useEditorFound()
  const editor = useEditorStore()
  useEffect(() => {
    loadEditorStatus()
    connectEditorBridge()
    // The editor's Text & Captions > Other languages page asks the app for
    // its options and its tabs (step "langs", lib/editorLanguages.ts).
    connectEditorLanguages()
    // Its Library > Animations page asks for blocks and layers the same way
    // (Animations by hand, lib/editorAnimations.ts).
    connectEditorAnimations()
    // Its Text to speech pane speaks with the app's voices the same way
    // (the voice-over tool, lib/editorVoice.ts).
    connectEditorVoice()
    const open = (): void => setPage('editor')
    window.addEventListener(OPEN_EDITOR_PAGE, open)
    return () => window.removeEventListener(OPEN_EDITOR_PAGE, open)
  }, [])
  // A click or focus anywhere in the app gives the keys back to the app
  // (a click in the editor gives them to the editor by itself).
  useEffect(() => {
    if (!editor.runtime.running) return
    const press = (): void => noteAppPointer('pointer')
    const focus = (): void => noteAppPointer('focus')
    document.addEventListener('pointerdown', press, true)
    document.addEventListener('focusin', focus, true)
    return () => {
      document.removeEventListener('pointerdown', press, true)
      document.removeEventListener('focusin', focus, true)
    }
  }, [editor.runtime.running])
  // Clip approvals are cards at the bottom right, which the editor would be
  // drawn over: while a project is shown, the strip offers them instead, and
  // the editor is hidden while they are open.
  const editorShown = page === 'editor' && !!editor.shownId
  // The Editor page's strip (a project shown, being opened, or one that
  // could not be opened) holds the AI Chat toggle itself, at its right end;
  // the app's top row would only push Clips Kitty Editor down.
  const editorStrip =
    page === 'editor' && editorFound && !!(editor.shownId || editor.opening || editor.openError)
  const approvals = usePendingApprovals()
  const [approvalsOpen, setApprovalsOpen] = useState(false)
  useEffect(() => {
    if (!editorShown || approvals === 0) setApprovalsOpen(false)
  }, [editorShown, approvals])
  useEditorCover(editorShown && approvalsOpen)
  // Whether any AI runs in the cloud on the user's own key, so the sidebar's
  // "100% local" line is only ever shown when it is true.
  const [cloudAI, setCloudAI] = useState('')
  useEffect(() => {
    const read = (): void => {
      api
        .ai()
        .then((s) => {
          const label = (id: string): string => s.providers.find((p) => p.id === id)?.label ?? id
          const parts: string[] = []
          if (!s.active.local && !s.active.server) parts.push(`${t('AI')}: ${label(s.active.provider)}`)
          if (s.transcription.backend !== 'local') {
            parts.push(`${t('transcription')}: ${label(s.transcription.backend)}`)
          }
          setCloudAI(parts.join(', '))
        })
        .catch(() => setCloudAI(''))
    }
    read()
    const id = setInterval(read, 30000)
    return () => clearInterval(id)
  }, [])
  // Mounted at the shell, not on the queue page: the point of a notification
  // is to reach someone who is NOT looking at the queue.
  useQueueNotifications()
  // How many channels and folders are being watched, for the live dot beside
  // "Watched channels", so it shows from every page that the PC is on the job.
  const [watching, setWatching] = useState(0)
  useEffect(() => {
    const load = (): void => {
      api
        .automation()
        .then((s) => setWatching(watchedNow(s)))
        .catch(() => setWatching(0))
    }
    load()
    const id = setInterval(load, 30000)
    return () => clearInterval(id)
  }, [])
  useEvents((e: StudioEvent) => {
    // The running job's progress is kept up to date here, on every page: only
    // some show the bar, and a video that ended while another page was open
    // was still "55%" on it, with a Cancel button.
    progressStore.current = applyEvent(progressStore.current, e)
    if ((e.type as string) === 'editor_project') onEditorProjectEvent(e)
    // An animation from AI Chat for the project the editor shows (HF-L).
    onEditorAnimationsEvent(e as { type?: string; project_id?: string; state?: string })
    // A language-tabs job's steps, for the editor's Other languages page.
    onEditorLanguagesEvent(e)
    if (e.type === 'automation' && !('activity' in e) && !('doing' in e)) {
      api
        .automation()
        .then((s) => setWatching(watchedNow(s)))
        .catch(() => {})
    }
  })
  // What the app asks before it closes in the middle of work, in the app's language.
  useEffect(sendClosingWords, [])
  // Language switches re-render the tree IN PLACE (no reload): the page
  // state lives here, so the user stays wherever they were (e.g. Settings).
  const [locale, setLocale] = useState(activeLocale())
  useEffect(() => {
    const onLang = (): void => setLocale(activeLocale())
    window.addEventListener('app-language-changed', onLang)
    return () => window.removeEventListener('app-language-changed', onLang)
  }, [])

  const openInStudio = (videoId: string, clipId?: number): void => {
    setStudioTarget({ videoId, clipId })
    setPage('studio')
  }

  // A watched channel's card opens its creator profile, already selected.
  const openCreator = (creatorId: number): void => {
    setCreatorTarget(creatorId)
    setPage('creators')
  }

  return (
    <div className="flex h-screen" key={locale}>
      <ApprovalCards
        onOpen={videoId => { setStudioTarget({videoId}); setPage('studio') }}
        hidden={editorShown && !approvalsOpen}
        onClose={editorShown ? () => setApprovalsOpen(false) : undefined}
        onRequestShow={() => setApprovalsOpen(true)}
        rightOffset={rightEdgeTakes(assistant, assistantSide, window.innerWidth)}
      />
      <ProjectExportPrompt />
      <aside className="w-52 shrink-0 bg-surface border-r border-raised/60 flex flex-col overflow-y-auto">
        {/* Same lockup as the website header: Clippy, then the name and
            tagline stacked beside him. `min-w-0` on the text column so a
            longer translated tagline wraps instead of pushing Clippy out of
            the sidebar — several of the 19 locales are wordier than English. */}
        <div className="px-5 py-5 flex items-center gap-2.5">
          <img
            src={mascot}
            alt=""
            width={34}
            height={34}
            className="shrink-0 w-[34px] h-[34px]"
          />
          <div className="min-w-0">
            <h1 className="text-lg font-bold leading-tight">
              Clips <span className="text-accent">Kitty</span>
            </h1>
            <p className="text-xs text-muted mt-px">{t('local-first AI clipping')}</p>
          </div>
        </div>
        <nav className="flex-1 px-3 space-y-1">
          {NAV.filter((item) => item.id !== 'editor' || editorFound).map((item) => (
            <button
              key={item.id}
              onClick={() => setPage(item.id)}
              className={`w-full text-left px-3 py-2.5 rounded-lg flex items-center gap-3 transition-colors ${
                page === item.id
                  ? 'bg-accent/15 text-accent font-medium'
                  : 'text-muted hover:bg-raised hover:text-ink'
              }`}
            >
              <span aria-hidden>{item.icon}</span>
              {t(item.label)}
              {item.id === 'watch' && watching > 0 && (
                <span
                  className="ml-auto relative flex size-2.5"
                  title={`${t('Watching')} ${watching}`}
                  aria-label={t('Watching')}
                >
                  <span className="absolute inline-flex size-full rounded-full bg-success opacity-60 animate-ping" />
                  <span className="relative inline-flex size-2.5 rounded-full bg-success" />
                </span>
              )}
            </button>
          ))}
        </nav>
        {/* Like an activity bar icon in VS Code: shows or hides the one AI
            Chat panel beside the page, on every page. */}
        <div className="px-3 pb-1">
          <button
            onClick={togglePanel}
            title={`${t(SHORTCUT_TIP)}\n${t(AI_CHAT_ABOUT)}`}
            aria-pressed={assistantMode === 'open'}
            aria-controls={PANEL_ID}
            className={`w-full text-left px-3 py-2.5 rounded-lg flex items-center gap-3 transition-colors ${
              assistantMode === 'open'
                ? 'bg-accent/15 text-accent font-medium'
                : 'text-muted hover:bg-raised hover:text-ink'
            }`}
          >
            <Sparkle size={16} />
            {t(AI_CHAT)}
          </button>
        </div>
        {/* Pinned below the nav: reachable from every page — bugs don't
            only happen on the Dashboard. */}
        <div className="px-3 pb-1">
          <FeedbackHub />
        </div>
        <ModelSwitcher />
        <div className="px-5 py-4 border-t border-raised/60">
          <a
            href={GITHUB_URL}
            target="_blank"
            rel="noreferrer"
            className="text-xs text-muted hover:text-accent transition-colors"
          >
            <span className="font-semibold">{t('Open source')}</span> — {t('view & modify on GitHub')} ↗
          </a>
          {/* Names the licence beside the source link, so "open source"
              means something specific. */}
          <p className="text-[10px] text-muted/60 mt-1.5">
            {cloudAI
              ? `Apache-2.0 · ${t('cloud AI on your key')} (${cloudAI})`
              : t('Apache-2.0 · 100% local · no cloud AI')}
          </p>
        </div>
      </aside>
      {/* The page's column: the AI Chat toggle's row, then the page. Placed
          by CSS order, so the panel can dock on either side of it without
          being mounted again. */}
      <div className="flex-1 min-w-0 flex flex-col order-2">
        {/* Like VS Code's toggle for its secondary side bar: the same button
            at the top right of every page, so a closed panel always has a way
            back. The Editor page's strip holds it instead (editorStrip). */}
        {!editorStrip && (
          <div className="h-9 shrink-0 flex items-center justify-end px-3 bg-base" data-page-header>
            <PanelToggle />
          </div>
        )}
        <main className="flex-1 min-w-0 min-h-0 overflow-y-auto flex flex-col">
          <UpdateBanner />
          {page === 'dashboard' && <Dashboard onOpenInStudio={openInStudio} />}
          {page === 'queue' && <Queue onOpenInStudio={(videoId) => openInStudio(videoId)} />}
          {page === 'watch' && (
            <Watch onOpenInStudio={(videoId) => openInStudio(videoId)} onOpenCreator={openCreator} />
          )}
          {page === 'studio' && (
            <ClipStudio target={studioTarget} onTargetConsumed={() => setStudioTarget(null)} />
          )}
          {page === 'editor' && editorFound && (
            <Editor approvals={approvals} onShowApprovals={() => setApprovalsOpen(true)} />
          )}
          {page === 'creators' && (
            <Creators initialSelected={creatorTarget} onTargetConsumed={() => setCreatorTarget(null)} />
          )}
          {page === 'marketplace' && <Marketplace />}
          {page === 'models' && <Models />}
          {page === 'settings' && <Settings />}
        </main>
      </div>
      {/* Beside the page, never over it: the page shrinks to make room. Its
          side (right, or left by the sidebar) is its own CSS order. */}
      <AssistantPanel pageWhere={PAGE_WHERE[page]} />
      {wizard && (
        <SetupWizard
          onClose={() => {
            setWizard(false)
            setPage('studio')
          }}
        />
      )}
    </div>
  )
}
