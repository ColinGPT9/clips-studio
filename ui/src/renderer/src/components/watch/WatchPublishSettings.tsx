import { useEffect, useRef, useState } from 'react'
import { api, errorText } from '../../lib/api'
import { discord, type Destination } from '../../lib/campaigns'
import type { Watch, WatchPublish } from '../../lib/types'
import { WOOPSOCIAL_PLATFORMS, platformLabel } from '../../lib/uploadpost'
import { t } from '../../lib/i18n'
import WatchPlatformOptions, { type PlatformOverrides } from './WatchPlatformOptions'
import WatchSchedule, { type ScheduleValue } from './WatchSchedule'
import { keptIds, watchPick, woopTargetLabel, type WoopAccount } from '../../lib/woopTargets'

/** Whether WoopSocial can publish, and which accounts it has. Null while
 *  loading. Shared by the add form and each channel's settings, so both offer
 *  the same platforms. */
export function useWoopAccounts(): { ready: boolean; connected: string[]; accounts: WoopAccount[] } | null {
  const [woop, setWoop] = useState<{ ready: boolean; connected: string[]; accounts: WoopAccount[] } | null>(null)
  useEffect(() => {
    let live = true
    const load = async (): Promise<void> => {
      try {
        const status = await api.woopSocialStatus()
        const ready = status.enabled && status.has_key
        const connections = ready ? await api.woopSocialConnections() : {connected: [], accounts: []}
        if (live) setWoop({ ready, connected: connections.connected, accounts: connections.accounts ?? [] })
      } catch {
        if (live) setWoop({ ready: false, connected: [], accounts: [] })
      }
    }
    void load()
    return () => {
      live = false
    }
  }, [])
  return woop
}

const MODES: { id: WatchPublish['mode']; label: string; hint: string }[] = [
  { id: 'off', label: 'Off', hint: 'Only make the clips.' },
  { id: 'ask', label: 'Ask first', hint: 'Make the clips, then wait for you to press Publish.' },
  {
    id: 'auto',
    label: 'Automatic (hands-off)',
    hint: 'Publish as soon as the clips are made. Anything that fails is tried again, so it keeps going with nobody at the PC.'
  }
]

const BACKLOG: { id: Watch['backlog']; label: string }[] = [
  { id: 'newest', label: 'Only the newest one' },
  { id: 'all', label: 'All of them' },
  { id: 'day', label: 'The ones from the last 24 hours' },
  { id: 'none', label: 'None, I will pick' }
]

/** What happens to a watched channel's clips, and to videos it finds late.
 *
 *  Configured once per channel, so nobody fills in a publish form for every
 *  video. The platforms offered are the ones actually connected to
 *  WoopSocial, not a fixed list: a box for an account that is not there would
 *  only produce a "skipped" row later. */
export default function WatchPublishSettings({
  watch,
  onSaved
}: {
  watch: Watch
  onSaved: () => void
}): JSX.Element {
  const p = watch.publish
  const [mode, setMode] = useState(p.mode)
  const [platforms, setPlatforms] = useState<string[]>(p.platforms)
  const [accounts, setAccounts] = useState<Record<string, string | string[]>>(p.accounts ?? {})
  const [schedule, setSchedule] = useState<ScheduleValue>({
    max_posts: p.max_posts ?? 0,
    spread: p.spread ?? true,
    per_day: p.per_day,
    gap_hours: p.gap_hours,
    day_start: p.day_start
  })
  const [hashtags, setHashtags] = useState(p.hashtags.map((h) => `#${h.replace(/^#/, '')}`).join(' '))
  const [aiHashtags, setAiHashtags] = useState(p.ai_hashtags)
  const [footer, setFooter] = useState(p.footer)
  const [discordDestination, setDiscordDestination] = useState<number | null>(
    p.discord_destination_id ?? null
  )
  const [destinations, setDestinations] = useState<Destination[]>([])
  useEffect(() => {
    let live = true
    void discord.destinations()
      .then((got) => {
        if (!live) return
        setDestinations(got.destinations)
        setDiscordDestination((id) => got.destinations.some((d) => d.id === id) ? id : null)
      })
      .catch(() => {})
    return () => {
      live = false
    }
  }, [])
  const [overrides, setOverrides] = useState<PlatformOverrides>(
    (p.overrides ?? {}) as PlatformOverrides
  )
  const [backlog, setBacklog] = useState(watch.backlog)
  const [minMinutes, setMinMinutes] = useState(watch.min_minutes)
  const [minViews, setMinViews] = useState(watch.min_views ?? 0)
  const [lookbackDays, setLookbackDays] = useState(watch.lookback_days ?? 7)
  const [maxPending, setMaxPending] = useState(watch.max_pending ?? 5)
  const clipWatch = watch.platform === 'twitch_clips'
  // A folder of recordings: no Discord links, and nothing is "posted" or too short.
  const folder = watch.platform === 'folder'
  const woop = useWoopAccounts()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [saved, setSaved] = useState(false)

  // Connected accounts, plus anything already chosen that has since been
  // disconnected, so a stale choice stays visible and can be unticked.
  const offered = WOOPSOCIAL_PLATFORMS.filter(
    (id) => woop?.connected.includes(id) || platforms.includes(id)
  )

  const save = async (): Promise<void> => {
    setBusy(true)
    setError(null)
    try {
      await api.patchWatch(watch.id, {
        publish: {
          mode,
          platforms,
          ...schedule,
          hashtags: hashtags
            .split(/[\s,]+/)
            .map((h) => h.replace(/^#/, '').trim())
            .filter(Boolean),
          ai_hashtags: aiHashtags,
          footer,
          discord_destination_id: folder ? null : discordDestination,
          overrides,
          accounts
        },
        backlog,
        ...(clipWatch ? { min_views: minViews, lookback_days: lookbackDays, max_pending: maxPending } : { min_minutes: minMinutes })
      })
      setSaved(true)
      setTimeout(() => setSaved(false), 2500)
      onSaved()
    } catch (e) {
      setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }

  // Every change saves itself a moment later: one panel, no button to forget.
  // Only real changes, compared with what was last saved.
  const current = JSON.stringify([
    mode, platforms, schedule, hashtags, aiHashtags, footer, overrides, backlog, minMinutes, minViews, lookbackDays, maxPending, discordDestination, accounts
  ])
  const lastSaved = useRef(current)
  useEffect(() => {
    if (current === lastSaved.current) return
    const id = setTimeout(() => {
      lastSaved.current = current
      void save()
    }, 600)
    return () => clearTimeout(id)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [current])

  return (
    <div className="mt-3 pt-3 border-t border-raised/60 space-y-4">
      <div className="space-y-2">
        <p className="label">{t('When the clips are made')}</p>
        <div className="flex gap-x-5 gap-y-2 flex-wrap">
          {MODES.map((m) => (
            <label key={m.id} className="flex items-center gap-2 cursor-pointer text-sm" title={t(m.hint)}>
              <input
                type="radio"
                name={`publish-mode-${watch.id}`}
                className="size-4 accent-[#38BDF8]"
                checked={mode === m.id}
                onChange={() => setMode(m.id)}
              />
              {t(m.label)}
            </label>
          ))}
        </div>
        <p className="text-xs text-muted">{t(MODES.find((m) => m.id === mode)?.hint ?? '')}</p>
        {watch.clipto && mode !== 'auto' && (
          <p className="text-xs text-muted">
            {t('Clipto Mining is on, so the clips of a campaign go out by themselves whatever is picked here.')}
          </p>
        )}
        {folder && (
          // Always there, not only once Automatic is on: a click here is saved at once.
          <p className={`text-xs ${mode === 'auto' ? 'text-warn' : 'text-muted'}`}>
            {t(
              'Automatic posts every new video in this folder without asking you, even a private recording or an old video you move into it, and every recording you press Clip this on.'
            )}
          </p>
        )}
      </div>

      {destinations.length > 0 && !folder && (
        <label className="block text-sm space-y-1">
          <span className="label block">{t('Send links to Discord')}</span>
          <select
            className="input"
            value={discordDestination ?? ''}
            onChange={(e) => setDiscordDestination(e.target.value ? Number(e.target.value) : null)}
          >
            <option value="">{t('None')}</option>
            {destinations.map((destination) => (
              <option key={destination.id} value={destination.id}>
                {destination.label}
              </option>
            ))}
          </select>
        </label>
      )}

      {mode !== 'off' && (
        <>
          {woop && !woop.ready ? (
            <div className="text-sm text-warn flex items-center gap-3 flex-wrap">
              {t('Publishing goes through WoopSocial, which is not set up yet.')}
              <button
                className="btn-ghost !px-2 !py-1 text-xs"
                onClick={() => window.dispatchEvent(new CustomEvent('open-settings'))}
              >
                {t('Open Settings')}
              </button>
            </div>
          ) : (
            <div className="space-y-2">
              <p className="label">{t('Publish to')}</p>
              {woop === null ? (
                <p className="text-sm text-muted">{t('Loading…')}</p>
              ) : offered.length === 0 ? (
                <p className="text-sm text-muted">
                  {t('No accounts are connected to WoopSocial yet. Connect them in Settings.')}
                </p>
              ) : (
                <div className="flex gap-x-5 gap-y-2 flex-wrap">
                  {offered.map((id) => (
                    <label key={id} className="flex items-center gap-2 cursor-pointer text-sm">
                      <input
                        type="checkbox"
                        className="size-4 accent-[#38BDF8]"
                        checked={platforms.includes(id)}
                        onChange={(e) =>
                          setPlatforms((prev) =>
                            e.target.checked ? [...prev, id] : prev.filter((x) => x !== id)
                          )
                        }
                      />
                      {woopTargetLabel(id, woop.accounts)}
                      {!woop.connected.includes(id) && (
                        <span className="text-xs text-warn">{t('(not connected)')}</span>
                      )}
                    </label>
                  ))}
                </div>
              )}
              {woop &&
                platforms.map((id) => {
                  const mine = woop.accounts.filter((a) => a.platform === id)
                  // One that isn't connected any more is shown as such: its
                  // clips wait for a new pick, they never go to all of them.
                  // "All" is the accounts connected when it was saved: one
                  // connected since is not in it until picked again.
                  const value = watchPick(id, woop.accounts, accounts[id])
                  const gone = value === 'gone'
                  const kept = mine.filter((a) => keptIds(accounts[id]).includes(a.id))
                  if (mine.length < 2 && !['gone', 'kept', 'pick'].includes(value)) return null
                  return (
                    <label key={`to-${id}`} className="flex items-center gap-2 text-sm">
                      <span
                        className="text-xs text-muted w-36 shrink-0"
                        title={t('Which of your connected accounts this platform posts to.')}
                      >
                        {t('Post to')} ({platformLabel(id)})
                      </span>
                      <select
                        className="input !py-1 text-sm flex-1"
                        value={value}
                        onChange={(e) => {
                          const picked = e.target.value
                          const all = mine.map((a) => a.id)
                          setAccounts((c) => ({ ...c, [id]: picked === '' ? all : picked }))
                        }}
                      >
                        {gone && (
                          <option value="gone" disabled>
                            {t('Not connected any more. Pick an account.')}
                          </option>
                        )}
                        {value === 'pick' && (
                          <option value="pick" disabled>
                            {t('Pick an account')}
                          </option>
                        )}
                        {value === 'kept' && (
                          <option value="kept">
                            {kept.map((a) => `@${(a.username || a.id).replace(/^@/, '')}`).join(', ')}
                          </option>
                        )}
                        <option value="">
                          {t('All')} {platformLabel(id)} {t('accounts')}
                        </option>
                        {mine.map((a) => (
                          <option key={a.id} value={a.id}>
                            {a.username ? `@${a.username.replace(/^@/, '')}` : a.id}
                          </option>
                        ))}
                      </select>
                    </label>
                  )
                })}
            </div>
          )}

          <WatchSchedule value={schedule} onChange={setSchedule} />

          <WatchPlatformOptions platforms={platforms} value={overrides} onChange={setOverrides} />

          <div className="text-sm space-y-1">
            <label className="label block" htmlFor={`watch-tags-${watch.id}`}>
              {t('Hashtags on every post')}
            </label>
            <input
              id={`watch-tags-${watch.id}`}
              className="input"
              value={hashtags}
              placeholder="#creatorname #twitch"
              onChange={(e) => setHashtags(e.target.value)}
            />
            <label className="flex items-center gap-2 cursor-pointer text-sm">
              <input
                type="checkbox"
                className="size-4 accent-[#38BDF8]"
                checked={!aiHashtags}
                onChange={(e) => setAiHashtags(!e.target.checked)}
              />
              {t('Only use my hashtags')}
              <span className="text-muted text-xs">{t('(leave out the ones the AI picks)')}</span>
            </label>
            <span className="text-xs text-muted block">
              {t('These go first on every caption, so they are always kept.')}
            </span>
          </div>

          <label className="text-sm space-y-1 block">
            <span className="label block">{t('Text under every caption (optional)')}</span>
            <textarea
              className="input min-h-16"
              value={footer}
              maxLength={1000}
              onChange={(e) => setFooter(e.target.value)}
            />
            <span className="text-xs text-muted block">
              {t(
                "Leave out links and 'clipped from' wording: TikTok can flag those posts as unoriginal content."
              )}
            </span>
          </label>
        </>
      )}

      {!folder && <div className="flex gap-x-6 gap-y-3 flex-wrap items-end">
        <label className="text-sm space-y-1">
          <span className="label block">
            {t('If several videos were posted while Clips Kitty was not watching, clip')}
          </span>
          <select
            className="input !w-72"
            value={backlog}
            onChange={(e) => setBacklog(e.target.value as Watch['backlog'])}
          >
            {BACKLOG.map((b) => (
              <option key={b.id} value={b.id}>
                {t(b.label)}
              </option>
            ))}
          </select>
        </label>
        <label className="text-sm space-y-1">
          <span className="label block">{clipWatch ? 'Post a clip once it has views' : t('Skip videos shorter than (minutes)')}</span>
          <input
            type="number"
            min={0}
            max={clipWatch ? 10000000 : 600}
            className="input !w-24"
            value={clipWatch ? minViews : minMinutes}
            onChange={(e) => clipWatch
              ? setMinViews(Math.max(0, Math.min(10000000, Number(e.target.value) || 0)))
              : setMinMinutes(Math.max(0, Number(e.target.value) || 0))}
          />
        </label>
        {clipWatch && <label className="text-sm space-y-1">
          <span className="label block">Look back days</span>
          <input type="number" min={1} max={90} className="input !w-24" value={lookbackDays}
            onChange={(e) => setLookbackDays(Math.max(1, Math.min(90, Number(e.target.value) || 1)))} />
        </label>}
        {clipWatch && <label className="text-sm space-y-1">
          <span className="label block">Maximum upcoming clips</span>
          <input type="number" min={1} max={100} className="input !w-24" value={maxPending}
            onChange={(e) => setMaxPending(Math.max(1, Math.min(100, Number(e.target.value) || 1)))} />
        </label>}
      </div>}

      <div className="flex items-center gap-3">
        <span className="text-xs text-muted">
          {busy ? t('Saving…') : t('Changes save as you make them.')}
        </span>
        {saved && <span className="text-sm text-accent">{t('Saved')}</span>}
        {error && <span className="text-sm text-error">{error}</span>}
      </div>
    </div>
  )
}
