import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../lib/api'
import type { Clip, QueueJob, QueueSnapshot, StudioEvent } from '../lib/types'
import { applyEvent, progressStore } from '../lib/jobProgress'
import { formatQueueEta, queueCounts, queueEta, remainingCount } from '../lib/queue'
import { useEvents } from '../lib/useEvents'
import AddVideos from '../components/queue/AddVideos'
import QueueItem from '../components/queue/QueueItem'
import { ListQueue, Play, Plus, Stop } from '../components/icons'
import { t } from '../lib/i18n'

/** The processing queue.
 *
 *  The point of this screen is to make a long batch survivable: queue ten
 *  videos, each with its own settings, press start, and leave. It is the only
 *  place that fetches or mutates queue state — the row components take a job
 *  and call back, so queue rules never end up spread across the UI.
 *
 *  The server is the authority. Events say "something changed, re-read it"
 *  rather than carrying deltas, and nothing here is applied optimistically: a
 *  reorder that only LOOKS applied because it raced the worker claiming the
 *  head of the queue is exactly the bug this screen exists to avoid. */
export default function Queue({
  onOpenInStudio
}: {
  onOpenInStudio?: (videoId: string) => void
}): JSX.Element {
  const [snapshot, setSnapshot] = useState<QueueSnapshot | null>(null)
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(false)
  const [adding, setAdding] = useState(false)
  const [confirming, setConfirming] = useState<string | null>(null)
  // Live progress for the running video, shared with the global bar so both
  // read the same fraction rather than each folding events their own way.
  const [live, setLive] = useState(progressStore.current)
  const [now, setNow] = useState(Date.now())
  const [clipMap, setClipMap] = useState<Map<number, Clip>>(new Map())
  const inFlight = useRef(false)

  // Fetch clip info so render jobs show their exact clip title and duration
  useEffect(() => {
    let active = true
    const loadClips = async (): Promise<void> => {
      try {
        const videos = await api.videos()
        const newMap = new Map<number, Clip>()
        await Promise.all(
          videos.map(async (v) => {
            try {
              const clips = await api.clips(v.video_id)
              for (const c of clips) {
                newMap.set(c.id, c)
              }
            } catch {
              // ignore
            }
          })
        )
        if (active) setClipMap(newMap)
      } catch {
        // ignore
      }
    }
    void loadClips()
    return () => {
      active = false
    }
  }, [snapshot])

  const refresh = useCallback(async (): Promise<void> => {
    if (inFlight.current) return
    inFlight.current = true
    try {
      setSnapshot(await api.queue())
      setError(null)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      inFlight.current = false
    }
  }, [])

  useEffect(() => {
    void refresh()
  }, [refresh])

  useEvents((e: StudioEvent) => {
    if (e.type === 'progress' || e.type === 'job') {
      progressStore.current = applyEvent(progressStore.current, e)
      setLive(progressStore.current)
    }
    if (e.type === 'queue' || e.type === 'job') void refresh()
  })

  // The ETA counts down between events, and a long stage can be quiet for
  // minutes — without a clock the estimate would look frozen.
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(id)
  }, [])

  // Belt-and-braces against a dropped WebSocket, same reasoning as the global
  // progress bar: the queue must not look stalled because a socket died.
  useEffect(() => {
    const id = setInterval(() => void refresh(), 20000)
    return () => clearInterval(id)
  }, [refresh])

  const act = async (fn: () => Promise<unknown>): Promise<void> => {
    setBusy(true)
    try {
      await fn()
      await refresh()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  const paused = snapshot?.paused ?? false
  const remaining = remainingCount(snapshot)
  const eta = queueEta(snapshot, live, now)
  const confident = snapshot?.estimate.confident ?? false
  const counts = queueCounts(snapshot)
  const renderBatch = counts.renders > 0
  const completedRenders = snapshot?.completed.filter((j) => j.type === 'render').length ?? 0

  /** Clearing removes rows permanently, and a full history can be a hundred
   *  of them, so it asks first. Two-step inline rather than window.confirm —
   *  the same idiom the Settings page already uses for deleting a video. */
  const clearButton = (
    what: 'completed' | 'failed' | 'queued',
    label: string,
    count: number
  ): JSX.Element =>
    confirming === what ? (
      <span className="flex items-center gap-1.5">
        <span className="text-xs text-muted">
          {t('Remove')} {count}?
        </span>
        <button
          className="btn-ghost !px-2 !py-1 text-xs text-error"
          disabled={busy}
          onClick={() => {
            setConfirming(null)
            void act(() => api.clearQueue(what))
          }}
        >
          {t('Remove')}
        </button>
        <button
          className="btn-ghost !px-2 !py-1 text-xs"
          onClick={() => setConfirming(null)}
        >
          {t('Cancel')}
        </button>
      </span>
    ) : (
      <button
        className="btn-ghost !px-2 !py-1 text-xs"
        disabled={busy}
        onClick={() => setConfirming(what)}
      >
        {t(label)}
      </button>
    )

  const section = (
    title: string,
    jobs: QueueJob[],
    opts?: { action?: JSX.Element; empty?: string; numbered?: boolean }
  ): JSX.Element | null => {
    if (jobs.length === 0 && !opts?.empty) return null
    return (
      <section className="space-y-2">
        <div className="flex items-center gap-3">
          <h2 className="text-sm font-semibold uppercase tracking-wide text-muted">
            {t(title)} {jobs.length > 0 && <span className="tabular-nums">({jobs.length})</span>}
          </h2>
          <div className="ml-auto">{opts?.action}</div>
        </div>
        {jobs.length === 0 ? (
          <p className="text-sm text-muted">{t(opts?.empty ?? '')}</p>
        ) : (
          <div className="space-y-2">
            {jobs.map((job, i) => (
              <QueueItem
                key={job.id}
                job={job}
                index={opts?.numbered ? i + 1 : 0}
                total={jobs.length}
                live={job.status === 'running' ? live : undefined}
                now={now}
                clipMap={clipMap}
                onChanged={refresh}
                onOpenInStudio={onOpenInStudio}
              />
            ))}
          </div>
        )}
      </section>
    )
  }

  // No max-width below: the generate bar's row of per-video options needs
  // about 1300px, and capping this page at max-w-4xl (896px) is what pushed
  // "Watermark (branding)" onto a second line here but not on the Dashboard,
  // which has never been capped.
  return (
    <div className="p-6 space-y-5 w-full">
      <div className="flex items-center gap-3 flex-wrap">
        <div className="flex items-center gap-2">
          <ListQueue size={18} className="text-accent" />
          <h1 className="text-xl font-bold">{t('Processing queue')}</h1>
        </div>
        <p className="text-sm text-muted">
          {t('Queue up a batch, then leave Clips Kitty running - it works through them on its own.')}
        </p>
      </div>

      {/* Status bar only once there is work. With an empty queue it would say
          nothing useful and push the thing the user came here to do down the
          page. */}
      {remaining > 0 && (
        <div className="card border-white/[0.08] flex items-center gap-4 flex-wrap">
          <div className="min-w-0">
            <div className="flex items-center gap-2 flex-wrap">
              <p className="text-lg font-semibold tabular-nums">
                {counts.summary}
              </p>
              {renderBatch && completedRenders > 0 && (
                <span className="text-xs px-2 py-0.5 rounded-full bg-accent/15 text-accent font-medium tabular-nums">
                  {completedRenders} clips completed
                </span>
              )}
            </div>
            {eta !== null && (
              <p className="text-sm text-muted tabular-nums">
                {confident ? t('About') : t('Roughly')} {formatQueueEta(eta)} {t('to go')}
                {renderBatch && ' · ~1m 23s per clip'}
                {!confident && !renderBatch && ` · ${t('the estimate sharpens after a few videos')}`}
              </p>
            )}
            {paused && (
              <p className="text-sm text-warn mt-0.5">
                {snapshot && snapshot.processing.length > 0
                  ? t('Stopping - the current video finishes, then the queue stops.')
                  : t('Stopped - nothing runs until you press Start queue.')}
              </p>
            )}
          </div>

          <div className="ml-auto flex items-center gap-2 flex-wrap">
            <button
              className="btn-ghost inline-flex items-center gap-1.5"
              onClick={() => setAdding(!adding)}
              aria-expanded={adding}
            >
              {!adding && <Plus size={13} />}
              {adding ? t('Close') : t('Add videos')}
            </button>
            {paused ? (
              <button
                className="btn-accent inline-flex items-center gap-1.5"
                disabled={busy}
                onClick={() => act(api.resumeQueue)}
                title={t('Start working through the queue, one video at a time.')}
              >
                <Play size={13} />
                {t('Start queue')}
              </button>
            ) : (
              <button
                className="btn-ghost inline-flex items-center gap-1.5"
                disabled={busy}
                onClick={() => act(api.pauseQueue)}
                title={t('Finish the current video, then stop. The queue is kept.')}
              >
                <Stop size={13} />
                {t('Stop queue')}
              </button>
            )}
          </div>
        </div>
      )}

      {/* Nothing queued: building the list IS the page. */}
      {(remaining === 0 || adding) && <AddVideos onAdded={refresh} />}
      {error && <div className="card border-error/40 text-error text-sm">{error}</div>}

      {snapshot && (
        <>
          {section('Processing', snapshot.processing)}
          {section('Up next', snapshot.queued, {
            numbered: true,
            action:
              snapshot.queued.length > 0
                ? clearButton('queued', 'Clear waiting', snapshot.queued.length)
                : undefined
          })}
          {section('Failed', snapshot.failed, {
            action: clearButton('failed', 'Clear failed', snapshot.failed.length)
          })}
          {section('Completed', snapshot.completed, {
            action: clearButton('completed', 'Clear completed', snapshot.completed.length)
          })}
        </>
      )}

      {!snapshot && !error && <p className="text-sm text-muted">{t('Loading…')}</p>}
    </div>
  )
}
