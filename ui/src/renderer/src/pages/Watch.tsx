import { useCallback, useEffect, useRef, useState } from 'react'
import { AwayToggle } from '../components/ApprovalCard'
import { api, errorText } from '../lib/api'
import type { AutomationStatus, StudioEvent, Watch as WatchRow, WatchPlatform } from '../lib/types'
import { useEvents } from '../lib/useEvents'
import WatchCard from '../components/watch/WatchCard'
import WatchLive from '../components/watch/WatchLive'
import AddCampaign from '../components/watch/AddCampaign'
import CliptoBox from '../components/watch/CliptoBox'
import WatchedFolders from '../components/watch/WatchedFolders'
import ConnectedAccountsCard, { type WatchChoices } from '../components/ConnectedAccountsCard'
import { useWoopAccounts } from '../components/watch/WatchPublishSettings'
import WatchSchedule, { type ScheduleValue } from '../components/watch/WatchSchedule'
import { rememberedMaxClips, seedOptions, withoutPipelineInSteps } from '../components/queue/AddVideos'
import PipelineFields from '../components/PipelineFields'
import MaxClipsField, { maxClipsApplies, withoutUnusedMaxClips } from '../components/queue/MaxClipsField'
import { usePipelines } from '../lib/plugins'
import type { JobOptions } from '../lib/types'
import { WOOPSOCIAL_PLATFORMS } from '../lib/uploadpost'
import { t } from '../lib/i18n'
import { useAIStatus } from '../lib/useAIStatus'
import { woopTargetLabel } from '../lib/woopTargets'
import OpenRouterPrompt from '../components/OpenRouterPrompt'
import SportFields from '../components/SportFields'
import { fitSport, sportForVertical, startingSport, useSports, verticalSports, verticalValue } from '../lib/sports'

type AddMode = 'auto' | 'ask' | 'off'

const ADD_MODES: { id: AddMode; label: string }[] = [
  { id: 'auto', label: 'Clip and publish automatically (hands-off)' },
  { id: 'ask', label: 'Clip, then ask me before publishing' },
  { id: 'off', label: 'Only clip' }
]

const PLACEHOLDER: Record<WatchPlatform, string> = {
  youtube: 'https://www.youtube.com/@channel or @handle',
  twitch: 'https://www.twitch.tv/channel or channel name',
  twitch_clips: 'https://www.twitch.tv/channel or channel name',
  kick: 'https://kick.com/channel or channel name'
}

/** Watched channels: a creator posts, Clips Kitty clips it, nobody pastes a link.
 *
 *  Everything here is off until switched on, and each channel is its own
 *  go-ahead. The page only shows and edits; the watching itself happens in
 *  the backend (server/automation.py), which keeps going with this page
 *  closed, and, when the tray option is on, with the window closed too. */
export default function Watch({
  onOpenInStudio,
  onOpenCreator
}: {
  onOpenInStudio?: (videoId: string) => void
  onOpenCreator?: (creatorId: number) => void
}): JSX.Element {
  const [status, setStatus] = useState<AutomationStatus | null>(null)
  const aiStatus = useAIStatus()
  const [watches, setWatches] = useState<WatchRow[] | null>(null)
  const [version, setVersion] = useState(0)
  const [platform, setPlatform] = useState<WatchPlatform>('youtube')
  const [channel, setChannel] = useState('')
  const [minViews, setMinViews] = useState(10000)
  const [lookbackDays, setLookbackDays] = useState(7)
  const [backfill, setBackfill] = useState(false)
  const [maxPending, setMaxPending] = useState(5)
  const clipWatch = platform === 'twitch_clips'
  const [adding, setAdding] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [tray, setTray] = useState<boolean | null>(null)
  const woop = useWoopAccounts()
  const [addMode, setAddMode] = useState<AddMode | null>(null)
  const [addPlatforms, setAddPlatforms] = useState<string[] | null>(null)
  // The channel just added opens its whole setup.
  const [justAdded, setJustAdded] = useState<number | null>(null)
  // "Add a campaign", and the channel whose Clipto Mining box it opens then.
  const [addingCampaign, setAddingCampaign] = useState(false)
  const [cliptoFor, setCliptoFor] = useState<number | null>(null)
  // How its clips go out, chosen before Add like in the Publish dialog.
  const [addSchedule, setAddSchedule] = useState<ScheduleValue>({
    max_posts: 0,
    spread: true,
    per_day: 5,
    gap_hours: 1,
    day_start: ''
  })
  // How its clips are made: the Generate bar's own settings to start with,
  // which is what "my settings" means everywhere else in the app.
  // The Generate settings, with Max clips as last chosen: this form shows it.
  const [addClip, setAddClip] = useState<JobOptions>(() =>
    withoutUnusedMaxClips({ ...seedOptions(), max_clips: rememberedMaxClips() })
  )
  const gamingPipelines = usePipelines()
  // Marketplace changes can remove the detector while this form stays open.
  // Wait for the installed list, then return to Gaming's built-in finder.
  useEffect(() => {
    if (gamingPipelines === null) return
    setAddClip((prev) => {
      if (!prev.pipeline || gamingPipelines.some((p) => p.id === prev.pipeline?.id)) return prev
      const { pipeline: _gone, ...next } = prev
      return next
    })
  }, [gamingPipelines])
  // A setting of the detector marked in red holds Add, as it holds Generate.
  const [detectorBad, setDetectorBad] = useState(false)
  const held = detectorBad && !clipWatch && Boolean(addClip.gaming && addClip.pipeline)
  // A game's plugin is offered only while Gaming / Reaction is on, and goes with it.
  const setModes = (next: JobOptions): void => {
    const detector = gamingPipelines?.find((p) => p.id === next.pipeline?.id)
    if (!next.gaming && detector?.category === 'gaming') delete next.pipeline
    setAddClip(next)
  }
  // The sports the engine offers; the Sports switch shows only when it has one.
  const sports = useSports()
  const offeredSports = sports ?? []
  // A remembered sport the engine no longer offers is fixed or dropped here,
  // not sent and refused.
  useEffect(() => {
    if (!sports) return
    setAddClip((prev) => {
      if (!prev.sport) return prev
      const fit = fitSport(prev.sport, sports)
      if (JSON.stringify(fit) === JSON.stringify(prev.sport)) return prev
      const next = { ...prev }
      if (fit) next.sport = fit
      else delete next.sport
      return next
    })
  }, [sports])
  const [addHashtags, setAddHashtags] = useState('')
  const [addOnlyMine, setAddOnlyMine] = useState(false)
  const inFlight = useRef(false)
  // Until touched, the add form follows what WoopSocial can do: hands-off with
  // every connected account when it is set up, asking first when it is not.
  const mode: AddMode = addMode ?? (woop?.ready ? 'auto' : 'ask')
  const connected = WOOPSOCIAL_PLATFORMS.filter((id) => woop?.connected.includes(id))
  const platforms = addPlatforms ?? connected

  const refresh = useCallback(async (): Promise<void> => {
    if (inFlight.current) return
    inFlight.current = true
    try {
      const [s, w] = await Promise.all([api.automation(), api.watches()])
      setStatus(s)
      setWatches(w)
      setVersion((v) => v + 1)
      setError(null)
    } catch (e) {
      setError(errorText(e))
    } finally {
      inFlight.current = false
    }
  }, [])

  useEffect(() => {
    void refresh()
  }, [refresh])

  useEvents((e: StudioEvent) => {
    if (e.type === 'automation' || e.type === 'queue' || e.type === 'job' || e.type === 'clipto') void refresh()
  })

  // Belt and braces against a dropped WebSocket, like the Queue page: a
  // watch's "checked 3 min ago" must not freeze because a socket died.
  useEffect(() => {
    const id = setInterval(() => void refresh(), 20000)
    return () => clearInterval(id)
  }, [refresh])

  // The tray option lives in the main process, which decides what closing
  // the window does. An older preload has no tray at all, so ask carefully.
  // Turning Clipto Mining on turns it on too, so it is asked again then.
  useEffect(() => {
    const bridge = window.studio?.tray
    if (!bridge) return
    bridge
      .get()
      .then((got) => setTray(got.keepInTray))
      .catch(() => setTray(null))
  }, [status?.clipto])

  const setKeepInTray = async (on: boolean): Promise<void> => {
    const bridge = window.studio?.tray
    if (!bridge) return
    const got = await bridge.set(on)
    setTray(got.keepInTray)
  }

  const act = async (fn: () => Promise<unknown>): Promise<void> => {
    setBusy(true)
    setError(null)
    try {
      await fn()
      await refresh()
    } catch (e) {
      setError(errorText(e))
    } finally {
      setBusy(false)
    }
  }

  // What the Add form says about a new channel's clips. The Twitch card's
  // "Watch my channel" uses the same choices, so both ways in agree.
  const addChoices = (): WatchChoices => ({
    publish: {
      mode,
      platforms,
      ...addSchedule,
      hashtags: addHashtags
        .split(/[\s,]+/)
        .map((h) => h.replace(/^#/, '').trim())
        .filter(Boolean),
      ai_hashtags: !addOnlyMine
    },
    options: withoutUnusedMaxClips(addClip)
  })

  const add = async (): Promise<void> => {
    if (!channel.trim() || held) return
    setAdding(true)
    setError(null)
    try {
      const choices = addChoices()
      const clipOptions = { captions: addClip.captions !== false, whole: true, gaming: true }
      const added = await api.addWatch(platform, channel.trim(),
        clipWatch ? { ...choices.publish, footer: 'Clipped by {clipper} on twitch.tv/{source_channel}' } : choices.publish,
        clipWatch ? clipOptions : choices.options,
        clipWatch ? { min_views: minViews, lookback_days: lookbackDays, backfill, max_pending: maxPending } : undefined)
      setJustAdded(added.id)
      setChannel('')
      await refresh()
    } catch (e) {
      setError(errorText(e))
    } finally {
      setAdding(false)
    }
  }

  // A campaign's creator who isn't watched yet: added with this form's choices,
  // switched off. "Turn on" in the box that opens next switches it on; after
  // Cancel nothing of the channel may be clipped or posted.
  const addCampaignChannel = async (place: WatchPlatform, name: string): Promise<number> => {
    const choices = addChoices()
    const added = await api.addWatch(place, name, choices.publish, choices.options, undefined, false)
    setJustAdded(added.id)
    return added.id
  }
  const cliptoWatch = watches?.find((w) => w.id === cliptoFor)

  return (
    <div className="p-6 space-y-5 w-full max-w-5xl">
      <div className="flex items-baseline gap-3 flex-wrap">
        <h1 className="text-xl font-bold">{t('Watched channels')}</h1>
        <AwayToggle />
        <p className="text-sm text-muted">
          {t('When a channel posts, Clips Kitty clips the new video and publishes the clips the way you set it up.')}{' '}
          <button
            className="underline underline-offset-2 hover:text-ink"
            onClick={() => document.getElementById('watched-folders')?.scrollIntoView({ behavior: 'smooth' })}
          >
            {t('Recording yourself? Watch a folder.')}
          </button>
        </p>
      </div>

      {/* The use case cloud AI exists for: a small always-on machine. Only
          the AI moves; watching, downloading, clipping and publishing stay
          on this PC. */}
      {aiStatus &&
        (aiStatus.active.local ? (
          <OpenRouterPrompt
            prominent
            title={t('Running Clips Kitty on a small, always-on PC?')}
            body={t(
              'Use OpenRouter with your own key: the AI runs in the cloud, while this PC watches, downloads, clips and publishes. Billed by OpenRouter to your account.'
            )}
          />
        ) : (
          (() => {
            // A plan signed in to (ChatGPT) only runs unattended jobs once
            // the user has allowed it in Settings → AI; say so here, where a
            // watch would otherwise just fail.
            const plan = aiStatus.signin?.find((s) => s.id === aiStatus.active.provider)
            const label = aiStatus.active.server
              ? t('Local server')
              : plan?.label ??
              aiStatus.providers.find((p) => p.id === aiStatus.active.provider)?.label ??
              aiStatus.active.provider
            return (
              <div className="space-y-1">
                <p className="text-xs text-muted">
                  {t('AI')}:{' '}
                  <span className="text-ink">
                    {label} · {aiStatus.active.model}
                  </span>
                  {!aiStatus.active.server && <> ({plan ? t('your plan') : t('your own key')})</>}
                </p>
                {plan && !plan.automation_allowed && (
                  <p className="text-xs text-amber-400">
                    ⚠{' '}
                    {t(
                      "Watched channels won't use your ChatGPT plan until you allow it in Settings → AI. Videos you clip yourself still use it."
                    )}
                  </p>
                )}
              </div>
            )
          })()
        ))}

      <WatchLive />

      <ConnectedAccountsCard
        compact
        watchChoices={addChoices}
        onWatchAdded={(id) => {
          setJustAdded(id)
          void refresh()
        }}
      />

      <section className="card space-y-3" aria-label={t('Watching')}>
        <div className="flex items-start justify-between gap-4">
          <div>
            <h2 className="font-semibold">{t('Watch channels')}</h2>
            <p className="text-sm text-muted mt-1 max-w-2xl">
              {status?.enabled
                ? `${t('Each channel is checked every')} ${status.interval_minutes} ${t('minutes while Clips Kitty is open. Hands-off channels are queued, clipped and published with nobody at the PC, so leave Clips Kitty running.')}`
                : t('Off. No channel is checked, and none of their videos is queued or published, until you switch it on.')}
            </p>
          </div>
          <label className="inline-flex items-center gap-2 text-sm shrink-0">
            <input
              type="checkbox"
              className="size-4 accent-[#38BDF8]"
              checked={Boolean(status?.enabled)}
              disabled={busy || status === null}
              onChange={(e) => void act(() => api.setAutomation({ enabled: e.target.checked }))}
              aria-label={t('Watch channels')}
            />
            {status?.enabled ? t('On') : t('Off')}
          </label>
        </div>
        <label className="flex items-start gap-2 text-sm cursor-pointer">
          <input
            type="checkbox"
            className="size-4 mt-0.5 accent-[#38BDF8]"
            checked={Boolean(status?.delete_sources)}
            disabled={busy || status === null}
            onChange={(e) => void act(() => api.setAutomation({ delete_sources: e.target.checked }))}
          />
          <span>
            {t('Delete each watched video’s download once its clips are published')}
            <span className="block text-xs text-muted">
              {t(
                'Keeps an always-on PC from filling its disk. The clips stay. Re-rendering one of those clips later needs the video downloaded again.'
              )}
            </span>
          </span>
        </label>
        {tray !== null && (
          <label className="flex items-start gap-2 text-sm cursor-pointer">
            <input
              type="checkbox"
              className="size-4 mt-0.5 accent-[#38BDF8]"
              checked={tray}
              onChange={(e) => void setKeepInTray(e.target.checked)}
            />
            <span>
              {t('Keep watching when the window is closed')}
              <span className="block text-xs text-muted">
                {t(
                  "Closing the window leaves Clips Kitty running in the system tray. Quit it from the tray icon. Closing a laptop's lid or choosing Sleep still stops it."
                )}
              </span>
            </span>
          </label>
        )}
      </section>

      <section className="card space-y-2" aria-label={t('Add a channel')}>
        <div className="flex items-center justify-between gap-3">
          <h2 className="font-semibold">{t('Add a channel')}</h2>
          <button
            className="btn-ghost !px-2 !py-1 text-xs"
            title={t('Sign up for a paid campaign you like. Its creator is watched for it.')}
            onClick={() => setAddingCampaign(true)}
          >
            {t('Add a campaign')}
          </button>
        </div>
        <div className="flex gap-2 flex-wrap">
          <select
            className="input !w-72"
            value={platform}
            onChange={(e) => setPlatform(e.target.value as WatchPlatform)}
            aria-label={t('Platform')}
          >
            <option value="youtube">YouTube</option>
            <option value="twitch">Twitch</option>
            <option value="twitch_clips">Twitch clips (made by viewers)</option>
            <option value="kick">Kick</option>
          </select>
          <input
            className="input flex-1 min-w-64"
            value={channel}
            placeholder={PLACEHOLDER[platform]}
            onChange={(e) => setChannel(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === 'Enter') void add()
            }}
            aria-label={t('Channel')}
          />
          <button className="btn-accent" onClick={() => void add()} disabled={adding || !channel.trim() || held}>
            {adding ? t('Finding the channel…') : t('Add')}
          </button>
        </div>
        <div className="space-y-2">
          {clipWatch && <div className="space-y-2 text-sm">
            <label className="flex items-center gap-2">Post a clip once it has
              <input type="number" className="input !w-32" min={0} max={10000000} value={minViews}
                aria-label={t("Post a clip once it has views")}
                onChange={(e) => setMinViews(Math.max(0, Math.min(10000000, Number(e.target.value) || 0)))} /> views
            </label>
            <label className="flex items-center gap-2">Look back
              <input type="number" className="input !w-24" min={1} max={90} value={lookbackDays}
                aria-label={t("Look back days")}
                onChange={(e) => setLookbackDays(Math.max(1, Math.min(90, Number(e.target.value) || 1)))} /> days
            </label>
            <label className="flex items-center gap-2">Keep at most
              <input type="number" className="input !w-24" min={1} max={100} value={maxPending}
                aria-label={t("Maximum upcoming clips")}
                onChange={(e) => setMaxPending(Math.max(1, Math.min(100, Number(e.target.value) || 1)))} /> upcoming clips
            </label>
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={backfill} onChange={(e) => setBackfill(e.target.checked)}
                aria-label={t("Also post clips already over the target from the lookback window")} />
              Also post clips already over the target from the lookback window
            </label>
            <p className="text-muted">Viewer clips are posted whole, with no trimming.</p>
            <p className="text-muted">Gaming layout · Viewer credited on every post · View counts can lag.</p>
            <p className="text-muted">Overlapping clips of the same VOD moment are skipped. Other qualifying clips wait for space.</p>
          </div>}
          <div className="flex items-center gap-3 flex-wrap">
            <span className="label">{t('When it posts')}</span>
            <select
              className="input !w-96"
              value={mode}
              onChange={(e) => setAddMode(e.target.value as AddMode)}
              aria-label={t('When it posts')}
            >
              {ADD_MODES.map((m) => (
                <option key={m.id} value={m.id}>
                  {t(m.label)}
                </option>
              ))}
            </select>
          </div>
          {mode !== 'off' && woop && !woop.ready && (
            <div className="text-sm text-warn flex items-center gap-3 flex-wrap">
              {t('Publishing goes through WoopSocial. Add your WoopSocial API key in Settings first.')}
              <button
                className="btn-ghost !px-2 !py-1 text-xs"
                onClick={() => window.dispatchEvent(new CustomEvent('open-settings'))}
              >
                {t('Open Settings')}
              </button>
            </div>
          )}
          {mode !== 'off' && woop?.ready && (
            <div className="flex items-center gap-x-5 gap-y-2 flex-wrap text-sm">
              <span className="label">{t('Publish to')}</span>
              {connected.length === 0 ? (
                <span className="text-muted">
                  {t('No accounts are connected to WoopSocial yet. Connect them in Settings.')}
                </span>
              ) : (
                connected.map((id) => (
                  <label key={id} className="flex items-center gap-2 cursor-pointer">
                    <input
                      type="checkbox"
                      className="size-4 accent-[#38BDF8]"
                      checked={platforms.includes(id)}
                      onChange={(e) =>
                        setAddPlatforms(
                          e.target.checked
                            ? [...platforms, id]
                            : platforms.filter((x) => x !== id)
                        )
                      }
                    />
                    {woopTargetLabel(id, woop?.accounts)}
                  </label>
                ))
              )}
            </div>
          )}
          <div className="flex items-center gap-x-5 gap-y-2 flex-wrap text-sm">
            <span className="label">{t('Clips')}</span>
            {(
              [
                ['captions', 'Captions', addClip.captions !== false],
                ['long_clips', '60s+', Boolean(addClip.long_clips)],
                ['longform', 'Longform', Boolean(addClip.longform)],
                ['vertical_live', 'Vertical Live', Boolean(addClip.vertical_live)],
                ['podcast', 'Podcast', Boolean(addClip.podcast)],
                ['two_people', 'Two people', Boolean(addClip.two_people)],
                ['gaming', 'Gaming / Reaction', Boolean(addClip.gaming)],
                ...(offeredSports.length > 0 || addClip.sport
                  ? ([['sport', 'Sports', Boolean(addClip.sport)]] as const)
                  : [])
              ] as const
            ).filter(([key]) => !clipWatch || key === 'captions').map(([key, label, on]) => (
              <label
                key={key}
                className="flex items-center gap-2 cursor-pointer"
                title={
                  key === 'vertical_live'
                    ? t('This channel streams vertically: keep each live’s own 9:16 layout, no face tracking. Videos with no vertical version are skipped.')
                    : key === 'gaming'
                      ? t('Game streams or reactions: the streamer’s webcam and the game (or the video they’re reacting to) together.')
                      : key === 'sport'
                        ? t('Matches: goals, saves, cards and big chances from the crowd, the commentary and the scoreboard, and a 9:16 crop that follows the ball.')
                        : key === 'two_people'
                          ? t('Keeps both people on screen, one above the other, instead of moving to whoever talks. Parts with one person, or two too close together, are framed as usual. With Podcast on as well, this decides the framing.')
                          : undefined
                }
              >
                <input
                  type="checkbox"
                  className="size-4 accent-[#38BDF8]"
                  checked={on}
                  onChange={(e) => {
                    const next = { ...addClip }
                    if (key === 'captions') next.captions = e.target.checked
                    else if (key === 'longform')
                      next.longform = e.target.checked ? { mode: 'short_clips' } : null
                    else if (key === 'sport') {
                      const start = e.target.checked ? (next.sport ?? startingSport(offeredSports)) : null
                      if (start) {
                        next.sport = start
                        // Scored as a match, not as a podcast or a game stream.
                        delete next.podcast
                        delete next.two_people
                        delete next.gaming
                        delete next.gaming_scoring
                      } else delete next.sport
                      setModes(next)
                      return
                    } else next[key] = e.target.checked
                    // Vertical Live keeps the live's own layout and Gaming splits
                    // webcam from game, so neither goes with the other, Podcast
                    // (reframes) or Longform (16:9).
                    if (e.target.checked && (key === 'vertical_live' || key === 'gaming')) {
                      delete next.podcast
                      next.longform = null
                      delete next[key === 'gaming' ? 'vertical_live' : 'gaming']
                    } else if (e.target.checked && (key === 'podcast' || key === 'longform')) {
                      delete next.vertical_live
                      delete next.gaming
                    }
                    if (e.target.checked && (key === 'podcast' || key === 'two_people' || key === 'gaming'))
                      delete next.sport
                    // Two people is for regular videos, Podcast included.
                    if (e.target.checked && key === 'two_people') {
                      delete next.vertical_live
                      delete next.gaming
                      delete next.gaming_scoring
                      next.longform = null
                    } else if (
                      e.target.checked &&
                      (key === 'vertical_live' || key === 'gaming' || key === 'longform')
                    )
                      delete next.two_people
                    setModes(next)
                  }}
                />
                {t(label)}
              </label>
            ))}
            {!clipWatch && maxClipsApplies(addClip) && (
              <MaxClipsField
                value={addClip.max_clips}
                label={t('Max clips for this channel')}
                onChange={(most) => {
                  const { max_clips: _old, ...rest } = addClip
                  setAddClip(most === undefined ? rest : { ...rest, max_clips: most })
                }}
              />
            )}
            <span className="text-xs text-muted">
              {t('Starts from your Generate settings. Caption style and more are in Clip settings after you add it.')}
            </span>
          </div>
          {!clipWatch && addClip.sport && offeredSports.length > 0 && (
            <div className="flex items-center gap-3 flex-wrap">
              <SportFields
                value={addClip.sport}
                sports={offeredSports}
                onChange={(sport) => setAddClip({ ...addClip, sport })}
                noCrop={Boolean(addClip.vertical_live)}
              />
            </div>
          )}
          {!clipWatch && addClip.gaming && (
            <div className="flex items-center gap-3 flex-wrap">
              <span
                className="text-xs text-muted basis-full"
                title={t('To pick one, make clips of one of their videos, open a clip in the Editor, choose Layout… and tick Remember for this creator’s next videos.')}
              >
                {t('Uses the layout remembered for this creator, when there is one.')}
              </span>
              <PipelineFields
                value={addClip.pipeline ?? { id: '' }}
                pipelines={gamingPipelines?.filter((p) => p.category === 'gaming' || p.id === addClip.pipeline?.id) ?? null}
                label={t('Gaming detector')}
                defaultChoiceLabel={t('All games (Clips Kitty)')}
                foldSettings
                name={t('Watched channel')}
                onChange={(choice) => {
                  const next = { ...addClip }
                  if (choice.id) {
                    next.pipeline = choice
                    delete next.gaming_scoring
                  } else delete next.pipeline
                  setAddClip(withoutPipelineInSteps(next))
                }}
                onProblem={setDetectorBad}
              />
            </div>
          )}
          {!clipWatch && addClip.vertical_live && (
            <div className="flex items-center gap-3 flex-wrap">
              <span className="label shrink-0">{t('Vertical Live content')}</span>
              <select
                className="input !w-72"
                value={verticalValue(addClip.sport) ?? (addClip.gaming_scoring ? 'gaming' : 'standard')}
                onChange={(e) => {
                  const next = { ...addClip }
                  if (e.target.value.startsWith('sport:')) {
                    // A sport is the Sports switch's match scoring, for a match streamed 9:16.
                    const start = sportForVertical(e.target.value, next.sport, offeredSports)
                    if (start) next.sport = start
                    delete next.podcast
                    delete next.gaming
                    delete next.gaming_scoring
                  } else {
                    delete next.sport
                    if (e.target.value === 'gaming') next.gaming_scoring = true
                    else delete next.gaming_scoring
                  }
                  setAddClip(next)
                }}
                aria-label={t('Vertical Live content')}
                title={t('Gaming / reaction: what you say counts as on any stream, and in-game moments (a kill streak, a boss going down, a goal) and the reactions to them add to it, from chat and your voice, even when you say little. Game characters and people in a video you watch aren’t taken for you.')}
              >
                <option value="standard">{t('Talking / IRL')}</option>
                <option value="gaming">{t('Gaming / reaction')}</option>
                {verticalSports(offeredSports).map((s) => (
                  <option key={s.value} value={s.value}>
                    {t(s.label)}
                  </option>
                ))}
              </select>
            </div>
          )}
          {mode !== 'off' && (
            <>
              <WatchSchedule value={addSchedule} onChange={setAddSchedule} />
              <div className="text-sm space-y-1">
                <label className="label block" htmlFor="add-watch-tags">
                  {t('Hashtags on every post')}
                </label>
                <input
                  id="add-watch-tags"
                  className="input"
                  value={addHashtags}
                  placeholder="#creatorname #twitch"
                  onChange={(e) => setAddHashtags(e.target.value)}
                />
                <label className="flex items-center gap-2 cursor-pointer text-sm">
                  <input
                    type="checkbox"
                    className="size-4 accent-[#38BDF8]"
                    checked={addOnlyMine}
                    onChange={(e) => setAddOnlyMine(e.target.checked)}
                  />
                  {t('Only use my hashtags')}
                  <span className="text-muted text-xs">{t('(leave out the ones the AI picks)')}</span>
                </label>
              </div>
            </>
          )}
        </div>
        <p className="text-xs text-muted">
          {mode === 'auto'
            ? t(
                'From now on, each new video is queued, clipped and published on the schedule above, with nobody at the PC. Videos already on the channel are listed but not clipped. Per-platform settings and caption text open after you add it.'
              )
            : t(
                'Videos already on the channel are listed but not clipped. Only what it posts from now on is, unless you pick one yourself.'
              )}
        </p>
        {platform === 'kick' && (
          <p className="text-xs text-warn">
            {t(
              'Kick has no official way to list a channel’s videos. Clips Kitty uses the same unofficial one its Kick downloads rely on, so it can stop working without notice.'
            )}
          </p>
        )}
      </section>

      {error && <div className="card border-error/40 text-error text-sm">{error}</div>}

      {watches && status && watches.length === 0 && (
        <p className="text-sm text-muted">{t('No channels yet.')}</p>
      )}
      {watches &&
        status &&
        watches.map((w) => (
          <WatchCard
            key={w.id}
            watch={w}
            automation={status}
            version={version}
            onChanged={() => void refresh()}
            onOpenInStudio={onOpenInStudio}
            onOpenCreator={onOpenCreator}
            openSetup={w.id === justAdded}
          />
        ))}
      {!watches && !error && <p className="text-sm text-muted">{t('Loading…')}</p>}
      <WatchedFolders
        automation={status}
        version={version}
        woop={woop}
        onChanged={() => void refresh()}
        onOpenInStudio={onOpenInStudio}
        onOpenCreator={onOpenCreator}
      />
      {addingCampaign && (
        <AddCampaign
          addChannel={addCampaignChannel}
          onClose={() => setAddingCampaign(false)}
          onKept={(id) => {
            setAddingCampaign(false)
            setCliptoFor(id)
            void refresh()
          }}
        />
      )}
      {cliptoWatch && !cliptoWatch.clipto && (
        <CliptoBox
          watch={cliptoWatch}
          watching={status?.enabled !== false}
          onClose={() => setCliptoFor(null)}
          onOn={() => {
            setCliptoFor(null)
            setTray(true)
            void refresh()
          }}
        />
      )}
    </div>
  )
}
