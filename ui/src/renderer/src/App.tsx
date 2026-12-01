import { useEffect, useState } from 'react'
import { Agentation } from 'agentation'
import Dashboard from './pages/Dashboard'
import ClipStudio from './pages/ClipStudio'
import Creators from './pages/Creators'
import Marketplace from './pages/Marketplace'
import Models from './pages/Models'
import Queue from './pages/Queue'
import Settings from './pages/Settings'
import Watch from './pages/Watch'
import FeedbackHub from './components/FeedbackHub'
import ModelSwitcher from './components/ModelSwitcher'
import SetupWizard, { setupDone } from './components/SetupWizard'
import UpdateBanner from './components/UpdateBanner'
import {
  CpuCube,
  ExternalLink,
  LayoutDashboard,
  ListQueue,
  MarketplaceGrid,
  PanelLeft,
  RadarWatch,
  Scissors,
  SlidersCog,
  Users
} from './components/icons'
import { activeLocale, t } from './lib/i18n'
import { api } from './lib/api'
import type { StudioEvent } from './lib/types'
import { useEvents } from './lib/useEvents'
import { useQueueNotifications } from './lib/queueNotifications'
import { ApprovalCards, ClipUpdatesProvider } from './components/ApprovalCard'
import { OPEN_MARKETPLACE, checkOnlineListAtStart } from './lib/plugins'
import mascot from './assets/mascot.png'

type Page = 'dashboard' | 'queue' | 'watch' | 'studio' | 'creators' | 'marketplace' | 'models' | 'settings'

const GITHUB_URL = 'https://github.com/ColinGPT9/clips-studio'
const SIDEBAR_KEY = 'clips-studio-sidebar-collapsed'

const NAV: { id: Page; label: string; icon: JSX.Element }[] = [
  { id: 'dashboard', label: 'Dashboard', icon: <LayoutDashboard size={16} /> },
  { id: 'queue', label: 'Queue', icon: <ListQueue size={16} /> },
  { id: 'watch', label: 'Watched channels', icon: <RadarWatch size={16} /> },
  // Renamed in 1.1.3. The previous label matched an existing product closely
  // enough to block the Microsoft Store listing, so do not change it back —
  // "Clip Editor" is also just what the page is.
  { id: 'studio', label: 'Clip Editor', icon: <Scissors size={16} /> },
  { id: 'creators', label: 'Creators', icon: <Users size={16} /> },
  // Community pipelines: browse the registry, install, manage (plugins/).
  { id: 'marketplace', label: 'Marketplace', icon: <MarketplaceGrid size={16} /> },
  { id: 'models', label: 'Models', icon: <CpuCube size={16} /> },
  { id: 'settings', label: 'Settings', icon: <SlidersCog size={16} /> }
]

export interface StudioTarget {
  videoId: string
  clipId?: number
}

export default function App(): JSX.Element {
  const [page, setPage] = useState<Page>('dashboard')
  const [studioTarget, setStudioTarget] = useState<StudioTarget | null>(null)
  const [creatorTarget, setCreatorTarget] = useState<number | null>(null)
  const [collapsed, setCollapsed] = useState<boolean>(() => {
    try {
      return localStorage.getItem(SIDEBAR_KEY) === '1'
    } catch {
      return false
    }
  })
  const toggleSidebar = (): void => {
    setCollapsed((prev) => {
      const next = !prev
      try {
        localStorage.setItem(SIDEBAR_KEY, next ? '1' : '0')
      } catch {
        /* ignore storage failure */
      }
      return next
    })
  }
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
          if (!s.active.local) parts.push(`${t('AI')}: ${label(s.active.provider)}`)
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
  // How many channels are being watched, for the live dot beside "Watched
  // channels", so it shows from every page that the PC is on the job.
  const [watching, setWatching] = useState(0)
  useEffect(() => {
    const load = (): void => {
      api
        .automation()
        .then((s) => setWatching(s.enabled ? s.watching : 0))
        .catch(() => setWatching(0))
    }
    load()
    const id = setInterval(load, 30000)
    return () => clearInterval(id)
  }, [])
  useEvents((e: StudioEvent) => {
    if (e.type === 'automation' && !('activity' in e) && !('doing' in e)) {
      api
        .automation()
        .then((s) => setWatching(s.enabled ? s.watching : 0))
        .catch(() => {})
    }
  })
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
    <ClipUpdatesProvider><div className="flex h-screen" key={locale}>
      <ApprovalCards onOpen={videoId => { setStudioTarget({videoId}); setPage('studio') }} />
      <aside
        className={`${
          collapsed ? 'w-16' : 'w-56'
        } shrink-0 bg-surface border-r border-white/[0.07] flex flex-col transition-[width] duration-200`}
      >
        <div
          className={`flex items-center ${
            collapsed ? 'justify-center px-2 py-4' : 'justify-between px-4 py-4'
          } border-b border-white/[0.06]`}
        >
          <div className="flex items-center gap-2.5 min-w-0">
            <img
              src={mascot}
              alt=""
              width={30}
              height={30}
              className="shrink-0 w-[30px] h-[30px] rounded-md"
            />
            {!collapsed && (
              <div className="min-w-0">
                <h1 className="text-base font-semibold tracking-tight leading-tight text-ink">
                  Clips <span className="text-accent">Kitty</span>
                </h1>
                <p className="text-[11px] text-muted truncate">{t('local-first AI clipping')}</p>
              </div>
            )}
          </div>
          {!collapsed && (
            <button
              type="button"
              onClick={toggleSidebar}
              aria-label={t('Collapse sidebar')}
              title={t('Collapse sidebar')}
              className="p-1.5 rounded-md text-muted hover:text-ink hover:bg-raised/80 transition-colors"
            >
              <PanelLeft size={15} />
            </button>
          )}
        </div>
        {collapsed && (
          <div className="px-2 pt-2 flex justify-center">
            <button
              type="button"
              onClick={toggleSidebar}
              aria-label={t('Expand sidebar')}
              title={t('Expand sidebar')}
              className="p-1.5 rounded-md text-muted hover:text-ink hover:bg-raised/80 transition-colors"
            >
              <PanelLeft size={15} />
            </button>
          </div>
        )}
        <nav className="flex-1 px-2.5 py-3 space-y-1">
          {NAV.map((item) => (
            <button
              key={item.id}
              onClick={() => setPage(item.id)}
              title={collapsed ? t(item.label) : undefined}
              aria-label={t(item.label)}
              className={`w-full ${
                collapsed ? 'justify-center px-2' : 'text-left px-3'
              } py-2 rounded-lg text-sm flex items-center gap-2.5 transition-colors relative ${
                page === item.id
                  ? 'bg-accent/15 text-accent font-medium ring-1 ring-accent/25'
                  : 'text-muted hover:bg-raised/70 hover:text-ink'
              }`}
            >
              <span aria-hidden className="shrink-0">
                {item.icon}
              </span>
              {!collapsed && <span className="truncate">{t(item.label)}</span>}
              {item.id === 'watch' && watching > 0 && (
                <span
                  className={`${
                    collapsed ? 'absolute top-1.5 right-1.5' : 'ml-auto'
                  } relative flex size-2`}
                  title={`${t('Watching')} ${watching}`}
                  aria-label={t('Watching')}
                >
                  <span className="absolute inline-flex size-full rounded-full bg-success opacity-60 animate-ping" />
                  <span className="relative inline-flex size-2 rounded-full bg-success" />
                </span>
              )}
            </button>
          ))}
        </nav>
        {!collapsed && (
          <>
            <div className="px-2.5 pb-1">
              <FeedbackHub />
            </div>
            <ModelSwitcher />
          </>
        )}
        <div className={`${collapsed ? 'px-2 py-3 text-center' : 'px-4 py-3.5'} border-t border-white/[0.06]`}>
          <a
            href={GITHUB_URL}
            target="_blank"
            rel="noreferrer"
            title={collapsed ? `${t('Open source')} — ${t('view & modify on GitHub')}` : undefined}
            className="text-xs text-muted hover:text-accent transition-colors inline-flex items-center gap-1.5"
          >
            {collapsed ? (
              <ExternalLink size={14} />
            ) : (
              <>
                <span className="font-medium text-ink/90">{t('Open source')}</span>
                <span>— GitHub</span>
                <ExternalLink size={11} />
              </>
            )}
          </a>
          {!collapsed && (
            <p className="text-[10px] text-muted/70 mt-1 leading-snug">
              {cloudAI
                ? `AGPL-3.0 · ${t('cloud AI on your key')} (${cloudAI})`
                : t('AGPL-3.0 · 100% local · no cloud AI')}
            </p>
          )}
        </div>
      </aside>
      <main className="flex-1 overflow-y-auto flex flex-col">
        <UpdateBanner />
        {page === 'dashboard' && <Dashboard onOpenInStudio={openInStudio} />}
        {page === 'queue' && <Queue onOpenInStudio={(videoId) => openInStudio(videoId)} />}
        {page === 'watch' && (
          <Watch onOpenInStudio={(videoId) => openInStudio(videoId)} onOpenCreator={openCreator} />
        )}
        {page === 'studio' && (
          <ClipStudio target={studioTarget} onTargetConsumed={() => setStudioTarget(null)} />
        )}
        {page === 'creators' && (
          <Creators initialSelected={creatorTarget} onTargetConsumed={() => setCreatorTarget(null)} />
        )}
        {page === 'marketplace' && <Marketplace />}
        {page === 'models' && <Models />}
        {page === 'settings' && <Settings />}
      </main>
      {wizard && (
        <SetupWizard
          onClose={() => {
            setWizard(false)
            setPage('studio')
          }}
        />
      )}
      {(import.meta.env.DEV || process.env.NODE_ENV === 'development') && (
        <Agentation endpoint="http://localhost:4747" appName="Clips Kitty Studio" />
      )}
    </div></ClipUpdatesProvider>
  )
}
