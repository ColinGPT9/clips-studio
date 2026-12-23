import { useEffect, useRef, useState, type RefObject } from 'react'
import { api, errorText } from '../lib/api'
import { t } from '../lib/i18n'
import { useDialogFocus } from '../lib/useDialogFocus'
import DiscordDestinationSelect from './DiscordDestinationSelect'
import FeatureBoundary from './FeatureBoundary'
import PublishedDiscordLinks from './PublishedDiscordLinks'
import YouTubePanel from './YouTubePanel'
import type { Clip } from '../lib/types'
import type { YouTubeStatus } from '../lib/youtube'
import { pickedAccount, type WoopAccount } from '../lib/woopTargets'
import {
  PROVIDER_LABEL,
  localZone,
  platformLabel,
  platformsFor,
  type Provider
} from '../lib/uploadpost'

/** Publish a whole batch of clips to several platforms.
 *
 *  A modal with an explicit confirm, deliberately, and deliberately NOT a
 *  twin of the Export button next to it. Export writes files to a folder and
 *  can be undone by deleting them; this posts publicly to every account the
 *  creator owns and cannot be taken back. Two actions with consequences that
 *  far apart should not be one misclick from each other, so this one states
 *  what it is about to do and waits to be told yes.
 *
 *  Spacing defaults to on, and to DAYS: a video's clips are a posting
 *  calendar, not an afternoon. Twelve landing on TikTok in the same second
 *  reads as spam and spends the per-account daily cap in one go. The
 *  provider's own scheduler does the spreading, so a run stretching over
 *  weeks keeps going with Clips Kitty closed.
 *
 *  With one clip (from the Clips page or the Editor page's Publish) it also
 *  holds what Quick edit had (step KC): "YouTube (direct upload)" while that
 *  is switched on in Settings, and the clip's "Published links".
 */
export default function PublishAllDialog({
  clips,
  provider,
  onClose,
  returnFocus,
  providerReady = true,
  youtube = false
}: {
  clips: Clip[]
  provider: Provider
  onClose: () => void
  /** WoopSocial or Upload-Post is set up. One clip can be published with
   *  only YouTube's direct upload, and then the window shows just that. */
  providerReady?: boolean
  /** Direct upload to YouTube is switched on (one clip only). */
  youtube?: boolean
  /** Where the keyboard goes when the window closes (the Editor page's
   *  Publish); without it, what had the focus when it opened. */
  returnFocus?: RefObject<HTMLElement>
}): JSX.Element {
  const [platforms, setPlatforms] = useState<string[]>([])
  const [discordDestination, setDiscordDestination] = useState<number | null>(null)
  const [connected, setConnected] = useState<string[]>([])
  // "Post to": which connected account each platform goes to (WoopSocial),
  // or which profile (Upload-Post). Shown only when there is a choice.
  const [accountList, setAccountList] = useState<WoopAccount[]>([])
  const [accountChoice, setAccountChoice] = useState<Record<string, string>>({})
  const [profiles, setProfiles] = useState<string[]>([])
  const [profile, setProfile] = useState('')
  // Nothing is sent before the accounts and the kept choice are read: without
  // them a chosen channel would quietly become every channel.
  const [targets, setTargets] = useState<'loading' | 'ok' | 'failed'>('loading')
  // A DAILY budget, because that is the shape posting limits take: WoopSocial
  // allows five YouTube posts a day, and sending 37 at once failed 32 of them.
  // One flat interval could not say "five a day, an hour apart" at all.
  const [perDay, setPerDay] = useState(5)
  const [gapHours, setGapHours] = useState(1)
  const [spread, setSpread] = useState(true)
  // Clips left out entirely, and clip -> platforms it should skip. Everything
  // starts included, so the common case costs nothing and only the exceptions
  // are work.
  const [dropped, setDropped] = useState<Set<number>>(new Set())
  const [excluded, setExcluded] = useState<Record<number, string[]>>({})
  // When these clips would go out and how many posts are already scheduled,
  // asked of the app: the same plan the batch uses, so the window never
  // promises a date that cannot happen.
  const [slots, setSlots] = useState<{ times: string[]; queued: number } | null>(null)
  const [synced, setSynced] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [done, setDone] = useState<{
    started: number
    skipped: { clip_id: number; reason: string }[]
    waiting: { clip_id: number; reason: string }[]
  } | null>(null)
  // The keyboard starts in the window and stays in it; Escape is Cancel
  // (never while it publishes, as Cancel is off then); closed, it goes back
  // to the button that opened it (F1 U-1, lib/useDialogFocus.ts).
  const box = useRef<HTMLDivElement>(null)
  useDialogFocus(box, () => {
    if (!busy) onClose()
  }, returnFocus)

  const backend =
    provider === 'woopsocial'
      ? { connections: api.woopSocialConnections, batch: api.woopSocialBatch }
      : { connections: api.uploadPostConnections, batch: api.uploadPostBatch }
  const usable = platformsFor(provider)
  const planProvider = provider === 'woopsocial' ? 'woopsocial' : 'upload_post'

  // YouTube's direct upload needs its account and settings (one clip only).
  const single = clips.length === 1
  const fileSeconds = useFileSeconds(single ? clips[0] : null)
  const [ytStatus, setYtStatus] = useState<YouTubeStatus | null>(null)
  useEffect(() => {
    if (!single || !youtube) return
    let alive = true
    api
      .youtubeStatus()
      .then((got) => alive && setYtStatus(got))
      .catch(() => {
        /* switched off or not reachable: the section stays away */
      })
    return () => {
      alive = false
    }
  }, [])

  useEffect(() => {
    if (!providerReady) return
    // Brought in step with the service first (read only there), so a post
    // deleted on their site no longer holds a place in the plan.
    void api
      .publishSync(planProvider)
      .catch(() => undefined)
      .then(() => setSynced(true))
  }, [])

  const readTargets = (): void => {
    setTargets('loading')
    const connections = backend.connections().then((got) => {
      setConnected(got.connected)
      setPlatforms(got.connected.filter((p) => usable.some((x) => x.id === p)))
      if ('accounts' in got && Array.isArray(got.accounts)) setAccountList(got.accounts)
    })
    if (provider === 'woopsocial') {
      Promise.all([connections, api.woopSocialStatus()])
        .then(([, status]) => {
          setAccountChoice(status.accounts || {})
          setTargets('ok')
        })
        .catch(() => setTargets('failed'))
    } else {
      connections.catch(() => {
        /* not connected yet; the picker still works */
      })
      Promise.all([api.uploadPostProfiles(), api.uploadPostStatus()])
        .then(([list, status]) => {
          const names = list.profiles.map((x) => x.username).filter(Boolean)
          setProfiles(names)
          // This window's last choice, kept apart from Settings' profile (the
          // one AI Chat and every other default send use).
          const last = lastUploadPostProfile()
          setProfile(last || status.profile || '')
          setTargets('ok')
        })
        .catch(() => setTargets('failed'))
    }
  }
  useEffect(() => {
    if (providerReady) readTargets()
  }, [])

  /** The account chosen for a platform: its id, 'all', or 'gone' for one that
   *  isn't connected any more, which has to be picked again. */
  const pickedFor = (platform: string): string =>
    pickedAccount(platform, accountList, accountChoice[platform])
  /** Connected accounts of one platform, when there is something to choose. */
  const choicesFor = (platform: string): WoopAccount[] =>
    accountList.filter((a) => a.platform === platform)
  const hasChoice = (platform: string): boolean =>
    choicesFor(platform).length > 1 || pickedFor(platform) !== 'all'
  const profileGone = profiles.length > 0 && !!profile && !profiles.includes(profile)
  /** A platform as "About to" names it: with its channels when there is a
   *  choice, so "every YouTube channel" is never a surprise. */
  const whereTo = (platform: string): string => {
    const label = platformLabel(platform)
    if (provider !== 'woopsocial' || !hasChoice(platform)) return label
    const picked = pickedFor(platform)
    const names = choicesFor(platform)
      .filter((a) => picked === 'all' || a.id === picked)
      .map((a) => (a.username ? `@${a.username.replace(/^@/, '')}` : a.id))
    return names.length ? `${label} (${names.join(', ')})` : label
  }
  /** A chosen channel can't be used: nothing is posted until it is picked. */
  const mustPick =
    targets === 'ok' &&
    (provider === 'woopsocial' ? platforms.some((p) => pickedFor(p) === 'gone') : profileGone)

  const toggle = (id: string): void =>
    setPlatforms((c) => (c.includes(id) ? c.filter((p) => p !== id) : [...c, id]))

  const chosen = clips.filter((c) => !dropped.has(c.id))
  /** Platforms this clip will actually go to. */
  const going = (id: number): string[] =>
    platforms.filter((p) => !(excluded[id] || []).includes(p))
  const posts = chosen.reduce((n, c) => n + going(c.id).length, 0)
  // Only clips with somewhere left to go: one excluded from everything is not
  // a post, and must not take a slot out of the day's budget either.
  const sending = chosen.filter((c) => going(c.id).length > 0)

  // The plan, as the batch will send it (GET /publish/slots): the days already
  // full and the posts already scheduled are stepped around.
  useEffect(() => {
    if (!providerReady || !synced || !spread || !sending.length) {
      setSlots(null)
      return
    }
    let live = true
    const timer = window.setTimeout(() => {
      api
        .publishSlots(planProvider, sending.length, perDay, gapHours)
        .then((got) => live && setSlots(got))
        .catch(() => live && setSlots(null)) // Publish says why
    }, 200)
    return () => {
      live = false
      window.clearTimeout(timer)
    }
  }, [synced, spread, sending.length, perDay, gapHours])
  const times = (slots?.times ?? []).map((x) => new Date(x))
  const queued = slots?.queued ?? 0
  const startAt = times[0] ?? null
  const finishAt = times.length > 1 ? times[times.length - 1] : null
  const days = new Set(times.map((x) => x.toDateString())).size

  const titleOf = (id: number): string => {
    const clip = clips.find((c) => c.id === id)
    return clip?.title || clip?.hook || `${t('Clip')} ${id}`
  }

  const toggleClip = (id: number): void =>
    setDropped((c) => {
      const next = new Set(c)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })

  const togglePlatformFor = (id: number, platform: string): void =>
    setExcluded((c) => {
      const off = new Set(c[id] || [])
      if (off.has(platform)) off.delete(platform)
      else off.add(platform)
      return { ...c, [id]: [...off] }
    })

  const run = async (): Promise<void> => {
    if (busy || !platforms.length || !sending.length || targets !== 'ok' || mustPick) return
    setBusy(true)
    setError('')
    try {
      // Only the exceptions travel, and only for clips being sent.
      const exclude: Record<string, string[]> = {}
      for (const c of sending) {
        const off = excluded[c.id] || []
        if (off.length) exclude[String(c.id)] = off
      }
      const daily = { per_day: spread ? perDay : 0, gap_hours: gapHours, exclude }
      // The exact accounts each platform goes to: the one picked, or every
      // one shown here ("All", or the only one). Never "all" left open, so a
      // channel connected after this window was read gets nothing.
      const accounts: Record<string, string | string[]> = {}
      for (const p of platforms) {
        const mine = choicesFor(p).map((a) => a.id)
        const picked = pickedFor(p)
        if (picked !== 'all') accounts[p] = picked
        else if (mine.length) accounts[p] = mine.length === 1 ? mine[0] : mine
      }
      const target =
        provider === 'woopsocial'
          ? Object.keys(accounts).length
            ? { accounts }
            : {}
          : profiles.length > 0 && profile
            ? { profile }
            : {}
      if (provider !== 'woopsocial' && profiles.length > 1 && profile) rememberUploadPostProfile(profile)
      const got = await backend.batch({
        discord_destination_id: discordDestination,
        clip_ids: sending.map((c) => c.id),
        platforms,
        ...daily,
        ...target,
        timezone: spread ? localZone() : ''
      })
      setDone({
        started: got.started.length,
        skipped: got.skipped,
        waiting: (got as { waiting?: { clip_id: number; reason: string }[] }).waiting ?? []
      })
    } catch (e) {
      setError(t(errorText(e)))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div
      className="fixed inset-0 z-50 bg-base/80 backdrop-blur-sm grid place-items-center p-6"
      role="dialog"
      aria-modal="true"
      aria-label={clips.length === 1 ? t('Publish this clip') : t('Publish all clips')}
      onClick={() => {
        // Not while it publishes, as Escape and Cancel (F1 review).
        if (!busy) onClose()
      }}
    >
      <div
        ref={box}
        tabIndex={-1}
        className={`card w-full ${single && youtube ? 'max-w-2xl' : 'max-w-lg'} space-y-4 max-h-[85vh] overflow-y-auto outline-none`}
        onClick={(e) => e.stopPropagation()}
      >
        <div>
          <h3 className="font-semibold text-lg">
            {single ? t('Publish this clip') : `${t('Publish')} ${clips.length} ${t('clips')}`}
          </h3>
          {providerReady && (
            <p className="text-xs text-muted mt-1">
              {t('Each clip is uploaded once and sent to every platform you pick, through your')}{' '}
              {PROVIDER_LABEL[provider]} {t('account.')}
            </p>
          )}
        </div>

        {!providerReady ? (
          <div className="space-y-2">
            <p className="text-xs text-muted">
              {single
                ? t('To send this clip to several platforms at once, set up WoopSocial or Upload-Post in Settings.')
                : t('To send these clips to your social accounts, set up WoopSocial or Upload-Post in Settings.')}
            </p>
            {!youtube && (
              <button className="btn-ghost w-full !py-2" onClick={onClose}>
                {t('Close')}
              </button>
            )}
          </div>
        ) : done ? (
          <div className="space-y-2 text-sm">
            {done.started > 0 ? (
              <p className="text-success">
                ✓ {done.started} {done.started === 1 ? t('clip') : t('clips')} {t('sent to')}{' '}
                {platforms.length} {platforms.length === 1 ? t('platform') : t('platforms')}.
              </p>
            ) : (
              !done.waiting.length && <p className="text-warn">{t('Nothing was sent.')}</p>
            )}
            {done.waiting.length > 0 && (
              <div className="text-xs text-ink space-y-0.5">
                <p>{t('Not sent yet. Find these in Schedule')}:</p>
                {done.waiting.map((s) => (
                  <p key={s.clip_id}>
                    {titleOf(s.clip_id)}: {t(s.reason)}
                  </p>
                ))}
              </div>
            )}
            {done.skipped.length > 0 && (
              <div className="text-xs text-warn space-y-0.5">
                <p>{t('Skipped')}:</p>
                {done.skipped.map((s) => (
                  <p key={s.clip_id}>
                    {titleOf(s.clip_id)}: {t(s.reason)}
                  </p>
                ))}
              </div>
            )}
            <p className="text-xs text-muted">
              {t('Schedule on the Clips page shows how each post is going.')}
            </p>
            <button className="btn-accent w-full !py-2" onClick={onClose}>
              {t('Done')}
            </button>
          </div>
        ) : (
          <>
            <div>
              <p className="label mb-1.5">{t('Publish to')}</p>
              <div className="flex flex-wrap gap-2">
                {usable.map((p) => {
                  const on = platforms.includes(p.id)
                  const linked = !connected.length || connected.includes(p.id)
                  return (
                    <button
                      key={p.id}
                      onClick={() => toggle(p.id)}
                      aria-pressed={on}
                      className={`px-3 py-1.5 rounded-lg text-xs border transition-colors ${
                        on ? 'border-accent bg-accent/15 text-ink' : 'border-raised text-muted'
                      } ${!linked ? 'opacity-50' : ''}`}
                      title={
                        !linked
                          ? `${t('Not connected to')} ${PROVIDER_LABEL[provider]} ${t('yet - it will be skipped')}`
                          : ''
                      }
                    >
                      {on ? '✓ ' : !linked ? '○ ' : ''}
                      {p.label}
                    </button>
                  )
                })}
              </div>
            </div>

            {provider === 'woopsocial' &&
              platforms.filter(hasChoice).map((p) => (
                <label key={`to-${p}`} className="flex items-center gap-2 text-sm">
                  <span
                    className="label !mb-0 w-28 shrink-0"
                    title={t('Which of your connected accounts this platform posts to.')}
                  >
                    {t('Post to')} ({platformLabel(p)})
                  </span>
                  <select
                    className="input !py-1 text-sm flex-1"
                    value={pickedFor(p)}
                    disabled={busy}
                    onChange={(e) => setAccountChoice((c) => ({ ...c, [p]: e.target.value }))}
                  >
                    {pickedFor(p) === 'gone' && (
                      <option value="gone" disabled>
                        {t('Pick an account')}
                      </option>
                    )}
                    <option value="all">
                      {t('All')} {platformLabel(p)} {t('accounts')}
                    </option>
                    {choicesFor(p).map((a) => (
                      <option key={a.id} value={a.id}>
                        {a.username ? `@${a.username.replace(/^@/, '')}` : a.id}
                      </option>
                    ))}
                  </select>
                </label>
              ))}
            {provider !== 'woopsocial' && (profiles.length > 1 || profileGone) && (
              <label className="flex items-center gap-2 text-sm">
                <span
                  className="label !mb-0 w-28 shrink-0"
                  title={t('Which of your Upload-Post profiles these clips go out from.')}
                >
                  {t('Post to')}
                </span>
                <select
                  className="input !py-1 text-sm flex-1"
                  value={profile}
                  disabled={busy}
                  onChange={(e) => setProfile(e.target.value)}
                >
                  {profileGone && (
                    <option value={profile} disabled>
                      {t('Pick a profile')}
                    </option>
                  )}
                  {profiles.map((name) => (
                    <option key={name} value={name}>
                      {name}
                    </option>
                  ))}
                </select>
              </label>
            )}

            {mustPick && (
              <p className="text-xs text-warn">
                {provider === 'woopsocial'
                  ? t("The account you chose before isn't connected any more. Pick one in Post to.")
                  : t("The profile you chose before isn't there any more. Pick one in Post to.")}
              </p>
            )}
            {targets === 'failed' && (
              <p className="text-xs text-warn">
                {t('Your connected accounts could not be read, so nothing can be posted yet.')}{' '}
                <button className="underline" onClick={readTargets}>
                  {t('Try again')}
                </button>
              </p>
            )}

            <DiscordDestinationSelect value={discordDestination} onChange={setDiscordDestination} disabled={busy} />

            <div className="space-y-2">
              <label className="flex items-center gap-2 text-sm">
                <input
                  type="checkbox"
                  checked={spread}
                  onChange={(e) => setSpread(e.target.checked)}
                />
                {t('Space them out')}
              </label>
              {spread ? (
                <div className="flex items-center gap-2 text-sm flex-wrap">
                  <input
                    type="number"
                    min={1}
                    step={1}
                    className="input !py-1 text-sm !w-16"
                    value={perDay}
                    onChange={(e) => setPerDay(Math.max(1, Number(e.target.value) || 1))}
                    aria-label={t('Posts per day')}
                  />
                  <span className="text-muted text-xs">{t('a day,')}</span>
                  <input
                    type="number"
                    min={0.5}
                    step={0.5}
                    className="input !py-1 text-sm !w-16"
                    value={gapHours}
                    onChange={(e) => setGapHours(Math.max(0.5, Number(e.target.value) || 1))}
                    aria-label={t('Hours between posts')}
                  />
                  <span className="text-muted text-xs">{t('hours apart')}</span>
                </div>
              ) : (
                /* Said plainly, because it is the choice that gets accounts
                   limited rather than a matter of taste. */
                <p className="text-xs text-warn">
                  {t(
                    'All of them go at once. Platforms treat a burst of posts as spam, and each account has a daily limit.'
                  )}
                </p>
              )}
            </div>

            {/* Which clip goes where. Pointless for a single clip, and the
                exceptions are the only interesting part, so everything starts
                on and a click is what takes something away. */}
            {!single && platforms.length > 0 && (
              <div>
                <div className="flex items-center justify-between mb-1.5">
                  <p className="label">{t('Clips')}</p>
                  <button
                    className="text-xs text-muted hover:text-accent"
                    onClick={() =>
                      setDropped((c) => (c.size ? new Set() : new Set(clips.map((x) => x.id))))
                    }
                  >
                    {dropped.size ? t('Select all') : t('Select none')}
                  </button>
                </div>
                <div className="max-h-48 overflow-y-auto border border-raised rounded-lg divide-y divide-raised">
                  {clips.map((c) => {
                    const on = !dropped.has(c.id)
                    return (
                      <div key={c.id} className="flex items-center gap-2 px-2 py-1.5">
                        <input
                          type="checkbox"
                          checked={on}
                          onChange={() => toggleClip(c.id)}
                          aria-label={`Include clip ${c.id}`}
                        />
                        <span
                          className={`text-xs flex-1 min-w-0 truncate ${on ? '' : 'text-muted line-through'}`}
                          title={c.title || c.hook || `Clip ${c.id}`}
                        >
                          {c.title || c.hook || `${t('Clip')} ${c.id}`}
                        </span>
                        <span className="flex gap-1 shrink-0">
                          {platforms.map((p) => {
                            const lit = on && going(c.id).includes(p)
                            return (
                              <button
                                key={p}
                                disabled={!on}
                                onClick={() => togglePlatformFor(c.id, p)}
                                aria-pressed={lit}
                                title={`${platformLabel(p)}${lit ? '' : ` - ${t('skipped')}`}`}
                                className={`px-1.5 py-0.5 rounded text-[10px] border ${
                                  lit
                                    ? 'border-accent bg-accent/15 text-ink'
                                    : 'border-raised text-muted line-through'
                                } ${on ? '' : 'opacity-40'}`}
                              >
                                {platformLabel(p)}
                              </button>
                            )
                          })}
                        </span>
                      </div>
                    )
                  })}
                </div>
              </div>
            )}

            {/* The whole point of the confirm: say what is about to happen,
                in the units that matter, before it happens. */}
            <div className="border border-raised rounded-lg p-3 text-xs space-y-1">
              <p className="font-medium text-sm">{t('About to')}</p>
              <p>
                {t('Create')} <span className="text-accent font-medium">{posts}</span>{' '}
                {posts === 1 ? t('post') : t('posts')} {t('from')} {sending.length}{' '}
                {sending.length === 1 ? t('clip') : t('clips')} {t('to')}{' '}
                {platforms.length ? platforms.map(whereTo).join(', ') : t('nothing yet')}
                {provider !== 'woopsocial' && profiles.length > 1 && profile && !profileGone
                  ? ` ${t('from the profile')} ${profile}`
                  : ''}
                .
              </p>
              {finishAt && (
                <p className="text-muted">
                  {perDay} {t('a day')} - {t('finishes')} {finishAt.toLocaleDateString()} (
                  {days} {days === 1 ? t('day') : t('days')}).
                </p>
              )}
              {startAt && (
                <p className="text-muted">
                  {t('Starts')} {startAt.toLocaleString([], { dateStyle: 'short', timeStyle: 'short' })}
                  {queued > 0 ? `, ${t('around the')} ${queued} ${t('already scheduled.')}` : '.'}
                </p>
              )}
              <p className="text-muted">{t('Uploads cannot be taken back.')}</p>
            </div>

            {error && <p className="text-xs text-error">{error}</p>}

            <div className="flex gap-2">
              <button className="btn-ghost flex-1 !py-2" onClick={onClose} disabled={busy}>
                {t('Cancel')}
              </button>
              <button
                className="btn-accent flex-1 !py-2"
                disabled={busy || !platforms.length || !sending.length || targets !== 'ok' || mustPick}
                onClick={() => void run()}
              >
                {busy
                  ? t('Publishing…')
                  : `${t('Yes, publish')} ${posts} ${posts === 1 ? t('post') : t('posts')}`}
              </button>
            </div>
          </>
        )}

        {single && youtube && ytStatus?.enabled && (
          <details
            className="border border-raised/60 rounded-lg"
            open={!providerReady}
          >
            <summary
              className="px-3 py-2 text-sm font-medium cursor-pointer hover:bg-raised/40 rounded-lg"
              title={t('Upload this clip straight to your YouTube channel, with its title, thumbnail and schedule.')}
            >
              {t('YouTube (direct upload)')}
            </summary>
            <div className="p-3 pt-0">
              <FeatureBoundary name="YouTube publishing">
                <YouTubePanel
                  clip={clips[0]}
                  status={ytStatus}
                  pendingRender={null}
                  duration={fileSeconds ?? clipSeconds(clips[0])}
                  onOpenSettings={() => window.dispatchEvent(new CustomEvent('open-settings'))}
                />
              </FeatureBoundary>
            </div>
          </details>
        )}

        {single && (
          <FeatureBoundary name="Published links">
            <PublishedDiscordLinks key={clips[0].id} clipId={clips[0].id} />
          </FeatureBoundary>
        )}

        {single && !providerReady && youtube && (
          <button className="btn-ghost w-full !py-2" onClick={onClose}>
            {t('Close')}
          </button>
        )}
      </div>
    </div>
  )
}

/** How long the clip's file is: an editor export's own length, else its window. */
function clipSeconds(clip: Clip): number {
  return clip.editor_export?.seconds ?? Math.max(0, clip.end_s - clip.start_s)
}

/** The clip file's real length, read from the file itself: a clip the old
 *  Quick edit sped up or cut is shorter than its window, and a frame asked
 *  for past its end can't be read. Null until it is known. */
function useFileSeconds(clip: Clip | null): number | null {
  const [seconds, setSeconds] = useState<number | null>(null)
  const id = clip?.id
  const version = clip?.media_version
  useEffect(() => {
    setSeconds(null)
    if (id === undefined) return
    const probe = document.createElement('video')
    probe.preload = 'metadata'
    probe.muted = true
    probe.onloadedmetadata = () => {
      if (Number.isFinite(probe.duration) && probe.duration > 0) setSeconds(probe.duration)
    }
    probe.src = api.mediaUrl(id, version)
    return () => {
      probe.onloadedmetadata = null
      probe.removeAttribute('src')
      probe.load()
    }
  }, [id, version])
  return seconds
}

/** The Upload-Post profile this window last posted to. Kept on this computer
 *  only, never written into Settings: choosing a profile for one batch must
 *  not move where AI Chat and other default sends go. */
const LAST_PROFILE_KEY = 'publish-all-upload-post-profile'

function lastUploadPostProfile(): string {
  try {
    return localStorage.getItem(LAST_PROFILE_KEY) || ''
  } catch {
    return ''
  }
}

function rememberUploadPostProfile(name: string): void {
  try {
    localStorage.setItem(LAST_PROFILE_KEY, name)
  } catch {
    /* private storage off: the window starts from Settings' profile */
  }
}
