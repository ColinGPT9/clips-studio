import { useEffect, useRef, useState } from 'react'
import { api, errorText, type SchedulePost } from '../lib/api'
import { t } from '../lib/i18n'
import { platformLabel } from '../lib/uploadpost'

/** What is due, and what actually happened, on WoopSocial and Upload-Post.
 *
 *  This exists because of a real run: 37 clips went out at once, five posted
 *  and thirty-two failed, and the app could say nothing about any of it.
 *
 *  The schedule is kept in step with the services: opening it reads what
 *  they really have (a post deleted there leaves this list, a time moved
 *  there shows here), and it reads again every minute while it is open.
 *  That read never changes anything on the services. Refresh does the same
 *  at once.
 */
const STATE_STYLE: Record<string, string> = {
  published: 'text-success',
  failed: 'text-error',
  skipped: 'text-muted',
  processing: 'text-warn',
  queued: 'text-warn',
  sending: 'text-warn',
  waiting_space: 'text-warn'
}

const STATE_WORD: Record<string, string> = {
  published: 'posted',
  failed: 'failed',
  skipped: 'skipped',
  processing: 'sending',
  queued: 'waiting',
  sending: 'sending',
  waiting_space: 'waiting for room'
}

const PROVIDER_LABEL: Record<string, string> = {
  woopsocial: 'WoopSocial',
  upload_post: 'Upload-Post'
}

/** How often the open window reads the services again. */
const SYNC_EVERY_MS = 60_000

/** Posted on one channel and failed on another: the label says which. */
const split = (p: SchedulePost): boolean => p.account_label.startsWith('Posted on ')

export default function ScheduleView({ onClose }: { onClose: () => void }): JSX.Element {
  const [posts, setPosts] = useState<SchedulePost[]>([])
  const [loading, setLoading] = useState(true)
  const [busy, setBusy] = useState(false)
  const [note, setNote] = useState('')
  // Every row being sent again. A second one of the same clip waits for the
  // first in the app, so each press counts and each says "Sending…".
  const [retrying, setRetrying] = useState<string[]>([])
  // Rows whose post doesn't say which channel it is for (or whose channel
  // is gone): the channels to pick from, and the one picked.
  const [choosing, setChoosing] = useState<Record<string, { options: { id: string; name: string }[]; picked: string }>>({})
  const syncing = useRef(false)

  const load = async (): Promise<SchedulePost[]> => {
    try {
      const got = await api.publishSchedule()
      setPosts(got.posts)
      return got.posts
    } catch {
      /* no provider on, or no key: an empty schedule is the honest answer */
      return []
    } finally {
      setLoading(false)
    }
  }

  /** Read the services and reload. `quiet` for the timer: no note unless
   *  something changed. */
  const sync = async (quiet: boolean): Promise<void> => {
    if (syncing.current) return
    syncing.current = true
    if (!quiet) {
      setBusy(true)
      setNote('')
    }
    try {
      const got = await api.publishSync('', !quiet)
      const parts: string[] = []
      if (got.removed) parts.push(`${got.removed} ${t('removed on the service')}`)
      if (got.time_changed) parts.push(`${got.time_changed} ${t('moved to a new time')}`)
      if (got.published) parts.push(`${got.published} ${t('posted')}`)
      if (got.failed) parts.push(`${got.failed} ${t('failed')}`)
      if (got.notes?.length) parts.push(got.notes.map((n) => t(n)).join(' '))
      const now = await load()
      // A post waiting for room has nothing to check on the service yet.
      const any = got.checked > 0 || now.some((p) => p.state === 'waiting_space')
      if (parts.length) setNote(parts.join(', ') + '.')
      else if (!quiet) setNote(any ? t('Up to date.') : t('Nothing is waiting.'))
    } catch (e) {
      if (!quiet) setNote(errorText(e))
    } finally {
      syncing.current = false
      if (!quiet) setBusy(false)
    }
  }

  useEffect(() => {
    void load().then(() => sync(true))
    const timer = window.setInterval(() => void sync(true), SYNC_EVERY_MS)
    return () => window.clearInterval(timer)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])

  const tryAgain = async (p: SchedulePost, picked = ''): Promise<void> => {
    const key = `${p.clip_id}-${p.platform}`
    setRetrying((now) => [...now, key])
    setNote('')
    try {
      const got = await api.publishRetry(p.clip_id, [p.platform], picked ? { [p.platform]: picked } : undefined)
      const first = got.results?.[0]
      if (first && !first.sent && first.reason && first.reason !== 'already settled') {
        setNote(t(first.reason))
      }
      setChoosing((now) => {
        const next = { ...now }
        if (first && !first.sent && first.choose?.length) {
          next[key] = { options: first.choose, picked: now[key]?.picked ?? '' }
        } else {
          delete next[key]
        }
        return next
      })
      await load()
    } catch (e) {
      setNote(errorText(e))
    } finally {
      setRetrying((now) => now.filter((k) => k !== key))
    }
  }

  const done = posts.filter((p) => p.state === 'published').length
  const failed = posts.filter((p) => p.state === 'failed').length
  const waiting = posts.filter((p) =>
    ['queued', 'processing', 'sending', 'waiting_space'].includes(p.state)
  ).length

  /** The line under a post that isn't out: where it split (two channels, one
   *  posted and one failed), why it failed, and when it is tried again. */
  const reasonLine = (p: SchedulePost): string => {
    if (p.state !== 'failed' && p.state !== 'waiting_space') return ''
    const parts: string[] = []
    if (split(p)) parts.push(`${p.account_label}.`)
    if (p.error) parts.push(t(p.error))
    if (p.retry_at) {
      parts.push(`${t('Trying again at')} ${new Date(p.retry_at).toLocaleString()}.`)
    }
    return parts.join(' ')
  }

  return (
    <div
      className="fixed inset-0 z-50 bg-base/80 backdrop-blur-sm grid place-items-center p-6"
      role="dialog"
      aria-modal="true"
      aria-label={t('Posting schedule')}
      onClick={onClose}
    >
      <div
        className="card w-full max-w-3xl space-y-3 max-h-[85vh] overflow-hidden flex flex-col"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-start justify-between gap-4">
          <div>
            <h3 className="font-semibold text-lg">{t('Posting schedule')}</h3>
            <p className="text-xs text-muted mt-1">
              {posts.length
                ? `${done} ${t('posted')}, ${waiting} ${t('waiting')}, ${failed} ${t('failed')}.`
                : t('Nothing scheduled yet.')}
            </p>
          </div>
          <button
            className="btn-ghost !py-1 !px-3 text-sm shrink-0"
            title={t('Checks WoopSocial and Upload-Post now. Nothing is changed there.')}
            onClick={() => void sync(false)}
          >
            {busy ? t('Checking…') : t('Refresh')}
          </button>
        </div>

        {note && <p className="text-xs text-muted">{note}</p>}

        <div className="flex-1 overflow-y-auto border border-raised rounded-lg divide-y divide-raised">
          {loading && <p className="p-3 text-sm text-muted">{t('Loading…')}</p>}
          {!loading && posts.length === 0 && (
            <p className="p-3 text-sm text-muted">
              {t('Publish some clips with a daily budget and they will appear here.')}
            </p>
          )}
          {posts.map((p) => {
            const key = `${p.clip_id}-${p.platform}`
            const canRetry = p.state === 'failed' || p.state === 'waiting_space'
            const reason = reasonLine(p)
            const tip = p.freed
              ? t('Its copy on WoopSocial was freed. The clip is still in Clips Kitty.')
              : reason
            const when = p.scheduled_for || p.sent_at
            return (
              <div key={`${key}-${p.provider}-${p.request_id}`} className="px-3 py-2 text-sm">
                <div className="flex items-center gap-3">
                  <span className="tabular-nums text-xs text-muted w-32 shrink-0">
                    {when ? new Date(when).toLocaleString() : '-'}
                  </span>
                  <span className="flex-1 min-w-0 truncate" title={p.title}>
                    {p.title}
                  </span>
                  <span
                    className="text-xs text-muted shrink-0"
                    title={PROVIDER_LABEL[p.provider] || p.provider}
                  >
                    {platformLabel(p.platform)}
                    {p.account_label && !split(p) ? ` · ${p.account_label}` : ''}
                  </span>
                  <span
                    className={`text-xs shrink-0 w-28 ${STATE_STYLE[p.state] || 'text-muted'}`}
                    title={tip || undefined}
                  >
                    {t(STATE_WORD[p.state] || p.state)}
                  </span>
                  {p.post_url && (
                    <button
                      className="text-xs text-accent shrink-0"
                      onClick={() => void window.studio.openExternal(p.post_url)}
                    >
                      {t('Open')}
                    </button>
                  )}
                  {canRetry && (
                    <button
                      className="text-xs text-accent shrink-0"
                      disabled={retrying.includes(key)}
                      title={t(
                        'Sends this post again. The service is checked first, so a post that went out is not sent twice.'
                      )}
                      onClick={() => void tryAgain(p)}
                    >
                      {retrying.includes(key) ? t('Sending…') : t('Try again')}
                    </button>
                  )}
                  {!p.post_url && !canRetry && <span className="w-10 shrink-0" />}
                </div>
                {reason && <p className="text-xs text-muted mt-1 pl-[8.75rem]">{reason}</p>}
                {canRetry && choosing[key] && (
                  <div className="flex items-center gap-2 mt-1 pl-[8.75rem]">
                    <select
                      className="input !py-0.5 text-xs flex-1"
                      aria-label={`${t('Post to')} (${platformLabel(p.platform)})`}
                      value={choosing[key].picked}
                      disabled={retrying.includes(key)}
                      onChange={(e) => {
                        const picked = e.target.value
                        setChoosing((now) => ({ ...now, [key]: { ...now[key], picked } }))
                      }}
                    >
                      <option value="" disabled>
                        {t('Pick a channel')}
                      </option>
                      {choosing[key].options.map((o) => (
                        <option key={o.id} value={o.id}>
                          @{o.name.replace(/^@/, '')}
                        </option>
                      ))}
                    </select>
                    <button
                      className="text-xs text-accent shrink-0"
                      disabled={!choosing[key].picked || retrying.includes(key)}
                      title={choosing[key].picked ? '' : t('Pick a channel first.')}
                      onClick={() => void tryAgain(p, choosing[key].picked)}
                    >
                      {t('Send to this channel')}
                    </button>
                  </div>
                )}
              </div>
            )
          })}
        </div>

        <button className="btn-accent w-full !py-2" onClick={onClose}>
          {t('Done')}
        </button>
      </div>
    </div>
  )
}
