/** Why a finished run produced the clips it did. Absent on videos processed
 *  before runs were summarised, so every reader must cope with null. */
export interface RunOutcome {
  clips: number
  candidates: number
  best_score: number | null
  min_score: number
  rejected: Record<string, number>
  measured: number
  nothing_detected: number
  /** Only set when no clips came out, and only when the evidence earns it.
   *  'render_failed': clips were chosen, and every one failed while being
   *  made (core/outcome.py note_render_failures). */
  cause:
    | 'no_people'
    | 'duplicates'
    | 'below_threshold'
    | 'no_candidates'
    | 'rated_out'
    | 'render_failed'
    | null
  /** Clips that failed while being made, and the commonest reason. Only
   *  present when at least one did. */
  render_failed?: number
  render_error?: string
  /** The clip direction given with the job, and what came of it. */
  intent?: ClipDirection
  /** A Sports job: what the match gave (sports/core/clips.py report). */
  sport?: SportReport
  /** Moments Marketplace plugins rated under the minimum score, so they were
   *  set aside (core/outcome.py). Only present when above 0. */
  rated_out?: number
  /** Each Rate & understand and Suggest edits plugin's run on this video
   *  (plugins/steps.py). Only present when the job chose one. */
  steps?: StepRun[]
  /** What the plugin that looked for the moments says itself about a run in
   *  which it found none (core/pipeline.py). */
  said?: { plugin: string; text: string }[]
}

/** One Marketplace plugin's run on a video's moments (plugins/steps.py
 *  after_finding), or on its clips (suggest_edits): what it was asked, and
 *  what came of it. */
export interface StepRun {
  plugin: string
  version: string
  /** Its installed name; the id when it wasn't installed. */
  name: string
  /** What it was asked for: ['understand'], ['rate'] or both, or ['edit']. */
  steps: string[]
  ok: boolean
  /** Moments (clips, in an edit run) it was given, said what happens in, and rated. */
  given: number
  noted: number
  rated: number
  /** Clips it suggested an edit for: only in an edit run. */
  suggested?: number
  /** Moments its rating put under the minimum score, so they were set aside. */
  set_aside: number
  /** Why it was skipped, in the creator's words (plugins/runner.py). */
  error?: string
}

/** What a match gave: the moments found by type, the score read off the
 *  scoreboard, and what couldn't be confirmed. */
export interface SportReport {
  sport: string
  highlights: string
  period: string
  found: Record<string, number>
  big_moments: number
  replays_grouped: number
  score: string
  scoreboard: boolean
  /** "broadcast" or "sideline" (a club camera, a phone); absent before it was reported. */
  footage?: string
  clips: number
  notes: string[]
}

export interface ClipDirection {
  direction: string
  understood: string[]
  not_found: string[]
  not_applied: string[]
  notes: string[]
  boosted: number
  added_windows: number
  required: number
}

export interface Video {
  video_id: string
  channel_id: string
  channel_name: string
  title: string
  status: string
  created_at: string
  updated_at: string
  clip_count: number
  process_seconds: number
  creator_id: number | null
  creator_name: string | null
  outcome?: RunOutcome | null
}

export interface SubScores {
  text?: number
  audio?: number
  visual?: number
  reaction?: number
  engagement?: number
  /** The gaming profile: how strongly chat, the streamer and the game mark an
   *  in-game moment here, what marked it, and the bonus when they agree. */
  game?: number
  game_why?: string
  game_bonus?: number
  /** The person's clip direction (analysis/intent.py): points it added, why,
   *  and the must-have this clip was kept for. */
  intent?: number
  intent_why?: string
  required?: string
  /** A Sports job: the moment this clip is (a goal, a save...), when it
   *  happened, what marked it, and the points it added. */
  sport_event?: string
  sport_label?: string
  sport_t?: number
  sport_minute?: number
  sport_why?: string
  sport_team?: string
  /** A player (or a team) as a match events list named them. */
  sport_player?: string
  /** A story reel joined from the match's clips: its kind and how many moments. */
  sport_reel?: string
  sport_parts?: number
  sport_period?: string
  sport_replay?: boolean
  sport_bonus?: number
  /** The game clock as the sport writes it ("Q4 0:32"), when the score bug was read. */
  sport_when?: string
  /** The game's situation that changed the moment's worth ("ties it, 0:02 left"). */
  sport_context?: string
  /** Someone on screen, only as the broadcast's own caption named them. */
  sport_person?: string
  /** A clip a community pipeline found: its id and version, its label for the
   *  moment and its reason, in the plugin's words (plugins/runner.py). */
  plugin?: string
  plugin_version?: string
  plugin_label?: string
  plugin_why?: string
  /** Rate & understand (plugins/steps.py): the score the moment was found
   *  with, set when it was first rated; each rating in the order it was
   *  applied (the last one counts); and what plugins said happens in it. */
  found_score?: number
  plugin_ratings?: PluginRating[]
  plugin_notes?: PluginNote[]
  /** Suggest edits (plugins/steps.py suggest_edits): what each plugin
   *  suggested for this clip, and what the creator did with it
   *  (plugins/edit_marks.py). None of it is in the clip until the creator
   *  uses it in the editor and applies their edits. */
  plugin_edits?: PluginEdit[]
  source?: string
  rerank_position?: number
}

/** What one plugin suggested for a clip, fitted to the editor's own controls
 *  (the SDK's host.read_edits). Every time is in seconds of the video. */
export interface SuggestedEdit {
  /** Spans to take out. */
  cuts?: [number, number][]
  /** Spans to silence; the picture stays. */
  mutes?: [number, number][]
  volume?: number
  fade_in?: number
  fade_out?: number
  speed?: number
  /** The editor's Hook title. */
  title_overlay?: { text: string; seconds: number }
  /** A layout: track, center or letterbox. */
  crop?: string
}

/** The editor fields one Use may set besides spans (plugins/edit_marks.py VALUES). */
export type SuggestionValue = 'volume' | 'fade_in' | 'fade_out' | 'speed' | 'hook' | 'crop'

/** What a used suggestion put in the clip's saved edit and is still there,
 *  in seconds of the video: Take it back takes out only this. */
export interface AppliedEdit {
  removed?: [number, number][]
  mutes?: [number, number][]
  muted_words?: MutedWord[]
  values?: Partial<Record<SuggestionValue, { before: unknown; after: unknown }>>
}

/** What a render says the creator used (POST /clips/{id}/render
 *  `suggestions`, and `render_first.suggestions` when publishing): each
 *  Use's additions, in seconds of the video. The worker keeps only what the
 *  render really changed. */
export interface UsedSuggestions {
  used: { id: string; applied: AppliedEdit }[]
}

/** One plugin's suggestion for one clip (scores.plugin_edits). */
export interface PluginEdit {
  /** The same for the same suggestion from the same plugin, across re-runs. */
  id: string
  plugin: string
  version?: string
  name?: string
  /** The clip's start and end, in seconds of the video, when it was suggested. */
  window?: [number, number]
  /** The shortest clip the video was made with: cuts were fitted to leave at least this. */
  min_length?: number
  edit: SuggestedEdit
  reason?: string
  state: 'new' | 'used' | 'hidden'
  /** Only on a used one. */
  applied?: AppliedEdit
  /** A forced re-run made the clip's file again without its saved edits. */
  remade?: boolean
}

/** A Marketplace plugin's score for one moment. Older entries may lack the name. */
export interface PluginRating {
  plugin: string
  version?: string
  name?: string
  score: number
  reason?: string
}

/** A Marketplace plugin's note on what happens in one moment. */
export interface PluginNote {
  plugin: string
  version?: string
  name?: string
  text: string
}

export interface CaptionLine {
  start: number
  end: number
  text: string
  /** Set on a line someone other than the main speaker says, when the
   *  caption style colours them (the engine marks it, video/captions.py
   *  tag_lines). */
  speaker?: number
}

/** Where in a clip someone other than the main speaker talks, as the render
 *  heard it (analysis/voice_turns.py): [start, end, speaker] in clip
 *  seconds, before any editor cuts. */
export type SpeakerTurn = [number, number, number]

/** One clip's captions translated into one language, held for review before
 *  anything is written to disk. `edited` means a human corrected the text,
 *  which protects it from being overwritten by a later re-translation. */
export interface Translation {
  language: string
  lines: CaptionLine[]
  post: { title?: string; description?: string; hashtags?: string[] }
  edited: boolean
  updated_at: string
}

/** A translated language being previewed over the editor's video: the
 *  translated lines, the English they replace (used to mask the captions
 *  already burned into the clip file), and the font a burn would use —
 *  non-Latin scripts need a font that has the glyphs or the preview shows
 *  boxes where the real burn would show text. */
export interface TranslationPreview {
  language: string
  lines: CaptionLine[]
  source: CaptionLine[]
  font: string | null
  style: Required<CaptionStyle>
}

/** Pending text overlays (hook title / restyled captions) drawn live over
 *  the editor preview so users see them without waiting for a render.
 *  Times are original-clip seconds; keep ranges map to the preview file. */
export interface LiveOverlay {
  hook: { text: string; seconds: number } | null
  captions: { lines: CaptionLine[]; style: Required<CaptionStyle> } | null
  bakedKeep?: [number, number][] // edits already burned into the preview file
  keep: [number, number][] // current pending edit — for hook timing
  // What's ALREADY burned into the preview file, so the overlay can mask it
  // with a blur strip while pending text is shown on top (otherwise the old
  // caption ghosts through behind the new one).
  burned?: { lines: CaptionLine[]; style: Required<CaptionStyle> } | null
  burnedHook?: { seconds: number } | null
}

/** A clip's caption style: one of Clips Kitty Editor's text presets, at the
 *  size and place the editor's Captions sheet offers (video/caption_presets.py). */
export interface CaptionStyle {
  /** The editor's preset id, e.g. "concat.bold-caption". */
  preset?: string
  size?: CaptionSize
  position?: 'bottom' | 'middle' | 'top'
  words_per_caption?: number
  /** Another colour for whoever isn't the main speaker (#126). */
  second_speaker?: boolean
  second_speaker_color?: string
  /** Keep captions clear of an app's own buttons and text. "off" keeps the
   *  editor's place. */
  safe_zone?: CaptionSafeZone
}

/** Where a caption dragged on the preview sits: its block's centre, as
 *  shares of the frame's width and height (0 to 1). Kept apart from
 *  CaptionStyle because a style without them is the plain one (the named
 *  position, in the middle across); null or absent puts the named place back. */
export interface CaptionSpot {
  x?: number | null
  y?: number | null
}

export type CaptionSize = 'small' | 'medium' | 'large'

export type CaptionSafeZone = 'off' | 'tiktok' | 'reels' | 'shorts'

/** One font file of the app's (the editor's own fonts), from GET /fonts. */
export interface BundledFace {
  file: string
  weight: number
  italic: boolean
}

/** One family of the app's fonts, from GET /fonts, named as the editor's
 *  presets name it. `urls` are engine paths, one per face, in `faces` order. */
export interface BundledFont {
  family: string
  weight: number | null
  scripts: string[]
  files: string[]
  faces?: BundledFace[]
  urls: string[]
  licence: string
}

/** A preset's whole look, as the editor resolves it (concat/src/presets.rs).
 *  Sizes are shares of the frame's height. */
export interface PresetLook {
  fontFamily: string
  fontSize: number
  fontWeight: number
  italic: boolean
  color: string
  opacity: number
  strokeWidth: number
  strokeColor: string
  shadow: boolean
  background: string
  backgroundRadius: number
  backgroundPaddingX: number
  backgroundPaddingY: number
  lineHeight: number
  tracking: number
}

/** One of the editor's text presets, from GET /caption-presets. */
export interface CaptionPreset {
  id: string
  name: string
  language: string
  sample: string
  style: PresetLook
}

export type FilterName =
  | 'none'
  | 'vibrant'
  | 'warm'
  | 'cool'
  | 'cinematic'
  | 'vintage'
  | 'bw'
  | 'fade'
  | 'golden'
  | 'tealorange'
  | 'cleangirl'
  | 'pinkglow'
  | 'peachy'
  | 'dreamy'
  | 'coast'
  | 'glow'

export interface Adjust {
  brightness?: number // -0.5..0.5, 0 = unchanged
  saturation?: number // 0..3, 1 = unchanged
  contrast?: number // 0.5..2, 1 = unchanged
  temperature?: number // -1..1, 0 = neutral (- cool, + warm)
  tint?: number // -1..1, 0 = neutral (- green, + magenta)
  sharpen?: number // 0..1, 0 = off
  vignette?: number // 0..1, 0 = off
}

export interface WatermarkConfig {
  type: 'text' | 'image' | 'both'
  text?: string
  font?: string
  font_size?: number
  color?: string
  opacity?: number
  position?: 'top_left' | 'top_right' | 'bottom_left' | 'bottom_right' | 'center' | 'moving' | 'custom'
  x?: number // custom position (0..1 fraction of frame width, watermark centre)
  y?: number // custom position (0..1 fraction of frame height)
  padding?: number
  scale?: number
  rotation?: number
  shadow?: boolean
  image_asset?: string
}

export interface BrandingProfile {
  id: number
  name: string
  config: WatermarkConfig
}

export interface MutedWord {
  start: number
  end: number
  word: string
}

/** Non-destructive manual edits (Shorts editor). All times are seconds
 *  relative to the clip start, on the clip's ORIGINAL timeline. */
export interface EditData {
  keep?: [number, number][]
  mutes: [number, number][]
  muted_words: MutedWord[]
  volume: number
  mute_all: boolean
  fade_in: number
  fade_out: number
  speed: number
  hook: { text: string; seconds: number } | null
  /** Background music: the person's own file (`path`). A clip from an older
   *  version can name a free track the app no longer ships (`library`, an
   *  id): it renders and opens without music. */
  music: { path?: string; library?: string; volume: number; duck: boolean } | null
}

/** One bundled sound from GET /assets/library. `url` is an engine path to
 *  prefix with the engine's address; `mood` is a sound effect's category. */
export interface LibrarySound {
  id: string
  kind: 'sfx'
  title: string
  mood: string
  seconds: number
  file: string
  url: string
  licence: string
}

export interface Word {
  start: number
  end: number
  word: string
}

export interface RenderOpts {
  crop?: 'track' | 'center' | 'bias_left' | 'bias_right' | 'letterbox'
  captions?: boolean
  /** False when the job that made the clip had captions off (#128); the
   *  clip's own `captions` wins over it. */
  job_captions?: boolean
  caption_style?: CaptionStyle
  caption_lines?: CaptionLine[]
  /** Saved by a render whose caption style has second_speaker on. */
  speaker_turns?: SpeakerTurn[]
  /** What a person said about who is talking, in the editor's Fix speakers:
   *  [start, end, 0 main | 1 other], laid over speaker_turns by the render
   *  (video/captions.py paint_turns). Sent whole; an empty list means none. */
  speaker_edits?: SpeakerTurn[]
  filter?: FilterName
  adjust?: Adjust
  edit?: EditData | null
  profile?: string // longform rendering profile (16:9); absent = vertical Short
  vertical_live?: boolean // an already-composed 9:16 live: whole frame, no crop
  /** Gaming / Reaction split (gaming/run.py). null turns it off for the clip. */
  gaming?: GamingSettings | null
  watermark?: WatermarkConfig | null
  /** A Sports job's clip: its sport, so a re-render frames the ball again. */
  sport?: string
}

/** Normalized [x, y, width, height] of a region of the SOURCE frame. */
export type FrameBox = [number, number, number, number]

/** A clip's Gaming / Reaction settings: the streamer's webcam in one half,
 *  the game (or the video being reacted to) in the other. */
export interface GamingSettings {
  /** The layout (gaming/layouts.json): split, basecam, half, fullscreen,
   *  blurred, small_cam, circle_cam, game_ui, mosaic, dual_cam, duo_split. */
  preset?: string
  /** Which goes on top in a stacked layout. */
  order?: 'cam_top' | 'game_top'
  /** The webcam band's share of the height, within the layout's range. */
  divider?: number
  /** The platform whose UI the streamer's face is kept clear of. */
  safe?: string
  /** A piece of the game's UI (Game UI, Mosaic), drawn by hand. */
  ui_box?: FrameBox | null
  /** A second webcam (Dual facecam, Duo split), drawn by hand. */
  cam2?: FrameBox | null
  /** Written by the render: the layout it could draw, and the face check. */
  used_preset?: string
  face?: { top: boolean; bottom: boolean }
  /** The webcam; null = no webcam (the game fills the screen). */
  cam?: FrameBox | null
  /** Who decided the webcam: drawn for this clip, remembered for the creator,
   *  found across the video, or to be found in this clip alone. */
  by?: 'user' | 'creator' | 'video' | 'clip'
  /** From before layouts: 'bottom' was the game on top. */
  cam_position?: 'top' | 'bottom'
  game_align?: 'left' | 'center' | 'right'
  /** The game drawn by hand; absent = found beside the webcam. */
  game_box?: FrameBox | null
  /** 'fit': the game whole, right against the webcam, blur above and below the two; 'fill': zoomed to fill. */
  game_fit?: 'fit' | 'fill'
  /** The stream's solid panels (a black chat bar, a splits timer), kept out of the game. */
  panels?: FrameBox[]
  /** Where the facecams and the Game UI were put on the Short: fractions of its width and height. */
  places?: Partial<Record<'cam' | 'cam2' | 'ui', FrameBox>>
  /** Written by the render: what the clip actually got. */
  layout?: 'split' | 'fill'
  used_cam?: FrameBox | null
}

export interface Clip {
  id: number
  video_id: string
  start_s: number
  end_s: number
  score: number
  hook: string
  path: string
  status: string
  scheduled_for: string | null
  title: string
  description: string
  hashtags: string[]
  scores: SubScores
  render_opts: RenderOpts
  created_at: string
  /** When the clip was exported, '' if never. Exporting sets it, and so does its star. */
  exported_at: string
  /** When a person last changed it, '' if never: its title, description or
   *  hashtags, or a re-render they asked for. Make clips again keeps it. */
  edited_at: string
  /** Changes whenever its video file does ('' with none): passed to
   *  api.mediaUrl, so a player shows the file as it is now (a clip Make clips
   *  again made again in place keeps its id). */
  media_version?: string
  /** Only for a clip whose file is a Clips Kitty Editor export (editor suite
   *  K2): the file's real length, and the project it came from ('' when
   *  that project is gone). */
  editor_export?: { seconds: number; project_id: string }
}

export interface Job {
  id: number
  type: 'process' | 'render' | 'translate'
  payload: string
  // 'cancelled' is written by the worker on a user cancel (server/jobs.py).
  status: 'queued' | 'running' | 'done' | 'failed' | 'cancelled'
  error: string
  created_at: string
  updated_at: string
}

/** One video's processing settings, snapshotted when it entered the queue.
 *  Editing one queued video's options can never reach another — each job
 *  owns its own copy. */
export interface JobOptions {
  whole?: boolean
  force?: boolean
  captions?: boolean
  caption_style?: CaptionStyle
  long_clips?: boolean
  podcast?: boolean
  /** Both people on screen, one above the other (video/two_people.py). With
   *  podcast it decides the framing; not with the other layouts. */
  two_people?: boolean
  /** An already-composed 9:16 live: keep its layout, skip face tracking
   *  (core/modes.py). Its own toggle; not combined with podcast or longform. */
  vertical_live?: boolean
  /** Gaming / Reaction: the streamer's webcam over the game or the video being
   *  reacted to (gaming/). Not combined with vertical_live, podcast or longform. */
  gaming?: boolean
  /** Score as a gaming stream (analysis/gaming.py): in-game moments and the
   *  reactions to them count, even with little said. Offered with Vertical
   *  Live; Gaming / Reaction always scores this way. */
  gaming_scoring?: boolean
  /** The split set up on the video's own frames before processing. */
  gaming_layout?: GamingSettings
  /** ...and kept for this creator's next videos. */
  gaming_remember?: boolean
  /** `shorts`: also make the 9:16 Shorts, in the same job (#98). */
  longform?: { mode: string; shorts?: boolean } | null
  watermark_profile_id?: number | null
  filter?: FilterName
  min_score?: number
  /** What the clips should be about, in the person's words: only adds points. */
  focus?: string
  max_clips?: number
  /** The Sports toggle: the match is scored and framed as that sport. */
  sport?: SportOption
  /** A community pipeline from the Marketplace finds the moments instead of
   *  Clips Kitty's own scoring (plugins/runner.py). Not with Sports, Gaming
   *  scoring or Longform; layouts still apply. */
  pipeline?: PipelineChoice
  /** Rate & understand (plugins/steps.py): up to 3 Marketplace plugins each
   *  that look at the moments once they're found. Understanders say what
   *  happens in them, for the titles; raters give each a new score, in this
   *  order, the last one counting. Not with Longform. */
  rate?: PipelineChoice[]
  understand?: PipelineChoice[]
  /** Suggest edits (plugins/steps.py suggest_edits): up to 3 Marketplace
   *  plugins that look at each clip about to be made and suggest edits,
   *  which wait for the creator in the editor. The job's own pipeline may be
   *  one of them. Not with Longform. */
  edit?: PipelineChoice[]
}

/** A job's pipeline: an installed plugin's id, and the settings changed from
 *  its defaults. No version: the installed (active) one runs. */
export interface PipelineChoice {
  id: string
  version?: string
  settings?: Record<string, unknown>
}

/** A Sports job's choices (sports.clean on the engine). */
export interface SportOption {
  name: string
  highlights?: string
  period?: string
  /** Teams or players to favour: only adds points, like a clip direction. */
  teams?: string
  /** With Custom highlights: the moments wanted, in the person's words. */
  request?: string
  /** What the footage is: absent means Automatic (club footage when no score box shows). */
  footage?: string
  /** The match's events as the person has them, one per line ("18:16 Goal"). */
  events?: string
  /** Story reels to join from the match's clips: 'recap', 'teams', 'players'. */
  reels?: string[]
  /** The phone screen the crop fills: absent is 'safe' (between the apps' top bar and caption), or 'full'. */
  screen?: string
}

/** One sport the engine offers (GET /sports), with its menus. */
export interface SportChoice {
  id: string
  label: string
  highlights: { id: string; label: string }[]
  periods: { id: string; label: string }[]
  /** Automatic, TV broadcast, Club or phone; absent from an engine that predates it. */
  footage?: { id: string; label: string }[]
  /** The Crop choice (basketball): clear of the apps' text, or full screen. Absent when the sport has none. */
  screens?: { id: string; label: string }[]
}

/** A queue row: the job, plus the video it is about. `display_title` comes
 *  from the videos table, so it is empty until the download names the video. */
export interface QueueJob {
  id: number
  type: 'process' | 'render' | 'translate' | 'editor_layout'
  status: 'queued' | 'running' | 'done' | 'failed' | 'cancelled'
  error: string
  position: number
  video_id: string
  display_title: string
  channel: string
  source_seconds: number
  url: string
  settings: JobOptions
  interrupted: 0 | 1
  attempts: number
  started_at: string
  finished_at: string
  created_at: string
  updated_at: string
  log_path: string
  /** A watched folder's recording, held back while another one is being recorded. */
  waiting_for_recording?: true
  /** What a finished Make clips again did; absent for every other job. */
  result?: RemakeResult
}

export interface QueueEstimate {
  /** Seconds for the WAITING videos only — the caller adds the running one. */
  queued_seconds: number
  per_video_seconds: number
  samples: number
  /** False until a few real runs exist; the UI softens its wording. */
  confident: boolean
}

export interface QueueSnapshot {
  processing: QueueJob[]
  queued: QueueJob[]
  completed: QueueJob[]
  failed: QueueJob[]
  paused: boolean
  estimate: QueueEstimate
  /** How many more videos may be queued right now. */
  capacity: number
  /** The cap on waiting + running videos (core/queue.py MAX_ACTIVE). */
  max_active: number
}

/** Why Make clips again keeps a clip (core/remake.py REASONS), in that order. */
export type RemakeReason =
  | 'longform'
  | 'story_reel'
  | 'edited'
  | 'published'
  | 'scheduled'
  | 'exported'
  | 'translated'
  | 'submitted'
  | 'chosen'
  | 'busy'
  | 'older'
  | 'unsure'

/** What Make clips again takes: a process job's options, less the link,
 *  force (the run is forced) and Longform (it makes the 9:16 clips again). */
export type RemakeOptions = Omit<JobOptions, 'force' | 'longform'> & { hashtags?: string[] }

/** GET /videos/{video_id}/remake: what the Library's Make clips again starts
 *  from (docs/editor-suite/api/step2-remake.md). */
export interface RemakePreview {
  video_id: string
  /** The last 9:16 run's options; {} when no run is left to read them from. */
  options: RemakeOptions
  from_job: number | null
  source: { kind: 'file' | 'link'; downloaded: boolean; link: string; usable: boolean }
  counts: {
    total: number
    replaced: number
    kept: number
    /** Each kept clip once, under its first reason. */
    kept_because: Partial<Record<RemakeReason, number>>
  }
  clips: { id: number; start_s: number; end_s: number; replace: boolean; reasons: RemakeReason[] }[]
  /** A process job for this video that is waiting or running. */
  queued_job: { job_id: number; status: 'queued' | 'running' } | null
  /** Why it can't be used right now; null when it can. 'busy': one of its
   *  clips is being published, exported or edited. */
  blocked: 'running' | 'queued' | 'source_gone' | 'busy' | 'queue_full' | null
}

/** What a finished Make clips again did (core/remake.py summary): on its
 *  queue row (QueueJob.result) and its "done" event (StudioEvent.result). */
export interface RemakeResult {
  /** The 9:16 clips the run made, and how many of them are new clips. */
  made?: number
  new?: number
  /** Clips from before made again in place with the new settings. */
  again?: number
  /** Clips from before deleted. */
  removed: number
  /** As the dialog counted them: a clip from before this update that was
   *  made again counts as kept. */
  replaced?: number
  kept?: number
  /** Clips from before left as they were; absent when replacing stopped partway. */
  unchanged?: number
  /** Clips the run couldn't make, when any: then nothing was replaced. */
  renders_failed?: number
  /** Replacing stopped partway: the clips from before not yet replaced are kept. */
  error?: boolean
}

export interface InstalledModel {
  name: string
  size_gb: number
}

/** One thing an install needs, and whether it has it. `fix` is written for
 *  a creator to act on, not a developer to debug. */
export interface PreflightCheck {
  name: string
  ok: boolean
  detail: string
  fix: string
  /** false = degraded but still usable (no GPU, low disk). */
  blocking: boolean
}

export interface Preflight {
  /** True when nothing BLOCKING is wrong — the app can make a clip. */
  ready: boolean
  checks: PreflightCheck[]
}

/** One of the four choices in Settings → Voice (GET /voice): the built-in
 *  voice, or a voice app the person runs on this PC. */
export interface VoiceEngine {
  id: 'builtin' | 'voicebox' | 'voicestudio' | 'custom' | 'elevenlabs' | 'openrouter'
  /** English; shown through t(). */
  name: string
  optional: boolean
  /** Whether it can speak right now. `message` says what to do when not. */
  ready: boolean
  code: string
  message: string
  address: string
  version: string
  languages: string[]
  /** Who answers for a voice's licence; for the engine's tooltip. */
  licence_note: string
  kokoro?: { ready: boolean; message: string; languages: string[] }
  piper?: { ready: boolean; languages: string[] }
  /** ElevenLabs: a paid service on the person's own key (never stood in
   *  for by the built-in voice). The key itself is never sent here: only
   *  whether one is saved and its last four characters. */
  cloud?: boolean
  paid?: boolean
  has_key?: boolean
  key_tail?: string
  /** OpenRouter refused the saved key the last time a voice was asked for. */
  key_refused?: boolean
  /** OpenRouter: what its chosen voice maker is and takes (`paid` too).
   *  `languages` are that maker's; `speed` is null when it has none. */
  model?: string
  model_name?: string
  free?: boolean
  pace?: boolean
  speed?: { min: number; max: number } | null
}

/** About what a one-minute voice-over costs, from OpenRouter's live price. */
export interface VoiceMakerPrice {
  kind: 'free' | 'under_cent' | 'cents' | 'unknown'
  cents: number | null
}

/** GET /voice/openrouter/models: the voice makers offered through OpenRouter. */
export interface VoiceMakers {
  models: {
    id: string
    name: string
    /** null when OpenRouter could not be reached. */
    price: VoiceMakerPrice | null
    free: boolean
    languages: string[]
    /** English; shown through t(). */
    licence_note: string
    commercial_ok: boolean | null
  }[]
  model: string
  default: string
  message: string
}

export interface VoiceStatus {
  engine: VoiceEngine['id']
  engines: VoiceEngine[]
  settings: {
    engine: VoiceEngine['id']
    voices: Record<string, string>
    custom_address: string
    custom_model: string
    fallback_to_builtin: boolean
    elevenlabs_model?: string
    openrouter_model?: string
  }
}

/** A voice to choose. The id says which engine speaks it. */
export interface VoiceOption {
  id: string
  name: string
  country: string
  quality: string
  language?: string
  engine?: string
  /** true = cleared for videos that earn money, false = not cleared (show
   *  the "not for monetised videos" tag), null = not known (show nothing). */
  commercial_ok?: boolean | null
  /** Voicebox only: false = Voicebox has not downloaded this voice's model. */
  ready?: boolean
}

/** GET /voice/voices. A closed voice app is an empty list and a `message`. */
export interface VoiceList {
  engine: string
  voices: VoiceOption[]
  default: string | null
  message: string
  code: string
}

/** One entry in Settings → AI: this PC (local, first) or a cloud provider on
 *  the user's own key. Never carries a key: `key_tail` is the last four. */
export interface AIProvider {
  id: string
  label: string
  local: boolean
  /** 1 = this PC (the default), 2 = the recommended cloud path (OpenRouter),
   *  3 = a direct provider API, offered as the advanced option. */
  tier: 1 | 2 | 3
  recommended: boolean
  tagline: string
  key_label: string
  key_url: string
  pricing_url: string
  privacy: string
  stt: boolean
  stt_models?: string[]
  /** The model the card puts first for each job: the cheapest that does it
   *  well (OpenRouter: Gemma for text, Whisper large-v3 turbo for voice). */
  preferred?: { text?: string; stt?: string; text_family?: string }
  /** Can be connected by signing in (OAuth), not only by pasting a key. */
  oauth?: boolean
  has_key: boolean
  key_tail: string
  /** The region the saved key belongs to, for providers whose keys only
   *  work in one (Qwen); "" otherwise. */
  key_region?: string
  /** Why this provider's consumer plan can't be used instead of a key
   *  (Claude Pro/Max, Google AI Pro/Ultra), with the provider's own page. */
  plan_note?: string
  plan_note_url?: string
}

/** A plan the user already pays for, signed in to instead of an API key
 *  (llm/signin/). Never carries a token. */
export interface AISignIn {
  id: string
  label: string
  /** The direct provider it sits under ("openai"). */
  group: string
  auth: 'signin'
  tagline: string
  privacy: string
  usage_url: string
  terms_url: string
  automation_note: string
  experimental: boolean
  available: boolean
  signin_label: string
  limit_note: string
  sign_out_note: string
  disclaimer: string
  signed_in: boolean
  plan: string
  email: string
  flow: {
    state: 'idle' | 'waiting' | 'done' | 'error'
    error: string
    device?: boolean
    verification_url?: string
    user_code?: string
  }
  limits: {
    windows: { label: string; used_percent: number; resets_at: number | null; minutes: number }[]
    reached: boolean
    resets_at: number | null
    known: boolean
  }
  /** Whether Watched channels and stream VODs may use the plan. */
  automation_allowed: boolean
}

export interface AIStatus {
  /** `server` is true while the person's own local server (Settings >
   *  Advanced settings > Local server) picks the clips. */
  active: { provider: string; model: string; local: boolean; server?: boolean }
  transcription: { backend: string; model: string }
  providers: AIProvider[]
  signin?: AISignIn[]
  /** After removing the OpenRouter key while OpenRouter was the usual voice:
   *  the name of the voice it went back to. */
  voice_back?: string
  local_server?: { label: string; model: string; in_use: boolean }
}

/** Settings > Advanced settings > Local server. Never carries the key. */
export interface LocalServerView {
  address: string
  default_address: string
  model: string
  in_use: boolean
  has_key: boolean
  key_tail: string
  tested: Record<string, { json: boolean; tools: boolean | null; short?: boolean; at: number }>
  privacy: string
  /** True on this PC, false on another machine on the network, null when the address can't be used. */
  loopback: boolean | null
}

export interface LocalServerTest {
  ok: boolean
  steps: { id: 'reachable' | 'models' | 'json' | 'tools'; ok: boolean; message: string }[]
  summary: string
}

export interface AIModel {
  id: string
  name: string
  context: number
  json_schema: boolean
  tools: boolean
  note: string
  /** Who makes it ("anthropic", "openai"), for grouping OpenRouter's long list. */
  vendor: string
  /** USD per 1M input / output tokens, where the provider's list says. */
  price: { input: number; output: number } | null
  /** Every price the provider lists for it, exactly; `estimate` marks a
   *  derived figure (a voice model's per-hour guess), which must say so. */
  pricing: { label: string; amount: number; unit: string; estimate: boolean }[]
  /** Listed at zero today. */
  free: boolean
  /** Known to do the job. For a voice model: returns word timings. */
  verified: boolean
  /** The provider's own page for it, with the current price. */
  page_url: string
}

export interface AIModelList {
  models: AIModel[]
  /** Unix seconds when the models and prices were fetched from the provider. */
  fetched_at: number
  kind: 'text' | 'stt'
}

export interface ModelsInfo {
  active: string
  installed: InstalledModel[]
  recommendations: { hardware: string; model: string; note: string }[]
  /** Models picked for a purpose rather than for how much VRAM you have.
   *  A separate list because folding them into `recommendations` put values
   *  like "Multilingual" under a "Your hardware" heading. */
  other_models?: { purpose: string; model: string; note: string }[]
  /** The one model to suggest for THIS machine, chosen server-side from the
   *  same table as `recommendations` so nothing can contradict it. */
  /** first_pull: what setup downloads first when it is not `model` (AMD/Intel cards). */
  /** size_gb: about how much setup downloads, in GB. */
  recommended?: { model: string; reason: string; first_pull?: string; size_gb?: number | null }
}

/** One local model download as GET /models/pulls keeps it. The model_pull
 *  events say the same live; this is for a window that missed some of them. */
export interface ModelPull {
  tag: string
  /** "starting", one of Ollama's own steps ("pulling manifest", "verifying
   *  sha256 digest"…), then "done" or "error". */
  status: string
  completed: number | null
  total: number | null
  error: string | null
  /** The download has ended, either way: `error` says whether it failed. */
  done: boolean
}

/** The speech model AMD and Intel cards use (Whisper on DirectML), as GET
 *  /models/gpu-speech reports it. `offered` is false on NVIDIA and CPU-only
 *  PCs, which never show it. */
export interface GpuSpeech {
  offered: boolean
  installed: boolean
  card: string
  folder: string
  size_bytes: number
  size_text: string
  /** What a download would still fetch (less than size_bytes after a cut
   *  or cancelled one, which carries on), and the same in words. */
  missing_bytes: number
  missing_text: string
  download: {
    /** idle, starting, downloading, done, error or cancelled. */
    status: string
    completed: number
    total: number
    file: string | null
    error: string | null
    done: boolean
  }
}

export interface GpuStats {
  name: string
  vram_used: number
  vram_total: number
  gpu_percent: number
  /** "amd" or "intel" for a card read from Windows' adapter list; absent for NVIDIA / XPU. */
  vendor?: string
  /** False when Windows has no GPU counters: the two use figures are 0, not measured. Absent = live. */
  live?: boolean
}

/** AMD/Intel graphics built into the processor, when there is no graphics card. */
export interface DisplayAdapter {
  name: string
  vendor: string
  vram_total: number
  integrated: boolean
}

export interface SystemStats {
  cpu_percent: number
  ram_percent: number
  data_dir_bytes: number
  disk_free_bytes: number
  gpu: GpuStats | null
  display_adapter?: DisplayAdapter | null
  /** Commit this backend PROCESS is running — not what is on disk. Python
   *  imports once, so a backend left running keeps executing the code it
   *  started with. Deliberately NOT shown in the UI: it means nothing to
   *  someone using the app. It is here for bug reports and for checking a
   *  running build during development. Empty in a packaged build (no git). */
  build_sha?: string
  uptime_seconds?: number
}

export interface Settings {
  model: string
  channel: string
  auto_upload: boolean
  privacy: string
  content_language: string // 'auto' or ISO code (es / pt / hi / id ...)
  translation_model: string // local model used for translation ('' = the main one)
  outro: boolean // append the Clips Kitty end card to each clip (clips.outro)
  min_score: number // clips.min_score: clips scoring below it are dropped (0-100)
  youtube_cookies: '' | 'firefox' | 'file' // 'file': the cookies.txt kept in the data folder (#136)
  /** Settings → Export: the preset the Export buttons use (Original until one
   *  is saved). Kept in the engine's database, and changed only through
   *  api.saveExportDefault, which sends the session header it needs. */
  export?: ExportPreset
}

// ---- Export presets (video/export_presets.py, docs/editor-suite/api/step1-export.md) ----

export type ExportResolution = 'same' | '720p' | '1080p' | '1440p' | '2160p' | 'custom'
export type ExportAspect = 'same' | '9:16' | '16:9' | '1:1' | '4:5' | 'custom'
export type ExportCodec = 'h264' | 'hevc' | 'av1'

/** What an exported clip comes out as. `kind: 'original'` is the clip's own
 *  file, copied byte for byte, and the rest is kept but not used. */
export interface ExportPreset {
  kind: 'original' | 'custom'
  /** Counts the SHORT side: 720p is 720x1280 at 9:16, 1280x720 at 16:9. */
  resolution: ExportResolution
  /** resolution 'custom' only (720-4096, even; under 720 is refused); the
   *  shape then comes from them. */
  width: number
  height: number
  aspect: ExportAspect
  /** aspect 'custom' only (1-32). */
  aspect_w: number
  aspect_h: number
  fill: 'crop' | 'blur' | 'bars'
  /** fill 'bars' only: #RRGGBB. */
  bar_color: string
  quality: 'smallest' | 'balanced' | 'high' | 'custom'
  /** quality 'custom' only: a CRF (`crf`, 1-51) or a bitrate (`bitrate_kbps`). */
  rate: 'crf' | 'bitrate'
  crf: number
  bitrate_kbps: number
  codec: ExportCodec
  encoder: 'auto' | 'cpu' | 'gpu'
  /** Never above the clip's own rate. */
  fps: 'same' | 24 | 25 | 30 | 50 | 60
  audio_kbps: number
  /** "Keep under N MB" (decimal, 5-4000), or null for no limit. */
  max_mb: number | null
}

/** GET /export/presets: the saved default, Original, the starting values of
 *  a custom preset, and every value the engine allows. */
export interface ExportPresetsInfo {
  default: ExportPreset
  original: ExportPreset
  custom: ExportPreset
  choices: {
    kind: string[]
    resolution: string[]
    aspect: string[]
    fill: string[]
    bar_color: string[]
    quality: string[]
    rate: string[]
    codec: string[]
    encoder: string[]
    fps: (string | number)[]
    audio_kbps: number[]
  }
  limits: Record<string, [number, number]>
}

/** GET /export/codecs: a codec this PC can encode, with FFmpeg's encoder on
 *  the processor and on the graphics card (null where there is none). */
export interface ExportCodecInfo {
  codec: ExportCodec
  cpu: string | null
  gpu: string | null
}

/** POST /export/estimate. `kind` 'range': show low-high (it depends on the
 *  footage); 'close': show bytes; 'copy': Original with a clip, its size. */
export interface ExportEstimate {
  kind: 'range' | 'close' | 'copy'
  bytes: number
  low: number
  high: number
  per_minute: { bytes: number; low: number; high: number }
  seconds: number
  width: number
  height: number
  fps: number
  codec: string
  encoder: string | null
  hardware: boolean
  /** The export is bigger than the clip: it can look no sharper than the clip. */
  upscale: boolean
  mode: 'copy' | 'quality' | 'bitrate' | 'target' | null
  video_kbps: number | null
  audio_kbps: number | null
  crf: number | null
  passes: number
  target_bytes: number | null
  /** false: the size limit is too small for this clip to look good. It goes
   *  no lower than the floor (floor_kbps), and the figures are about that
   *  size, over the limit. */
  target_reachable: boolean | null
  /** With a size limit: true when the clip may fit under it anyway (even
   *  the low end of its estimate is under it). null without a limit, as are
   *  the next three. */
  fits_anyway: boolean | null
  /** true when its size without the limit is known well enough beforehand
   *  to hold a clip that won't fit to the limit from the start. A clip that
   *  may fit, or one this is false for (a graphics card, colour bars or a
   *  blurred background, a very calm clip), is first made just as without
   *  the limit, and made again only if it came out over. */
  sure: boolean | null
  /** The lowest video bitrate (kbps) a size limit is met with at this size,
   *  frame rate and codec: below it the picture breaks up. */
  floor_kbps: number | null
  /** The longest clip, in seconds, that still looks good under the size
   *  limit at this size, shape, frame rate, codec and sound. */
  longest_watchable_s: number | null
  /** false: this PC can't encode the preset's codec. */
  available: boolean
  clip_id: number | null
}

/** A finished export's file. */
export interface ExportResult {
  bytes: number
  width: number
  height: number
  fps: number
  codec: string
  encoder: string
  hardware: boolean
  duration: number
  mode: 'quality' | 'bitrate' | 'target'
  video_kbps: number | null
  crf: number | null
  audio_kbps: number
  upscale: boolean
  target_bytes: number | null
  /** Over the size limit, after it was made again where it could be. */
  over_target: boolean
  /** Why it is over (null when it isn't): 'too_small', the limit is too
   *  small for this clip to look good, so it went no lower than the floor;
   *  'missed', over all the same after it was made again. */
  over_reason: 'too_small' | 'missed' | null
  /** The floor the size limit was held to (kbps), or null without a limit. */
  floor_kbps: number | null
  /** It came out over the size limit, and this file is one made again, smaller.
   *  false when the file made just as without the limit was kept, because
   *  making it again gave nothing smaller. */
  retried: boolean
  /** The graphics card refused, so it was made on the processor. */
  fell_back_to_cpu: boolean
  path: string
  file: string
}

/** An export on the editor lane (server/editor_lane.py): any preset but
 *  Original. Kept in the engine's memory only, numbered from 1 at each
 *  engine start. */
export interface ExportJob {
  export_id: number
  kind: 'export'
  clip_id: number | null
  status: 'queued' | 'running' | 'done' | 'failed' | 'cancelled'
  /** A cancel was asked for and FFmpeg is being stopped. */
  cancelling: boolean
  /** 0-1 over every pass; never goes back. 1 only when done. */
  fraction: number
  pass: number | null
  passes: number | null
  encoder: string | null
  /** It came out over the size limit and is being made again, smaller (and
   *  stays true once done). `fraction` has used up the bar by then, so show
   *  `attempt_fraction`. */
  smaller: boolean
  /** 0-1: how far along the current try is, from 0 again when it is made
   *  again smaller. null until the export starts. */
  attempt_fraction: number | null
  folder: string
  name: string
  preset: ExportPreset
  result: ExportResult | null
  error: string | null
  created_at: string
  started_at: string | null
  finished_at: string | null
}

/** Events arriving over the WebSocket. */
export interface StudioEvent {
  /** 'queue' is a bare ping meaning "the queue changed, re-read it".
   *  'publish' is a YouTube upload. It is deliberately NOT 'job': jobProgress
   *  resets the global processing bar on any 'job' event, and an upload has
   *  nothing to do with the video pipeline's progress.
   *  'clip_replaced' is a re-render done: the clip is back under a new id.
   *  'export' is an export on the editor lane, with the job in `export`; the
   *  processing bar ignores it, as it has nothing to do with the queue. */
  type: 'progress' | 'job' | 'model_pull' | 'queue' | 'publish' | 'automation' | 'clip_replaced' | 'clipto' | 'export'
  /** export only: the export job as it is now. */
  export?: ExportJob
  /** clipto only: a sign-in just ran out. */
  signed_out?: string
  /** The posting schedule's events only (server/events.py): when it happened
   *  (unix seconds) and its id, so it is told once. */
  at?: number
  event_id?: string
  // Clips Kitty Editor (editor suite K2) also sends 'editor_project' (a
  // project being made), 'clip_file_replaced' (an export taken in as a clip's
  // video), 'editor_export' (an export saved to a folder) and
  // 'editor_animations' (an animation from AI Chat queued for or put
  // in a project, `state` "pending" or "applied"); `type` is read as a
  // string for those (lib/editor.ts, App.tsx, ClipStudio.tsx).
  /** editor_project only: the project's id and how far it is (0 to 1). */
  id?: string
  progress?: number
  /** clip_file_replaced, editor_export and editor_animations: the editor project. */
  project_id?: string
  /** clip_replaced only: the clip's id before the re-render, and after it. */
  old?: number
  new?: number
  job_id?: number
  /** Present on 'job' events: lets the queue ignore re-renders. */
  job_type?: 'process' | 'render' | 'translate' | 'editor_layout'
  /** 'job' events of a Make clips again that finished: what it did. */
  result?: RemakeResult
  /** Publish events only. */
  publish_job?: number
  clip_id?: number
  phase?: 'prepare' | 'upload' | 'metadata' | 'done' | 'failed' | 'cancelled' | 'checked'
  terminal?: 'done' | 'failed' | 'cancelled' | 'checked'
  youtube_id?: string
  url?: string
  warnings?: string[]
  locked_private?: boolean
  state?: string
  status?: string
  stage?: string
  message?: string
  video_id?: string
  title?: string
  clip?: number
  total?: number
  /** Progress events of a job making both formats (#98): the part of the
   *  bar this pass fills, [0, 0.5] for the Shorts and [0.5, 1] for the 16:9. */
  span?: [number, number]
  /** Remote rendering only: "on Gaming PC · uploading 62%", "waiting for Gaming PC". */
  remote?: string
  /** A Marketplace plugin rating or understanding the moments ('ranking' and
   *  'understand' events): its name, for the progress label. */
  plugin?: string
  clips?: number
  current?: number
  fraction?: number
  duration?: number
  seconds?: number
  downloaded?: number
  error?: string
  tag?: string
  completed?: number
  /** Videos still waiting when a job ended — used by the finish notification. */
  remaining?: number
}

/** Creator intelligence */
export interface CreatorAccount {
  account_id: number
  platform: string
  username: string
}

export interface CreatorSummary {
  creator_id: number
  display_name: string
  aliases: string[]
  learning_enabled: number
  videos: number
  clips: number
  avg_score: number | null
  accounts: CreatorAccount[]
  /** A watched channel learns into this profile. */
  watched?: boolean
}

export interface CreatorSuggestion {
  creator_a: { id: number; name: string; platform: string }
  creator_b: { id: number; name: string; platform: string }
  reason: string
}

export interface CreatorKnowledgeItem {
  knowledge_id: number
  knowledge_type: string
  information: string
  confidence: string
  source_video: string | null
  created_at: string
  /** How many times the creator has actually been heard saying it. */
  times_seen: number
  last_seen: string | null
  /** 'active' = used for scoring/titles; 'candidate' = a phrase heard too few
   *  times to count yet; 'dormant' = not said again in a long time. */
  state: 'active' | 'candidate' | 'dormant'
}

export interface CreatorEvent {
  event_id: number
  event_name: string
  description: string
  status: string
  detected_date: string
}

export interface CreatorDetail {
  creator_id: number
  display_name: string
  aliases: string[]
  learning_enabled: number
  /** "About this creator": what the person wrote for the AI, '' if nothing. */
  description: string
  default_branding_id: number | null
  accounts: CreatorAccount[]
  knowledge: CreatorKnowledgeItem[]
  events: CreatorEvent[]
  feedback: Record<string, number>
  preferences: { weight_bias: Record<string, number>; preferred_duration: number | null; signals: number } | null
}

/** One clip in a proposed batch of uploads. A plan is a proposal: nothing has
 *  been uploaded until somebody confirms it. */
export interface PublishPlanItem {
  clip_id: number
  title: string
  description: string
  privacy: string
  publish_at: string | null
}

// ---- watched channels (server/automation.py) ---------------------------------

export type WatchPlatform = 'youtube' | 'twitch' | 'twitch_clips' | 'kick'

/** What happens to a watched video's clips. Configured once per channel. */
export interface WatchPublish {
  /** off: leave them. ask: stop at "ready to publish". auto: publish at once. */
  mode: 'off' | 'ask' | 'auto'
  platforms: string[]
  /** Best clips of each video to post. 0 posts every clip. */
  max_posts: number
  /** False: post each clip as soon as it is made instead of spacing them. */
  spread: boolean
  /** A daily budget, queued behind everything already scheduled. */
  per_day: number
  gap_hours: number
  /** Local "HH:MM" for each day's first post, or "" for as soon as possible. */
  day_start: string
  /** The creator's own, set once. They lead every caption. */
  hashtags: string[]
  /** False: only the hashtags above, none of the AI's. */
  ai_hashtags: boolean
  /** Under each caption. {source_url}, {source_title}, {source_channel} and
   *  {source_platform} are filled in. */
  footer: string
  overrides: Record<string, Record<string, string | boolean>>
  discord_destination_id?: number | null
  /** "Post to": platform to WoopSocial account id, or the exact ids ("All"
   *  is the ones connected when it was saved). Absent or "": an older
   *  version's "every account", kept as ids the first time they are read. */
  accounts?: Record<string, string | string[]>
}

export interface Watch {
  id: number
  platform: WatchPlatform | 'folder'
  channel_key: string
  name: string
  enabled: boolean
  preset: string
  options: JobOptions
  publish: WatchPublish
  backlog: 'all' | 'newest' | 'day' | 'none'
  min_minutes: number
  min_views?: number
  lookback_days?: number
  backfill?: boolean
  max_pending?: number
  last_ok_poll_at: number
  next_poll_at: number
  last_error: string
  counts: Record<string, number>
  /** The creator profile this channel's videos learn into, or null when the
   *  channel has no readable name to make one from. */
  creator?: WatchCreator | null
  /** Clipto Mining's switch; the rest is lib/clipto.ts. `clipto_stopping`:
   *  off, but posts or links of a campaign are left. */
  clipto?: boolean
  clipto_stopping?: boolean
}

/** A watched folder: a watch like a channel's, with the folder it looks at.
 *  `name` is the creator's name, "" when none was given. */
export interface WatchedFolder extends Watch {
  /** The whole path, and its last part. */
  path: string
  folder: string
  /** Unix seconds of the last look that worked, 0 before the first. */
  looked_at: number
}

export interface WatchCreator {
  id: number
  name: string
  learning: boolean
  /** Videos of this creator finished so far, and facts and storyline events
   *  learned from them. */
  videos: number
  facts: number
}

export interface WatchDelivery {
  clip_id: number
  platform: string
  state: string
  post_url: string
  scheduled_for: string
  error: string
}

export interface WatchItem {
  /** A watched folder's recording: its file name (`url` is "" then), and
   *  whether it is not in the folder any more. */
  file?: string
  gone?: boolean
  views?: number
  reached_at?: number
  clipper?: string
  id: number
  watch_id: number
  platform: WatchPlatform | 'folder'
  video_id: string
  url: string
  title: string
  published_at: number
  detected_at: number
  status:
    | 'earlier'
    | 'waiting_for_video'
    | 'waiting_for_queue'
    | 'queued'
    | 'processing'
    | 'complete'
    | 'failed'
    | 'cancelled'
    | 'skipped'
    | 'error'
  /** While Clipto Mining looks for its campaign, or has one for it. */
  clipto?: 'looking' | 'campaign'
  reason: string
  job_id: number
  publish_state: '' | 'off' | 'ask' | 'publishing' | 'done'
  publish_error: string
  clips?: number
  deliveries?: WatchDelivery[]
  progress?: { percent?: number; label?: string } | null
  waiting_behind?: number
  queue_paused?: boolean
  details?: string
  /** Hands-off retries: how many were used and when the next is due
   *  (unix seconds, 0 when none is scheduled). */
  retries: number
  retry_at: number
  publish_attempts: number
  publish_retry_at: number
  delivery_retries: number
  /** 1: the download was deleted once the clips were published. 2: there was
   *  none to delete. 0: kept. */
  source_freed: number
}

export interface AutomationStatus {
  enabled: boolean
  /** Clipto Mining works on a channel, or has posts or links left. */
  clipto?: boolean
  /** Delete each watched video's download once its clips are published. */
  delete_sources: boolean
  interval_minutes: number
  watches: number
  watching: number
  /** Watched folders, counted apart: each has its own On/Off. */
  folders: number
  folders_watching: number
  /** Each preset's options (server/integrations.py PRESETS), e.g. Longform for highlights. */
  presets: { id: string; name: string; description: string; options?: JobOptions }[]
}

/** What the watcher is doing now and did last, for the live panel. */
export interface AutomationActivity {
  now: {
    state: 'off' | 'watching' | 'waiting' | 'busy'
    text: string
    progress?: { percent: number; label: string; eta_seconds: number | null } | null
  }
  /** Channels being watched right now (0 when watching is off). */
  watching: number
  /** Unix seconds of the next channel check, 0 if none is due. */
  next_check_at: number
  /** Newest first. `url` is the video found or the post that went live. */
  events: { at: number; text: string; kind: string; url?: string }[]
}
