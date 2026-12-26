import { useCallback, useEffect, useState } from 'react'
import { errorText } from '../../lib/api'
import { clipto, looking, needBrowser, type CliptoEvent, type CliptoStatus, type CliptoView } from '../../lib/clipto'
import { t } from '../../lib/i18n'
import type { AutomationStatus, Watch } from '../../lib/types'
import { platformLabel } from '../../lib/uploadpost'
import AddCampaign from './AddCampaign'
import CliptoBox, { BrowserChoice, SignIn, WithoutCampaign } from './CliptoBox'

/** One channel's Clipto Mining, as the engine has it. A channel with the
 *  switch off asks the engine nothing until its fold is opened. */
export interface CliptoState {
  view: CliptoView | null
  status: CliptoStatus | null
  error: string
  load: () => Promise<void>
  act: (fn: () => Promise<unknown>) => Promise<void>
  busy: boolean
}

export function useClipto(watch: Watch, open: boolean, version: number): CliptoState {
  const [view, setView] = useState<CliptoView | null>(null)
  const [status, setStatus] = useState<CliptoStatus | null>(null)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const wanted = open || watch.clipto === true || watch.clipto_stopping === true
  const load = useCallback(async (): Promise<void> => {
    try {
      const [v, s] = await Promise.all([clipto.view(watch.id), clipto.status()])
      setView(v)
      setStatus(s)
    } catch (e) {
      setError(errorText(e))
    }
  }, [watch.id])
  useEffect(() => {
    if (wanted) void load()
  }, [wanted, load, version])
  const act = async (fn: () => Promise<unknown>): Promise<void> => {
    setBusy(true)
    setError('')
    try {
      await fn()
      await load()
    } catch (e) {
      setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }
  return { view, status, error, load, act, busy }
}

const count = (n: number, one: string, more: string): string => `${n} ${t(n === 1 ? one : more)}`

/** Links wait for the person: an account to link on a site, or a sign-in that ran out. */
export function cliptoNeedsYou(watch: Watch, state: CliptoState, automation: AutomationStatus): boolean {
  const account = (state.view?.accounts.length ?? 0) > 0
  // Switched off, what is left still goes in.
  if (!watch.clipto) return watch.clipto_stopping === true && account
  if (!automation.enabled || !watch.enabled) return false
  const ended = state.status?.window_open === false && state.status.sites.some((site) => site.state === 'ended')
  return ended || account
}

/** The fold's title: "Off", "On · 3 links in", "On · needs you", "Sign in again", "Off · 2 posts left". */
export function cliptoTitle(watch: Watch, state: CliptoState, automation: AutomationStatus): string {
  if (watch.clipto) {
    if (!automation.enabled || !watch.enabled) return `${t('On')} · ${t('paused')}`
    if (state.status && !state.status.signed_in && !state.status.window_open) return t('Sign in again')
    if (cliptoNeedsYou(watch, state, automation)) return `${t('On')} · ${t('needs you')}`
    return state.view && state.view.in > 0 ? `${t('On')} · ${count(state.view.in, 'link in', 'links in')}` : t('On')
  }
  if (watch.clipto_stopping && state.view) {
    if (cliptoNeedsYou(watch, state, automation)) return `${t('Off')} · ${t('needs you')}`
    const { posts, links } = state.view.left
    if (posts > 0) return `${t('Off')} · ${count(posts, 'post left', 'posts left')}`
    if (links > 0) return `${t('Off')} · ${count(links, 'link left', 'links left')}`
  }
  return t('Off')
}

/** "14:10", or "Dec 21, 14:10" when it is another day. */
function when(seconds: number): string {
  const at = new Date(seconds * 1000)
  const today = at.toDateString() === new Date().toDateString()
  return at.toLocaleString([], { ...(today ? {} : { month: 'short', day: 'numeric' }), hour: '2-digit', minute: '2-digit' })
}

function eventText(e: CliptoEvent): { text: string; tone: string } {
  const why = e.detail ? `: ${t(e.detail)}` : ''
  switch (e.what) {
    case 'joined':
      return { text: t('Joined'), tone: 'text-accent' }
    case 'sends':
      return { text: t('Putting the link in…'), tone: 'text-muted' }
    case 'in':
      return { text: t('Link in'), tone: 'text-accent' }
    case 'unsure':
      return { text: t(e.detail), tone: 'text-warn' }
    case 'approved':
      return { text: t('Approved'), tone: 'text-success' }
    case 'refused':
      return { text: t('Refused') + why, tone: 'text-warn' }
    case 'waits':
      return { text: t('Not in yet') + why, tone: 'text-warn' }
    case 'checks':
      return { text: t('Checking whether the link went in'), tone: 'text-muted' }
    case 'failed':
      return { text: t('Not in') + why, tone: 'text-error' }
    case 'ended':
      return { text: t('The campaign ended'), tone: 'text-muted' }
    case 'normal':
      return { text: t('Goes out as a normal clip') + why, tone: 'text-muted' }
    default:
      return { text: t('Skipped') + why, tone: 'text-muted' }
  }
}

function Happened({ events }: { events: CliptoEvent[] }): JSX.Element {
  const open = (url: string): void => void window.studio?.openExternal(url)
  return (
    <ul className="space-y-1 text-xs" aria-label={t('What happened')}>
      {events.map((e, i) => {
        const { text, tone } = eventText(e)
        return (
          <li key={`${e.at}-${e.what}-${i}`} className="flex gap-x-2 flex-wrap">
            <span className="text-muted tabular-nums">{when(e.at)}</span>
            <span className={tone}>{text}</span>
            {e.platform && e.url && (
              <button className="hover:text-accent" onClick={() => open(e.url!)}>
                {platformLabel(e.platform)}
              </button>
            )}
            {e.campaign && (
              <button className="text-muted hover:text-accent truncate max-w-xs" title={e.campaign} onClick={() => open(e.address)}>
                {e.campaign}
              </button>
            )}
            {e.title && (
              <span className="text-muted truncate max-w-xs" title={e.title}>
                {e.title}
              </span>
            )}
            {e.again !== undefined && e.again * 1000 > Date.now() && (
              <span className="text-muted">
                {t('Trying again at')} {when(e.again)}
              </span>
            )}
          </li>
        )
      })}
    </ul>
  )
}

/** What is inside the third fold of a watched channel. */
export default function CliptoMining({
  watch,
  automation,
  state,
  onChanged
}: {
  watch: Watch
  automation: AutomationStatus
  state: CliptoState
  onChanged: () => void
}): JSX.Element {
  const { view, status, error, act, busy } = state
  const [box, setBox] = useState(false)
  const [adding, setAdding] = useState(false)
  const [tray, setTray] = useState(true)
  useEffect(() => {
    void window.studio?.tray?.get().then((got) => setTray(got.keepInTray))
  }, [watch.clipto])

  // On, but paused or with watching off: only this fold needs the browser then.
  const on = view?.on === true
  useEffect(() => (on ? needBrowser() : undefined), [on])
  const [wasOn, setWasOn] = useState(false)
  if (on && !wasOn) setWasOn(true)
  const wait = on && status !== null && looking(status)
  const load = state.load
  useEffect(() => {
    if (!wait) return
    const id = setInterval(() => void load(), 1500)
    return () => clearInterval(id)
  }, [wait, load])

  const change = (fn: () => Promise<unknown>): void =>
    void act(async () => {
      await fn()
      onChanged()
    })

  if (!view || !status) return <p className="text-sm text-muted">{error ? t(error) : t('Loading…')}</p>

  const notes: string[] = []
  if (view.on) {
    if (!automation.enabled) notes.push(t('Watch channels is off. Switch it on at the top of this page.'))
    else if (!watch.enabled) notes.push(t('This channel is paused.'))
    if (status.problem && !wait) notes.push(t(status.problem))
    if (!tray) notes.push(t('Clips Kitty has to stay open.'))
  }
  const closeIt = status.checking ? '' : t('Close the sign-in window to go on.')
  const doing = status.window_open
    ? closeIt
    : view.doing.text && `${t(view.doing.text)}${view.doing.at > 0 ? ` ${t('Trying again at')} ${when(view.doing.at)}.` : ''}`

  return (
    <div className="space-y-3 rounded-lg bg-raised/40 p-3">
      <label
        className="flex w-fit items-center gap-2 text-sm cursor-pointer"
        title={t('A campaign site could close an account over automation.')}
      >
        <input
          type="checkbox"
          className="size-4 accent-[#38BDF8]"
          checked={view.on}
          disabled={busy || (!view.on && Boolean(view.cannot))}
          onChange={(e) => (e.target.checked ? setBox(true) : change(() => clipto.set(watch.id, { on: false })))}
        />
        {t('Find campaigns for this creator and put my links in')}
      </label>
      {/* It was on before: what the channel does from here on. */}
      {!view.on && (wasOn || view.happened.length > 0) && watch.enabled && automation.enabled && (
        <p className="text-sm text-muted">
          {watch.publish.mode === 'auto'
            ? t('New videos are clipped and posted normally now. To stop the channel, untick On.')
            : t('New videos are clipped normally now. To stop the channel, untick On.')}
        </p>
      )}
      {!view.on && view.cannot && <p className="text-sm text-warn">{t(view.cannot)}</p>}
      {notes.map((note) => (
        <p key={note} className="text-sm text-warn">
          {note}
        </p>
      ))}
      {wait && <p className="text-sm text-muted">{t('Looking for your browser…')}</p>}
      {view.on && !doing && view.happened.length === 0 && notes.length === 0 && status.signed_in && !status.window_open && (
        <p className="text-sm text-muted">{t("Ready. It starts with the creator's next video.")}</p>
      )}
      {view.on && doing && (
        <p className="text-sm text-accent">
          {doing}
          {!status.window_open && view.doing.address && (
            <button
              className="ml-2 underline underline-offset-2 hover:text-ink"
              title={view.doing.address}
              onClick={() => void window.studio?.openExternal(view.doing.address!)}
            >
              {view.doing.campaign || view.doing.address}
            </button>
          )}
        </p>
      )}
      {view.on && (
        <>
          <WithoutCampaign
            value={view.without}
            disabled={busy}
            onChange={(without) => change(() => clipto.set(watch.id, { without }))}
          />
          {!wait && (
            <BrowserChoice
              status={status}
              disabled={busy || status.window_open}
              onChange={(b) => void act(() => clipto.chooseBrowser(b))}
            />
          )}
          <SignIn
            status={status}
            disabled={busy || Boolean(status.problem)}
            onSignIn={(site) => act(() => clipto.signIn(site))}
          />
        </>
      )}
      {view.links.length > 0 && (
        <ul className="text-sm space-y-1" aria-label={t('Campaigns you added')}>
          {view.links.map((link) => (
            <li key={link.uuid} className="flex items-center gap-2">
              <button
                className="hover:text-accent truncate"
                title={link.name || link.address}
                onClick={() => void window.studio?.openExternal(link.address)}
              >
                {link.name || link.address}
              </button>
              <button
                className="btn-ghost !px-2 !py-0.5 text-xs"
                disabled={busy}
                onClick={() => change(() => clipto.forget(watch.id, link.address))}
              >
                {t('Remove')}
              </button>
            </li>
          ))}
        </ul>
      )}
      {!view.cannot && (
        <button className="btn-ghost !px-2 !py-1 text-xs" onClick={() => setAdding(true)}>
          {t('Add a campaign')}
        </button>
      )}
      {view.happened.length > 0 && <Happened events={view.happened} />}
      {error && <p className="text-sm text-error">{t(error)}</p>}

      {adding && (
        <AddCampaign
          watch={watch}
          onClose={() => setAdding(false)}
          onKept={() => {
            setAdding(false)
            void state.load()
            if (!view.on) setBox(true)
          }}
        />
      )}
      {box && (
        <CliptoBox
          watch={watch}
          watching={automation.enabled}
          onClose={() => setBox(false)}
          onOn={() => {
            setBox(false)
            setTray(true)
            void state.load()
            onChanged()
          }}
        />
      )}
    </div>
  )
}
