import { useState } from 'react'
import { api } from '../../lib/api'
import type { Clip, QueueJob } from '../../lib/types'
import type { JobProgress } from '../../lib/jobProgress'
import { currentFraction, etaSeconds, formatEta } from '../../lib/jobProgress'
import { describeOptions, jobLabel, ranFor, sourceOf } from '../../lib/queue'
import QueueItemSettings from './QueueItemSettings'
import { t } from '../../lib/i18n'
import { useLocalAI } from '../../lib/useAIStatus'
import OpenRouterPrompt from '../OpenRouterPrompt'
import { AlertTriangle, Ban, Check, ChevronDown, ChevronRight, Clock, Close, Play } from '../icons'

/** A job that failed in a request to the local Ollama runtime: the address it
 *  listens on or its API paths are in the message. Only then is a cloud
 *  alternative worth suggesting; a download or render failure is not this. */
const LOCAL_AI_FAILURE = /\/api\/(generate|chat)|:1143[45]\b|ollama/i

/** The local model the job needs was never downloaded (llm/manager.py
 *  missing_model). A local AI failure too, but one the Models page fixes.
 *  Its own wording, not just "isn't downloaded": a plugin's model that
 *  isn't here says that too (plugins/models.py), and neither the Models page
 *  nor a cloud key gets a plugin its model. */
const MODEL_NOT_DOWNLOADED = /isn.t downloaded\. Download it on the Models page/i

/** Vertical Live refused the source as not 9:16 (core/modes.py MISMATCH). */
const NOT_VERTICAL = /is not a vertical 9:16 source/

function StatusIcon({ status }: { status: string }): JSX.Element {
  switch (status) {
    case 'running':
      return <Play size={13} />
    case 'done':
      return <Check size={13} />
    case 'failed':
      return <AlertTriangle size={13} />
    case 'cancelled':
      return <Ban size={13} />
    default:
      return <Clock size={13} />
  }
}

const TONE: Record<string, string> = {
  running: 'text-accent',
  queued: 'text-muted',
  done: 'text-success',
  failed: 'text-error',
  cancelled: 'text-muted'
}

/** One row of the processing queue.
 *
 *  Presentational: it renders a job and calls back. It never holds queue
 *  state, so the page stays the single place that knows what the queue is. */
export default function QueueItem({
  job,
  index,
  total,
  live,
  now,
  clipMap,
  onChanged,
  onOpenInStudio
}: {
  job: QueueJob
  /** 1-based position among waiting videos; 0 when not applicable. */
  index: number
  total: number
  /** Live progress, only for the running row. */
  live?: JobProgress
  now: number
  clipMap?: Map<number, Clip>
  onChanged: () => void
  onOpenInStudio?: (videoId: string) => void
}): JSX.Element {
  const [busy, setBusy] = useState(false)
  const localAI = useLocalAI()
  const [open, setOpen] = useState(false)
  const [log, setLog] = useState<string | null>(null)
  const [error, setError] = useState<string | null>(null)

  const run = async (fn: () => Promise<unknown>): Promise<void> => {
    setBusy(true)
    setError(null)
    try {
      await fn()
      onChanged()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  const chips = describeOptions(job.settings)
  const source = sourceOf(job.url)
  const running = job.status === 'running'
  const waiting = job.status === 'queued'
  const eta = running && live ? etaSeconds(live, now) : null
  const pct = running && live ? Math.round(currentFraction(live, now) * 100) : 0
  const elapsed = running && live ? Math.max(0, Math.round((now - live.startedAt) / 1000)) : 0
  const took = ranFor(job)
  const notDownloaded = !!job.error && MODEL_NOT_DOWNLOADED.test(job.error)
  // A model never downloaded keeps the cloud suggestion beside the Models page.
  const localFailure = notDownloaded || (!!job.error && LOCAL_AI_FAILURE.test(job.error))

  return (
    <div className={`rounded-xl border px-3.5 py-3 bg-surface/80 ${running ? 'border-accent/40 bg-accent/5' : 'border-white/[0.07]'}`}>
      <div className="flex items-start gap-3">
        <span className={`shrink-0 mt-0.5 ${TONE[job.status] ?? 'text-muted'}`} aria-hidden>
          <StatusIcon status={job.status} />
        </span>
        <div className="min-w-0 flex-1">
          <div className="flex items-baseline gap-2 flex-wrap">
            {waiting && index > 0 && (
              <span className="text-xs text-muted tabular-nums shrink-0">#{index}</span>
            )}
            <p className="font-medium truncate min-w-0" title={job.url || jobLabel(job, clipMap)}>
              {jobLabel(job, clipMap)}
            </p>
            {source && <span className="text-xs text-muted shrink-0">{source}</span>}
            {job.channel && <span className="text-xs text-muted shrink-0">· {job.channel}</span>}
          </div>

          {running && live && (
            <div className="mt-1.5 space-y-1">
              <div className="flex items-baseline justify-between gap-2 text-sm flex-wrap">
                <span className="text-accent font-medium">
                  {job.type === 'render'
                    ? 'Re-rendering 9:16 layout (FFmpeg)'
                    : (live.label || t('Starting…'))}
                </span>
                <div className="flex items-center gap-2 text-xs text-muted tabular-nums">
                  <span className="font-semibold text-accent">{pct}%</span>
                  <span>· {elapsed}s elapsed</span>
                  {eta !== null && (
                    <span>· ~{formatEta(eta)} {t('left')}</span>
                  )}
                </div>
              </div>
              <div className="h-1.5 rounded-full bg-raised overflow-hidden">
                <div
                  className="h-full bg-accent transition-[width] duration-500 rounded-full"
                  style={{ width: `${Math.max(2, pct)}%` }}
                />
              </div>
            </div>
          )}

          {waiting && (
            <p className="text-xs text-muted mt-0.5">
              {job.interrupted
                ? t('Restarted after an interruption - resumes from its last finished stage')
                : job.type === 'render'
                  ? t('Waiting in batch · ~1m 23s est. render')
                  : t('Waiting')}
            </p>
          )}

          {took && !running && (
            <p className="text-sm text-muted mt-0.5">
              {job.status === 'done' ? t('Finished in') : t('Ran for')} {took}
              {job.attempts > 1 && ` · ${job.attempts} ${t('attempts')}`}
            </p>
          )}

          {job.error && (
            <p className="text-sm text-error mt-1 break-words">{job.error}</p>
          )}
          {job.error && NOT_VERTICAL.test(job.error) && (
            <button
              className="btn-ghost !py-0.5 !px-2 text-xs mt-1.5"
              disabled={busy}
              onClick={() => void run(() => api.retryJob(job.id, true))}
              title={t('Clip it again with the normal framing, which follows faces and reframes for 9:16')}
            >
              {t('Use standard processing')}
            </button>
          )}
          {notDownloaded && (
            <button
              className="btn-ghost !py-0.5 !px-2 text-xs mt-1.5"
              onClick={() => window.dispatchEvent(new Event('open-models'))}
              title={t('Download a model, or choose one you have')}
            >
              {t('Open Models')}
            </button>
          )}
          {localAI && localFailure && (
            <OpenRouterPrompt
              className="mt-1.5"
              title={t('Having trouble running AI locally?')}
              body={t('OpenRouter is the recommended cloud alternative, on your own key.')}
            />
          )}

          {chips.length > 0 && (
            <div className="flex gap-1.5 flex-wrap mt-1.5">
              {chips.map((c) => (
                <span
                  key={c}
                  className="text-[11px] px-1.5 py-0.5 rounded bg-raised text-muted"
                >
                  {c}
                </span>
              ))}
            </div>
          )}

          {log !== null && (
            <pre className="mt-2 max-h-64 overflow-auto text-[11px] leading-relaxed bg-base/60 rounded p-2 whitespace-pre-wrap break-words">
              {log || t('No log was recorded for this run.')}
            </pre>
          )}

          {open && waiting && <QueueItemSettings job={job} onSaved={onChanged} />}
          {/* The running video's settings are visible but not editable.
              Showing nothing at all read as a missing feature; the truth is
              that changing them mid-run would render some of this video's
              clips one way and the rest another. */}
          {running && (
            <p className="text-xs text-muted mt-1.5">
              {t('Settings are locked while this video processes.')}
            </p>
          )}
          {error && <p className="text-sm text-error mt-1">{error}</p>}
        </div>

        <div className="flex items-center gap-1 shrink-0">
          {waiting && (
            <>
              <button
                className="btn-ghost !px-2 !py-1"
                title={t('Run this one next')}
                aria-label={t('Move to the front of the queue')}
                disabled={busy || index <= 1}
                onClick={() => run(() => api.moveJob(job.id, { to: 'top' }))}
              >
                ⇈
              </button>
              <button
                className="btn-ghost !px-2 !py-1"
                title={t('Move up')}
                aria-label={t('Move up')}
                disabled={busy || index <= 1}
                onClick={() => run(() => api.moveJob(job.id, { delta: -1 }))}
              >
                ▲
              </button>
              <button
                className="btn-ghost !px-2 !py-1"
                title={t('Move down')}
                aria-label={t('Move down')}
                disabled={busy || index >= total}
                onClick={() => run(() => api.moveJob(job.id, { delta: 1 }))}
              >
                ▼
              </button>
              {job.type === 'process' && (
                <button
                  className="btn-ghost !px-2 !py-1 text-xs"
                  aria-expanded={open}
                  title={t('Change this video’s settings')}
                  onClick={() => setOpen(!open)}
                >
                  <span className="inline-flex items-center gap-1">
                    {t('Settings')}
                    {open ? <ChevronDown size={12} /> : <ChevronRight size={12} />}
                  </span>
                </button>
              )}
            </>
          )}

          {running && (
            <button
              className="btn-ghost !px-2 !py-1"
              disabled={busy || !job.video_id}
              title={t('Stop this video (finishes the clip it is on)')}
              onClick={() => run(() => api.cancelProcessing(job.video_id))}
            >
              {busy ? t('Cancelling…') : t('Cancel')}
            </button>
          )}

          {(job.status === 'failed' || job.status === 'cancelled') && (
            <button
              className="btn-ghost !px-2 !py-1"
              disabled={busy}
              title={t('Put this video back in the queue with the same settings')}
              onClick={() => run(() => api.retryJob(job.id))}
            >
              {t('Retry')}
            </button>
          )}

          {job.status === 'done' && job.video_id && onOpenInStudio && (
            <button
              className="btn-ghost !px-2 !py-1"
              title={t('Open the clips from this video')}
              onClick={() => onOpenInStudio(job.video_id)}
            >
              {t('Clips')}
            </button>
          )}

          {!running && job.log_path && (
            <button
              className="btn-ghost !px-2 !py-1"
              title={t('Show what happened during this run')}
              onClick={async () => {
                if (log !== null) {
                  setLog(null)
                  return
                }
                try {
                  const res = await api.jobLog(job.id)
                  setLog(res.log)
                } catch (e) {
                  setError(e instanceof Error ? e.message : String(e))
                }
              }}
            >
              {t('Log')}
            </button>
          )}

          {!running && (
            <button
              className="btn-ghost !px-2 !py-1"
              disabled={busy}
              title={t('Remove from the queue')}
              aria-label={t('Remove from the queue')}
              onClick={() => run(() => api.deleteJob(job.id))}
            >
              <Close size={13} />
            </button>
          )}
        </div>
      </div>
    </div>
  )
}
