import { useEffect, useRef, useState } from 'react'
import { api } from '../../lib/api'
import type { BrandingProfile, CaptionStyle, JobOptions, PipelineChoice, SportOption } from '../../lib/types'
import CaptionStyleControls, { DEFAULT_CAPTION_STYLE } from '../CaptionStyleControls'
import SportFields from '../SportFields'
import { sportForVertical, startingSport, useSports, verticalSports, verticalValue } from '../../lib/sports'
import { pickBranding, watermarkSelection } from '../../lib/branding'
import { useEditPlugins, usePipelines, useStepPlugins } from '../../lib/plugins'
import {
  MOMENT_STEPS,
  editPatch,
  editPostingLines,
  hasSteps,
  stepPostingLines,
  stepsPatch,
  usableFor
} from '../../lib/steps'
import { t } from '../../lib/i18n'
import MaxClipsField, { cleanMaxClips, maxClipsApplies } from './MaxClipsField'

/** Settings for ONE queued video, or for every video a watched channel posts.
 *
 *  Every queued job carries its own snapshot of these options, so changing
 *  them here cannot reach any other video in the queue — that isolation is
 *  the whole reason the settings live on the job row rather than in the
 *  app-wide preferences the Generate bar writes to.
 *
 *  Editable only while a video is still waiting. Once the worker has claimed
 *  it, changing the configuration halfway would render some of its clips one
 *  way and the rest another, so the running item shows its settings read-only.
 *
 *  One Save posts the whole panel. Caption style alone has eight fields, and
 *  a request per keystroke would be absurd.
 *
 *  Rate & understand and Suggest edits, like Pipeline, are chosen when a
 *  video is added; here they can only be kept or turned off. A watched
 *  channel (`channel`) has its options replaced on every save, so the kept
 *  choices are sent back each time.
 *
 *  The Library's Make clips again dialog used it too (that window was
 *  removed from the Clips page in KC), for a video's last settings: its Save queues the video (`saveLabel`), beside a Cancel, and
 *  with no Longform switch. When that video was made as one whole clip, the
 *  dialog shows a Whole video switch (`offerWhole`), to keep or turn off. */
export default function QueueItemSettings({
  job,
  onSaved,
  save: saveTo,
  heading = 'Settings for this video only',
  autoSave = false,
  channel,
  saveLabel = 'Save settings',
  savingLabel = 'Saving…',
  onCancel,
  noLongform = false,
  offerWhole = false
}: {
  job: { id: number; settings: JobOptions }
  onSaved: () => void
  /** Where the options go. A queued job by default; a watched channel passes
   *  its own, so both edit the same options through the same controls. */
  save?: (patch: Partial<JobOptions> & { clear?: string[] }) => Promise<unknown>
  heading?: string
  /** Save each change as it is made, with no Save button. For a watched
   *  channel, where a second Save button was one too many: captions were
   *  unticked, the other panel was saved, and clips came out with captions. */
  autoSave?: boolean
  /** A watched channel's publishing, and whether its preset makes Longform
   *  clips. Absent for a queued video. */
  channel?: {
    mode: 'off' | 'ask' | 'auto'
    max_posts: number
    presetLongform: boolean
    /** The preset's Longform mode, such as 'highlights' for Stream
     *  highlights: used when this channel's own settings have no Longform. */
    presetLongformMode?: string
  }
  /** The Save button's words, and its words while it works, in English
   *  (shown through t()), for a panel whose Save does more than save. */
  saveLabel?: string
  savingLabel?: string
  /** A Cancel button beside Save, for the panel in a dialog. */
  onCancel?: () => void
  /** No Longform switch: Make clips again makes the 9:16 clips again. */
  noLongform?: boolean
  /** A Whole video switch when these settings make the whole video one clip
   *  (a watched channel's Twitch clips are made so), to keep or turn off:
   *  Make clips again, so a setting the run would use is never hidden. */
  offerWhole?: boolean
}): JSX.Element {
  const s = job.settings ?? {}
  // Whole video: kept or turned off, as Pipeline is. With it on, the AI picks
  // no moments, so the switches that pick them go off when it's kept on, and
  // it goes off when one of them is turned on (the engine refuses the two
  // together). Only read with `offerWhole`, which only the dialog passes, and
  // never with autoSave: it isn't in the autosave key below.
  const wholeShown = offerWhole && Boolean(s.whole)
  const [whole, setWhole] = useState(Boolean(s.whole))
  const wholeOff = (): void => {
    if (wholeShown) setWhole(false)
  }
  const [captions, setCaptions] = useState(s.captions !== false)
  const [longClips, setLongClips] = useState(Boolean(s.long_clips))
  const [maxClips, setMaxClips] = useState<number | undefined>(cleanMaxClips(s.max_clips))
  const [podcast, setPodcast] = useState(Boolean(s.podcast))
  const [twoPeople, setTwoPeople] = useState(Boolean(s.two_people))
  const [verticalLive, setVerticalLive] = useState(Boolean(s.vertical_live))
  const [gamingScoring, setGamingScoring] = useState(Boolean(s.gaming_scoring))
  const [gaming, setGaming] = useState(Boolean(s.gaming))
  const [sport, setSport] = useState<SportOption | null>(s.sport ?? null)
  const sports = useSports() ?? []
  const [longform, setLongform] = useState(Boolean(s.longform))
  const [longformMode, setLongformMode] = useState(s.longform?.mode ?? 'short_clips')
  const [longformShorts, setLongformShorts] = useState(Boolean(s.longform?.shorts))
  // Max clips is for separate clips: not one whole-video clip, nor Longform
  // Highlights or Edited Stream, which make one long video. A watched
  // channel's preset counts when its own settings have no Longform (Stream
  // highlights is such a preset).
  const longformInUse = longform
    ? { mode: longformMode }
    : channel?.presetLongformMode
      ? { mode: channel.presetLongformMode }
      : null
  const maxClipsShown = maxClipsApplies({ whole: wholeShown && whole, longform: longformInUse })
  const [watermark, setWatermark] = useState(Boolean(s.watermark_profile_id))
  // The branding profile it was saved with; ticked anew, the one picked last on
  // the Dashboard. null: none was made yet, so there is nothing to burn in.
  const [brandings, setBrandings] = useState<BrandingProfile[] | null>(null) // null: no answer yet
  const [ownBranding, setOwnBranding] = useState(s.watermark_profile_id)
  const branding = brandings
    ? (pickBranding(brandings, ownBranding, watermarkSelection().profileId)?.id ?? null)
    : (ownBranding ?? watermarkSelection().profileId)
  useEffect(() => {
    api
      .branding()
      .then((list) => {
        setBrandings(list)
        // Its profile was deleted since: nothing is burned in any more.
        if (s.watermark_profile_id && !list.some((p) => p.id === s.watermark_profile_id)) setWatermark(false)
      })
      .catch(() => undefined)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])
  // A Marketplace pipeline is chosen when the video is added; here it can only
  // be kept or turned off, which the modes that pick moments their own way need.
  const [pipeline, setPipeline] = useState<PipelineChoice | null>(s.pipeline ?? null)
  const pipelineId = s.pipeline?.id
  const pipelineName = usePipelines()?.find((p) => p.id === pipelineId)?.name ?? pipelineId
  // Rate & understand, kept or turned off. Set from the settings as the panel
  // opens, so opening it never saves.
  const [stepsKept, setStepsKept] = useState(Boolean(s.rate?.length || s.understand?.length))
  // For the names on the switch and a plugin that has gone; never saved.
  const stepPlugins = useStepPlugins()
  // Suggest edits, kept or turned off, set the same way.
  const [editKept, setEditKept] = useState(Boolean(s.edit?.length))
  const editPlugins = useEditPlugins()
  const [style, setStyle] = useState<Required<CaptionStyle>>({
    ...DEFAULT_CAPTION_STYLE,
    ...(s.caption_style ?? {})
  })
  const [styleOpen, setStyleOpen] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [saved, setSaved] = useState(false)

  const setStyleField = <K extends keyof CaptionStyle>(key: K, value: CaptionStyle[K]): void =>
    setStyle((prev) => ({ ...prev, [key]: value }))

  const save = async (): Promise<void> => {
    setBusy(true)
    setError(null)
    try {
      // `clear` is how an option goes back OFF: an absent field means
      // "unchanged" on the server, so switching a toggle off has to say so.
      const clear: string[] = []
      const patch: Partial<JobOptions> & { clear?: string[] } = { captions }
      if (wholeShown) {
        if (whole) patch.whole = true
        else clear.push('whole')
      }
      if (longClips) patch.long_clips = true
      else clear.push('long_clips')
      // A hidden Max clips sends nothing: Longform Highlights is one video
      // built from every good moment, not from the top few.
      if (maxClips !== undefined && maxClipsShown) patch.max_clips = maxClips
      else clear.push('max_clips')
      if (podcast) patch.podcast = true
      else clear.push('podcast')
      if (twoPeople) patch.two_people = true
      else clear.push('two_people')
      if (verticalLive) patch.vertical_live = true
      else clear.push('vertical_live')
      if (verticalLive && gamingScoring && !sport) patch.gaming_scoring = true
      else clear.push('gaming_scoring')
      if (gaming) patch.gaming = true
      else clear.push('gaming', 'gaming_layout', 'gaming_remember')
      if (sport) patch.sport = sport
      else clear.push('sport')
      if (longform) patch.longform = { mode: longformMode, ...(longformShorts ? { shorts: true } : {}) }
      else clear.push('longform')
      // Left as it is when kept: the job already carries the checked choice.
      // A channel's options are replaced on every save, so it sends a kept one back.
      if (!pipeline) clear.push('pipeline')
      else if (channel) patch.pipeline = pipeline
      // Kept, a channel sends them back (its options are replaced); a queued
      // video leaves them as they are, like Pipeline.
      const steps = stepsPatch(s, stepsKept, Boolean(channel))
      Object.assign(patch, steps.patch)
      clear.push(...steps.clear)
      const edits = editPatch(s, editKept, Boolean(channel))
      Object.assign(patch, edits.patch)
      clear.push(...edits.clear)
      if (watermark && branding) patch.watermark_profile_id = branding
      else clear.push('watermark_profile_id')
      patch.caption_style = style
      patch.clear = clear
      await (saveTo ? saveTo(patch) : api.patchJob(job.id, patch))
      setSaved(true)
      setTimeout(() => setSaved(false), 2500)
      onSaved()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  // Saves a moment after the last change, so a burst of clicks is one save,
  // and only when something actually differs from what was last saved.
  const current = JSON.stringify([
    captions,
    longClips,
    maxClips,
    podcast,
    twoPeople,
    verticalLive,
    gamingScoring,
    gaming,
    sport,
    longform,
    longformMode,
    longformShorts,
    watermark,
    pipeline,
    stepsKept,
    editKept,
    style
  ])
  const lastSaved = useRef(current)
  useEffect(() => {
    if (!autoSave || current === lastSaved.current) return
    const id = setTimeout(() => {
      lastSaved.current = current
      void save()
    }, 500)
    return () => clearTimeout(id)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [autoSave, current])

  // Shown only, never saved: the kept plugins' names, any that can no longer
  // do their step, and what they change about a channel's posts.
  const nameOf = (id: string): string => stepPlugins?.find((p) => p.id === id)?.name ?? id
  const stepNames = [...new Set(MOMENT_STEPS.flatMap((step) => (s[step] ?? []).map((c) => nameOf(c.id))))]
  const stepsGone =
    stepPlugins === null
      ? []
      : [
          ...new Set(
            MOMENT_STEPS.flatMap((step) =>
              (s[step] ?? [])
                .filter((c) => !usableFor(stepPlugins, step).some((p) => p.id === c.id))
                .map((c) => nameOf(c.id))
            )
          )
        ]
  const postingLines = channel ? stepPostingLines(channel, s, t) : []
  const editNames = (s.edit ?? []).map((c) => editPlugins?.find((p) => p.id === c.id)?.name ?? c.id)
  const editGone =
    editPlugins === null
      ? []
      : (s.edit ?? []).filter((c) => !editPlugins.some((p) => p.id === c.id)).map((c) => c.id)
  const editLines = channel ? editPostingLines(channel, s, t) : []

  const toggle = (
    label: string,
    hint: string,
    checked: boolean,
    onChange: (v: boolean) => void,
    title: string,
    hidden = false,
    disabled = false
  ): JSX.Element | null =>
    hidden ? null : (
      <label
        className={`flex items-center gap-2 text-sm ${disabled ? 'opacity-50 cursor-not-allowed' : 'cursor-pointer'}`}
        title={title}
      >
        <input
          type="checkbox"
          className="size-4 accent-[#38BDF8]"
          disabled={disabled}
          checked={checked}
          onChange={(e) => onChange(e.target.checked)}
        />
        {t(label)} {hint && <span className="text-muted">{t(hint)}</span>}
      </label>
    )

  return (
    <div className="mt-3 pt-3 border-t border-raised/60 space-y-3">
      <p className="label">{t(heading)}</p>
      <div className="flex gap-x-5 gap-y-2 flex-wrap">
        {wholeShown &&
          toggle(
            'Whole video',
            '(one clip)',
            whole,
            (on) => {
              setWhole(on)
              if (on) {
                // The AI picks no moments: what picks them goes off.
                setLongClips(false)
                setTwoPeople(false)
                setLongform(false)
                setSport(null)
                setPipeline(null)
                setStepsKept(false)
                setEditKept(false)
              }
            },
            // Through t() here: toggle() shows its title as given.
            t(
              'Last time the whole video became one clip, with no moments picked by the AI. Leave it on to make that clip again with these settings, or turn it off to let the AI pick the best moments. 60s+, Sports, a pipeline and Marketplace plugins can’t be used with it, so turning one of them on turns this off.'
            )
          )}
        {toggle('Captions', '', captions, setCaptions, 'Burn captions into this video’s clips')}
        {toggle(
          '60s+',
          '(TikTok monetization)',
          longClips,
          (on) => {
            setLongClips(on)
            if (on) wholeOff()
          },
          'TikTok monetization requires videos over 1 minute. On: clips run 61-180s.'
        )}
        {toggle(
          'Longform',
          '(16:9 clips)',
          longform,
          (on) => {
            setLongform(on)
            if (on) {
              setTwoPeople(false)
              setVerticalLive(false)
              setGaming(false)
              setPipeline(null)
              setStepsKept(false)
              setEditKept(false)
              wholeOff()
            }
          },
          'Makes 16:9 clips for YouTube and X. Leave it off for 9:16 Shorts, from any video.',
          noLongform
        )}
        {toggle(
          'Vertical Live',
          '(already-vertical video)',
          verticalLive,
          (on) => {
            // Keeps the live's own 9:16 layout, so the options that reframe
            // or change the shape go off with it.
            setVerticalLive(on)
            if (on) {
              setPodcast(false)
              setTwoPeople(false)
              setLongform(false)
              setGaming(false)
            }
          },
          'Only for a video that is already vertical (9:16); leave it off to make 9:16 Shorts from a normal 16:9 video. A livestream that was already vertical when it was streamed: keeps its own 9:16 layout, no face tracking or reframing. For a watched channel, videos with no vertical version are skipped.'
        )}
        {toggle(
          'Podcast',
          '(multi-cam)',
          podcast,
          (on) => {
            setPodcast(on)
            if (on) {
              setVerticalLive(false)
              setGaming(false)
              setSport(null)
            }
          },
          'For multi-camera podcasts: each shot gets one steady crop on whoever is talking.'
        )}
        {toggle(
          'Two people',
          '(both on screen)',
          twoPeople,
          (on) => {
            // For regular videos, Podcast included: the other layouts go off.
            setTwoPeople(on)
            if (on) {
              setLongform(false)
              setVerticalLive(false)
              setGaming(false)
              setSport(null)
              wholeOff()
            }
          },
          'Keeps both people on screen, one above the other, instead of moving to whoever talks. Parts with one person, or two too close together, are framed as usual. With Podcast on as well, this decides the framing.',
          Boolean(channel?.presetLongform)
        )}
        {toggle(
          'Gaming / Reaction',
          '(split-screen)',
          gaming,
          (on) => {
            // Splits the webcam from the game: the other layout modes go off.
            setGaming(on)
            if (on) {
              setPodcast(false)
              setTwoPeople(false)
              setLongform(false)
              setVerticalLive(false)
              setSport(null)
            }
          },
          'Game streams and reaction videos: the streamer’s webcam and the game (or the video they’re reacting to) together. With no webcam, the game is shown alone.'
        )}
        {(sports.length > 0 || sport) &&
          toggle(
            'Sports',
            '(match)',
            Boolean(sport),
            (on) => {
              // A match is scored as a match: not as a podcast or a game stream.
              setSport(on ? (sport ?? startingSport(sports)) : null)
              if (on) {
                setPodcast(false)
                setTwoPeople(false)
                setGaming(false)
                setGamingScoring(false)
                setPipeline(null)
                wholeOff()
              }
            },
            'A match or a game (Soccer, Basketball): its moments from the crowd, the commentary and the scoreboard, one clip per moment, and a 9:16 crop that follows the play.'
          )}
        {s.pipeline &&
          toggle(
            'Pipeline',
            `(${pipelineName})`,
            Boolean(pipeline),
            (on) => {
              setPipeline(on ? (s.pipeline ?? null) : null)
              if (on) {
                setSport(null)
                setLongform(false)
                setGamingScoring(false)
                wholeOff()
              }
            },
            'A pipeline from the Marketplace picks this video’s moments. Sports, Gaming scoring and Longform pick them their own way, so turning one of them on turns the pipeline off.'
          )}
        {hasSteps(s) &&
          (channel?.presetLongform ? (
            <span className="text-sm text-muted">
              {t('Rate & understand')} · {t('Not used: this channel’s preset makes Longform clips.')}
            </span>
          ) : (
            toggle(
              'Rate & understand',
              `(${stepNames.join(', ')})`,
              stepsKept,
              (on) => {
                setStepsKept(on)
                if (on) {
                  setLongform(false) // the engine refuses the two together
                  wholeOff() // and these with a whole-video clip
                }
              },
              channel
                ? 'Marketplace plugins rate this channel’s moments or say what happens in them, as chosen for this channel. Here they can only be kept or turned off. Longform picks its moments its own way, so turning it on turns these off.'
                : 'Marketplace plugins rate this video’s moments or say what happens in them, as chosen when it was added. Here they can only be kept or turned off. Longform picks its moments its own way, so turning it on turns these off.'
            )
          ))}
        {Boolean(s.edit?.length) &&
          (channel?.presetLongform ? (
            <span className="text-sm text-muted">
              {t('Suggest edits')} · {t('Not used: this channel’s preset makes Longform clips.')}
            </span>
          ) : (
            toggle(
              'Suggest edits',
              `(${editNames.join(', ')})`,
              editKept,
              (on) => {
                setEditKept(on)
                if (on) {
                  setLongform(false) // the engine refuses the two together
                  wholeOff() // and these with a whole-video clip
                }
              },
              channel
                ? 'Marketplace plugins suggest edits for this channel’s clips, as chosen for this channel. Suggestions are kept with each clip; using one in the editor comes in a later update. Here they can only be kept or turned off. Longform makes its clips its own way, so turning it on turns these off.'
                : 'Marketplace plugins suggest edits for this video’s clips, as chosen when it was added. Suggestions are kept with each clip; using one in the editor comes in a later update. Here they can only be kept or turned off. Longform makes its clips its own way, so turning it on turns these off.'
            )
          ))}
        {toggle(
          'Watermark',
          '(branding)',
          watermark && branding !== null,
          (on) => {
            setWatermark(on)
            setOwnBranding(null)
          },
          branding === null
            ? t('Create a branding profile first: tick Watermark on the Dashboard.')
            : 'Burn your logo / channel handle into every clip of this video.',
          false,
          branding === null
        )}
      </div>

      {channel && gaming && (
        <p
          className="text-xs text-muted"
          title={t('To pick one, make clips of one of their videos, open a clip in the Editor, choose Layout… and tick Remember for this creator’s next videos.')}
        >
          {t('Uses the layout remembered for this creator, when there is one.')}
        </p>
      )}

      {stepsKept && !channel?.presetLongform && stepsGone.length + postingLines.length > 0 && (
        <div className="space-y-1">
          {stepsGone.map((name) => (
            <p key={name} className="text-xs text-error">
              {name}{' '}
              {t('isn’t installed and turned on any more. Turn off Rate & understand, or install it again.')}
            </p>
          ))}
          {postingLines.map((line) => (
            <p key={line} className="text-xs text-warn">
              {line}
            </p>
          ))}
        </div>
      )}

      {editKept && !channel?.presetLongform && editGone.length + editLines.length > 0 && (
        <div className="space-y-1">
          {editGone.map((name) => (
            <p key={name} className="text-xs text-error">
              {name} {t('isn’t installed and turned on any more. Turn off Suggest edits, or install it again.')}
            </p>
          ))}
          {editLines.map((line) => (
            <p key={line} className="text-xs text-warn">
              {line}
            </p>
          ))}
        </div>
      )}

      {sport && sports.length > 0 && (
        <div className="flex items-center gap-3 flex-wrap">
          <SportFields value={sport} sports={sports} onChange={setSport} noCrop={verticalLive} />
        </div>
      )}

      {verticalLive && (
        <div className="flex items-center gap-3 flex-wrap">
          <p className="label shrink-0">{t('Vertical Live content')}</p>
          <select
            className="input !w-72"
            value={verticalValue(sport) ?? (gamingScoring ? 'gaming' : 'standard')}
            onChange={(e) => {
              if (e.target.value.startsWith('sport:')) {
                // A sport is the Sports switch's match scoring, for a match streamed 9:16.
                setSport(sportForVertical(e.target.value, sport, sports))
                setPodcast(false)
                setGaming(false)
                setGamingScoring(false)
                setPipeline(null)
                wholeOff()
              } else {
                setSport(null)
                setGamingScoring(e.target.value === 'gaming')
                if (e.target.value === 'gaming') setPipeline(null)
              }
            }}
            aria-label={t('Vertical Live content')}
            title={t('Gaming / reaction: what you say counts as on any stream, and in-game moments (a kill streak, a boss going down, a goal) and the reactions to them add to it, from chat and your voice, even when you say little. Game characters and people in a video you watch aren’t taken for you.')}
          >
            <option value="standard">{t('Talking / IRL')}</option>
            <option value="gaming">{t('Gaming / reaction')}</option>
            {verticalSports(sports).map((s) => (
              <option key={s.value} value={s.value}>
                {t(s.label)}
              </option>
            ))}
          </select>
        </div>
      )}

      {longform && (
        <div className="flex items-center gap-3 flex-wrap">
          <p className="label shrink-0">{t('Longform output')}</p>
          <select
            className="input !w-64"
            value={longformMode}
            onChange={(e) => setLongformMode(e.target.value)}
            aria-label={t("Longform output type")}
          >
            <option value="short_clips">Short Clips (up to 60s, horizontal)</option>
            <option value="clips_140">Clips (up to 140s — X/Twitter)</option>
            <option value="highlights">Highlights (best-of, 8-20 min by quality)</option>
            <option value="edited_stream">Edited Stream (downtime removed)</option>
          </select>
          <label
            className="flex items-center gap-2 text-sm cursor-pointer"
            title={t(
              'Makes the vertical 9:16 Shorts of this video too, in the same run: the Shorts first, then the 16:9 output. The horizontal clips are marked 16:9.'
            )}
          >
            <input
              type="checkbox"
              className="size-4 accent-[#38BDF8]"
              checked={longformShorts}
              onChange={(e) => setLongformShorts(e.target.checked)}
            />
            {t('Also make 9:16 Shorts')}
          </label>
        </div>
      )}

      {maxClipsShown && (
        <div className="flex items-center gap-3 flex-wrap">
          <MaxClipsField value={maxClips} onChange={setMaxClips} />
        </div>
      )}

      <button
        className="btn-ghost"
        onClick={() => setStyleOpen(!styleOpen)}
        aria-expanded={styleOpen}
        disabled={!captions}
      >
        {t('Caption style')} {styleOpen ? '▾' : '▸'}
      </button>
      {styleOpen && captions && (
        <CaptionStyleControls idPrefix={`q${job.id}`} style={style} onChange={setStyleField} />
      )}

      <div className="flex items-center gap-3">
        {autoSave ? (
          <span className="text-xs text-muted">
            {busy ? t('Saving…') : t('Changes save as you make them.')}
          </span>
        ) : (
          <button className="btn-accent shrink-0" onClick={save} disabled={busy}>
            {busy ? t(savingLabel) : t(saveLabel)}
          </button>
        )}
        {onCancel && (
          <button className="btn-ghost shrink-0" onClick={onCancel} disabled={busy}>
            {t('Cancel')}
          </button>
        )}
        {saved && <span className="text-sm text-accent">{t('Saved')}</span>}
        {error && <span className="text-sm text-error">{error}</span>}
      </div>
    </div>
  )
}
