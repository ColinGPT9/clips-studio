import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import NoClipsExplanation from '../components/NoClipsExplanation'
import AddVideos from '../components/queue/AddVideos'
import { Trash } from '../components/icons'
import ProcessingBar from '../components/ProcessingBar'
import SystemStats from '../components/SystemStats'
import { cloudModelLabel } from '../lib/activeModel'
import { untilAnswered } from '../lib/engineAnswer'
import { AI_CHANGED } from '../lib/aiSetup'
import { api } from '../lib/api'
import { exportActivityLine } from '../lib/exportJobs'
import { useEvents } from '../lib/useEvents'
import { useJobWatch } from '../lib/useJobWatch'
import { t } from '../lib/i18n'
import type { Clip, ExportJob, Settings, StudioEvent, Video } from '../lib/types'

const DONATE_URL = 'https://paypal.me/clipsstudio'
/** The pool's gap-5, in pixels. */
const STACK_GAP = 20
/** A stacked card's least height before the videos card has rows to measure. */
const STACKED_CARD_FLOOR = 224

type SortMode = 'newest' | 'channel'

/** The feed, kept while the app shows another page. */
let keptLog: string[] = []
/** The posting schedule's events the feed has shown (server/events.py gives
 *  each an id), so reading back what was missed never repeats one. */
const shownEvents = new Set<string>()

/** The Activity feed's line for an event, or null when it has nothing new to
 *  say. `exportsSaid`: what the feed has said about each export. */
function describeEvent(e: StudioEvent, exportsSaid: Map<string, ExportJob['status']>): string | null {
  if (e.type === 'progress') {
    if (e.stage === 'render') return `Rendering clip ${e.clip}/${e.total}${e.remote ? ` · ${e.remote}` : ''}`
    if (e.stage === 'done') return `Finished — ${e.clips} clip(s) created`
    if (e.stage === 'prefetch') return 'Downloading the next queued video in the background'
    return `Stage: ${e.stage}${e.title ? ` — ${e.title}` : ''}`
  }
  if (e.type === 'job') return `Job ${e.job_id}: ${e.status}${e.error ? ` (${e.error})` : ''}`
  if (e.type === 'model_pull') return `Model ${e.tag}: ${e.status}`
  // About two a second while an export runs: the feed tells only when one
  // starts and how it ended (Clip Studio has the progress bar).
  if (e.type === 'export') return e.export ? exportActivityLine(exportsSaid, e.export, t) : null
  // An event there are no words for only tells some page to look again.
  return publishActivityLine(e as unknown as Record<string, unknown>)
}

/** The posting schedule's own lines (server/publish_sync.py, publish_retry.py,
 *  woopsocial_space.py), and how an upload to YouTube ended
 *  (server/publisher.py). null: nothing to tell. */
function publishActivityLine(e: Record<string, unknown>): string | null {
  const n = (k: string): number => Number(e[k] || 0)
  if (e.type === 'publish_space') {
    const freed = (e.freed as { title?: string }[] | undefined) || []
    if (!freed.length) return null
    const names = freed
      .slice(0, 5)
      .map((f) => (f.title ? `"${f.title}"` : ''))
      .filter(Boolean)
      .join(', ')
    const more = freed.length > 5 ? ` ${t('and')} ${freed.length - 5} ${t('more')}` : ''
    return `${t('Freed space on WoopSocial: removed the copies of')} ${freed.length} ${t(
      freed.length === 1 ? 'posted clip' : 'posted clips'
    )}${names ? ` (${names}${more})` : ''}. ${t('Your clips are still in Clips Kitty.')}`
  }
  if (e.type === 'publish_sync') {
    const where = e.provider === 'upload_post' ? 'Upload-Post' : 'WoopSocial'
    const parts: string[] = []
    if (n('removed')) parts.push(`${n('removed')} ${t('removed')}`)
    if (n('time_changed')) parts.push(`${n('time_changed')} ${t('moved to a new time')}`)
    if (n('published')) parts.push(`${n('published')} ${t('posted')}`)
    if (n('failed')) parts.push(`${n('failed')} ${t('failed')}`)
    if (!parts.length) return null
    return `${t('Schedule updated from')} ${where}: ${parts.join(', ')}.`
  }
  if (e.type === 'publish_retry') {
    return `${t('Trying again')} (${n('attempt')} ${t('of')} ${n('of')}): ${String(e.title || '')}`
  }
  if (e.type === 'publish' && e.terminal && e.message) {
    return `${e.terminal === 'failed' ? 'YouTube: ' : ''}${t(String(e.message))}`
  }
  return null
}

export default function Dashboard({
  onOpenInStudio
}: {
  onOpenInStudio: (videoId: string, clipId?: number) => void
}): JSX.Element {
  const [videos, setVideos] = useState<Video[]>([])
  // Right after a start the engine hasn't said which there are.
  const [videosKnown, setVideosKnown] = useState(false)
  const [settings, setSettings] = useState<Settings | null>(null)
  // The app's model when it runs in the cloud ("OpenRouter · model"), so the
  // chip names the provider as the sidebar does. "" on this PC.
  const [cloudModel, setCloudModel] = useState('')
  const [log, setLog] = useState<string[]>(keptLog)
  const [sort, setSort] = useState<SortMode>('newest')
  const [channelFilter, setChannelFilter] = useState<{
    creatorId: number | null
    label: string
  } | null>(null)
  const [search, setSearch] = useState('')
  const [expanded, setExpanded] = useState<string | null>(null)
  const [clipsByVideo, setClipsByVideo] = useState<Record<string, Clip[]>>({})
  const lastEventAt = useRef(Date.now())
  // How far along each export was when the Activity feed last heard of it.
  const exportsSaid = useRef(new Map<string, ExportJob['status']>())
  const logRef = useRef<HTMLDivElement>(null)
  // Only follow the feed while the user is already at the bottom, so
  // scrolling up to read something is not yanked away by the next event.
  const logPinned = useRef(true)
  const poolRef = useRef<HTMLDivElement>(null)
  const [poolH, setPoolH] = useState(0)
  const [poolW, setPoolW] = useState(0)
  // The videos card's least height when the two cards are stacked: its
  // header, the table head and two rows (measureVideosFloor).
  const [videosFloor, setVideosFloor] = useState<number | null>(null)
  const videosCardRef = useRef<HTMLElement>(null)
  const promoRef = useRef<HTMLDivElement>(null)
  const [promoH, setPromoH] = useState(0)
  // The videos card's header and list, for sizing the list to whole rows.
  const videosHeaderRef = useRef<HTMLDivElement>(null)
  const videosScrollRef = useRef<HTMLDivElement>(null)
  // The publishing referral, if one has been configured. Empty means the
  // call to action does not exist rather than pointing nowhere.
  const [publishUrl, setPublishUrl] = useState('')
  // Only watch while something is actually in flight, so an idle Dashboard
  // never polls.
  const busy = videos.some((v) => v.status !== 'done' && v.status !== 'failed')

  const readModel = async (): Promise<void> => {
    setSettings(await api.settings())
    setCloudModel(await api.ai().then((s) => cloudModelLabel(s, t)).catch(() => ''))
  }

  const show = async (list: Video[]): Promise<void> => {
    setVideos(list)
    setVideosKnown(true)
    await readModel()
    // An expanded row keeps the clips it fetched when it was opened, so
    // after a re-render it would go on showing the previous version. Re-read
    // whichever row is open rather than leaving it stale.
    if (expanded) {
      const fresh = await api.clips(expanded)
      setClipsByVideo((prev) => ({ ...prev, [expanded]: fresh }))
    }
  }

  const refresh = async (): Promise<void> => {
    try {
      await show(await api.videos())
    } catch {
      /* backend not answering */
    }
  }

  useEffect(() => {
    // The page can be there before the engine: the list was empty then until
    // the next video was done.
    const stop = untilAnswered(
      () => api.videos(),
      (list) => void show(list).catch(() => {})
    )
    // The sidebar beside this page changed the model: the chip follows.
    const follow = (): void => void readModel().catch(() => {})
    window.addEventListener(AI_CHANGED, follow)
    return () => {
      stop()
      window.removeEventListener(AI_CHANGED, follow)
    }
  }, [])

  useEffect(
    () =>
      // An older build that has no answer: no call to action.
      untilAnswered(
        () => api.woopSocialStatus(),
        (s) => setPublishUrl(s.affiliate_url || '')
      ),
    []
  )

  useEffect(() => {
    const el = logRef.current
    if (el && logPinned.current) el.scrollTop = el.scrollHeight
  }, [log])

  // The feed's box settles after the page opens (the cards above it load),
  // so it keeps to the newest line when its size changes too.
  useEffect(() => {
    const el = logRef.current
    if (!el || typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(() => {
      if (logPinned.current) el.scrollTop = el.scrollHeight
    })
    observer.observe(el)
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    const el = poolRef.current
    if (!el || typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(([entry]) => {
      setPoolH(entry.contentRect.height)
      setPoolW(entry.contentRect.width)
    })
    observer.observe(el)
    return () => observer.disconnect()
  }, [])

  // The promo cards' height, which the stacked page keeps room for.
  useEffect(() => {
    const el = promoRef.current
    if (!el || typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(() => setPromoH(Math.ceil(el.getBoundingClientRect().height)))
    observer.observe(el)
    return () => observer.disconnect()
  }, [])

  /** Size the list to a whole number of rows.
   *
   *  Scrolling a list whose box is not a multiple of the row height always
   *  ends with a channel name sliced through the middle at the bottom edge.
   *  Rather than leaving that to chance, the box is set to exactly as many
   *  whole rows as fit — nine rows and a little empty space beats nine and
   *  a half.
   *
   *  It has to be max-height, not height: the box is a `flex-1` child, and
   *  flex-grow overrides a plain height outright — the first version of this
   *  set 320px and the browser rendered 339. A maximum is respected by flex
   *  layout, so it actually binds.
   *
   *  Cleared before measuring so the layout reports the space really
   *  available; measuring the already-clamped box would shrink it a little
   *  more on every pass.
   */
  function snapListToWholeRows(): void {
    const scroller = videosScrollRef.current
    if (!scroller) return
    scroller.style.maxHeight = ''
    const rows = scroller.querySelectorAll('tr[data-video-row]')
    const head = scroller.querySelector('thead')
    if (rows.length === 0) return
    const available = scroller.getBoundingClientRect().height
    const headH = head ? head.getBoundingClientRect().height : 0
    const rowH = rows[0].getBoundingClientRect().height
    if (rowH <= 0 || available <= 0) return
    const fits = Math.floor((available - headH) / rowH)
    // Only when the list actually overflows. A short list keeps its natural
    // size rather than being padded out to a box it does not fill.
    if (fits >= 1 && rows.length > fits) {
      // Rounded UP: the header is a fractional 24.5px, and flooring left the
      // last row half a pixel short of the edge, which costs a whole row.
      scroller.style.maxHeight = `${Math.ceil(headH + fits * rowH)}px`
    }
  }

  /** Header + table head + two rows of the videos card, in whole pixels, or
   *  null before there are rows to measure. The scroller is the card's only
   *  growing child, so card minus scroller is a fixed cost. */
  function measureVideosFloor(): number | null {
    const card = videosCardRef.current
    const scroller = videosScrollRef.current
    if (!card || !scroller) return null
    const scrollH = scroller.getBoundingClientRect().height
    if (scrollH <= 0) return null
    const rows = scroller.querySelectorAll('tr[data-video-row]')
    if (rows.length === 0) return null
    const head = scroller.querySelector('thead')
    const chrome = card.getBoundingClientRect().height - scrollH
    const unit = rows[0].getBoundingClientRect().height
    const headH = head ? head.getBoundingClientRect().height : 0
    return Math.ceil(chrome + headH + unit * 2)
  }

  // Watch the header rather than the card: the card is what the snap
  // resizes, so observing it would feed back into itself. The header still
  // changes on every input that moves the list: wrapping on width, the
  // filter chip appearing, a wordier language, zoom.
  useEffect(() => {
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(() => snapListToWholeRows())
    if (videosHeaderRef.current) observer.observe(videosHeaderRef.current)
    return () => observer.disconnect()
  }, [])

  useEffect(() => {
    keptLog = log
  }, [log])

  /** Put an event in the Activity feed, once. */
  const say = (e: StudioEvent): void => {
    if (e.event_id) {
      if (shownEvents.has(e.event_id)) return
      shownEvents.add(e.event_id)
    }
    const msg = describeEvent(e, exportsSaid.current)
    if (msg !== null) {
      const line = `${(e.at ? new Date(e.at * 1000) : new Date()).toLocaleTimeString()}  ${msg}`
      setLog((prev) => {
        // Skip consecutive duplicates: only log when the message actually
        // changes, so a stage that emits every second doesn't spam the feed.
        const last = prev[prev.length - 1]
        if (last && last.slice(last.indexOf('  ') + 2) === msg) return prev
        // Oldest first, newest at the bottom: a feed you read downwards, and
        // the only order in which following it means anything.
        return [...prev, line].slice(-200)
      })
    }
  }

  // What the posting schedule did while this page was away (room freed from
  // the Publish window or Settings, posts sent again).
  useEffect(
    () =>
      // An older engine doesn't have it: only what comes from now on.
      untilAnswered(
        () => api.publishActivity(),
        (got) => got.events.forEach(say)
      ),
    []
  )

  useEvents((e) => {
    lastEventAt.current = Date.now()
    say(e)
    if (e.type === 'job' && (e.status === 'done' || e.status === 'failed')) refresh()
  })

  // That single event is not guaranteed to arrive -- the server drops events
  // for a client that falls behind, and a long render emits thousands. Miss it
  // once and this page shows an empty video after a run that worked, which
  // reads as "no clips were created". Ask the server when the stream goes
  // quiet instead of assuming.
  useJobWatch({ active: busy, lastEventAt, onSettled: refresh })

  const remove = async (videoId: string, label: string): Promise<void> => {
    if (!window.confirm(`Delete "${label}" and all its clips? This removes the files from disk too.`))
      return
    try {
      await api.deleteVideo(videoId)
      refresh()
    } catch (e) {
      window.alert(`Could not delete: ${e instanceof Error ? e.message : String(e)}`)
    }
  }

  const fmtTime = (s: number): string => {
    if (!s) return '—'
    const m = Math.floor(s / 60)
    return m > 0 ? `${m}m ${Math.round(s % 60)}s` : `${Math.round(s)}s`
  }

  const toggleExpand = async (videoId: string): Promise<void> => {
    if (expanded === videoId) {
      setExpanded(null)
      return
    }
    setExpanded(videoId)
    if (!clipsByVideo[videoId]) {
      try {
        const clips = await api.clips(videoId)
        setClipsByVideo((prev) => ({ ...prev, [videoId]: clips }))
      } catch {
        /* leave empty */
      }
    }
  }

  const shown = useMemo(() => {
    let list = [...videos]
    if (channelFilter) {
      // Creator-aware: clicking a channel shows ALL of that creator's
      // channels (e.g. their Twitch and YouTube accounts linked in the
      // Creators tab), falling back to the exact channel string for
      // videos with no creator profile.
      list = list.filter((v) =>
        channelFilter.creatorId != null
          ? v.creator_id === channelFilter.creatorId
          : (v.channel_name || 'Unknown channel') === channelFilter.label
      )
    }
    const q = search.trim().toLowerCase()
    if (q) {
      list = list.filter(
        (v) =>
          (v.title || '').toLowerCase().includes(q) ||
          (v.channel_name || '').toLowerCase().includes(q)
      )
    }
    if (sort === 'channel') {
      list.sort(
        (a, b) =>
          (a.channel_name || 'zzz').localeCompare(b.channel_name || 'zzz') ||
          b.created_at.localeCompare(a.created_at)
      )
    } else {
      list.sort((a, b) => b.created_at.localeCompare(a.created_at))
    }
    return list
  }, [videos, sort, channelFilter, search])

  // The rest of what the header observer cannot see: the first rows
  // arriving, and the first pass once the pool has reported its height.
  // Before paint, so the list is already whole rows the first time it is drawn.
  useLayoutEffect(snapListToWholeRows, [shown.length, poolH, publishUrl, expanded])
  // Stacked (the page narrower than 64rem, as with AI Chat's panel
  // open on a small screen): the two cards never squeeze below the videos
  // card's header and two rows each. The page scrolls instead.
  const stacked = poolW > 0 && poolW < 1024
  useLayoutEffect(() => {
    // Measured unclamped, then the snap puts the whole rows back.
    const scroller = videosScrollRef.current
    if (scroller) scroller.style.maxHeight = ''
    const floor = measureVideosFloor()
    snapListToWholeRows()
    if (floor !== null && floor !== videosFloor) setVideosFloor(floor)
  }, [shown.length, stacked, poolH])
  const cardFloor = videosFloor ?? STACKED_CARD_FLOOR

  return (
    <div className="h-full flex flex-col p-6 gap-4">
      {/* Pinned top: title + post bar always visible */}
      <div className="shrink-0 space-y-4">
        <div className="flex items-center justify-between">
          <h2 className="text-2xl font-bold">{t('Dashboard')}</h2>
          {settings && (
            <span
              className="bg-raised px-3 py-1.5 rounded-lg text-sm"
              title={t('The model that picks your clips. Change it in the sidebar or in Settings → AI.')}
            >
              {t('model:')}{' '}
              <span className="text-accent font-medium">{cloudModel || settings.model}</span>
            </span>
          )}
        </div>
        {/* The same list builder as the Queue page, not a second copy: one
            video or ten, each with its own options, started when you say so. */}
        <AddVideos onAdded={refresh} />
        <ProcessingBar />
      </div>

      {/* Middle: videos + activity, each scrolls on its own */}
      {/* Two tall cards side by side when the page is wide enough, stacked
          when not. Measured on the page's own width (a container query), not
          the window's: AI Chat's panel at the right edge takes its
          share of the window. Each row takes an equal share of the height and
          the cards scroll inside. */}
      <div
        ref={poolRef}
        className="@container flex-1 min-h-0 flex flex-col gap-5"
        style={stacked ? { minHeight: cardFloor * 2 + STACK_GAP * 2 + promoH } : undefined}
        data-stacked={stacked || undefined}
      >
        <div
          className="flex-1 min-h-0 grid grid-cols-1 @5xl:grid-cols-2 auto-rows-[minmax(0,1fr)] gap-5"
          style={stacked ? { minHeight: cardFloor * 2 + STACK_GAP } : undefined}
        >
        <section
          ref={videosCardRef}
          className="card flex flex-col overflow-hidden"
          aria-label={t("Processed videos")}
        >
          <div
            ref={videosHeaderRef}
            className="flex items-center justify-between mb-3 gap-3 flex-wrap shrink-0"
          >
            <h3 className="font-semibold">{t('Processed videos')}</h3>
            <div className="flex items-center gap-2 flex-wrap">
              <input
                type="search"
                className="input !w-44 !py-1 text-sm"
                placeholder={t('Search title or channel…')}
                aria-label={t("Search processed videos by title or channel")}
                value={search}
                onChange={(e) => setSearch(e.target.value)}
              />
              {channelFilter && (
                <button className="btn-ghost !px-2.5 !py-1 text-xs" onClick={() => setChannelFilter(null)}>
                  {channelFilter.label} ✕
                </button>
              )}
              <label htmlFor="sort-videos" className="label">
                {t('Sort')}
              </label>
              <select
                id="sort-videos"
                className="input !w-32 !py-1 text-sm"
                value={sort}
                onChange={(e) => setSort(e.target.value as SortMode)}
              >
                <option value="newest">{t('Newest')}</option>
                <option value="channel">{t('Channel A–Z')}</option>
              </select>
            </div>
          </div>

          <div ref={videosScrollRef} className="overflow-y-auto flex-1 min-h-0">
          {shown.length === 0 ? (
            <p className="text-muted text-sm">
              {videosKnown ? t('Nothing yet - paste a link above to make your first clips.') : t('Loading…')}
            </p>
          ) : (
            <table className="w-full text-sm">
              <thead>
                <tr className="label text-left">
                  <th className="pb-2 font-normal">{t('Channel')}</th>
                  <th className="pb-2 font-normal">{t('Title')}</th>
                  <th className="pb-2 font-normal">{t('Status')}</th>
                  <th className="pb-2 font-normal text-right">{t('Clips')}</th>
                  <th className="pb-2 font-normal text-right">{t('Time')}</th>
                  <th className="pb-2 font-normal"></th>
                </tr>
              </thead>
              <tbody>
                {shown.map((v) => (
                  <>
                    {/* Marked so the drag cap can measure a row's height
                        without picking up an expanded row's clip list. */}
                    <tr key={v.video_id} data-video-row className="border-t border-raised/50">
                      <td className="py-2 pr-2 max-w-36">
                        <button
                          className="text-accent hover:underline truncate block max-w-full text-left"
                          onClick={() =>
                            setChannelFilter({
                              creatorId: v.creator_id ?? null,
                              label: v.creator_name || v.channel_name || 'Unknown channel'
                            })
                          }
                          aria-label={`Show all videos from ${v.creator_name || v.channel_name || 'unknown channel'}`}
                          title={
                            v.creator_id != null
                              ? 'Show this creator’s videos from all their linked channels'
                              : undefined
                          }
                        >
                          {v.channel_name || '—'}
                        </button>
                      </td>
                      <td className="py-2 pr-3">
                        <button
                          className="text-left hover:text-accent truncate block max-w-64"
                          onClick={() => toggleExpand(v.video_id)}
                          aria-expanded={expanded === v.video_id}
                          aria-label={`Show generated clip titles for ${v.title || v.video_id}`}
                        >
                          {expanded === v.video_id ? '▾ ' : '▸ '}
                          {v.title || v.video_id}
                        </button>
                      </td>
                      <td className="py-2">
                        <span
                          className={
                            v.status === 'done'
                              ? 'text-success'
                              : v.status === 'failed'
                                ? 'text-error'
                                : 'text-warn'
                          }
                        >
                          {v.status}
                        </span>
                      </td>
                      <td className="py-2 text-right tabular-nums">{v.clip_count}</td>
                      <td className="py-2 text-right tabular-nums text-muted">
                        {fmtTime(v.process_seconds)}
                      </td>
                      <td className="py-2 text-right">
                        <button
                          className="text-muted hover:text-error px-1"
                          onClick={() => remove(v.video_id, v.title || v.video_id)}
                          aria-label={`Delete ${v.title || v.video_id}`}
                          title={t("Delete this video and its clips")}
                        >
                          <Trash />
                        </button>
                      </td>
                    </tr>
                    {expanded === v.video_id && (
                      <tr key={`${v.video_id}-clips`}>
                        <td colSpan={6} className="pb-3 pl-6">
                          {clipsByVideo[v.video_id] === undefined ? (
                            <p className="text-muted text-xs">{t('Loading clips…')}</p>
                          ) : clipsByVideo[v.video_id].length === 0 ? (
                            <NoClipsExplanation outcome={v.outcome} compact />
                          ) : (
                            <ul className="space-y-1 text-xs text-muted pl-1">
                              {clipsByVideo[v.video_id].map((c) => (
                                <li key={c.id}>
                                  <button
                                    className="text-left text-accent hover:underline"
                                    onClick={() => onOpenInStudio(v.video_id, c.id)}
                                    title={t("Open this clip in Clips")}
                                  >
                                    {c.title || c.hook || 'Untitled'}
                                  </button>{' '}
                                  <span className="text-muted">
                                    ({Math.round(c.end_s - c.start_s)}s · score {c.score})
                                  </span>
                                </li>
                              ))}
                            </ul>
                          )}
                        </td>
                      </tr>
                    )}
                  </>
                ))}
              </tbody>
            </table>
          )}
          </div>
        </section>

        <section
          className="card flex flex-col overflow-hidden"
          aria-label={t("Activity log")}
        >
          <h3 className="font-semibold mb-3 shrink-0">{t('Activity')}</h3>
          <div
            ref={logRef}
            onScroll={(e) => {
              const el = e.currentTarget
              logPinned.current = el.scrollHeight - el.scrollTop - el.clientHeight < 40
            }}
            className="overflow-y-auto flex-1 min-h-0 font-mono text-xs space-y-1 text-muted"
            role="log"
          >
            {log.length === 0 ? (
              <p>{t('Waiting for events…')}</p>
            ) : (
              log.map((line, i) => <p key={i}>{line}</p>)
            )}
          </div>
          {/* System stats tucked at the bottom of Activity, out of the way */}
          <div className="shrink-0 mt-3 pt-3 border-t border-raised/60">
            <SystemStats compact />
          </div>
        </section>

        </div>


        {/* Sits above the chat box rather than under it. The assistant is the
            last thing on the page because that is where every chat app puts
            its input, and reaching past it to a promo would be odd.

            Two asks of equal weight. Publishing sits first
            because it is what someone looking at a finished clip wants next,
            and because it is the one that pays for the app.

            Both cards are the same three rows — blurb, button, footnote — so
            the buttons land on the same line however the text above them
            wraps.

            Flat tint rather than the gradient this used to be: split across
            two cards, a left-to-right gradient ended one half bright and
            started the next half dark, so the seam down the middle read as
            two different colours. */}
        <div ref={promoRef} className="shrink-0 grid gap-4 @3xl:grid-cols-2 items-stretch">
          {publishUrl && (
            <div className="card bg-accent/20 border border-accent/40 !py-3 flex flex-col">
              {/* The footnote sits inside the text column rather than under
                  the whole card, so the button centres against everything
                  beside it instead of floating above the optical middle.
                  The row fills the card, which the grid stretches to match
                  its neighbour, and the button centres on that: however long
                  either card's text runs, both buttons sit on one line while
                  both headings stay at the top. */}
              <div className="flex-1 flex flex-wrap items-center justify-between gap-x-4 gap-y-3">
                <div className="min-w-0 flex-1 basis-56 self-start">
                  {/* One message in every state, and it sells. The card used
                      to go quiet once posting was set up, which wasted the
                      best spot on the page: the referral is how the app earns
                      and it is worth showing whether or not this machine has
                      an account yet. */}
                  <p className="font-bold text-lg text-ink">
                    {t('Post every clip everywhere 🚀')}
                  </p>
                  {/* Names the free ceiling instead of praising the free
                      tier. The referral pays only on a subscription, and the
                      old line sold the plan that earns nothing. The limit is
                      real: every tier reaches the same networks through their
                      API (it has no Bluesky, which an earlier version of this
                      line claimed), but free connects two accounts, so YouTube
                      plus TikTok plus Instagram already does not fit. The
                      honest sentence and the persuasive one are the same
                      sentence.
                      It names the five that streamers and YouTubers post to.
                      LinkedIn, Threads and Pinterest still work everywhere
                      publishing does; they are just not worth the card's space. */}
                  <p className="text-sm text-ink/80 mt-0.5">
                    {t(
                      'One upload reaches YouTube, TikTok, Instagram, Facebook and X. The free plan connects two accounts. Connect them all and post everywhere at once. Then add your WoopSocial API key in Settings so Clips Kitty can post for you.'
                    )}
                  </p>
                  {/* Readable, not buried: it has to be legible to be a
                      disclosure at all, and it is never shown apart from the
                      link it describes — so both are here in every state. */}
                  <p className="text-xs text-ink/70 mt-1.5">
                    {t(
                      'Affiliate link - Clips Kitty may earn a commission if you sign up through it, at no extra cost to you.'
                    )}
                  </p>
                </div>
                {/* One call to action, not two. A second button competing
                    with it split the card's job; where to put the key is
                    said in the text instead. */}
                <button
                  onClick={() => void window.studio.openExternal(publishUrl)}
                  className="btn-accent shrink-0 text-lg px-8 py-3.5 font-semibold"
                  title={publishUrl}
                >
                  {t('Start posting everywhere ↗')}
                </button>
              </div>
            </div>
          )}

          <div
            className={`card bg-accent/20 border border-accent/40 !py-3 flex flex-col${
              publishUrl ? '' : ' @3xl:col-span-2'
            }`}
          >
            {/* Same shape as the card opposite: the row fills the card and
                the button centres on it, so the two buttons stay in line. */}
            <div className="flex-1 flex flex-wrap items-center justify-between gap-x-4 gap-y-3">
              <div className="min-w-0 flex-1 basis-56 self-start">
                <p className="font-bold text-lg text-ink">
                  {t('Clips Kitty is free & open source ❤️')}
                </p>
                <p className="text-sm text-ink/80 mt-0.5">
                  {t('It runs on your PC with no fees. Donations cover development.')}
                </p>
                {/* Mirrors the footnote opposite, so both cards read alike. */}
                <p className="text-xs text-ink/70 mt-1.5">
                  {t('Any amount, one-off or monthly, through PayPal. No account needed.')}
                </p>
              </div>
              <button
                onClick={() => window.studio.openDonateWindow()}
                className="btn-accent shrink-0 text-lg px-8 py-3.5 font-semibold"
                title={DONATE_URL}
              >
                {t('Donate ❤️')}
              </button>
            </div>
          </div>
        </div>

      </div>
    </div>
  )
}