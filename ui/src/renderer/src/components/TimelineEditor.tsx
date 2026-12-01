import { useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react'
import { api } from '../lib/api'
import { t } from '../lib/i18n'
import type {
  CaptionLine,
  CaptionStyle,
  Clip,
  EditData,
  GamingSettings,
  HookStyle,
  LiveOverlay,
  PluginEdit,
  SpeakerTurn,
  TranslationPreview,
  UsedSuggestions,
  WatermarkConfig,
  Word
} from '../lib/types'
import FeatureBoundary from './FeatureBoundary'
import GamingLayoutEditor from './GamingLayoutEditor'
import EditSuggestions from './EditSuggestions'
import {
  ADDED,
  ALREADY,
  NOTHING_LEFT,
  TAKEN_BACK,
  applySuggestion,
  defaultEdit,
  fromApplied,
  marksAfterUndo,
  marksWithout,
  pushed,
  suggestionCards,
  takeBack,
  toggledWord,
  usedForRender,
  wordMuted as isWordMuted,
  withoutMarks,
  type ClipContext,
  type UseDelta,
  type UseMark
} from '../lib/editSuggestions'
import { applyTextEdits, type WordEdit } from '../lib/captionEdits'
import { PRESETS } from '../lib/gamingLayout'
import { compactEdits, fixSpeakers, groupWords, paintTurns, tagLines } from '../lib/speakerTurns'
import MultilingualExport from './MultilingualExport'
import { TEMPLATES, type TemplatePreset } from '../lib/templates'
import WatermarkControls, { DEFAULT_WATERMARK } from './WatermarkControls'
import {
  Badge,
  Ban,
  Chat,
  Check,
  Close,
  ExternalLink,
  Film,
  Folder,
  Keyboard,
  LayoutFrame,
  Note,
  Palette,
  Pencil,
  Refresh,
  Scissors,
  Sparkle,
  SubtitlesIcon,
  Trash,
  TrimEnd,
  TrimStart,
  TypeIcon,
  Undo as UndoIcon,
  YouTube as YouTubeIcon,
  Zap
} from './icons'
import CaptionStyleControls, { DEFAULT_CAPTION_STYLE } from './CaptionStyleControls'
import ColorControls from './ColorControls'
import EditChat from './EditChat'
import UploadPostPanel from './UploadPostPanel'
import YouTubePanel from './YouTubePanel'
import PublishedDiscordLinks from './PublishedDiscordLinks'
import { rememberYoutubeEnabled, youtubeEnabledSync, type YouTubeStatus } from '../lib/youtube'
import type { Provider, UploadPostStatus } from '../lib/uploadpost'

type Tab =
  | 'layout'
  | 'captions'
  | 'subtitles'
  | 'audio'
  | 'motion'
  | 'watermark'
  | 'color'
  | 'ai'
  | 'youtube'
  | 'uploadpost'
const TABS: { id: Tab; label: string; icon: JSX.Element }[] = [
  { id: 'layout', label: 'Layout & Framing', icon: <LayoutFrame size={13} /> },
  { id: 'captions', label: 'Captions', icon: <TypeIcon size={13} /> },
  { id: 'subtitles', label: 'Subtitles', icon: <SubtitlesIcon size={13} /> },
  { id: 'audio', label: 'Audio', icon: <Note size={13} /> },
  { id: 'motion', label: 'Effects', icon: <Zap size={13} /> },
  { id: 'watermark', label: 'Watermark', icon: <Badge size={13} /> },
  { id: 'color', label: 'Color', icon: <Palette size={13} /> },
  { id: 'ai', label: 'AI edit', icon: <Sparkle size={13} /> }
]

/** Appended only when YouTube publishing is switched on in Settings.
 *
 *  Kept OUT of TABS rather than filtered out of it, so that an install which
 *  never enables the feature renders exactly the tab strip it always had —
 *  no gap, no disabled entry, nothing to explain. */
const YOUTUBE_TAB: { id: Tab; label: string; icon: JSX.Element } = {
  id: 'youtube',
  label: 'YouTube',
  icon: <YouTubeIcon />
}

/** Appended only when Upload-Post is switched on AND a key is stored.
 *
 *  Same rule as the YouTube tab, for the same reason: an install that never
 *  brings an Upload-Post key renders the tab strip it always had. The key
 *  check matters as well as the toggle — a tab that can only say "not
 *  connected" is an advertisement, not a feature. */
const UPLOADPOST_TAB: { id: Tab; label: string; icon: JSX.Element } = {
  id: 'uploadpost',
  label: 'Publish',
  icon: <ExternalLink size={13} />
}

/** One step Undo can take back: the edit list as it was, or the speaker
 *  fixes as they were (null = as the clip was saved). A Use or Take it back
 *  of a suggested edit is one step: it also holds the layout as it was, and
 *  the Use mark Undo drops or puts back (lib/editSuggestions.ts). */
type Past = { edit: EditData; layout?: string; suggestion?: UseMark } | { speakers: SpeakerTurn[] | null }

/** Shorts finishing editor: trim / split / delete sections, mute sections or
 *  single words, volume + fades — all non-destructive. Edits are stored with
 *  the clip and applied by a re-render; the preview SIMULATES them on the
 *  current file (skips removed parts, mutes muted ones), so nothing renders
 *  until Apply.
 *
 *  All edit coordinates are seconds on the clip's ORIGINAL timeline. The
 *  preview file may already have earlier edits baked in, so playback times
 *  are mapped through the baked keep-ranges in both directions. */

type Range = [number, number]

const MIN_SEG = 0.25
const PAUSE_GAP = 0.6 // "tighten pauses" removes silences longer than this
const PAUSE_PAD = 0.12
const MAX_ZOOM = 8 // timeline zoom: 1x = whole clip fits, 8x = frame-accurate

// Words that commonly get Shorts age-restricted, demonetized or suppressed.
// "Censor" mutes their audio AND strips them from the burned captions —
// platform moderation reads both. Exact-token match after normalization.
const PROFANITY = new Set([
  'fuck', 'fucking', 'fucked', 'fucker', 'fuckin', 'motherfucker', 'motherfucking',
  'shit', 'shitty', 'bullshit', 'shits',
  'bitch', 'bitches', 'asshole', 'assholes',
  'dick', 'dickhead', 'pussy', 'cunt', 'cock',
  'bastard', 'whore', 'slut', 'hoe', 'hoes', 'tits', 'titties',
  'nigga', 'niggas', 'nigger', 'faggot', 'fag', 'retard', 'retarded',
  'goddamn', 'goddamnit'
])

const normToken = (w: string): string => w.toLowerCase().replace(/[^a-z]/g, '')

function isDefault(e: EditData, duration: number): boolean {
  const keep = e.keep ?? [[0, duration]]
  return (
    keep.length === 1 &&
    keep[0][0] < 0.05 &&
    keep[0][1] > duration - 0.05 &&
    e.mutes.length === 0 &&
    !e.mute_all &&
    Math.abs(e.volume - 1) < 0.01 &&
    e.fade_in === 0 &&
    e.fade_out === 0 &&
    Math.abs((e.speed ?? 1) - 1) < 0.01 &&
    !e.hook?.text &&
    !e.music?.path
  )
}

/** original-timeline -> baked-preview-file time (edits already rendered). */
function origToBaked(t: number, bakedKeep: Range[] | undefined): number {
  if (!bakedKeep) return t
  let offset = 0
  for (const [a, b] of bakedKeep) {
    if (t <= b) return offset + Math.max(0, t - a)
    offset += b - a
  }
  return offset
}

export function bakedToOrig(t: number, bakedKeep: Range[] | undefined): number {
  if (!bakedKeep) return t
  let offset = 0
  for (const [a, b] of bakedKeep) {
    if (t - offset <= b - a) return a + (t - offset)
    offset += b - a
  }
  return bakedKeep[bakedKeep.length - 1]?.[1] ?? t
}

/** ranges in `base` that are NOT covered by keep (i.e. removed). */
function removedRanges(keep: Range[], duration: number): Range[] {
  const out: Range[] = []
  let cursor = 0
  for (const [a, b] of keep) {
    if (a - cursor > 0.02) out.push([cursor, a])
    cursor = Math.max(cursor, b)
  }
  if (duration - cursor > 0.02) out.push([cursor, duration])
  return out
}

/** One line saying what a split clip's layout and webcam are. */
function describeSplit(g: GamingSettings, pending: boolean): string {
  const name = PRESETS[g.used_preset ?? g.preset ?? 'half']?.label ?? 'Split'
  const gameTop = g.order ? g.order === 'game_top' : g.cam_position === 'bottom'
  const camera = `${name}, ${gameTop ? 'game on top' : 'camera on top'}`
  const shown = g.game_fit === 'fill' ? 'zoomed to fill' : 'shown whole on a blur'
  const game = g.game_box ? `game area drawn by you, ${shown}` : `game ${shown}`
  if (g.by === 'user') {
    if (g.cam === null) return `No webcam: the game fills the screen (${game}).`
    return `Webcam set by you, ${camera}, ${game}.`
  }
  if (g.by === 'creator') return `Using the split saved for this creator, ${camera}.`
  if (pending || !g.layout) return 'The webcam is found when this clip renders.'
  if (!g.used_cam) return 'No webcam found: the game fills the screen. Set it by hand if there is one.'
  return `Webcam found automatically, ${camera}, ${game}.`
}

export default function TimelineEditor({
  clip,
  videoRef,
  onChanged,
  onPreview,
  onReloadClip,
  onLiveOverlay,
  onTranslationPreview,
  watermark,
  setWatermark,
  tabRequest,
  onActiveTabChange,
  isLandscape: propsIsLandscape,
  setIsLandscape
}: {
  clip: Clip
  videoRef: React.RefObject<HTMLVideoElement>
  onChanged: () => void
  onPreview: (url: string | null) => void
  onReloadClip?: () => void
  onLiveOverlay: (o: LiveOverlay | null) => void
  /** Subtitles tab: draw a translated language over the editor video. */
  onTranslationPreview: (p: TranslationPreview | null) => void
  watermark: WatermarkConfig | null
  setWatermark: (w: WatermarkConfig | null) => void
  /** Lets the editor header open a tab. `n` increments on every press so
   *  clicking the same button twice still re-opens it; activeTab lives here,
   *  and lifting it out just for one button would be a lot of plumbing. */
  tabRequest?: { tab: Tab; n: number }
  onActiveTabChange?: (tab: string) => void
  isLandscape?: boolean
  setIsLandscape?: (l: boolean) => void
}): JSX.Element {
  const duration = clip.end_s - clip.start_s
  const baked = useMemo<EditData | null>(() => clip.render_opts?.edit ?? null, [clip.id])
  const [edit, setEdit] = useState<EditData>(() => ({
    ...defaultEdit(duration),
    ...(clip.render_opts?.edit ?? {})
  }))
  // What Undo steps back through, in the order it was done: the edit list
  // (cuts, mutes, volume...) and the speaker fixes share it, so Ctrl+Z
  // always takes back the last thing, whichever kind it was.
  const [history, setHistory] = useState<Past[]>([])
  // The suggested edits used in this session, by id: what each Use added,
  // in seconds of the clip. Kept outside the Undo history, so its 30-step
  // cap can't lose one; Undo of the Use drops it, and Reset drops them all.
  // Apply sends them, so the clip records which suggestions it now has.
  const [uses, setUses] = useState<Record<string, UseDelta>>({})
  const [words, setWords] = useState<Word[]>([])
  // Whether api.clipWords has answered for this clip. Until it has, a
  // suggested mute can't hide its words in the captions, so its Use waits.
  const [wordsRead, setWordsRead] = useState(false)
  const [captionBase, setCaptionBase] = useState<CaptionLine[] | null>(null)
  const [playhead, setPlayhead] = useState(0) // original-timeline seconds
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  // Layout override: Auto = the AI decides (tracking/letterbox), Letterbox =
  // force the full frame on a blurred backdrop, Center = static center crop.
  const storedCrop = clip.render_opts?.crop ?? 'track'
  const [layout, setLayout] = useState<string>(storedCrop)
  const isLandscape = propsIsLandscape !== undefined ? propsIsLandscape : !!clip.render_opts?.profile
  // Vertical Live keeps the live's own 9:16 layout: there is no crop to
  // choose, so the Layout buttons would do nothing.
  const isVerticalLive = !!clip.render_opts?.vertical_live
  // Gaming / Reaction split (gaming/run.py): the webcam in one half, the game
  // or the video being reacted to in the other. null = not a split clip.
  const storedGaming: GamingSettings | null = clip.render_opts?.gaming ?? null
  const [gaming, setGaming] = useState<GamingSettings | null>(storedGaming)
  const [gamingOpen, setGamingOpen] = useState(false)
  const [rememberGaming, setRememberGaming] = useState(false)
  // Caption style (font/size/colour/position) for THIS clip.
  const storedStyle: Required<CaptionStyle> = {
    ...DEFAULT_CAPTION_STYLE,
    ...(clip.render_opts?.caption_style ?? {})
  }
  if (clip.render_opts?.gaming?.caption_y !== undefined) {
    storedStyle.caption_y = clip.render_opts.gaming.caption_y
  }
  const [captionStyle, setCaptionStyle] = useState<Required<CaptionStyle>>(storedStyle)
  // Whether this clip burns captions: its own switch, else the choice of the
  // job that made it (core/pipeline.py captions_on, #128).
  const storedCaptionsOn =
    (clip.render_opts?.captions ?? clip.render_opts?.job_captions ?? true) !== false
  const [captionsOn, setCaptionsOn] = useState(storedCaptionsOn)
  // Which editing panel is open (CapCut-style tabs replace the old stack).
  const [activeTab, setActiveTab] = useState<Tab>('captions')
  // Read synchronously from the localStorage mirror so the FIRST paint is
  // already right. Asking the API first would flash a YouTube tab in and out
  // of the strip on every editor open for people who have it switched off.
  const [ytEnabled, setYtEnabled] = useState(youtubeEnabledSync())
  const [ytStatus, setYtStatus] = useState<YouTubeStatus | null>(null)
  const [upStatus, setUpStatus] = useState<UploadPostStatus | null>(null)
  const [wsStatus, setWsStatus] = useState<UploadPostStatus | null>(null)
  // WoopSocial is the one Clips Kitty leads with; Upload-Post is the
  // alternative for anyone who needs what it does that WoopSocial does not.
  const [provider, setProvider] = useState<Provider>('woopsocial')
  // Both, not just the toggle: a tab that can only say 'not connected'
  // is an advertisement rather than a feature.
  const upReady = Boolean(upStatus?.enabled && upStatus?.has_key)
  const wsReady = Boolean(wsStatus?.enabled && wsStatus?.has_key)
  // The tab appears if EITHER provider is set up.
  const publishReady = upReady || wsReady
  const activeStatus = provider === 'woopsocial' ? wsStatus : upStatus
  const [tightening, setTightening] = useState(false)
  const [tightenNote, setTightenNote] = useState('')

  const updatePreviewRef = useRef<((overrides?: {
    gaming?: GamingSettings | null
    captionStyle?: Required<CaptionStyle>
    watermark?: WatermarkConfig | null
    layout?: string
    profile?: string | null
    clearProfile?: boolean
  }) => Promise<void>) | null>(null)

  const applyTemplateToEditor = (tmpl: TemplatePreset): void => {
    let nextGaming: GamingSettings | null = null
    let nextLayout = layout
    const isTargetLandscape = tmpl.renderOpts.profile === 'landscape' || tmpl.format === 'longform'
    setIsLandscape?.(isTargetLandscape)
    if (tmpl.renderOpts.gaming) {
      nextGaming = {
        ...(gaming ?? storedGaming ?? {}),
        ...tmpl.renderOpts.gaming,
        by: 'user'
      }
      setGaming(nextGaming)
    } else if (isTargetLandscape) {
      nextLayout = 'center'
      setLayout('center')
      setGaming(null)
    }
    const nextStyle = tmpl.renderOpts.caption_style
      ? { ...captionStyle, ...tmpl.renderOpts.caption_style }
      : captionStyle
    if (tmpl.renderOpts.caption_style) {
      setCaptionStyle(nextStyle)
    }
    const nextWm = tmpl.renderOpts.watermark !== undefined ? tmpl.renderOpts.watermark : watermark
    if (tmpl.renderOpts.watermark !== undefined) {
      setWatermark(nextWm)
    }
    setNotice(`Applied ${tmpl.name} — rendering instant preview…`)
    updatePreviewRef.current?.({
      gaming: nextGaming,
      layout: nextLayout,
      captionStyle: nextStyle,
      watermark: nextWm,
      profile: isTargetLandscape ? 'landscape' : null,
      clearProfile: !isTargetLandscape
    })
  }

  // Leaving the Subtitles tab must take its preview off the video with it.
  // The panel unmounts on a tab switch, so its own cleanup can no longer
  // reach the editor — without this the translated captions stay painted
  // over the video while you are editing the ENGLISH ones, and, because a
  // translation preview outranks the pending-edit overlay, they also hide
  // the caption changes you are making. Nothing is written either way; it
  // was always only the preview that was wrong.
  useEffect(() => {
    if (activeTab !== 'subtitles') onTranslationPreview(null)
  }, [activeTab])
  useEffect(() => () => onTranslationPreview(null), [])
  useEffect(() => {
    onActiveTabChange?.(activeTab)
  }, [activeTab, onActiveTabChange])
  // Watermark / branding for THIS clip — state lifted to EditorModal so the
  // live draggable overlay on the preview and these controls stay in sync.
  const storedWatermark = clip.render_opts?.watermark ?? null
  // What a click on a transcript word does: mute it; with "Edit caption text"
  // ON, open a text box to retype it; with "Fix speakers" ON, switch who says
  // it. One value, so only one of the two can be on.
  const [wordMode, setWordMode] = useState<'mute' | 'text' | 'speaker'>('mute')
  const [wordEdits, setWordEdits] = useState<WordEdit[]>([])
  const [editingWord, setEditingWord] = useState<{ i: number; value: string } | null>(null)
  // Whether the open word box has already been closed, kept or not: the
  // blur that can follow as it goes must not keep the word a second time.
  const wordBoxDone = useRef(false)
  // Fix speakers: what a person has said about who is talking, as the list
  // of statements the render lays over what it heard (speaker_edits).
  // null = as the clip was saved.
  const [speakerEdits, setSpeakerEdits] = useState<SpeakerTurn[] | null>(null)
  const lastSpeakerWord = useRef<number | null>(null)
  // Draft preview: when set, the video element shows a low-res render with
  // ALL edits baked in — live simulation must be off (it would double-apply).
  const [draftEditJson, setDraftEditJson] = useState<string | null>(null)
  const barRef = useRef<HTMLDivElement>(null)
  const dragging = useRef<'start' | 'end' | null>(null)
  // Timeline zoom: the bar grows to zoom × the container width inside a
  // horizontal scroller, so 1 pixel covers less time — precise trims/splits.
  const [zoom, setZoom] = useState(1)
  const scrollRef = useRef<HTMLDivElement>(null)
  const pendingScroll = useRef<number | null>(null)
  const [scrollW, setScrollW] = useState(600) // container width, for tick spacing

  const keep: Range[] = edit.keep ?? [[0, duration]]
  const removed = removedRanges(keep, duration)
  const bakedRemoved = baked?.keep ? removedRanges(baked.keep, duration) : []

  useEffect(() => {
    setEdit({ ...defaultEdit(duration), ...(clip.render_opts?.edit ?? {}) })
    setHistory([])
    setUses({})
    setNotice('')
    setDraftEditJson(null)
    setLayout(clip.render_opts?.crop ?? 'track')
    setGaming(clip.render_opts?.gaming ?? null)
    setGamingOpen(false)
    setRememberGaming(false)
    const nextStyle: Required<CaptionStyle> = {
      ...DEFAULT_CAPTION_STYLE,
      ...(clip.render_opts?.caption_style ?? {})
    }
    if (clip.render_opts?.gaming?.caption_y !== undefined) {
      nextStyle.caption_y = clip.render_opts.gaming.caption_y
    }
    setCaptionStyle(nextStyle)
    setWordEdits([])
    // A box left open on the clip before keeps nothing on this one.
    wordBoxDone.current = true
    setEditingWord(null)
    setSpeakerEdits(null)
    lastSpeakerWord.current = null
    setZoom(1)
    onPreview(null)
    setWordsRead(false)
    api
      .clipWords(clip.id)
      .then((r) => {
        setWords(r.words)
        setWordsRead(true)
      })
      .catch(() => setWords([]))
    api
      .captions(clip.id)
      .then((r) => setCaptionBase(r.lines))
      .catch(() => setCaptionBase(null))
  }, [clip.id])

  // ---- preview simulation: skip newly-removed sections, mute new mutes ----
  // Runs on requestAnimationFrame, not timeupdate: timeupdate only fires a
  // few times per second, which sails right past a 0.3s muted word — the
  // mute would never audibly engage in the preview.
  const draftActive = draftEditJson !== null

  // Live edit state read by the animation loop through refs, so the loop is
  // set up ONCE per clip — not torn down and recreated on every trim-drag
  // frame (that churn was what froze the video while trimming).
  const editRef = useRef(edit)
  const removedRef = useRef(removed)
  const bakedRemovedRef = useRef(bakedRemoved)
  const scrubbing = useRef(false) // suppress auto-skip while seeking/dragging
  const scrubDrag = useRef(false) // true while dragging the playhead
  const [showKeys, setShowKeys] = useState(false)
  useEffect(() => {
    editRef.current = edit
    removedRef.current = removed
    bakedRemovedRef.current = bakedRemoved
  })

  useEffect(() => {
    const el = videoRef.current
    if (!el) return
    if (draftActive) {
      el.playbackRate = 1
      return
    }
    let raf = 0
    let lastShown = -1
    const tick = (): void => {
      raf = requestAnimationFrame(tick)
      const e = editRef.current
      const tOrig = bakedToOrig(el.currentTime, baked?.keep)
      if (Math.abs(tOrig - lastShown) > 0.03) {
        lastShown = tOrig
        setPlayhead(tOrig)
      }
      // Skip over removed sections ONLY while genuinely playing and not while
      // the user is scrubbing/dragging — otherwise it fights manual seeks.
      if (!el.paused && !scrubbing.current && !dragging.current) {
        for (const [a, b] of removedRef.current) {
          const alreadyBaked = bakedRemovedRef.current.some(([x, y]) => a >= x - 0.05 && b <= y + 0.05)
          if (!alreadyBaked && tOrig > a + 0.02 && tOrig < b - 0.02) {
            el.currentTime = origToBaked(Math.min(b + 0.02, duration), baked?.keep)
            return
          }
        }
      }
      const inNewMute =
        e.mutes.some(([a, b]) => tOrig >= a - 0.02 && tOrig <= b + 0.02) &&
        !(baked?.mutes ?? []).some(([a, b]) => tOrig >= a && tOrig <= b)
      el.muted = e.mute_all || inNewMute
      if (!el.muted) el.volume = Math.max(0, Math.min(1, e.volume))
      el.playbackRate = Math.max(0.25, (e.speed ?? 1) / (baked?.speed ?? 1))
    }
    raf = requestAnimationFrame(tick)
    return () => {
      cancelAnimationFrame(raf)
      el.muted = false
      el.volume = 1
      el.playbackRate = 1
    }
  }, [baked, duration, videoRef, draftActive])

  const push = (next: EditData): void => {
    setHistory((h) => pushed<Past>(h, { edit }))
    setEdit(next)
  }
  /** A Use or Take it back of a suggested edit: the edit list, and the
   *  layout when it changes it, as one Undo step that also holds the
   *  suggestion's mark. A step that didn't change the layout doesn't hold
   *  it, so its Undo never takes back a layout chosen by hand since. */
  const pushSuggestion = (next: EditData, nextLayout: string, mark: UseMark): void => {
    const step: Past = nextLayout !== layout ? { edit, layout, suggestion: mark } : { edit, suggestion: mark }
    setHistory((h) => pushed<Past>(h, step))
    setEdit(next)
    setLayout(nextLayout)
  }
  const undo = (): void => {
    setHistory((h) => {
      if (h.length === 0) return h
      const last = h[h.length - 1]
      if ('edit' in last) {
        setEdit(last.edit)
        if (last.layout !== undefined) setLayout(last.layout)
        if (last.suggestion) {
          const mark = last.suggestion
          setUses((u) => marksAfterUndo(u, mark))
        }
      } else setSpeakerEdits(last.speakers)
      return h.slice(0, -1)
    })
  }

  const seekOrig = (t: number, hold = false): void => {
    const el = videoRef.current
    if (!el) return
    const clamped = Math.max(0, Math.min(duration, t))
    scrubbing.current = true // keep the auto-skip from yanking the playhead back
    el.currentTime = origToBaked(clamped, baked?.keep)
    setPlayhead(clamped)
    if (!hold) window.setTimeout(() => (scrubbing.current = false), 250)
  }

  // ---- scrubbing: press and DRAG anywhere on the timeline to move through
  // the video (not just click). Pointer capture keeps it tracking even when
  // the cursor leaves the bar.
  const timeFromX = (clientX: number): number => {
    const rect = barRef.current?.getBoundingClientRect()
    if (!rect) return playhead
    return Math.max(0, Math.min(duration, ((clientX - rect.left) / rect.width) * duration))
  }
  const startScrub = (e: React.PointerEvent): void => {
    if (dragging.current) return // a trim handle owns this gesture
    scrubDrag.current = true
    e.currentTarget.setPointerCapture(e.pointerId)
    seekOrig(timeFromX(e.clientX), true)
  }
  const moveScrub = (e: React.PointerEvent): void => {
    if (!scrubDrag.current) return
    seekOrig(timeFromX(e.clientX), true)
  }
  const endScrub = (): void => {
    if (!scrubDrag.current) return
    scrubDrag.current = false
    window.setTimeout(() => (scrubbing.current = false), 150)
  }

  const fmt = (t: number): string =>
    `${Math.floor(t / 60)}:${String(Math.floor(t % 60)).padStart(2, '0')}.${Math.floor((t % 1) * 10)}`

  // ---- timeline zoom -------------------------------------------------------
  /** Zoom so the given original-timeline moment stays under the same pixel
   *  (like CapCut: Ctrl+scroll zooms around the cursor, buttons around the
   *  playhead). The scroll correction applies after React lays out the new
   *  bar width. */
  const zoomTo = (next: number, focusT?: number): void => {
    const clamped = Math.max(1, Math.min(MAX_ZOOM, next))
    const sc = scrollRef.current
    if (sc && clamped !== zoom) {
      const f = focusT ?? playhead
      const viewX = (f / duration) * sc.clientWidth * zoom - sc.scrollLeft
      pendingScroll.current = (f / duration) * sc.clientWidth * clamped - viewX
    }
    setZoom(clamped)
  }
  useLayoutEffect(() => {
    if (pendingScroll.current !== null && scrollRef.current) {
      scrollRef.current.scrollLeft = Math.max(0, pendingScroll.current)
      pendingScroll.current = null
    }
  }, [zoom])

  // Ctrl+scroll (and trackpad pinch) zooms around the cursor. Native
  // listener because React's root-level wheel handlers are passive —
  // preventDefault there can't stop the browser's page zoom.
  const wheelZoom = useRef<(e: WheelEvent) => void>(() => { })
  useEffect(() => {
    wheelZoom.current = (e: WheelEvent): void => {
      zoomTo(zoom * (e.deltaY < 0 ? 1.25 : 0.8), timeFromX(e.clientX))
    }
  })
  useEffect(() => {
    const sc = scrollRef.current
    if (!sc) return
    const onWheel = (e: WheelEvent): void => {
      if (e.ctrlKey) {
        e.preventDefault()
        wheelZoom.current(e)
        return
      }
      // Plain wheel pans the zoomed timeline (there is no visible
      // scrollbar to grab — panning is wheel / playhead-follow only).
      if (sc.scrollWidth > sc.clientWidth) {
        e.preventDefault()
        sc.scrollLeft += e.deltaY + e.deltaX
      }
    }
    sc.addEventListener('wheel', onWheel, { passive: false })
    return () => sc.removeEventListener('wheel', onWheel)
  }, [])

  // Track the visible width so ruler tick spacing adapts to the window size.
  useEffect(() => {
    const sc = scrollRef.current
    if (!sc) return
    const ro = new ResizeObserver(() => setScrollW(sc.clientWidth || 600))
    ro.observe(sc)
    return () => ro.disconnect()
  }, [])

  // While playing zoomed in, page the view so the playhead stays visible
  // (only when it leaves the viewport — free scrolling is never fought).
  useEffect(() => {
    if (zoom <= 1 || scrubDrag.current || dragging.current) return
    const sc = scrollRef.current
    const bar = barRef.current
    if (!sc || !bar) return
    const x = (playhead / duration) * bar.clientWidth
    if (x < sc.scrollLeft + 4 || x > sc.scrollLeft + sc.clientWidth - 4) {
      sc.scrollLeft = Math.max(0, x - sc.clientWidth * 0.2)
    }
  }, [playhead, zoom, duration])

  // Ruler ticks: pick the step so labels sit ~70px+ apart at the current zoom.
  const ruler = useMemo(() => {
    const pxPerSec = (scrollW * zoom) / Math.max(duration, 0.1)
    const steps = [0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120]
    const step = steps.find((s) => s * pxPerSec >= 70) ?? 300
    const ticks: number[] = []
    for (let t = 0; t <= duration - step * 0.3; t += step) ticks.push(Number(t.toFixed(2)))
    return { step, ticks }
  }, [scrollW, zoom, duration])

  const fmtTick = (t: number): string =>
    ruler.step >= 1
      ? `${Math.floor(t / 60)}:${String(Math.round(t % 60)).padStart(2, '0')}`
      : fmt(t)

  // The kept segment the playhead is in — highlighted, and what "Delete
  // section" removes (no more click-to-select fighting click-to-seek).
  const playheadSeg = keep.findIndex(([a, b]) => playhead >= a - 0.01 && playhead <= b + 0.01)

  const trimToPlayhead = (edge: 'start' | 'end'): void => {
    const k = keep.map((r) => [...r] as Range)
    if (edge === 'start') k[0][0] = Math.min(playhead, k[0][1] - MIN_SEG)
    else k[k.length - 1][1] = Math.max(playhead, k[k.length - 1][0] + MIN_SEG)
    push({ ...edit, keep: k })
  }

  const splitAtPlayhead = (): void => {
    const t = playhead
    const idx = keep.findIndex(([a, b]) => t > a + MIN_SEG && t < b - MIN_SEG)
    if (idx === -1) return
    const next = [...keep]
    const [a, b] = next[idx]
    next.splice(idx, 1, [a, Number(t.toFixed(2))], [Number(t.toFixed(2)), b])
    push({ ...edit, keep: next })
  }

  const deleteSelected = (): void => {
    if (playheadSeg < 0 || keep.length <= 1) return
    push({ ...edit, keep: keep.filter((_, i) => i !== playheadSeg) })
  }

  const tightenPauses = (): void => {
    if (words.length < 2) return
    let ranges = [...keep]
    for (let i = 1; i < words.length; i++) {
      const gapA = words[i - 1].end + PAUSE_PAD
      const gapB = words[i].start - PAUSE_PAD
      if (gapB - gapA < PAUSE_GAP) continue
      ranges = ranges.flatMap<Range>(([a, b]) => {
        if (gapA <= a && gapB >= b) return []
        if (gapB <= a || gapA >= b) return [[a, b]]
        const out: Range[] = []
        if (gapA - a >= MIN_SEG) out.push([a, gapA])
        if (b - gapB >= MIN_SEG) out.push([gapB, b])
        return out
      })
    }
    if (ranges.length !== keep.length) push({ ...edit, keep: ranges })
    setNotice(`Removed ${ranges.length - keep.length} pause(s)`)
  }

  const censorProfanity = (): void => {
    const flagged = words.filter((w) => PROFANITY.has(normToken(w.word)) && !wordMuted(w))
    if (flagged.length === 0) {
      setNotice('No flagged words found in this clip')
      return
    }
    push({
      ...edit,
      muted_words: [
        ...edit.muted_words,
        ...flagged.map((w) => ({ start: w.start, end: w.end, word: w.word }))
      ],
      mutes: [
        ...edit.mutes,
        ...flagged.map(
          (w): Range => [
            Number(Math.max(0, w.start - 0.04).toFixed(2)),
            Number(Math.min(duration, w.end + 0.04).toFixed(2))
          ]
        )
      ]
    })
    setNotice(`Muted ${flagged.length} flagged word(s) — audio + captions clean after Apply`)
  }

  // A word mute silences the word and hides it in the captions. Its rules
  // live in lib/editSuggestions.ts, where tests check that a used
  // suggestion's mute never stops one toggling.
  const wordMuted = (w: Word): boolean => isWordMuted(edit, w)

  const toggleWord = (w: Word): void => push(toggledWord(edit, w, duration))

  // The word box keeps what was typed however it closes, by Enter or by a
  // click anywhere else: a fix typed and then clicked away from used to be
  // dropped without a word (#147). Escape alone closes it keeping nothing.
  const openWordBox = (i: number, value: string): void => {
    wordBoxDone.current = false
    setEditingWord({ i, value })
  }
  const keepWord = (w: Word, typed: string): void => {
    wordBoxDone.current = true
    const to = typed.trim()
    setWordEdits((prev) => [
      ...prev.filter((x) => x.start !== w.start),
      ...(to && to !== w.word ? [{ start: w.start, from: w.word, to }] : [])
    ])
    setEditingWord(null)
  }
  const dropWord = (): void => {
    wordBoxDone.current = true
    setEditingWord(null)
  }

  // Trim handles: drag the outer edges of the first/last kept segment. Global
  // listeners are attached ONCE (they read live state via refs), so dragging
  // doesn't churn subscriptions.
  const dragStartEdit = useRef<EditData | null>(null)
  useEffect(() => {
    const move = (e: PointerEvent): void => {
      if (!dragging.current) return
      const rect = barRef.current?.getBoundingClientRect()
      if (!rect) return
      const t = Math.max(0, Math.min(duration, ((e.clientX - rect.left) / rect.width) * duration))
      setEdit((prev) => {
        const k = (prev.keep ?? [[0, duration]]).map((r) => [...r] as Range)
        if (dragging.current === 'start') k[0][0] = Math.min(t, k[0][1] - MIN_SEG)
        else k[k.length - 1][1] = Math.max(t, k[k.length - 1][0] + MIN_SEG)
        return { ...prev, keep: k }
      })
    }
    const up = (): void => {
      if (dragging.current) {
        dragging.current = null
        if (dragStartEdit.current) {
          const before = dragStartEdit.current
          setHistory((h) => [...h.slice(-30), { edit: before }]) // undo restores pre-drag
          dragStartEdit.current = null
        }
      }
    }
    window.addEventListener('pointermove', move)
    window.addEventListener('pointerup', up)
    return () => {
      window.removeEventListener('pointermove', move)
      window.removeEventListener('pointerup', up)
    }
  }, [duration])

  // ---- fixing who is talking, by hand (the second speaker's caption colour) ----
  // What the render heard is saved with the clip (speaker_turns). Where it
  // heard wrong, a person says who is talking: each click is a statement
  // about a stretch of the clip, kept in a list (speaker_edits) that the
  // render lays over what it hears. Everything drawn here comes out of the
  // same calculation the render makes (lib/speakerTurns.ts) on that list, so
  // what is shown is what will burn.
  //
  // Offered only on a clip rendered with the option on that still has it on:
  // until a render has listened there is nothing to put right.
  const speakerOn = captionStyle.second_speaker && captionsOn
  const speakerWas = storedStyle.second_speaker
  // A clip whose caption text was saved keeps those lines, and the render
  // colours each of them whole: there a click switches a whole caption.
  const savedLines = (clip.render_opts?.caption_lines?.length ?? 0) > 0
  const heardTurns: SpeakerTurn[] = clip.render_opts?.speaker_turns ?? []
  const savedSpeakerEdits: SpeakerTurn[] = clip.render_opts?.speaker_edits ?? []
  const currentEdits = speakerEdits ?? savedSpeakerEdits
  // A word muted or retyped makes Apply send the clip's lines (they hold the
  // changed text), and lines the render is given it does not regroup.
  const willSendLines =
    captionBase !== null &&
    (wordEdits.length > 0 || edit.muted_words.length > 0 || (baked?.muted_words?.length ?? 0) > 0)
  // What this mode shows and what each click says, worked out in
  // lib/speakerTurns.ts: which words can be switched (one by one, or a whole
  // caption where the render is given the clip's lines), who says each as it
  // will burn, and the statement a click, a shift-click or Swap adds.
  const fixing = useMemo(
    () =>
      fixSpeakers({
        words,
        heard: heardTurns,
        lines: captionBase,
        saved: savedLines,
        sending: willSendLines && speakerOn,
        perCaption: captionStyle.words_per_caption,
        storedPerCaption: storedStyle.words_per_caption,
        duration
      }),
    [
      words,
      captionBase,
      clip.id,
      savedLines,
      willSendLines,
      speakerOn,
      captionStyle.words_per_caption,
      storedStyle.words_per_caption,
      duration
    ]
  )
  // Who says each word in the list: now, as the clip was saved, and going
  // only by what was heard.
  const whoSays = useMemo(() => fixing.speakers(currentEdits), [fixing, speakerEdits, clip.id])
  const loadedWhoSays = useMemo(() => fixing.speakers(savedSpeakerEdits), [fixing, clip.id])
  const heardWhoSays = useMemo(() => fixing.speakers([]), [fixing])
  // Something to go back from: a fix that shows in this clip. (One kept from
  // a part trimmed off shows nowhere, and is left alone.)
  const fixedByHand = whoSays.some((who, i) => who !== heardWhoSays[i])
  const canFixSpeakers = speakerOn && speakerWas && words.length > 0 && (!fixing.whole || captionBase !== null)
  // "Changed" is what a person would see as changed: a clip nobody touched,
  // or one put back as it was, sends nothing.
  const speakerDirty =
    canFixSpeakers && speakerEdits !== null && whoSays.some((who, i) => who !== loadedWhoSays[i])
  // With the feature not offered the mode falls back to muting, so it can
  // never go on running behind a button that is no longer there.
  const mode = wordMode === 'speaker' && !canFixSpeakers ? 'mute' : wordMode
  // The list as it is sent: whole (a fix lying outside a trimmed clip stays
  // in it, and is back in place if the clip grows again), less what a later
  // statement has overruled.
  const pendingSpeakerEdits = (): SpeakerTurn[] => compactEdits(currentEdits)
  // The turns captions are coloured by, as the next render will have them.
  const saidTurns: SpeakerTurn[] = speakerOn ? paintTurns(heardTurns, currentEdits) : []
  const saySpeakers = (next: SpeakerTurn[]): void => {
    setHistory((h) => [...h.slice(-30), { speakers: speakerEdits }])
    setSpeakerEdits(next)
  }
  const clickSpeaker = (i: number, upTo: boolean): void => {
    if (!fixing.stretch(i)) return
    // Shift-click: every word from the last one clicked up to this one.
    const from = upTo ? lastSpeakerWord.current : null
    const next = from !== null ? fixing.upTo(currentEdits, from, i) : fixing.click(currentEdits, i)
    lastSpeakerWord.current = i
    // The same list back means there was nothing to say: no step to undo.
    if (next.length !== currentEdits.length || next.some((said, k) => said !== currentEdits[k])) saySpeakers(next)
    // To the word itself: it can be heard, and its caption is on screen.
    seekOrig((words[i].start + words[i].end) / 2)
  }
  const swapSpeakers = (): void => {
    lastSpeakerWord.current = null
    saySpeakers(fixing.swap(currentEdits))
  }
  const speakersAsHeard = (): void => {
    lastSpeakerWord.current = null
    saySpeakers([])
  }

  const layoutDirty = layout !== storedCrop
  const gamingDirty = JSON.stringify(gaming) !== JSON.stringify(storedGaming)
  const styleDirty = JSON.stringify(captionStyle) !== JSON.stringify(storedStyle)
  const captionsDirty = captionsOn !== storedCaptionsOn
  const wmDirty = JSON.stringify(watermark) !== JSON.stringify(storedWatermark)
  const dirty =
    layoutDirty ||
    gamingDirty ||
    (rememberGaming && !!gaming) ||
    styleDirty ||
    captionsDirty ||
    wmDirty ||
    wordEdits.length > 0 ||
    speakerDirty ||
    JSON.stringify(edit) !== JSON.stringify({ ...defaultEdit(duration), ...(baked ?? {}) })
  const pendingJson = (): string =>
    JSON.stringify({
      e: edit,
      l: layout,
      g: gaming,
      s: captionStyle,
      o: captionsOn,
      w: wordEdits,
      m: watermark,
      k: speakerDirty ? currentEdits : null
    })
  const draftStale = draftActive && draftEditJson !== pendingJson()

  // Retyped words replace the misheard ones in the captions, and word mutes
  // also CENSOR the word there (f**k): lib/captionEdits.ts, from the base
  // lines every time, so un-muting restores the real text.
  const pendingCaptionLines = (): CaptionLine[] | null => {
    const hasMutes = edit.muted_words.length > 0 || (baked?.muted_words?.length ?? 0) > 0
    if (!captionBase || (!hasMutes && wordEdits.length === 0)) return null
    // With the second speaker's colour on, a clip whose lines still come
    // from the transcript is sent them as they stand now, ending where the
    // speaker changes; the render then colours each line whole.
    const base = (speakerOn && fixing.given(saidTurns)) || captionBase
    // Who says a line is worked out afresh at every render, never saved on it.
    return applyTextEdits(base, wordEdits, edit.muted_words).map(({ speaker: _speaker, ...line }) => line)
  }

  // ---- live text overlay ---------------------------------------------------
  // Pending hook titles and caption changes (style, corrections, censoring)
  // are drawn as DOM text over the preview video, so they show INSTANTLY —
  // no Update-preview render needed just to see a font or a fixed word.
  // Runs every render but is JSON-guarded, so the parent only re-renders
  // when the payload actually changes (no setState feedback loop).
  const lastOverlayJson = useRef('')
  useEffect(() => {
    let payload: LiveOverlay | null = null
    if (!draftActive) {
      const hookPending =
        edit.hook?.text && JSON.stringify(edit.hook) !== JSON.stringify(baked?.hook ?? null)
          ? edit.hook
          : null
      const capsDirty =
        styleDirty ||
        wordEdits.length > 0 ||
        speakerDirty ||
        edit.muted_words.length > (baked?.muted_words?.length ?? 0)
      let captions: LiveOverlay['captions'] = null
      if (capsDirty && captionsOn && captionBase && captionBase.length > 0) {
        let base = captionBase
        const n = Math.max(1, captionStyle.words_per_caption)
        if (speakerOn) {
          // The second speaker's colour goes by what the last render heard,
          // with any hand fix laid over it (a clip never rendered with the
          // option has neither yet: the colour shows after Update preview).
          // As the render will do it: lines the user saved keep their
          // grouping and are coloured whole; otherwise a line ends where
          // the speaker changes.
          // Made from the word list only where it holds every caption (a
          // stretch of the transcript without word timings is in none of it).
          const given = fixing.given(saidTurns)
          base = given
            ? tagLines(given, saidTurns, words)
            : words.length > 0 && fixing.covered
              ? groupWords(words, n, saidTurns)
              : tagLines(base, saidTurns, words)
        } else if (words.length > 0 && n !== storedStyle.words_per_caption) {
          // Regroup from the transcript when words-per-caption changed, the
          // same way the render does (captionBase kept the old grouping).
          base = groupWords(words, n)
        }
        captions = { lines: applyTextEdits(base, wordEdits, edit.muted_words), style: captionStyle }
      }
      if (hookPending || captions) {
        // Old text already burned into the preview file — the overlay blurs
        // it out underneath the pending text so it doesn't ghost through.
        const captionsBurned =
          storedCaptionsOn && (captionBase?.length ?? 0) > 0
        payload = {
          hook: hookPending,
          captions,
          bakedKeep: baked?.keep,
          keep,
          burned:
            captions && captionsBurned && captionBase
              ? { lines: captionBase, style: storedStyle }
              : null,
          burnedHook: hookPending && baked?.hook?.text ? { seconds: baked.hook.seconds } : null
        }
      }
    }
    const json = JSON.stringify(payload)
    if (json !== lastOverlayJson.current) {
      lastOverlayJson.current = json
      onLiveOverlay(payload)
    }
  })
  // Clear the overlay when the editor unmounts (e.g. back to clips).
  useEffect(() => () => onLiveOverlay(null), [])

  const updatePreview = async (overrides?: {
    gaming?: GamingSettings | null
    captionStyle?: Required<CaptionStyle>
    watermark?: WatermarkConfig | null
    layout?: string
    profile?: string | null
    clearProfile?: boolean
  }): Promise<void> => {
    setBusy(true)
    setNotice('Generating preview render…')
    try {
      const g = overrides && 'gaming' in overrides ? overrides.gaming : (gamingDirty ? gaming : undefined)
      const cs = overrides?.captionStyle ?? (styleDirty ? captionStyle : null)
      const wm = overrides && 'watermark' in overrides ? (overrides.watermark ?? {}) : (wmDirty ? (watermark ?? {}) : undefined)
      const lay = overrides?.layout ?? layout
      const targetLandscape = overrides?.profile !== undefined ? overrides.profile === 'landscape' : isLandscape
      const clearProf = overrides?.clearProfile ?? !targetLandscape
      const prof = targetLandscape ? 'landscape' : null
      const res = await api.previewClip(
        clip.id,
        isDefault(edit, duration) ? null : edit,
        pendingCaptionLines(),
        lay,
        cs,
        wm,
        g ?? undefined,
        speakerDirty ? pendingSpeakerEdits() : undefined,
        captionsDirty ? captionsOn : undefined,
        clearProf,
        prof
      )
      setDraftEditJson(pendingJson())
      onPreview(res.url)
      setNotice('Preview loaded — clip transformed with new layout.')
    } catch (e) {
      setNotice(`Preview error: ${e instanceof Error ? e.message : String(e)}`)
    } finally {
      setBusy(false)
    }
  }
  updatePreviewRef.current = updatePreview

  const backToOriginal = (): void => {
    setDraftEditJson(null)
    onPreview(null)
  }

  // The mirror is a guess from last session; the API is the authority. If it
  // says off, the tab disappears and we fall back off it.
  useEffect(() => {
    let alive = true
    api
      .youtubeStatus()
      .then((status) => {
        if (!alive) return
        setYtStatus(status)
        setYtEnabled(Boolean(status.enabled))
        rememberYoutubeEnabled(Boolean(status.enabled))
      })
      .catch(() => {
        // Backend not up yet, or an older build with no such route. Leave the
        // mirror alone rather than hiding a tab someone is mid-way through.
      })
    return () => {
      alive = false
    }
  }, [])

  // Upload-Post, asked for separately: the two providers are independent and
  // one being off says nothing about the other.
  useEffect(() => {
    let alive = true
    api
      .uploadPostStatus()
      .then((status) => alive && setUpStatus(status))
      .catch(() => {
        // Backend not up, or a build without the route. No tab, no noise.
      })
    api
      .woopSocialStatus()
      .then((status) => alive && setWsStatus(status))
      .catch(() => {
        /* same */
      })
    return () => {
      alive = false
    }
  }, [])

  useEffect(() => {
    if (!ytEnabled) {
      setActiveTab((current) => (current === 'youtube' ? 'captions' : current))
    }
  }, [ytEnabled])

  useEffect(() => {
    // Land on a provider that is actually set up, preferring WoopSocial.
    if (wsReady) setProvider('woopsocial')
    else if (upReady) setProvider('uploadpost')
  }, [upReady, wsReady])

  useEffect(() => {
    if (!publishReady) {
      setActiveTab((current) => (current === 'uploadpost' ? 'captions' : current))
    }
  }, [publishReady])

  useEffect(() => {
    if (tabRequest) setActiveTab(tabRequest.tab)
  }, [tabRequest?.n])

  const tabs = useMemo(
    () => [...TABS, ...(ytEnabled ? [YOUTUBE_TAB] : []), ...(publishReady ? [UPLOADPOST_TAB] : [])],
    [ytEnabled, publishReady]
  )

  /** The render options Apply edits would send.
   *
   *  Publishing calls this exact function rather than rebuilding the object,
   *  so an uploaded video can never drift from what Apply produces — a copy
   *  here would go stale the first time a new edit type is added. */
  const buildRenderOpts = (): Record<string, unknown> => {
    const renderOpts: Record<string, unknown> = {
      edit: isDefault(edit, duration) ? null : edit
    }
    if (layoutDirty) renderOpts.crop = layout
    // null turns the split off for this clip; settings turn it on or change it.
    if (gamingDirty) renderOpts.gaming = gaming
    const effectiveStyle = {
      ...captionStyle,
      ...(gaming?.caption_y !== undefined ? { caption_y: gaming.caption_y } : {})
    }
    if (styleDirty || gaming?.caption_y !== undefined) renderOpts.caption_style = effectiveStyle
    if (captionsDirty) renderOpts.captions = captionsOn
    if (wmDirty) renderOpts.watermark = watermark
    const lines = pendingCaptionLines()
    if (lines) renderOpts.caption_lines = lines
    // The whole list, always: an empty one means no fix is left.
    if (speakerDirty) renderOpts.speaker_edits = pendingSpeakerEdits()
    if (isLandscape) {
      renderOpts.profile = 'landscape'
    } else {
      renderOpts.profile = null
      renderOpts.clear_profile = true
    }
    return renderOpts
  }

  // ---- edits Marketplace plugins suggested (scores.plugin_edits) -------------
  // Each waits on the clip as a card above the timeline. Use draws it on the
  // timeline like Trim pauses & filler: nothing renders, and it goes into the
  // clip only when the creator applies their edits. The words and the edit
  // arithmetic are lib/editSuggestions.ts's.
  const suggestions = clip.scores?.plugin_edits
  const suggestionClip: ClipContext = {
    start: clip.start_s,
    end: clip.end_s,
    words: wordsRead ? words : undefined,
    // The saved edit, as the editor opened it: a used suggestion it still
    // holds isn't offered Hide.
    saved: {
      edit: { ...defaultEdit(duration), ...(baked ?? {}) },
      layout: clip.render_opts?.crop ?? 'track'
    },
    // A layout is never set where the Layout buttons don't show, nor on a
    // split: another layout there would switch the split off.
    noLayout: isLandscape ? 'landscape' : isVerticalLive ? 'vertical_live' : gaming ? 'gaming' : undefined
  }
  const suggestionView = useMemo(
    () => suggestionCards(suggestions, { edit, layout }, uses, suggestionClip),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [
      suggestions,
      edit,
      layout,
      uses,
      baked,
      words,
      wordsRead,
      gaming,
      isLandscape,
      isVerticalLive,
      clip.start_s,
      clip.end_s
    ]
  )
  const suggestionOf = (id: string): PluginEdit | undefined => suggestions?.find((e) => e?.id === id)
  /** What Apply, or Apply edits & upload, says was used. */
  const usedSuggestions = (): UsedSuggestions | undefined => usedForRender(uses, suggestions, clip.start_s)

  const onUseSuggestion = (id: string): void => {
    const entry = suggestionOf(id)
    if (!entry) return
    // The card turns Use off when it would leave almost nothing of the clip,
    // or before the clip's words are read; never draw it then.
    const off = suggestionView.cards.find((c) => c.id === id)?.useOff
    if (off) {
      setNotice(off)
      return
    }
    const used = applySuggestion({ edit, layout }, entry.edit, suggestionClip)
    if (!used.changed) {
      setNotice(ALREADY)
      return
    }
    pushSuggestion(used.state.edit, used.state.layout, { id, kind: 'use', delta: used.delta })
    setUses((u) => ({ ...u, [id]: used.delta }))
    setNotice(ADDED)
  }

  const onTakeBack = (id: string): void => {
    const entry = suggestionOf(id)
    const session = uses[id] ?? null
    const delta = session ?? (entry?.state === 'used' ? fromApplied(entry.applied, clip.start_s) : null)
    if (!delta) return
    const back = takeBack({ edit, layout }, delta, suggestionClip)
    if (!back.changed) {
      setNotice(NOTHING_LEFT)
      return
    }
    pushSuggestion(back.state.edit, back.state.layout, { id, kind: 'take_back', delta: session })
    if (session) setUses((u) => marksWithout(u, [id]))
    setNotice(TAKEN_BACK)
  }

  /** Hide or show suggestions on the clip (PATCH /clips/{id}). Nothing renders. */
  const setSuggestionState = async (ids: string[], state: 'hidden' | 'new'): Promise<void> => {
    setBusy(true)
    try {
      for (const id of ids) await api.patchClip(clip.id, { suggestion: { id, state } })
      if (state === 'hidden') setUses((u) => marksWithout(u, ids))
      onChanged()
    } catch (e) {
      setNotice(String(e))
    } finally {
      setBusy(false)
    }
  }

  /** A clip a forced re-run made again without its saved edits: render the
   *  saved options again (the render route with no new options). */
  const makeAgain = async (): Promise<void> => {
    setBusy(true)
    setNotice('')
    try {
      await api.rerenderClip(clip.id)
      setNotice('Making the clip again with your saved edits — re-rendering…')
      onChanged()
    } catch (e) {
      setNotice(String(e))
    } finally {
      setBusy(false)
    }
  }

  const apply = async (): Promise<void> => {
    setBusy(true)
    setNotice('')
    try {
      const cleared = isDefault(edit, duration)
      const renderOpts = buildRenderOpts()
      // Before the re-render: it replaces the clip's row, and this id with it.
      let remembered = ''
      if (rememberGaming && gaming) {
        try {
          await api.saveCreatorGamingLayout(clip.id, gaming)
          remembered = ' The split is remembered for this creator’s next videos.'
          setRememberGaming(false)
        } catch (e) {
          remembered = ` (Couldn’t remember the split for this creator: ${e instanceof Error ? e.message : e})`
        }
      }
      await api.rerenderClip(clip.id, undefined, renderOpts, usedSuggestions())
      // Off the draft and back on the clip: the draft is a file of the edits
      // as they were, and left up it went on showing the old text after the
      // re-render had burned the new (#147). The clip itself is replaced
      // when the render is done, and the editor follows it.
      backToOriginal()
      setNotice(
        (cleared ? 'Restoring original — re-rendering…' : 'Applying edits — re-rendering…') + remembered
      )
      onChanged()
    } catch (e) {
      setNotice(String(e))
    } finally {
      setBusy(false)
    }
  }

  const pct = (t: number): string => `${((t / duration) * 100).toFixed(2)}%`

  // ---- keyboard shortcuts -------------------------------------------------
  // Bound on the window so they work wherever you are in the editor, but
  // NEVER while typing (inputs, textareas, contenteditable) — otherwise
  // pressing "s" in the hook-title field would split the clip.
  useEffect(() => {
    const onKey = (e: KeyboardEvent): void => {
      const t = e.target as HTMLElement | null
      const typing =
        !!t &&
        (t.tagName === 'INPUT' ||
          t.tagName === 'TEXTAREA' ||
          t.tagName === 'SELECT' ||
          t.isContentEditable)
      if (e.key === '?' && !typing) {
        e.preventDefault()
        setShowKeys((s) => !s)
        return
      }
      if (showKeys && e.key === 'Escape') {
        // Capture phase + stopPropagation: dismiss the cheat sheet WITHOUT
        // also tripping EditorModal's Escape-closes-the-editor handler.
        e.preventDefault()
        e.stopPropagation()
        setShowKeys(false)
        return
      }
      if (typing || busy) return

      const el = videoRef.current
      const mod = e.ctrlKey || e.metaKey
      if (mod && e.key.toLowerCase() === 'z') {
        e.preventDefault()
        undo()
        return
      }
      if (mod) return // leave other Ctrl/Cmd combos to the OS

      switch (e.key) {
        case ' ':
        case 'k':
        case 'K':
          e.preventDefault()
          if (el) el.paused ? void el.play() : el.pause()
          break
        case 'ArrowLeft':
          e.preventDefault()
          seekOrig(playhead - (e.shiftKey ? 1 : 0.1))
          break
        case 'ArrowRight':
          e.preventDefault()
          seekOrig(playhead + (e.shiftKey ? 1 : 0.1))
          break
        case 'j':
        case 'J':
          e.preventDefault()
          seekOrig(playhead - 1)
          break
        case 'l':
        case 'L':
          e.preventDefault()
          seekOrig(playhead + 1)
          break
        case 's':
        case 'S':
          e.preventDefault()
          splitAtPlayhead()
          break
        case 'i':
        case 'I':
          e.preventDefault()
          trimToPlayhead('start')
          break
        case 'o':
        case 'O':
          e.preventDefault()
          trimToPlayhead('end')
          break
        case 'm':
        case 'M': {
          e.preventDefault()
          const w = words.find((x) => playhead >= x.start - 0.05 && playhead <= x.end + 0.05)
          if (w) toggleWord(w)
          else setNotice('No transcript word at the playhead to mute')
          break
        }
        case 'Delete':
        case 'Backspace':
          e.preventDefault()
          deleteSelected()
          break
        case '+':
        case '=':
          e.preventDefault()
          zoomTo(zoom * 1.5)
          break
        case '-':
        case '_':
          e.preventDefault()
          zoomTo(zoom / 1.5)
          break
      }
    }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  })

  return (
    <div className="bg-surface border border-white/[0.08] rounded-xl p-4 space-y-3">
      {showKeys && (
        <div
          className="fixed inset-0 z-50 bg-black/75 backdrop-blur-xs flex items-center justify-center p-6"
          onClick={() => setShowKeys(false)}
          role="dialog"
          aria-modal="true"
          aria-label={t("Keyboard shortcuts")}
        >
          <div
            className="bg-surface border border-white/[0.1] rounded-2xl p-5 w-full max-w-md shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between mb-3">
              <p className="font-semibold inline-flex items-center gap-2">
                <Keyboard size={16} /> Keyboard shortcuts
              </p>
              <button
                className="text-muted hover:text-ink p-1 rounded hover:bg-raised"
                onClick={() => setShowKeys(false)}
                aria-label={t("Close")}
              >
                <Close size={14} />
              </button>
            </div>
            <dl className="text-sm space-y-1.5">
              {(
                [
                  ['Space / K', 'Play or pause'],
                  ['J / L', 'Back / forward 1 second'],
                  ['← / →', 'Step 0.1s (hold Shift for 1s)'],
                  ['S', 'Split at the playhead'],
                  ['I', 'Trim the start to the playhead'],
                  ['O', 'Trim the end to the playhead'],
                  ['M', 'Mute / un-mute the word at the playhead'],
                  ['Delete', 'Delete the section at the playhead'],
                  ['+ / −', 'Zoom the timeline (or Ctrl+scroll on it)'],
                  ['Ctrl + Z', 'Undo'],
                  ['?', 'Show or hide this list']
                ] as const
              ).map(([k, what]) => (
                <div key={k} className="flex items-center gap-3">
                  <dt className="shrink-0">
                    <kbd className="bg-raised border border-raised/80 rounded px-1.5 py-0.5 text-xs font-mono">
                      {k}
                    </kbd>
                  </dt>
                  <dd className="text-muted">{what}</dd>
                </div>
              ))}
            </dl>
            <p className="text-[11px] text-muted/70 mt-3">
              Shortcuts are ignored while you&apos;re typing in a text field.
            </p>
          </div>
        </div>
      )}

      <div className="flex items-center justify-between">
        <p className="font-medium text-sm inline-flex items-center gap-1.5">
          <Film size={15} /> Edit video
        </p>
        <div className="flex gap-3 text-xs items-center">
          <button
            className="text-muted hover:text-ink inline-flex items-center gap-1.5"
            onClick={() => setShowKeys(true)}
            title={t("Keyboard shortcuts (?)")}
            aria-label={t("Show keyboard shortcuts")}
          >
            <Keyboard /> Shortcuts
          </button>
          <button
            className="text-muted hover:text-ink disabled:opacity-40 inline-flex items-center gap-1.5"
            disabled={history.length === 0}
            onClick={undo}
            title={t("Undo (Ctrl+Z)")}
          >
            <UndoIcon /> Undo
          </button>
          <button
            className="text-muted hover:text-red-400"
            onClick={() => {
              push(defaultEdit(duration))
              setLayout('track')
              setGaming(storedGaming)
              setRememberGaming(false)
              const nextStyle: Required<CaptionStyle> = {
      ...DEFAULT_CAPTION_STYLE,
      ...(clip.render_opts?.caption_style ?? {})
    }
    if (clip.render_opts?.gaming?.caption_y !== undefined) {
      nextStyle.caption_y = clip.render_opts.gaming.caption_y
    }
    setCaptionStyle(nextStyle)
              setCaptionsOn(storedCaptionsOn)
              setWatermark(clip.render_opts?.watermark ?? null)
              setWordEdits([])
              setEditingWord(null)
              setSpeakerEdits(null)
              lastSpeakerWord.current = null
              // Like the caption style, speaker fixes are not brought back
              // by undoing Reset: their steps go, or Undo would restore some
              // of them beside an edit list they were never made with.
              // Suggestions used in this session are no longer used: their
              // marks go, from the history too, so Undo can't bring one back.
              setUses({})
              setHistory((h) => withoutMarks(h.filter((step) => 'edit' in step)))
            }}
          >
            Reset
          </button>
        </div>
      </div>

      <EditSuggestions
        cards={suggestionView.cards}
        hidden={suggestionView.hidden.length}
        busy={busy}
        makeAgainOff={dirty ? 'Apply your edits instead: that makes the clip again with them.' : ''}
        onUse={onUseSuggestion}
        onHide={(id) => void setSuggestionState([id], 'hidden')}
        onTakeBack={onTakeBack}
        onMakeAgain={() => void makeAgain()}
        onShowHidden={() => void setSuggestionState(suggestionView.hidden, 'new')}
      />

      {/* timeline — press and DRAG anywhere to scrub; zoom in for precise cuts */}
      <div className="space-y-1">
        <div className="flex items-center gap-1.5 text-xs">
          <span className="text-muted mr-auto">
            Timeline · Ctrl+scroll to zoom{zoom > 1 ? ' · scroll to move around' : ''}
          </span>
          <button
            className="bg-raised w-6 h-6 rounded hover:bg-raised/70 disabled:opacity-40 leading-none"
            onClick={() => zoomTo(zoom / 1.5)}
            disabled={zoom <= 1}
            title={t("Zoom out (−)")}
            aria-label={t("Zoom timeline out")}
          >
            −
          </button>
          <span className="text-muted tabular-nums w-9 text-center">{zoom.toFixed(1)}×</span>
          <button
            className="bg-raised w-6 h-6 rounded hover:bg-raised/70 disabled:opacity-40 leading-none"
            onClick={() => zoomTo(zoom * 1.5)}
            disabled={zoom >= MAX_ZOOM}
            title={t("Zoom in (+)")}
            aria-label={t("Zoom timeline in")}
          >
            +
          </button>
          <button
            className="bg-raised px-2 h-6 rounded hover:bg-raised/70 disabled:opacity-40"
            onClick={() => zoomTo(1)}
            disabled={zoom <= 1}
            title={t("Fit the whole clip in view")}
          >
            Fit
          </button>
        </div>
        <div ref={scrollRef} className="overflow-x-auto no-scrollbar bg-base rounded-md">
          <div
            ref={barRef}
            className="relative h-16 cursor-ew-resize select-none touch-none"
            style={{ width: `${zoom * 100}%` }}
            onPointerDown={startScrub}
            onPointerMove={moveScrub}
            onPointerUp={endScrub}
            onPointerCancel={endScrub}
            role="slider"
            aria-label={t("Clip timeline — drag to scrub, arrow keys to step")}
            aria-valuemin={0}
            aria-valuemax={duration}
            aria-valuenow={playhead}
            aria-valuetext={fmt(playhead)}
            tabIndex={0}
          >
            {/* time ruler */}
            <div className="absolute top-0 inset-x-0 h-4 border-b border-raised/40 pointer-events-none">
              {ruler.ticks.map((t) => (
                <div key={t} className="absolute top-0 h-full" style={{ left: pct(t) }}>
                  <div className="absolute bottom-0 left-0 w-px h-1.5 bg-muted/60" />
                  <span className="absolute top-0 left-1 text-[9px] leading-4 text-muted/80 tabular-nums whitespace-nowrap">
                    {fmtTick(t)}
                  </span>
                </div>
              ))}
              {/* minor tick between each label */}
              {ruler.ticks.map((t) => (
                <div
                  key={`h${t}`}
                  className="absolute bottom-0 w-px h-1 bg-muted/30"
                  style={{ left: pct(t + ruler.step / 2) }}
                />
              ))}
            </div>
            {keep.map(([a, b], i) => (
              <div
                key={i}
                className={`absolute top-4 bottom-0 rounded-sm pointer-events-none ${i === playheadSeg && keep.length > 1
                  ? 'bg-accent/60 ring-1 ring-accent'
                  : 'bg-accent/25'
                  }`}
                style={{ left: pct(a), width: pct(b - a) }}
              />
            ))}
            {edit.mutes.map(([a, b], i) => (
              <div
                key={`m${i}`}
                className="absolute bottom-0 h-1.5 bg-red-500/80 rounded-sm pointer-events-none"
                style={{ left: pct(a), width: pct(Math.max(b - a, 0.1)) }}
              />
            ))}
            {/* trim handles */}
            <div
              className="absolute top-4 bottom-0 w-2 bg-accent rounded-l-md cursor-ew-resize"
              style={{ left: `calc(${pct(keep[0][0])} - 4px)` }}
              onPointerDown={(e) => {
                e.stopPropagation()
                dragging.current = 'start'
                dragStartEdit.current = editRef.current
              }}
              title={t("Drag to trim the start")}
            />
            <div
              className="absolute top-4 bottom-0 w-2 bg-accent rounded-r-md cursor-ew-resize"
              style={{ left: `calc(${pct(keep[keep.length - 1][1])} - 4px)` }}
              onPointerDown={(e) => {
                e.stopPropagation()
                dragging.current = 'end'
                dragStartEdit.current = editRef.current
              }}
              title={t("Drag to trim the end")}
            />
            {/* playhead: line + grab knob + live time readout */}
            <div
              className="absolute top-0 h-full pointer-events-none z-10"
              style={{ left: pct(playhead) }}
            >
              <div className="absolute inset-y-0 -left-px w-0.5 bg-white shadow" />
              <div className="absolute top-0 -left-1.5 w-3 h-3 rounded-full bg-white shadow ring-1 ring-black/30" />
              <span
                className={`absolute top-0 text-[10px] tabular-nums bg-black/70 text-white px-1 py-0.5 rounded whitespace-nowrap ${playhead / Math.max(duration, 0.1) > 0.85 ? 'right-2.5' : 'left-2.5'
                  }`}
              >
                {fmt(playhead)}
              </span>
            </div>
          </div>
        </div>
      </div>

      <div className="flex gap-2 flex-wrap text-xs">
        <button
          className="bg-raised px-2.5 py-1.5 rounded-md hover:bg-raised/70 inline-flex items-center gap-1.5"
          onClick={() => trimToPlayhead('start')}
          title={t("Set the clip's START to the playhead (I)")}
        >
          <TrimStart /> Trim start here
        </button>
        <button
          className="bg-raised px-2.5 py-1.5 rounded-md hover:bg-raised/70 inline-flex items-center gap-1.5"
          onClick={() => trimToPlayhead('end')}
          title={t("Set the clip's END to the playhead (O)")}
        >
          <TrimEnd /> Trim end here
        </button>
        <button
          className="bg-raised px-2.5 py-1.5 rounded-md hover:bg-raised/70 inline-flex items-center gap-1.5"
          onClick={splitAtPlayhead}
          title={t("Split the section at the playhead (S)")}
        >
          <Scissors /> Split at playhead
        </button>
        <button
          className="bg-raised px-2.5 py-1.5 rounded-md hover:bg-raised/70 disabled:opacity-40 inline-flex items-center gap-1.5"
          disabled={playheadSeg < 0 || keep.length <= 1}
          onClick={deleteSelected}
          title={t("Delete the section the playhead is in (Delete)")}
        >
          <Trash /> Delete section
        </button>
        <button
          className="bg-raised px-2.5 py-1.5 rounded-md hover:bg-raised/70 disabled:opacity-40 inline-flex items-center gap-1.5"
          disabled={words.length < 2}
          onClick={tightenPauses}
          title={t("Automatically remove silences longer than 0.6s")}
        >
          <Zap /> Tighten pauses
        </button>
        <button
          className="bg-raised px-2.5 py-1.5 rounded-md hover:bg-raised/70 disabled:opacity-40 inline-flex items-center gap-1.5"
          disabled={words.length === 0}
          onClick={censorProfanity}
          title={t("Mute every swear word — audio silenced and captions censored (f**k), so platforms can't flag either")}
        >
          <Ban /> Censor swearing
        </button>
        <span className="text-muted self-center ml-auto tabular-nums">
          {keep.reduce((s, [a, b]) => s + (b - a), 0).toFixed(1)}s / {duration.toFixed(1)}s
        </span>
      </div>

      {/* ── Quick Viral Templates Switcher ── */}
      <div className="flex items-center gap-2 px-3 py-2 bg-base/60 border border-white/[0.07] rounded-lg text-xs flex-wrap">
        <span className="font-semibold text-accent uppercase tracking-wider text-[11px] inline-flex items-center gap-1">
          <Zap size={12} /> Viral Templates
        </span>
        <div className="flex gap-1.5 flex-wrap">
          {TEMPLATES.map((tmpl) => (
            <button
              key={tmpl.id}
              type="button"
              onClick={() => applyTemplateToEditor(tmpl)}
              className="px-2.5 py-1 rounded-md bg-surface hover:bg-accent/15 hover:text-accent border border-white/[0.07] text-ink text-xs transition-colors inline-flex items-center gap-1"
              title={tmpl.description}
            >
              <span>{tmpl.name}</span>
              <span className="text-[10px] text-muted tabular-nums">({tmpl.format === 'shorts' ? '9:16' : '16:9'})</span>
            </button>
          ))}
        </div>
        <button
          type="button"
          onClick={() => {
            setActiveTab('layout')
            setGaming(gaming ?? storedGaming ?? { by: 'clip', preset: 'split', divider: 0.32 })
            setGamingOpen(true)
          }}
          className="px-2.5 py-1 rounded-md bg-accent/15 text-accent hover:bg-accent/25 border border-accent/30 text-xs font-medium ml-auto inline-flex items-center gap-1.5 cursor-pointer transition-colors"
          title="Open visual facecam & game layout editor"
        >
          <LayoutFrame size={12} />
          <span>Customize Layout &amp; Cam</span>
        </button>
      </div>

      {/* ── editing tabs (grouped, CapCut-style) ── */}
      <div className="flex gap-1 border-b border-white/[0.08] text-xs overflow-x-auto" role="tablist">
        {tabs.map((t) => {
          const changed =
            (t.id === 'layout' && (layoutDirty || gamingDirty)) ||
            (t.id === 'captions' && (styleDirty || captionsDirty || wordEdits.length > 0 || speakerDirty)) ||
            (t.id === 'watermark' && wmDirty) ||
            (t.id === 'motion' &&
              ((edit.speed ?? 1) !== 1 || !!edit.hook || !!edit.music))
          return (
            <button
              key={t.id}
              role="tab"
              aria-selected={activeTab === t.id}
              onClick={() => setActiveTab(t.id)}
              className={`px-3 py-2 -mb-px border-b-2 whitespace-nowrap inline-flex items-center gap-1.5 transition-colors ${activeTab === t.id
                ? 'border-accent text-accent font-medium'
                : 'border-transparent text-muted hover:text-ink'
                }`}
            >
              <span aria-hidden className="inline-flex items-center">{t.icon}</span>
              <span>{t.label}</span>
              {changed && <span className="size-1.5 rounded-full bg-accent" />}
            </button>
          )
        })}
      </div>

      {/* transcript — click a word to mute it, or turn on text-editing mode */}
      {activeTab === 'captions' && words.length > 0 && (
        <div className="space-y-1.5">
          <div className="flex items-center gap-2 flex-wrap">
            <button
              onClick={() => {
                setWordMode(mode === 'text' ? 'mute' : 'text')
                setEditingWord(null)
              }}
              className={`text-xs px-2.5 py-1 rounded-md ${mode === 'text' ? 'bg-accent/20 text-accent font-medium' : 'bg-raised text-muted hover:text-ink'
                }`}
              title={t("Fix words the transcription got wrong — the burned caption text updates on Apply")}
            >
              <Pencil className="mr-1.5" />
              Edit caption text{mode === 'text' ? ' — ON' : ''}
            </button>
            {/* Only with "Second speaker in another colour" on for this clip. */}
            {speakerOn && words.length > 0 && (
              <button
                disabled={!canFixSpeakers}
                onClick={() => {
                  setWordMode(mode === 'speaker' ? 'mute' : 'speaker')
                  setEditingWord(null)
                  lastSpeakerWord.current = null
                }}
                className={`text-xs px-2.5 py-1 rounded-md disabled:opacity-50 disabled:cursor-not-allowed ${mode === 'speaker'
                  ? 'bg-accent/20 text-accent font-medium'
                  : 'bg-raised text-muted hover:text-ink'
                  }`}
                title={
                  canFixSpeakers
                    ? 'Put right who is talking: switch words to the other speaker’s colour, or back'
                    : 'Apply once with “Second speaker in another colour” ticked, so the second voice is found. Then fix it here.'
                }
              >
                <Chat className="mr-1.5" />
                Fix speakers{mode === 'speaker' ? ' — ON' : ''}
              </button>
            )}
            {mode === 'speaker' && (
              <>
                <button
                  onClick={swapSpeakers}
                  className="text-xs px-2.5 py-1 rounded-md bg-raised text-muted hover:text-ink"
                  title={t("Switch every caption of this clip: for when the wrong person was taken as the main speaker, or the whole clip is the other one")}
                >
                  Swap speakers
                </button>
                {fixedByHand && (
                  <button
                    onClick={speakersAsHeard}
                    className="text-xs px-2.5 py-1 rounded-md bg-raised text-muted hover:text-ink"
                    title={t("Drop every fix made by hand on this clip and go by what was heard")}
                  >
                    Back to automatic
                  </button>
                )}
              </>
            )}
            <span className="text-[11px] text-muted">
              {mode === 'speaker'
                ? fixing.whole
                  ? 'Click a word to switch who says its caption.'
                  : 'Click a word to switch who says it. Shift-click switches every word up to it.'
                : mode === 'text'
                  ? 'Click a word below to retype it. Click the button again when done.'
                  : 'Click a word to mute it (audio silent, caption censored).'}
            </span>
          </div>
          <div
            className={`max-h-28 overflow-y-auto bg-base rounded-md p-2 leading-6 ${mode === 'speaker' ? 'select-none' : ''
              }`}
          >
            {words.map((w, i) => {
              if (editingWord?.i === i) {
                return (
                  <input
                    key={i}
                    autoFocus
                    value={editingWord.value}
                    onChange={(e) => setEditingWord({ i, value: e.target.value })}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') keepWord(w, editingWord.value)
                      if (e.key === 'Escape') {
                        // This word's box only. Let through, it reached
                        // EditorModal's Escape too and closed the editor with
                        // every edit in it.
                        e.stopPropagation()
                        dropWord()
                      }
                    }}
                    onBlur={() => {
                      if (!wordBoxDone.current) keepWord(w, editingWord.value)
                    }}
                    className="text-xs mr-1 w-24 bg-raised border border-accent rounded px-1"
                    aria-label={`Correct the word ${w.word}`}
                  />
                )
              }
              const inRemoved = removed.some(([a, b]) => w.start >= a && w.end <= b)
              const muted = wordMuted(w)
              const corrected = wordEdits.find((x) => x.start === w.start)
              // Fix speakers: whether a click on this word switches anything
              // (a word, or its whole saved caption), and who says it now.
              const fixable = mode === 'speaker' && fixing.stretch(i) !== null
              const theirs = fixable && whoSays[i] === 1
              return (
                <button
                  key={i}
                  onClick={(e) =>
                    mode === 'speaker'
                      ? clickSpeaker(i, e.shiftKey)
                      : mode === 'text'
                        ? openWordBox(i, corrected?.to ?? w.word)
                        : toggleWord(w)
                  }
                  className={`text-xs mr-1 rounded px-0.5 ${muted
                    ? 'line-through text-red-400 bg-red-500/10'
                    : corrected
                      ? 'text-accent bg-accent/10'
                      : inRemoved
                        ? 'text-muted/40 line-through'
                        : 'text-muted hover:text-ink hover:bg-raised'
                    }`}
                  // A bar under the other speaker's words, in their caption
                  // colour. Not an underline: muted and cut words are struck
                  // through, and the two are one CSS property.
                  style={
                    theirs && !inRemoved
                      ? { borderBottom: `2px solid ${captionStyle.second_speaker_color}`, borderRadius: 0 }
                      : undefined
                  }
                  title={
                    mode === 'speaker'
                      ? !fixable
                        ? 'No caption holds this word'
                        : theirs
                          ? 'The other speaker says this — click to make it the main speaker’s'
                          : 'The main speaker says this — click to make it the other speaker’s'
                      : mode === 'text'
                        ? corrected
                          ? `Caption says “${corrected.to}” — click to change`
                          : 'Click to retype this word'
                        : muted
                          ? 'Un-mute this word (audio and caption come back)'
                          : 'Mute this word — audio goes silent and the caption shows it censored (f**k)'
                  }
                >
                  {corrected?.to ?? w.word}
                </button>
              )
            })}
          </div>
        </div>
      )}

      {/* caption font & style for this clip */}
      {activeTab === 'captions' && (
        <div className="border border-raised/60 rounded-lg p-3">
          <label
            className="flex items-center gap-1.5 cursor-pointer text-xs mb-2"
            title={t("Burn captions into this clip. Off keeps the clip without captions when you edit it; Apply or Update preview to see it.")}
          >
            <input
              type="checkbox"
              checked={captionsOn}
              onChange={(e) => setCaptionsOn(e.target.checked)}
            />
            Captions
          </label>
          <p className="label mb-2">Caption font &amp; style</p>
          <CaptionStyleControls
            idPrefix={`clip-${clip.id}`}
            style={captionStyle}
            onChange={(key, value) => setCaptionStyle((s) => ({ ...s, [key]: value }))}
          />
        </div>
      )}

      {/* translated subtitles — its own section, not part of Captions, and
          fenced off so a fault in this optional feature cannot blank the
          editor or endanger an unsaved edit */}
      {activeTab === 'subtitles' && (
        <FeatureBoundary name="Subtitles">
          <MultilingualExport
            clipId={clip.id}
            videoId={clip.video_id}
            onPreview={onTranslationPreview}
          />
        </FeatureBoundary>
      )}

      {/* watermark / branding for this clip */}
      {activeTab === 'watermark' && (
        <div className="border border-raised/60 rounded-lg p-3 space-y-2">
          {!watermark ? (
            <button
              className="bg-raised px-2.5 py-1.5 rounded-md text-xs hover:bg-raised/70"
              onClick={() => setWatermark({ ...DEFAULT_WATERMARK })}
            >
              + Add a watermark to this clip
            </button>
          ) : (
            <>
              <div className="flex justify-end">
                <button
                  className="text-xs text-muted hover:text-red-400"
                  onClick={() => setWatermark(null)}
                  title={t("Remove the watermark from this clip")}
                >
                  Remove watermark
                </button>
              </div>
              <WatermarkControls
                config={watermark}
                landscape={isLandscape}
                onChange={(patch) => setWatermark({ ...(watermark ?? DEFAULT_WATERMARK), ...patch })}
              />
              <p className="text-[11px] text-muted/70">Tip: drag it on the preview to place it exactly.</p>
            </>
          )}
        </div>
      )}

      {/* audio controls */}
      {activeTab === 'audio' && (
        <div className="flex items-center gap-3 flex-wrap text-xs">
          {/* Proposes cuts into the normal edit list, so they are drawn on the
            timeline and can be adjusted or undone before anything renders. */}
          <button
            className="btn-ghost !py-1 text-xs"
            disabled={tightening}
            title={t("Find pauses and filler words (um, uh) and cut them. The cuts appear on the timeline for you to check — nothing renders until you Apply.")}
            onClick={async () => {
              setTightening(true)
              setTightenNote('')
              try {
                const r = await api.tightenClip(clip.id)
                if (r.cuts === 0) {
                  setTightenNote('Nothing to trim — no dead air or filler found.')
                } else {
                  push({ ...edit, keep: r.keep })
                  setTightenNote(
                    `${r.cuts} cut(s), ${r.removed_seconds.toFixed(1)}s removed → ${r.new_duration.toFixed(1)}s. Undo if it took too much.`
                  )
                }
              } catch (err) {
                setTightenNote(`Error: ${err instanceof Error ? err.message : String(err)}`)
              } finally {
                setTightening(false)
              }
            }}
          >
            {tightening ? 'Finding…' : 'Trim pauses & filler'}
          </button>
          {tightenNote && <span className="text-muted">{tightenNote}</span>}
          <label
            className="flex items-center gap-1.5 cursor-pointer"
            title={t("Remove ALL of the clip's audio — e.g. to post it with background music only")}
          >
            <input
              type="checkbox"
              checked={edit.mute_all}
              onChange={(e) => push({ ...edit, mute_all: e.target.checked })}
            />
            Mute all
          </label>
          <label className="flex items-center gap-1.5">
            Volume
            <input
              type="range"
              min={0}
              max={200}
              value={Math.round(edit.volume * 100)}
              disabled={edit.mute_all}
              className="w-24 accent-[#38BDF8]"
              onChange={(e) => setEdit({ ...edit, volume: Number(e.target.value) / 100 })}
              onMouseUp={() => setHistory((h) => [...h.slice(-30), { edit }])}
            />
            <span className="tabular-nums w-8">{Math.round(edit.volume * 100)}%</span>
          </label>
          {(['fade_in', 'fade_out'] as const).map((k) => (
            <label key={k} className="flex items-center gap-1.5">
              {k === 'fade_in' ? 'Fade in' : 'Fade out'}
              <select
                value={edit[k]}
                onChange={(e) => push({ ...edit, [k]: Number(e.target.value) })}
                className="bg-base border border-raised rounded px-1 py-0.5"
              >
                <option value={0}>off</option>
                <option value={0.3}>0.3s</option>
                <option value={0.5}>0.5s</option>
                <option value={1}>1s</option>
              </select>
            </label>
          ))}
        </div>
      )}

      {/* layout & framing tab */}
      {activeTab === 'layout' && (
        <div className="border border-white/[0.08] bg-base/40 rounded-lg p-3 space-y-3">
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold uppercase tracking-wider text-accent inline-flex items-center gap-1.5">
              <LayoutFrame size={13} /> Layout &amp; Split-Screen Framing
            </span>
            {gaming && (
              <button
                type="button"
                className="btn-accent !py-1 !px-2.5 text-xs font-semibold inline-flex items-center gap-1.5"
                onClick={() => setGamingOpen(true)}
              >
                <LayoutFrame size={12} />
                <span>Open Visual Box Editor</span>
              </button>
            )}
          </div>

          {/* Format selector: 9:16 Shorts vs 16:9 Longform */}
          <div className="flex items-center gap-2 pb-2 border-b border-white/[0.07]">
            <span className="text-muted text-xs font-medium">Format:</span>
            {[
              ['shorts', 'Shorts (9:16)'],
              ['longform', 'Longform (16:9)']
            ].map(([fKey, fLabel]) => {
              const isSelected = (isLandscape ? 'longform' : 'shorts') === fKey
              return (
                <button
                  key={fKey}
                  type="button"
                  onClick={() => {
                    const nextLandscape = fKey === 'longform'
                    setIsLandscape?.(nextLandscape)
                    if (nextLandscape) {
                      setLayout('center')
                      setGaming(null)
                      updatePreviewRef.current?.({ layout: 'center', gaming: null, profile: 'landscape', clearProfile: false })
                    } else {
                      const nextG = gaming ?? storedGaming ?? { by: 'clip', preset: 'split', divider: 0.32, game_fit: 'fit', game_anchor: 'center' }
                      setGaming(nextG)
                      updatePreviewRef.current?.({ gaming: nextG, profile: null, clearProfile: true })
                    }
                  }}
                  className={`px-3 py-1 rounded text-xs font-medium transition-colors ${isSelected
                    ? 'bg-accent text-white font-semibold shadow-sm'
                    : 'bg-raised text-muted hover:text-ink'
                    }`}
                >
                  {fLabel}
                </button>
              )
            })}
          </div>

          {isLandscape && (
            <div className="space-y-2 text-xs">
              <div className="flex items-center gap-2 flex-wrap">
                <span className="text-muted">Mode:</span>
                {[
                  ['center', 'Center', 'Standard 16:9 horizontal stream'],
                  ['letterbox', 'Letterbox Blur', 'Framed on blurred ambient backdrop']
                ].map(([val, lab, tip]) => (
                  <button
                    key={val}
                    type="button"
                    onClick={() => {
                      setLayout(val)
                      setGaming(null)
                      updatePreviewRef.current?.({ layout: val, gaming: null, profile: 'landscape' })
                    }}
                    className={`px-3 py-1.5 rounded-md ${layout === val
                      ? 'bg-accent/20 text-accent font-semibold border border-accent/40'
                      : 'bg-raised text-muted hover:text-ink'
                      }`}
                    title={tip}
                  >
                    {lab}
                  </button>
                ))}
              </div>
              <p className="text-[11px] text-muted">
                Widescreen 1920×1080 horizontal clip for YouTube and standard video players.
              </p>
            </div>
          )}

          {!isLandscape && isVerticalLive && (
            <p className="text-xs text-muted">Layout: Vertical Live keeps the stream’s native 9:16 layout.</p>
          )}

          {!isLandscape && !isVerticalLive && (
            <div className="space-y-2 text-xs">
              <div className="flex items-center gap-2 flex-wrap">
                <span className="text-muted">Mode:</span>
                {(
                  [
                    ['split', 'Gaming / Reaction', 'Webcam and game split or layered together (70/30, PiP, etc.)'],
                    ['track', 'Auto (AI)', 'Subject tracking or letterbox picked automatically'],
                    ['letterbox', 'Letterbox', 'Full frame on blurred backdrop'],
                    ['center', 'Center', 'Static center crop, no tracking']
                  ] as const
                ).map(([value, label, tip]) => (
                  <button
                    key={value}
                    onClick={() => {
                      if (value === 'split') {
                        setGaming(gaming ?? storedGaming ?? { by: 'clip', preset: 'split', divider: 0.32 })
                      } else {
                        setLayout(value)
                        setGaming(null)
                      }
                    }}
                    className={`px-3 py-1.5 rounded-md ${(gaming ? 'split' : layout) === value
                      ? 'bg-accent/20 text-accent font-semibold border border-accent/40'
                      : 'bg-raised text-muted hover:text-ink'
                      }`}
                    title={tip}
                  >
                    {label}
                  </button>
                ))}
              </div>

              {gaming && (
                <div className="bg-base/60 rounded-lg p-2.5 border border-raised/60 space-y-2">
                  <div className="flex items-center gap-2 flex-wrap">
                    <span className="text-muted font-medium">Quick Presets:</span>
                    {[
                      ['split', 'Viral Split 70/30', { divider: 0.32, order: 'cam_top' as const, game_fit: 'fill' as const }],
                      ['circle_cam', 'Reaction PiP (Circle)', { game_fit: 'fill' as const }],
                      ['fullscreen', 'Full Gameplay', { game_fit: 'fill' as const }],
                      ['half', 'Half & Half (50/50)', { divider: 0.5, order: 'cam_top' as const }],
                      ['small_cam', 'Small Cam Corner', { game_fit: 'fill' as const }]
                    ].map(([pId, pLabel, pOpts]) => (
                      <button
                        key={pId as string}
                        type="button"
                        onClick={() => {
                          const updated = { ...gaming, preset: pId as string, ...(pOpts as object) }
                          setGaming(updated)
                          void api.patchClip(clip.id, { render_opts: { gaming: updated } }).catch(() => undefined)
                          setNotice(`Switched layout to ${pLabel}`)
                        }}
                        className={`px-2.5 py-1 rounded text-xs ${gaming.preset === pId
                          ? 'bg-accent text-white font-medium shadow-sm'
                          : 'bg-raised text-ink hover:bg-raised/70'
                          }`}
                      >
                        {pLabel as string}
                      </button>
                    ))}
                  </div>

                  <div className="flex items-center justify-between text-xs pt-1 text-muted">
                    <span>{describeSplit(gaming, gamingDirty)}</span>
                    <button
                      type="button"
                      className="text-xs text-accent hover:underline flex items-center gap-1 font-medium"
                      onClick={() => setGamingOpen(true)}
                    >
                      <span>Adjust webcam/game boundaries</span> ↗
                    </button>
                  </div>
                </div>
              )}
            </div>
          )}
        </div>
      )}

      {gamingOpen && gaming && (
        <GamingLayoutEditor
          source={{ clipId: clip.id }}
          context="clip"
          settings={gaming}
          remember={rememberGaming}
          onClose={() => setGamingOpen(false)}
          onDone={async (next, remember) => {
            setGaming(next)
            setRememberGaming(remember)
            const nextStyle = next.caption_y !== undefined ? { ...captionStyle, caption_y: next.caption_y } : captionStyle
            if (next.caption_y !== undefined) setCaptionStyle(nextStyle)
            try {
              await api.patchClip(clip.id, {
                render_opts: {
                  gaming: next,
                  ...(next.caption_y !== undefined ? { caption_style: nextStyle } : {})
                }
              })
              setNotice('Saved layout to clip — updating preview…')
              onChanged()
              updatePreview({ gaming: next, captionStyle: nextStyle })
            } catch (e) {
              console.warn('Could not patch clip layout:', e)
            }
          }}
          onSaveAndRerender={async (next, remember) => {
            setGaming(next)
            setRememberGaming(remember)
            const nextStyle = next.caption_y !== undefined ? { ...captionStyle, caption_y: next.caption_y } : captionStyle
            if (next.caption_y !== undefined) setCaptionStyle(nextStyle)
            setNotice('Re-rendering clip with new layout on GPU…')
            try {
              const currentOpts = buildRenderOpts()
              const res = await api.rerenderClip(
                clip.id,
                undefined,
                { ...currentOpts, gaming: next, ...(next.caption_y !== undefined ? { caption_style: nextStyle } : {}) },
                usedSuggestions()
              )
              setNotice(`Re-render queued (Job #${res.job_id}) — updating preview.`)
              onChanged()
              onReloadClip?.()
              updatePreview({ gaming: next, captionStyle: nextStyle })
            } catch (e) {
              setNotice(`Error: ${e instanceof Error ? e.message : String(e)}`)
            }
          }}
        />
      )}

      {/* speed / hook title / music — the Effects tab */}
      {activeTab === 'motion' && (
        <div className="space-y-2 text-xs">
          <div className="flex items-center gap-3 flex-wrap">
            <label className="flex items-center gap-1.5">
              Speed
              <select
                value={edit.speed ?? 1}
                onChange={(e) => push({ ...edit, speed: Number(e.target.value) })}
                className="bg-base border border-raised rounded px-1 py-0.5"
              >
                {[0.75, 1, 1.25, 1.5, 2].map((s) => (
                  <option key={s} value={s}>
                    {s}x
                  </option>
                ))}
              </select>
            </label>
            <label className="flex items-center gap-1.5 flex-1 min-w-48">
              Hook title
              <input
                value={edit.hook?.text ?? ''}
                placeholder={t("big top text for the first seconds, e.g. WAIT FOR IT…")}
                className="flex-1 bg-base border border-raised rounded px-2 py-1"
                onChange={(e) =>
                  setEdit({
                    ...edit,
                    hook: e.target.value.trim()
                      ? {
                        text: e.target.value,
                        seconds: edit.hook?.seconds ?? 3,
                        style: edit.hook?.style ?? 'viral_pop'
                      }
                      : null
                  })
                }
                onBlur={() => setHistory((h) => [...h.slice(-30), { edit }])}
              />
            </label>
            {edit.hook && (() => {
              const presets = [2, 3, 5, 8]
              const isFullHook = edit.hook.seconds >= duration - 0.5
              const selectVal = isFullHook ? 'full' : String(edit.hook.seconds)
              const hasCustom = !isFullHook && !presets.includes(edit.hook.seconds)
              return (
                <>
                  <select
                    value={selectVal}
                    onChange={(e) => {
                      const val = e.target.value
                      const nextSec =
                        val === 'full'
                          ? Number(Math.max(2, duration + 0.65).toFixed(2))
                          : Number(val)
                      push({ ...edit, hook: { ...edit.hook!, seconds: nextSec } })
                    }}
                    className="bg-base border border-raised rounded px-1.5 py-0.5 tabular-nums"
                    aria-label={t("How long the hook title stays on screen")}
                  >
                    {presets.map((s) => (
                      <option key={s} value={String(s)}>
                        {s}s
                      </option>
                    ))}
                    {hasCustom && (
                      <option value={String(edit.hook.seconds)}>
                        {edit.hook.seconds}s
                      </option>
                    )}
                    <option value="full">Full clip</option>
                  </select>
                  <select
                    value={edit.hook.style ?? 'viral_pop'}
                    onChange={(e) =>
                      push({
                        ...edit,
                        hook: { ...edit.hook!, style: e.target.value as HookStyle }
                      })
                    }
                    className="bg-base border border-raised rounded px-1.5 py-0.5"
                    aria-label={t("Hook banner visual style")}
                    title={t("Hook visual style")}
                  >
                    <option value="viral_pop">Viral Pop</option>
                    <option value="tiktok_card">TikTok Card</option>
                    <option value="glass_pill">Glass Pill</option>
                  </select>
                </>
              )
            })()}
          </div>
          <div className="flex items-center gap-3 flex-wrap">
            <label className="flex items-center gap-1.5 flex-1 min-w-56">
              Music
              <input
                value={edit.music?.path ?? ''}
                placeholder={t("background music — loops under the clip")}
                className="flex-1 bg-base border border-raised rounded px-2 py-1"
                onChange={(e) =>
                  setEdit({
                    ...edit,
                    music: e.target.value.trim()
                      ? {
                        path: e.target.value,
                        volume: edit.music?.volume ?? 0.25,
                        duck: edit.music?.duck ?? true
                      }
                      : null
                  })
                }
                onBlur={() => setHistory((h) => [...h.slice(-30), { edit }])}
              />
            </label>
            <button
              className="bg-raised px-2.5 py-1 rounded-md hover:bg-raised/70"
              onClick={async () => {
                const path = await window.studio.pickAudioFile()
                if (path) {
                  push({
                    ...edit,
                    music: {
                      path,
                      volume: edit.music?.volume ?? 0.25,
                      duck: edit.music?.duck ?? true
                    }
                  })
                }
              }}
              title={t("Choose a music file from your computer")}
            >
              <Folder className="mr-1.5" />
              Browse…
            </button>
            {edit.music && (
              <>
                <label className="flex items-center gap-1.5">
                  Vol
                  <input
                    type="range"
                    min={5}
                    max={100}
                    value={Math.round(edit.music.volume * 100)}
                    className="w-20 accent-[#38BDF8]"
                    onChange={(e) =>
                      setEdit({ ...edit, music: { ...edit.music!, volume: Number(e.target.value) / 100 } })
                    }
                  />
                </label>
                <label className="flex items-center gap-1.5 cursor-pointer" title={t("Music automatically dips whenever the creator talks")}>
                  <input
                    type="checkbox"
                    checked={edit.music.duck}
                    onChange={(e) => push({ ...edit, music: { ...edit.music!, duck: e.target.checked } })}
                  />
                  Duck under voice
                </label>
              </>
            )}
          </div>
        </div>
      )}

      {/* Color and AI-edit tabs (moved in from the editor's side column). */}
      {activeTab === 'color' && (
        <ColorControls clip={clip} videoRef={videoRef} onChanged={onChanged} />
      )}
      {activeTab === 'ai' && <EditChat clip={clip} onQueued={setNotice} />}

      {/* Publishing. Fenced like the other optional panels: a failure in here
          must not blank an editor holding unsaved trims. */}
      {activeTab === 'youtube' && ytEnabled && ytStatus?.enabled && (
        <FeatureBoundary name="YouTube publishing">
          <YouTubePanel
            clip={clip}
            status={ytStatus}
            // Unsaved edits mean the publish renders first, through the very
            // same job Apply edits queues — so what lands on YouTube is what
            // the preview showed, and the timeline stays editable after.
            // Suggestions used in this session go with it, as with Apply.
            pendingRender={dirty ? { render_opts: buildRenderOpts(), suggestions: usedSuggestions() } : null}
            duration={duration}
            currentTime={playhead}
            onOpenSettings={() => window.dispatchEvent(new CustomEvent('open-settings'))}
          />
        </FeatureBoundary>
      )}

      {/* Multi-platform publishing, fenced the same way. Unlike the YouTube
          panel this one does not render first when there are unsaved edits:
          it uploads the clip file as it stands, so the button is held until
          the edits are applied rather than quietly publishing a stale cut. */}
      {activeTab === 'uploadpost' && publishReady && activeStatus && (
        <FeatureBoundary name="Upload-Post publishing">
          {dirty ? (
            <p className="text-sm text-muted">
              Apply your edits first — publishing sends the rendered file, so unsaved
              trims would not be in it.
            </p>
          ) : (
            <UploadPostPanel
              clip={clip}
              status={activeStatus}
              provider={provider}
              otherAvailable={upReady && wsReady}
              onSwitchProvider={setProvider}
            />
          )}
        </FeatureBoundary>
      )}

      <FeatureBoundary name="Published links">
        <PublishedDiscordLinks key={clip.id} clipId={clip.id} />
      </FeatureBoundary>

      {/* draft preview: the real result — captions, hook, music, everything */}
      <div className="flex gap-2 items-center flex-wrap">
        <button
          className="bg-raised px-3 py-1.5 rounded-md text-xs font-medium hover:bg-raised/70 disabled:opacity-40"
          disabled={busy}
          onClick={() => updatePreview()}
          title={t("Renders the clip for real with ALL pending changes — same framing/zoom, tracking, captions, hook, music and speed as the final export. Can take up to a minute.")}
        >
          {busy ? (
            'Rendering…'
          ) : (
            <span className="inline-flex items-center gap-1.5">
              <Refresh /> Update preview
            </span>
          )}
        </button>
        {draftActive && (
          <button
            className="text-xs text-muted hover:text-ink inline-flex items-center gap-1.5"
            onClick={backToOriginal}
          >
            <Film /> Show rendered clip
          </button>
        )}
        {draftStale && (
          <span className="text-xs text-yellow-400">
            Edits changed since this draft — update the preview
          </span>
        )}
      </div>

      <button
        className="btn-accent w-full disabled:opacity-40"
        disabled={busy || !dirty}
        onClick={apply}
        title={dirty ? 'Re-render the clip with your changes' : 'No changes yet — edit something first'}
      >
        {busy ? 'Queuing…' : dirty ? 'Apply edits (re-render)' : 'Apply edits — no changes yet'}
      </button>
      {notice && <p className="text-xs text-muted">{notice}</p>}
      <p className="text-[11px] text-muted/70">
        Cuts, mutes and speed are simulated instantly as you play. For the TRUE result — updated
        caption text, hook title, music, exact framing — press “Update preview” (a real render,
        up to a minute). Nothing is final until Apply.
      </p>
    </div>
  )
}
