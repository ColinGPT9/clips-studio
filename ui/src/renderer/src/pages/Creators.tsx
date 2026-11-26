import { t } from '../lib/i18n'
import { useCallback, useEffect, useRef, useState } from 'react'
import { api } from '../lib/api'
import type {
  BrandingProfile,
  CreatorDetail,
  CreatorSuggestion,
  CreatorSummary,
  WatermarkConfig
} from '../lib/types'
import WatermarkControls, { DEFAULT_WATERMARK } from '../components/WatermarkControls'
import { Trash } from '../components/icons'

const PLATFORM_BADGE: Record<string, string> = {
  youtube: 'bg-red-500/15 text-red-400',
  twitch: 'bg-purple-500/15 text-purple-400',
  kick: 'bg-green-500/15 text-green-400'
}

const KNOWLEDGE_LABELS: Record<string, string> = {
  topic: 'Topics',
  game: 'Games',
  series: 'Series',
  catchphrase: 'Catchphrases',
  joke: 'Running jokes',
  collaborator: 'Collaborators',
  format: 'Formats'
}

// Why a learned fact is or isn't being used. Catchphrases used to fill up
// with lines the creator said once, so the count is shown and anything not in
// play is dimmed and labelled rather than quietly listed as fact.
const STATE_CHIP: Record<string, { label: string; className: string; title: string }> = {
  candidate: {
    label: 'not confirmed',
    className: 'bg-raised text-muted',
    title:
      'Only heard once or twice. It stays here in case they say it again, but it is not used for scoring or titles until it repeats.'
  },
  dormant: {
    label: 'dormant',
    className: 'bg-raised text-muted',
    title:
      'They have not said this again in months of videos, so it no longer affects scoring or titles. It comes back the next time they say it.'
  }
}

const EVENT_CHIP: Record<string, string> = {
  announced: 'bg-blue-500/15 text-blue-400',
  in_progress: 'bg-yellow-500/15 text-yellow-400',
  completed: 'bg-green-500/15 text-green-400',
  stale: 'bg-raised text-muted'
}

// "About this creator": the engine cuts the text to this many characters.
const ABOUT_MAX = 600

function PlatformBadge({ platform }: { platform: string }): JSX.Element {
  return (
    <span
      className={`text-[10px] px-1.5 py-0.5 rounded font-medium uppercase ${PLATFORM_BADGE[platform] ?? 'bg-raised text-muted'}`}
    >
      {platform}
    </span>
  )
}

export default function Creators({
  initialSelected = null,
  onTargetConsumed
}: {
  /** Open with this profile selected: a watched channel's "Open in Creators". */
  initialSelected?: number | null
  onTargetConsumed?: () => void
} = {}): JSX.Element {
  const [creators, setCreators] = useState<CreatorSummary[]>([])
  const [suggestions, setSuggestions] = useState<CreatorSuggestion[]>([])
  const [selected, setSelected] = useState<number | null>(initialSelected)
  const [detail, setDetail] = useState<CreatorDetail | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [addPlatform, setAddPlatform] = useState('youtube')
  const [addChannel, setAddChannel] = useState('')
  const [brandingProfiles, setBrandingProfiles] = useState<BrandingProfile[]>([])
  const [wmCreating, setWmCreating] = useState(false)
  const [wmName, setWmName] = useState('')
  const [wmConfig, setWmConfig] = useState<WatermarkConfig>(DEFAULT_WATERMARK)

  const loadBranding = (): void => {
    api.branding().then(setBrandingProfiles).catch(() => setBrandingProfiles([]))
  }
  useEffect(loadBranding, [])

  const refresh = useCallback(async (): Promise<void> => {
    try {
      const data = await api.creators()
      setCreators(data.creators)
      setSuggestions(data.suggestions)
    } catch (e) {
      setError(String(e))
    }
  }, [])

  useEffect(() => {
    void refresh()
  }, [refresh])

  // Arriving from a watched channel: once the list is there, bring that
  // profile's card into view, then let the app forget the request.
  useEffect(() => {
    if (initialSelected === null || creators.length === 0) return
    document
      .querySelector(`[data-creator="${initialSelected}"]`)
      ?.scrollIntoView({ behavior: 'smooth', block: 'center' })
    onTargetConsumed?.()
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [initialSelected, creators.length])

  useEffect(() => {
    if (selected === null) {
      setDetail(null)
      return
    }
    api
      .creatorDetail(selected)
      .then(setDetail)
      .catch((e) => setError(String(e)))
  }, [selected])

  const act = async (fn: () => Promise<unknown>): Promise<void> => {
    setBusy(true)
    setError('')
    try {
      await fn()
      await refresh()
      if (selected !== null) setDetail(await api.creatorDetail(selected).catch(() => null))
    } catch (e) {
      setError(String(e))
    } finally {
      setBusy(false)
    }
  }

  // "About this creator" as it is being typed. It saves when the box loses
  // focus, like a setting; the engine answers with the text as it stored it.
  const [about, setAbout] = useState('')
  const aboutNow = useRef<{ id: number; text: string; saved: string } | null>(null)
  useEffect(() => {
    setAbout(detail?.description ?? '')
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [detail?.creator_id, detail?.description])
  aboutNow.current = detail
    ? { id: detail.creator_id, text: about, saved: detail.description ?? '' }
    : null
  const saveAbout = async (): Promise<void> => {
    const now = aboutNow.current
    if (!now || now.text === now.saved) return
    try {
      const { description } = await api.setCreatorDescription(now.id, now.text)
      setDetail((d) => (d && d.creator_id === now.id ? { ...d, description } : d))
      if (aboutNow.current?.id === now.id && aboutNow.current.text === now.text) setAbout(description)
    } catch (e) {
      setError(String(e))
    }
  }
  // Leaving the page mid-sentence still saves what was typed.
  useEffect(
    () => () => {
      const now = aboutNow.current
      if (now && now.text !== now.saved) {
        void api.setCreatorDescription(now.id, now.text).catch(() => undefined)
      }
    },
    []
  )

  const knowledgeByType = (detail?.knowledge ?? []).reduce<
    Record<string, CreatorDetail['knowledge']>
  >((acc, k) => {
    ;(acc[k.knowledge_type] ??= []).push(k)
    return acc
  }, {})

  // Facts sitting there doing nothing: unconfirmed phrases and dormant items.
  const unusedCount = (detail?.knowledge ?? []).filter((k) => k.state !== 'active').length

  return (
    <div className="p-6 max-w-5xl mx-auto space-y-5">
      <div>
        <h2 className="text-xl font-bold">Creators</h2>
        <p className="text-sm text-muted mt-1">
          The app learns each creator over time — their channels, topics, running jokes and
          storylines — to pick and title clips better. Everything stays on this computer.
        </p>
      </div>

      {error && (
        <div className="bg-red-500/10 border border-red-500/30 text-red-400 text-sm rounded-lg px-4 py-2.5">
          {error}
        </div>
      )}

      {suggestions.length > 0 && (
        <div className="bg-surface border border-accent/40 rounded-xl p-4 space-y-3">
          <h3 className="font-semibold text-sm">
            Possible matches — are these the same creator?
          </h3>
          {suggestions.map((s, i) => (
            <div key={i} className="flex items-center gap-3 text-sm flex-wrap">
              <span className="font-medium">{s.creator_a.name}</span>
              <PlatformBadge platform={s.creator_a.platform} />
              <span className="text-muted">+</span>
              <span className="font-medium">{s.creator_b.name}</span>
              <PlatformBadge platform={s.creator_b.platform} />
              <button
                disabled={busy}
                onClick={() => act(() => api.mergeCreators(s.creator_b.id, s.creator_a.id))}
                className="ml-auto px-3 py-1 rounded-lg bg-accent/15 text-accent text-xs font-medium hover:bg-accent/25 disabled:opacity-50"
              >
                Link as same creator
              </button>
            </div>
          ))}
          <p className="text-xs text-muted">
            Linking combines their videos, stats and learned knowledge under one profile.
          </p>
        </div>
      )}

      {/* Columns by the page's own width, not the window's (Ask Clips
          Kitty's panel takes its share). */}
      <div className="@container">
      <div className="grid grid-cols-1 @3xl:grid-cols-5 gap-5">
        <div className="@3xl:col-span-2 space-y-2">
          {creators.length === 0 && (
            <p className="text-sm text-muted">
              No creators yet — process a video and its channel will appear here automatically.
            </p>
          )}
          {creators.map((c) => (
            // relative wrapper, not a nested button: the card is itself a
            // button, and a delete control inside it would be invalid markup
            // and swallow the card's own click.
            <div key={c.creator_id} className="relative group" data-creator={c.creator_id}>
              <button
                onClick={() => setSelected(c.creator_id === selected ? null : c.creator_id)}
                className={`w-full text-left bg-surface border rounded-xl p-4 pr-10 transition-colors ${
                  selected === c.creator_id
                    ? 'border-accent'
                    : 'border-raised/60 hover:border-raised'
                }`}
              >
                <div className="flex items-center gap-2 flex-wrap">
                  <span className="font-semibold">{c.display_name}</span>
                  {c.accounts.map((a) => (
                    <PlatformBadge key={a.account_id} platform={a.platform} />
                  ))}
                  {c.watched && (
                    <span
                      className="text-[10px] px-1.5 py-0.5 rounded font-medium uppercase bg-success/15 text-success"
                      title={t("A watched channel learns into this profile")}
                    >
                      Watched
                    </span>
                  )}
                </div>
                <p className="text-xs text-muted mt-1.5">
                  {c.videos} video{c.videos === 1 ? '' : 's'} · {c.clips} clip
                  {c.clips === 1 ? '' : 's'}
                  {c.avg_score != null && ` · avg score ${c.avg_score}`}
                </p>
              </button>
              <button
                disabled={busy}
                aria-label={`Delete ${c.display_name}`}
                title={
                  c.videos
                    ? `Delete this profile. Its ${c.videos} video(s) stay — they just lose their creator.`
                    : 'Delete this empty profile'
                }
                onClick={() => {
                  const tail = c.videos
                    ? `\n\n${c.videos} video(s) stay in your library — they just won't be attributed to anyone.`
                    : ''
                  if (
                    window.confirm(
                      `Delete the profile for ${c.display_name}?\n\nIts channels, learned knowledge, storylines and protected words are removed. No video or clip is deleted.${tail}`
                    )
                  ) {
                    void act(async () => {
                      await api.deleteCreator(c.creator_id)
                      if (selected === c.creator_id) setSelected(null)
                    })
                  }
                }}
                className="absolute top-3 right-3 p-1 rounded-md text-muted/50 opacity-0 group-hover:opacity-100 focus:opacity-100 hover:text-red-400 hover:bg-raised transition disabled:opacity-30"
              >
                <Trash />
              </button>
            </div>
          ))}
        </div>

        <div className="@3xl:col-span-3">
          {!detail ? (
            <p className="text-sm text-muted pt-2">
              Select a creator to see their channels and what the app has learned.
            </p>
          ) : (
            <div className="bg-surface border border-raised/60 rounded-xl p-5 space-y-5">
              <div className="flex items-start justify-between gap-3">
                <div>
                  <h3 className="font-bold text-lg">{detail.display_name}</h3>
                  {detail.aliases.length > 1 && (
                    <p className="text-xs text-muted mt-0.5">
                      Also known as: {detail.aliases.filter((a) => a !== detail.display_name).join(', ')}
                    </p>
                  )}
                </div>
                <label className="flex items-center gap-2 text-xs text-muted shrink-0 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={!!detail.learning_enabled}
                    disabled={busy}
                    onChange={(e) => {
                      const enabled = e.target.checked
                      void act(async () => {
                        await api.setCreatorLearning(detail.creator_id, enabled)
                        if (
                          !enabled &&
                          window.confirm(
                            `Learning is now off for ${detail.display_name}. Also wipe everything already learned about them (knowledge, storylines, feedback history) to save space? This can't be undone.`
                          )
                        ) {
                          await api.wipeCreatorMemory(detail.creator_id)
                        }
                      })
                    }}
                  />
                  Learning enabled
                </label>
              </div>

              <div>
                <div className="flex items-baseline justify-between gap-2 mb-2">
                  <label htmlFor="creator-about" className="text-sm font-semibold">
                    {t('About this creator')}
                  </label>
                  {about.length >= ABOUT_MAX - 100 && (
                    <span className="text-[11px] text-muted tabular-nums">
                      {about.length} / {ABOUT_MAX}
                    </span>
                  )}
                </div>
                <textarea
                  id="creator-about"
                  className="input text-sm resize-y"
                  rows={3}
                  maxLength={ABOUT_MAX}
                  value={about}
                  onChange={(e) => setAbout(e.target.value)}
                  onBlur={() => void saveAbout()}
                  title={t(
                    'Tell the AI who this creator is: what their videos are about and which moments matter. Example: "Plays horror games with two friends. The best moments are the jump scares." The AI reads it as background when it picks clips and writes titles. It stays on this PC, unless you use cloud AI with your own key: then it is sent to that provider with the rest of the request.'
                  )}
                />
              </div>

              <div>
                <h4 className="text-sm font-semibold mb-2">Default branding</h4>
                <div className="flex items-center gap-2 flex-wrap">
                  <select
                    className="input !w-56 !py-1.5 text-sm"
                    value={detail.default_branding_id ?? ''}
                    disabled={busy}
                    onChange={(e) => {
                      const v = e.target.value ? Number(e.target.value) : null
                      void act(() => api.setCreatorBranding(detail.creator_id, v))
                    }}
                  >
                    <option value="">None</option>
                    {brandingProfiles.map((p) => (
                      <option key={p.id} value={p.id}>
                        {p.name}
                      </option>
                    ))}
                  </select>
                  {!wmCreating && (
                    <button
                      className="btn-ghost !py-1 text-xs"
                      onClick={() => {
                        setWmCreating(true)
                        setWmName(`${detail.display_name} branding`)
                        setWmConfig({ ...DEFAULT_WATERMARK, text: `@${detail.display_name}` })
                      }}
                    >
                      + New branding
                    </button>
                  )}
                  <span className="text-[11px] text-muted">
                    auto-applied to this creator’s videos
                  </span>
                </div>

                {wmCreating && (
                  <div className="mt-3 border border-raised/60 rounded-lg p-3 space-y-2">
                    <input
                      className="input !py-1.5 text-sm !w-64"
                      value={wmName}
                      placeholder={t("Profile name")}
                      onChange={(e) => setWmName(e.target.value)}
                    />
                    <WatermarkControls
                      config={wmConfig}
                      onChange={(patch) => setWmConfig((c) => ({ ...c, ...patch }))}
                    />
                    <div className="flex items-center gap-2">
                      <button
                        className="btn-accent !py-1.5"
                        disabled={busy}
                        onClick={() =>
                          act(async () => {
                            const { id } = await api.createBranding(wmName || 'Branding', wmConfig)
                            await api.setCreatorBranding(detail.creator_id, id)
                            loadBranding()
                            setWmCreating(false)
                          })
                        }
                      >
                        Create &amp; assign
                      </button>
                      <button className="text-xs text-muted hover:text-ink" onClick={() => setWmCreating(false)}>
                        Cancel
                      </button>
                    </div>
                  </div>
                )}
              </div>

              <div>
                <h4 className="text-sm font-semibold mb-2">Channels</h4>
                <div className="space-y-1.5">
                  {detail.accounts.map((a) => (
                    <div key={a.account_id} className="flex items-center gap-2 text-sm">
                      <PlatformBadge platform={a.platform} />
                      <span>{a.username}</span>
                      {detail.accounts.length > 1 && (
                        <button
                          disabled={busy}
                          onClick={() => act(() => api.splitCreatorAccount(a.account_id))}
                          className="ml-auto text-xs text-muted hover:text-red-400"
                          title={t("Detach this channel into its own profile")}
                        >
                          Detach
                        </button>
                      )}
                    </div>
                  ))}
                </div>
                <form
                  className="flex items-center gap-2 mt-3"
                  onSubmit={(e) => {
                    e.preventDefault()
                    if (!addChannel.trim()) return
                    void act(() =>
                      api.addCreatorAccount(detail.creator_id, addPlatform, addChannel.trim())
                    ).then(() => setAddChannel(''))
                  }}
                >
                  <select
                    value={addPlatform}
                    onChange={(e) => setAddPlatform(e.target.value)}
                    className="bg-base border border-raised rounded-lg px-2 py-1.5 text-xs"
                    aria-label={t("Platform of the channel to add")}
                  >
                    <option value="youtube">YouTube</option>
                    <option value="twitch">Twitch</option>
                    <option value="kick">Kick</option>
                  </select>
                  <input
                    value={addChannel}
                    onChange={(e) => setAddChannel(e.target.value)}
                    placeholder={t("Add another channel (exact name)")}
                    className="flex-1 bg-base border border-raised rounded-lg px-3 py-1.5 text-xs"
                    aria-label={t("Channel name to add")}
                  />
                  <button
                    type="submit"
                    disabled={busy || !addChannel.trim()}
                    className="px-3 py-1.5 rounded-lg bg-accent/15 text-accent text-xs font-medium hover:bg-accent/25 disabled:opacity-50"
                  >
                    Add
                  </button>
                </form>
                <p className="text-[11px] text-muted mt-1.5">
                  Use this when the same creator has a channel the app didn&apos;t connect
                  automatically. Their future videos will land on this profile.
                </p>
              </div>

              {detail.events.length > 0 && (
                <div>
                  <h4 className="text-sm font-semibold mb-2">Storylines &amp; events</h4>
                  <div className="space-y-1.5">
                    {detail.events.map((ev) => (
                      <div key={ev.event_id} className="flex items-center gap-2 text-sm">
                        <span
                          className={`text-[10px] px-1.5 py-0.5 rounded font-medium ${EVENT_CHIP[ev.status] ?? 'bg-raised text-muted'}`}
                        >
                          {ev.status.replace('_', ' ')}
                        </span>
                        <span>{ev.event_name}</span>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              <div>
                <h4 className="text-sm font-semibold mb-2">Learned knowledge</h4>
                {detail.knowledge.length === 0 ? (
                  <p className="text-xs text-muted">
                    Nothing yet — knowledge builds up as this creator&apos;s videos are processed.
                  </p>
                ) : (
                  <div className="space-y-3">
                    <p className="text-[11px] text-muted -mt-1">
                      A catchphrase has to actually repeat before it counts, and anything they
                      stop saying goes dormant. Greyed-out entries aren&apos;t used for scoring or
                      titles.{' '}
                      {unusedCount > 0 && (
                        <button
                          disabled={busy}
                          onClick={() => {
                            if (
                              window.confirm(
                                `Forget ${unusedCount} unused entr${unusedCount === 1 ? 'y' : 'ies'} for ${detail.display_name}?\n\nThese are phrases heard only once and facts they've stopped mentioning — none of them affect your clips today. Anything they say again is relearned.`
                              )
                            ) {
                              void act(() => api.clearUnusedKnowledge(detail.creator_id))
                            }
                          }}
                          className="text-accent hover:underline disabled:opacity-50"
                        >
                          Forget the {unusedCount} unused.
                        </button>
                      )}
                    </p>
                    {Object.entries(knowledgeByType).map(([type, items]) => (
                      <div key={type}>
                        <p className="text-xs text-muted font-medium mb-1">
                          {KNOWLEDGE_LABELS[type] ?? type}
                        </p>
                        <div className="space-y-1">
                          {items!.map((k) => {
                            const chip = STATE_CHIP[k.state]
                            return (
                              <div
                                key={k.knowledge_id}
                                className="flex items-center gap-2 text-sm"
                              >
                                <span className={`flex-1 ${chip ? 'text-muted' : ''}`}>
                                  {k.information}
                                </span>
                                {k.times_seen > 1 && (
                                  <span
                                    className="text-[10px] text-muted tabular-nums shrink-0"
                                    title={`Heard ${k.times_seen} times across this creator's videos`}
                                  >
                                    {k.times_seen}×
                                  </span>
                                )}
                                {chip && (
                                  <span
                                    className={`text-[10px] px-1.5 py-0.5 rounded font-medium shrink-0 ${chip.className}`}
                                    title={chip.title}
                                  >
                                    {chip.label}
                                  </span>
                                )}
                                <button
                                  disabled={busy}
                                  onClick={() =>
                                    act(() =>
                                      api.deleteCreatorKnowledge(detail.creator_id, k.knowledge_id)
                                    )
                                  }
                                  className="text-xs text-muted hover:text-red-400"
                                  title={t("Delete — this fact is wrong")}
                                  aria-label={`Delete learned fact: ${k.information}`}
                                >
                                  <Trash />
                                </button>
                              </div>
                            )
                          })}
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </div>

              <div className="pt-1 border-t border-raised/60">
                <button
                  disabled={busy}
                  onClick={() => {
                    if (
                      window.confirm(
                        `Wipe everything learned about ${detail.display_name} from this computer — knowledge, storylines and feedback history? The profile, videos and clips stay. This can't be undone.`
                      )
                    ) {
                      void act(() => api.wipeCreatorMemory(detail.creator_id))
                    }
                  }}
                  className="text-xs text-muted hover:text-red-400 transition-colors"
                >
                  <Trash className="mr-1.5" />
                  Wipe learned memory for this creator
                </button>
                {/* Removing the profile itself. Videos and clips are only
                    unlinked, never deleted — say so in the prompt, and say
                    how many, so tidying the list can't feel risky. */}
                <button
                  disabled={busy}
                  onClick={() => {
                    const stats = creators.find((c) => c.creator_id === detail.creator_id)
                    const vids = stats?.videos ?? 0
                    const tail = vids
                      ? `\n\n${vids} video(s) stay in your library — they just won't be attributed to anyone.`
                      : ''
                    if (
                      window.confirm(
                        `Delete the profile for ${detail.display_name}?\n\nIts channels, learned knowledge, storylines and protected words are removed. No video or clip is deleted.${tail}`
                      )
                    ) {
                      void act(async () => {
                        await api.deleteCreator(detail.creator_id)
                        setSelected(null)
                      })
                    }
                  }}
                  className="ml-4 text-xs text-muted hover:text-red-400 transition-colors"
                >
                  <Trash className="mr-1.5" />
                  Delete this creator
                </button>
              </div>

              <div>
                <h4 className="text-sm font-semibold mb-1">Your preferences for this creator</h4>
                {detail.preferences ? (
                  <p className="text-xs text-muted">
                    Active — based on {detail.preferences.signals} of your exports/edits, clip
                    scoring now leans toward what you keep
                    {detail.preferences.preferred_duration != null &&
                      ` (you tend to keep ~${Math.round(detail.preferences.preferred_duration)}s clips)`}
                    .
                  </p>
                ) : (
                  <p className="text-xs text-muted">
                    Not enough data yet — as you export and edit clips, scoring will learn what
                    works for this creator.
                  </p>
                )}
              </div>
            </div>
          )}
        </div>
      </div>
      </div>
    </div>
  )
}
