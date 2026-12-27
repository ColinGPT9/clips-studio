import type { historyFor } from './assistantChat'
import type { WoopAccount } from './woopTargets'

/** Whether the AI Chat box can run, on which model, and if not why. */
export interface AgentStatus {
  ready: boolean
  /** A full spec: "ollama/gemma4:e4b", "openrouter/google/gemma-4-26b-a4b-it". */
  model: string
  configured: string
  reason: string
  install?: { model: string; size_gb: number } | null
  /** The provider whose key Settings → AI should open, or "". */
  settings?: string
}

export interface AgentModel {
  spec: string
  name: string
  tools: boolean
  note: string
}

export interface AgentModelGroup {
  id: string
  label: string
  tier: number
  local: boolean
  has_key: boolean
  /** True when the fix is in Settings → AI (add a key, sign in). */
  settings: boolean
  message: string
  models: AgentModel[]
}

export interface AgentModelList {
  groups: AgentModelGroup[]
  /** The box's own remembered choice, or "" (following the app's model). */
  chosen: string
  /** The app's model, the one that picks clips. */
  active: string
  /** What the box uses now: the first usable one, in order. */
  default: string
}
import type {
  StudioEvent,
  AIModelList,
  AISignIn,
  AIStatus,
  LocalServerTest,
  LocalServerView,
  AutomationActivity,
  AutomationStatus,
  BrandingProfile,
  BundledFont,
  CaptionLine,
  CaptionPreset,
  CaptionStyle,
  Clip,
  CreatorDetail,
  CreatorSuggestion,
  CreatorSummary,
  ExportCodecInfo,
  ExportEstimate,
  ExportJob,
  ExportPreset,
  ExportPresetsInfo,
  GpuSpeech,
  FilterName,
  FrameBox,
  GamingSettings,
  Job,
  JobOptions,
  LibrarySound,
  ModelPull,
  ModelsInfo,
  Preflight,
  PublishPlanItem,
  QueueSnapshot,
  RemakeOptions,
  RemakePreview,
  RenderOpts,
  Settings,
  SpeakerTurn,
  SportChoice,
  SystemStats,
  Translation,
  UsedSuggestions,
  Video,
  VoiceList,
  VoiceMakers,
  VoiceOption,
  VoiceStatus,
  Watch,
  WatchItem,
  WatchedFolder,
  WatchPlatform,
  WatchPublish,
  WatermarkConfig,
  Word
} from './types'
import type {
  Playlist,
  PublishJobRow,
  PublishRecord,
  VideoCategory,
  YouTubeChannel,
  YouTubeSettings,
  YouTubeStatus
} from './youtube'
import type { Capabilities, FanOut, PlatformRow, UploadPostStatus } from './uploadpost'
import type { RemoteRenderState } from './remoteRender'
import { sendAskingFirst, sendAskingFirstForNewFiles } from './projectExportPrompt'

export const API_BASE = 'http://127.0.0.1:8765'

/** What the Gaming / Reaction layout editor shows frames of. */
export type LayoutSource = { clipId: number } | { url?: string; path?: string }

/** Everyone on one frame (normalized): box [x, y, w, h], head [cx, top, chin]. */
export interface FramePeople {
  size: [number, number]
  people: { box: FrameBox; head: [number, number, number] | null; confidence: number }[]
}

function layoutQuery(source: { url?: string; path?: string }): string {
  return source.path ? `&path=${encodeURIComponent(source.path)}` : `&url=${encodeURIComponent(source.url ?? '')}`
}

/** A request that makes a clip again from its own window (Apply, the chat
 *  edit, the caption save, "Apply edits & upload"): as request(), but when the
 *  clip's file is a Clips Kitty Editor export the person is asked first
 *  (lib/projectExportPrompt.ts), and the request is sent again with
 *  replace_project_edits only when they choose "Apply anyway". */
async function renderRequest<T>(
  path: string,
  body: Record<string, unknown>,
  method: 'POST' | 'PUT' = 'POST',
  /** Where the flag goes: the body itself, or the body's part that is the
   *  render ("Apply edits & upload" sends it as render_first). */
  withReplace: (body: Record<string, unknown>) => Record<string, unknown> = (b) => ({ ...b, replace_project_edits: true })
): Promise<T> {
  const res = await sendAskingFirst((replace) =>
    fetch(`${API_BASE}${path}`, {
      method,
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(replace ? withReplace(body) : body)
    })
  )
  if (!res.ok) {
    const text = await res.text().catch(() => '')
    throw new Error(`${res.status} ${path}: ${text.slice(0, 200)}`)
  }
  return res.json() as Promise<T>
}

/** A request that makes new files from a clip's own settings (Export in
 *  other languages): when a clip's file is a Clips Kitty Editor export the
 *  person is asked first, and "Make it anyway" sends it again with
 *  without_project_edits (lib/projectExportPrompt.ts). The session header
 *  goes too: a dub in a paid voice (ElevenLabs, OpenRouter) is started only by the app. */
async function newFilesRequest<T>(path: string, body: Record<string, unknown>): Promise<T> {
  const headers = await sessionHeaders()
  const res = await sendAskingFirstForNewFiles((goAhead) =>
    fetch(`${API_BASE}${path}`, {
      method: 'POST',
      headers,
      body: JSON.stringify(goAhead ? { ...body, without_project_edits: true } : body)
    })
  )
  if (!res.ok) {
    const text = await res.text().catch(() => '')
    throw new Error(`${res.status} ${path}: ${text.slice(0, 200)}`)
  }
  return res.json() as Promise<T>
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    headers: { 'Content-Type': 'application/json' },
    ...init
  })
  if (!res.ok) {
    const body = await res.text().catch(() => '')
    // JSON is kept whole, so errorText() can read the app's own sentence.
    throw new Error(`${res.status} ${path}: ${body.slice(0, body.startsWith('{') ? 2000 : 200)}`)
  }
  return res.json() as Promise<T>
}

/** The headers of a call the engine guards with the desktop app's session
 *  secret (an export in another size, cancelling one, saving Settings →
 *  Export): Content-Type as well, since request() replaces the whole headers
 *  object. The secret is the plugin routes' one (sessionSecret() in
 *  plugins.ts, which can't be imported here: plugins.ts imports this file).
 *  Without one (the browser shim) no header is sent: Original exports work as
 *  always, and the engine answers anything else with its own refusal. */
/** GET /storage/location (server/storage_api.py). */
export interface StorageLocation {
  path: string
  source: 'env' | 'settings' | 'pointer' | 'default'
  pinned: boolean
  available: boolean
  default: boolean
  default_path: string
  status: string
  drive: string
  free_bytes: number | null
  clips: number | null
  bytes?: number
  move: {
    state: string
    source: string
    target: string
    percent?: number
    reason?: string
    detail?: string
    bytes?: number
    clips?: number
    not_moved?: string[]
    kept?: string
    old_bytes?: number
  } | null
}

export interface StorageBusy {
  what:
    | 'jobs'
    | 'voiceover'
    | 'thumbnail'
    | 'animation'
    | 'uploads'
    | 'campaigns'
    | 'model_download'
    | 'speech_download'
    | 'exports'
    | 'elsewhere'
  count: number
}

/** POST /storage/location/check: can a folder take the library. */
export interface StorageCheck {
  kind: 'fine' | 'library' | 'older_copy' | 'refused'
  final: string
  reason?: string
  bytes?: number
  need_bytes?: number
  free_bytes?: number
  drive?: string
  removable?: boolean
  default?: boolean
  seconds?: [number, number] | null
  /** Files in the library, and the part a move still has to copy (less
   *  than the whole when the folder already holds an unchanged copy: a
   *  stopped move's partial copy, or the old copy kept in the default folder). */
  files?: number
  copy_bytes?: number
  copy_files?: number
  library?: { data_id: string; created?: string; generation: number; clips: number | null }
  /** 'library' that belongs with the one in use (an older copy was used while
   *  the newer folder was away): clips the folder in use has and it lacks. */
  only_here?: number | null
  /** 'unreadable': the folder of the library that can't be read. */
  detail?: string
  busy: StorageBusy[]
}

/** GET/PUT /editor/ai-apps (server/ai_apps_api.py). */
export interface AIAppsState {
  on: boolean
  serving: boolean
  reason: 'serving' | 'no_project' | 'old_editor' | 'taken' | 'failed' | 'off'
  lines: {
    claude_code: string
    claude_desktop: string
    codex: string
    other: string
    /** Whether Clips Kitty Editor is installed (its lines are in the text). */
    editor: boolean
  } | null
}

export async function sessionHeaders(): Promise<Record<string, string>> {
  const headers: Record<string, string> = { 'Content-Type': 'application/json' }
  const secret = await (window.studio?.pluginSession?.() ?? Promise.resolve('')).catch(() => '')
  if (secret) headers['X-Clips-Kitty-Session'] = secret
  return headers
}

/** A call to the voice routes (Settings → Voice), which the engine guards
 *  with the session secret. Their errors carry a plain line meant to be shown
 *  as it is ("Open Voicebox to use it."), so that line is the Error's text. */
async function voiceRequest<T>(path: string, init?: RequestInit): Promise<T> {
  return plainRequest<T>(path, { ...init, headers: await sessionHeaders() })
}

/** A call whose refusal is a plain sentence the person reads as it is (AI
 *  Chat's answers): the sentence is the Error's text, without the code and
 *  the JSON around it. */
export async function plainRequest<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, { headers: { 'Content-Type': 'application/json' }, ...init })
  if (!res.ok) {
    const body = (await res.json().catch(() => null)) as { detail?: unknown } | null
    const detail = body?.detail
    const message =
      typeof detail === 'string'
        ? detail
        : typeof (detail as { message?: unknown } | undefined)?.message === 'string'
          ? (detail as { message: string }).message
          : ''
    throw new Error(message || `${res.status} ${path}`)
  }
  return res.json() as Promise<T>
}

/** Which preset an export uses: the one saved in Settings → Export
 *  ('default', which is Original until another is chosen), Original, or one
 *  given in full. */
export type ExportPresetChoice = 'default' | 'original' | ExportPreset

/** What an export answers. Original is the copy, made before the answer
 *  (`exported`). Any other preset answers at once with one editor-lane job
 *  per clip (`jobs`), and `skipped` lists the clips that have no file. */
export interface ExportAnswer {
  exported: string[]
  jobs?: ExportJob[]
  skipped?: number[]
}

export const api = {
  health: () => request<{ ok: boolean }>('/health'),
  /** Can this install actually make a clip? FFmpeg, Ollama, model, GPU, disk. */
  preflight: () => request<Preflight>('/health/preflight'),
  systemStats: () => request<SystemStats>('/system/stats'),

  feedbackDiagnostics: (videoId?: string) =>
    request<Record<string, unknown>>(
      `/feedback/diagnostics${videoId ? `?video_id=${encodeURIComponent(videoId)}` : ''}`
    ),
  feedbackSubmit: (payload: {
    kind: 'bug' | 'feature' | 'improvement'
    title: string
    answers: Record<string, string>
    areas: string[]
    severity: string
    include_diagnostics: boolean
    video_id?: string
    images: { path: string }[]
  }) =>
    request<{ ok: boolean; url?: string; markdown: string; error?: string }>('/feedback/submit', {
      method: 'POST',
      body: JSON.stringify(payload)
    }),

  createJob: (
    url: string,
    opts?: {
      force?: boolean
      captionStyle?: CaptionStyle
      captions?: boolean
      longClips?: boolean
      filter?: FilterName
      longform?: { mode: string; shorts?: boolean } | null
      watermarkProfileId?: number | null
      podcast?: boolean
      verticalLive?: boolean
      gaming?: boolean
    }
  ) =>
    request<{ job_id: number | null; already_processed?: boolean; video_id?: string }>('/jobs', {
      method: 'POST',
      body: JSON.stringify({
        url,
        force: opts?.force ?? false,
        caption_style: opts?.captionStyle ?? null,
        captions: opts?.captions ?? null,
        long_clips: opts?.longClips ?? null,
        filter: opts?.filter && opts.filter !== 'none' ? opts.filter : null,
        longform: opts?.longform ?? null,
        watermark_profile_id: opts?.watermarkProfileId ?? null,
        podcast: opts?.podcast ?? null,
        vertical_live: opts?.verticalLive ?? null,
        gaming: opts?.gaming ?? null
      })
    }),
  /** Import a file from this computer and queue it. Takes the same options as
   *  a pasted link, so an upload can be set up exactly like a download. */
  addLocalVideo: (
    opts: { path: string; title?: string; channel?: string; platform?: string; source_url?: string } & JobOptions
  ) =>
    request<{ job_id: number | null; video_id: string; already_processed?: boolean }>('/videos/local', {
      method: 'POST',
      body: JSON.stringify({
        path: opts.path,
        title: opts.title ?? '',
        channel: opts.channel ?? '',
        platform: opts.platform ?? 'youtube',
        captions: opts.captions ?? null,
        caption_style: opts.caption_style ?? null,
        long_clips: opts.long_clips ?? null,
        podcast: opts.podcast ?? null,
        two_people: opts.two_people ?? null,
        vertical_live: opts.vertical_live ?? null,
        gaming: opts.gaming ?? null,
        gaming_scoring: opts.gaming_scoring ?? null,
        gaming_layout: opts.gaming_layout ?? null,
        gaming_remember: opts.gaming_remember ?? null,
        source_url: opts.source_url ?? '',
        longform: opts.longform ?? null,
        watermark_profile_id: opts.watermark_profile_id ?? null,
        filter: opts.filter ?? null,
        min_score: opts.min_score ?? null,
        focus: opts.focus ?? null,
        sport: opts.sport ?? null,
        max_clips: opts.max_clips ?? null,
        pipeline: opts.pipeline ?? null,
        rate: opts.rate ?? null,
        understand: opts.understand ?? null,
        edit: opts.edit ?? null,
        force: opts.force ?? false
      })
    }),
  /** A picked file's size and shape, before it is added (for the Vertical
   *  Live suggestion). */
  localVideoShape: (path: string) =>
    request<{ width: number; height: number; orientation: 'vertical' | 'horizontal' | 'other' }>(
      `/videos/local/shape?path=${encodeURIComponent(path)}`
    ),
  jobs: () => request<Job[]>('/jobs'),
  /** The sports the Sports toggle offers, with their menus (sports/ on the
   *  engine). Empty when it has none. */
  sports: () => request<SportChoice[]>('/sports'),

  // ---- processing queue ----
  queue: () => request<QueueSnapshot>('/queue'),
  pauseQueue: () => request<{ paused: boolean }>('/queue/pause', { method: 'POST' }),
  resumeQueue: () => request<{ paused: boolean }>('/queue/resume', { method: 'POST' }),
  /** delta -1/+1 steps one place; `to` jumps to either end. */
  moveJob: (jobId: number, move: { delta?: number; to?: 'top' | 'bottom' }) =>
    request<{ moved: boolean }>(`/jobs/${jobId}/move`, {
      method: 'POST',
      body: JSON.stringify({ delta: move.delta ?? 0, to: move.to ?? null })
    }),
  /** `standard`: run it again without Vertical Live (for a video it refused
   *  as not 9:16). */
  retryJob: async (jobId: number, standard = false) =>
    request<{ job_id: number }>(`/jobs/${jobId}/retry${standard ? '?standard=true' : ''}`, {
      method: 'POST',
      // A dub in a paid voice runs again only for the app itself.
      headers: await sessionHeaders()
    }),
  deleteJob: (jobId: number) =>
    request<{ deleted: number }>(`/jobs/${jobId}`, { method: 'DELETE' }),
  clearQueue: (what: 'completed' | 'failed' | 'queued' | 'all') =>
    request<{ deleted: number }>('/queue/clear', {
      method: 'POST',
      body: JSON.stringify({ what })
    }),
  /** Change ONE queued video's settings. Only fields present are changed;
   *  `clear` puts an option back to the app-wide default. */
  patchJob: (jobId: number, patch: Partial<JobOptions> & { clear?: string[] }) =>
    request<{ ok: boolean }>(`/jobs/${jobId}`, {
      method: 'PATCH',
      body: JSON.stringify(patch)
    }),
  /** Queue a staged list. Each item carries its OWN settings — that is the
   *  point of staging, so there is no batch-wide option set here. */
  createJobsBatch: (items: ({ url: string } & JobOptions)[]) =>
    request<{
      created: { url: string; job_id: number; video_id: string }[]
      skipped: { url: string; reason: string; detail?: string; video_id?: string }[]
    }>('/jobs/batch', {
      method: 'POST',
      body: JSON.stringify({ items })
    }),
  jobLog: (jobId: number, tail = 300) =>
    request<{ log: string; missing: boolean }>(`/jobs/${jobId}/log?tail=${tail}`),

  cancelProcessing: (videoId: string) =>
    request<{ cancelling: string }>('/cancel', {
      method: 'POST',
      body: JSON.stringify({ video_id: videoId })
    }),
  storage: () =>
    request<{
      reclaimable: Record<string, { files: number; bytes: number }>
      reclaimable_bytes: number
      sources: { files: number; bytes: number }
    }>('/storage'),
  storageVideos: () =>
    request<{
      videos: {
        video_id: string
        title: string
        channel: string
        clips: number
        source_bytes: number
        transcript_bytes: number
        clip_bytes: number
        total_bytes: number
      }[]
      total_bytes: number
    }>('/storage/videos'),

  storageCleanup: () =>
    request<{ files_removed: number; bytes_freed: number }>('/storage/cleanup', {
      method: 'POST'
    }),
  deleteVideo: (videoId: string) =>
    request<{ deleted: string }>(`/videos/${videoId}`, { method: 'DELETE' }),
  deleteClip: (clipId: number) =>
    request<{ deleted: number; bytes_freed: number }>(`/clips/${clipId}`, { method: 'DELETE' }),
  /** Make clips again (#190): the video's last settings, whether it can be
   *  made again now, and how many of its clips would be replaced and kept
   *  (docs/editor-suite/api/step2-remake.md). Reads only. */
  remakePreview: (videoId: string) =>
    request<RemakePreview>(`/videos/${encodeURIComponent(videoId)}/remake`),
  /** Queue the video's clips to be made again with these options: all of
   *  them, not a patch, since a key left out means the setting's own value.
   *  Only queues, as createJob does. */
  remakeVideo: (videoId: string, options: RemakeOptions) =>
    request<{ job_id: number; video_id: string }>(`/videos/${encodeURIComponent(videoId)}/remake`, {
      method: 'POST',
      body: JSON.stringify(options)
    }),

  videos: () => request<Video[]>('/videos'),
  clips: (videoId: string) => request<Clip[]>(`/videos/${videoId}/clips`),
  patchClip: (
    id: number,
    patch: {
      title?: string
      description?: string
      hashtags?: string[]
      exported?: boolean
      /** Hide or show an edit a plugin suggested. A suggestion is used by
       *  applying it, never here (plugins/edit_marks.py). */
      suggestion?: { id: string; state: 'hidden' | 'new' }
    }
  ) =>
    request<Clip>(`/clips/${id}`, { method: 'PATCH', body: JSON.stringify(patch) }),
  captions: (id: number) => request<{ lines: CaptionLine[] }>(`/clips/${id}/captions`),
  saveCaptions: (id: number, lines: CaptionLine[]) =>
    renderRequest<{ job_id: number }>(`/clips/${id}/captions`, { lines }, 'PUT'),
  tightenClip: (id: number, opts?: { silence?: boolean; fillers?: boolean }) =>
    request<{
      keep: [number, number][]
      removed_seconds: number
      cuts: number
      new_duration: number
    }>(`/clips/${id}/tighten`, {
      method: 'POST',
      body: JSON.stringify({ silence: opts?.silence ?? true, fillers: opts?.fillers ?? true })
    }),
  /** Whether the assistant can run, and which model it would use. The app's
   *  default scoring model cannot call tools, so this is a real question.
   *  `install` is the Gemma 4 build to offer when no installed model can. */
  agentStatus: (model = '') =>
    request<AgentStatus>(`/agent/status${model ? `?model=${encodeURIComponent(model)}` : ''}`),
  /** The box's model picker: Ollama, then OpenRouter, then the direct
   *  providers and plan sign-ins, each model marked with whether it can use
   *  tools. The box's choice is its own, apart from the app's model. */
  agentModels: () => request<AgentModelList>('/agent/models'),
  /** Remember the box's model. "" follows the app's model again. Never
   *  changes the model that picks clips. */
  chooseAgentModel: (model: string) =>
    plainRequest<AgentStatus & { chosen: string }>('/agent/model', {
      method: 'PUT',
      body: JSON.stringify({ model })
    }),
  /** One exchange with the assistant. `steps` is what it actually did, `plan`
   *  is a proposed batch of uploads that NOTHING has acted on yet. */
  agentChat: (
    message: string,
    /** The words so far; each reply also carries its tool steps (name,
     *  whether it changed something, the clip), never their raw results. */
    history: ReturnType<typeof historyFor>,
    /** The Generate bar's current toggles, so a job the assistant queues
     *  behaves like one started by hand. */
    defaults?: JobOptions,
    /** The box's model from its picker; "" is the one it remembers. */
    model = '',
    /** Where the box is: the page, and on the Clip Editor the open clip. */
    context = '',
    /** This ask's id: an animation it makes reports its progress under it. */
    run = '',
    /** AI Chat's "Attach a video": the attached file (a path on this PC,
     *  never uploaded; `force` only from Make clips again), and the video
     *  attached earlier in the chat, for "these clips". */
    extra: { attachment?: { path: string; force?: boolean }; attached_video?: string } = {}
  ) =>
    plainRequest<{
      reply: string
      model: string
      steps: { tool: string; arguments: Record<string, unknown>; result: string }[]
      plan: { items: PublishPlanItem[]; warnings: string[] } | null
      /** What happened to the attached video; absent when none was sent. */
      attachment?: AttachmentOutcome
      /** An animation asked for in this reply and not made or changed: the
       *  app's own reason (server/agent.py animation_failure). */
      animation_failed?: { tool: string; reason: string }
      /** The plan card has channels to tick: the app writes the reply
       *  (assistantChat.ts planLine), after what else was done. */
      plan_line?: { before: string }
      /** Edited the open project: Ctrl+Z this often undoes it. */
      edit_line?: { steps: number }
      /** The reply line by line when the app wrote it, or a line of it: what
       *  was done in the open project, or that no video is open to edit
       *  (assistantChat.ts editSaid). */
      said?: { text: string; values?: Record<string, string> }[]
      /** The plan for the next message (assistantChat.ts historyFor). */
      plan_note?: string
    }>('/agent/chat', {
      method: 'POST',
      body: JSON.stringify({ message, history, defaults, model, context, run, ...extra })
    }),
  /** AI Chat's attached video, checked by the engine with Add videos'
   *  limits. A refusal throws an Error whose text is the engine's plain
   *  sentence ("That file doesn't look like a video."). */
  checkAttachment: async (path: string): Promise<AttachmentCheck> => {
    const res = await fetch(`${API_BASE}/agent/attachment`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ path })
    })
    if (!res.ok) {
      const body = (await res.json().catch(() => ({}))) as { detail?: unknown }
      // No sentence from the engine: an empty message, and the panel says it in its own words.
      throw new Error(typeof body.detail === 'string' ? body.detail : '')
    }
    return res.json() as Promise<AttachmentCheck>
  },
  /** AI Chat's microphone: a recording turned into text by the engine's own
   *  Whisper, on this PC (POST /agent/dictate). Nothing is kept. A refusal
   *  throws an Error whose text is the engine's plain line, or '' for none. */
  dictate: async (audio: Blob): Promise<string> => {
    const headers = await sessionHeaders()
    headers['Content-Type'] = audio.type || 'audio/webm'
    const res = await fetch(`${API_BASE}/agent/dictate`, { method: 'POST', headers, body: audio })
    if (!res.ok) {
      const body = (await res.json().catch(() => null)) as { detail?: unknown } | null
      const detail = body?.detail
      const message =
        typeof detail === 'string'
          ? detail
          : typeof (detail as { message?: unknown } | undefined)?.message === 'string'
            ? (detail as { message: string }).message
            : ''
      throw new Error(message)
    }
    const got = (await res.json()) as { text?: unknown }
    return typeof got.text === 'string' ? got.text : ''
  },
  /** One job's row, for AI Chat's watch of an attached video's run (404: gone). */
  job: (jobId: number) =>
    request<{ id: number; status: string; error: string | null; video_id: string | null }>(`/jobs/${jobId}`),
  /** How far the animation an ask is making is, and the time left (N7).
   *  An id the engine doesn't know gives stage null. */
  animationProgress: (run: string) =>
    request<{
      run: string
      stage: string | null
      attempt?: number
      pct?: number | null
      done?: number | null
      total?: number | null
      eta_s?: number | null
      elapsed_s?: number | null
      finished?: boolean
      error?: string | null
    }>(`/animations/progress?run=${encodeURIComponent(run)}`),
  /** Carry out a plan the person has agreed to. Only a click reaches this. */
  executePublishPlan: (items: PublishPlanItem[]) =>
    request<{
      started: { clip_id: number; publish_job_id: number }[]
      skipped: { clip_id: number; reason: string }[]
    }>('/publish/plan/execute', { method: 'POST', body: JSON.stringify({ items }) }),
  aiEdit: (id: number, message: string) =>
    renderRequest<{ reply: string; job_id: number | null }>(`/clips/${id}/ai-edit`, { message }),
  /** `suggestions`: the edits plugins suggested that the creator used in
   *  this render, as the editor recorded each Use. */
  rerenderClip: (
    id: number,
    range?: { start?: number; end?: number },
    renderOpts?: RenderOpts,
    suggestions?: UsedSuggestions
  ) =>
    renderRequest<{ job_id: number }>(`/clips/${id}/render`, {
      ...(range ?? {}),
      render_opts: renderOpts ?? null,
      ...(suggestions ? { suggestions } : {})
    }),
  /** Export with the preset saved in Settings → Export unless told otherwise.
   *  Original copies the file, exactly as before; anything else queues an
   *  editor-lane job, whose progress arrives as 'export' events. */
  exportClip: async (id: number, folder: string, preset: ExportPresetChoice = 'default') =>
    request<ExportAnswer>(`/clips/${id}/export`, {
      method: 'POST',
      headers: await sessionHeaders(),
      body: JSON.stringify({ folder, preset })
    }),
  exportBatch: async (clipIds: number[], folder: string, preset: ExportPresetChoice = 'default') =>
    request<ExportAnswer>('/export/batch', {
      method: 'POST',
      headers: await sessionHeaders(),
      body: JSON.stringify({ clip_ids: clipIds, folder, preset })
    }),
  /** The saved default, Original, a custom preset's starting values and every
   *  allowed value. Probes nothing, so it answers at once. */
  exportPresets: () => request<ExportPresetsInfo>('/export/presets'),
  /** The caption fonts that ship with the app (assets/fonts), with the URLs
   *  of their files on the engine, so the preview draws with what burns. */
  bundledFonts: () => request<{ fonts: BundledFont[] }>('/fonts'),
  /** The free sound effects that ship with the app (assets/library). It ships no music. */
  audioLibrary: () => request<{ items: LibrarySound[] }>('/assets/library'),
  /** Where the engine serves one of them, for an audio player. */
  audioLibraryUrl: (sound: LibrarySound) => `${API_BASE}${sound.url}`,
  /** Named caption looks (config/caption_presets.json), Classic first. */
  captionPresets: () => request<{ presets: CaptionPreset[] }>('/caption-presets'),
  /** The codecs this PC can export in. The engine's first answer tests each
   *  encoder (under a second where the drivers answer at once). */
  exportCodecs: () => request<{ codecs: ExportCodecInfo[] }>('/export/codecs'),
  /** How big an export comes out: for `clip_id`'s own file, or else for a
   *  1080x1920 60 fps clip `seconds` long (60: the per-minute figure). */
  exportEstimate: (body: { preset?: ExportPresetChoice; clip_id?: number; seconds?: number }) =>
    request<ExportEstimate>('/export/estimate', { method: 'POST', body: JSON.stringify(body) }),
  /** The editor lane's exports, newest first: waiting, running and the last
   *  100 finished. Empty after the engine restarts. */
  exportJobs: () => request<{ jobs: ExportJob[] }>('/export/jobs'),
  /** A waiting export is dropped; a running one is stopped and its
   *  unfinished file deleted. Answers the job, normally cancelled. */
  cancelExport: async (exportId: number) =>
    request<ExportJob>(`/export/jobs/${exportId}/cancel`, {
      method: 'POST',
      headers: await sessionHeaders()
    }),
  /** Save Settings → Export (the Export buttons' preset). The engine answers
   *  it as it keeps it: checked, clamped and complete. */
  saveExportDefault: async (preset: ExportPreset) =>
    request<{ ok: boolean; export: ExportPreset }>('/settings', {
      method: 'PATCH',
      headers: await sessionHeaders(),
      body: JSON.stringify({ export: preset })
    }),
  /** A clip's video. Pass its media_version: the URL then changes when the
   *  file does, and a player loads the new one (a clip made again in place
   *  keeps its id). The engine ignores it. */
  mediaUrl: (clipId: number, version?: string) =>
    version
      ? `${API_BASE}/media/${clipId}?v=${encodeURIComponent(version)}`
      : `${API_BASE}/media/${clipId}`,
  clipWords: (clipId: number) => request<{ words: Word[] }>(`/clips/${clipId}/words`),
  previewClip: (
    clipId: number,
    edit: unknown,
    captionLines?: unknown,
    crop?: string | null,
    captionStyle?: CaptionStyle | null,
    watermark?: WatermarkConfig | Record<string, never>,
    gaming?: GamingSettings | null,
    /** Pending hand fixes of who is talking; undefined = the clip's saved
     *  ones, an empty list = none. */
    speakerEdits?: SpeakerTurn[],
    /** The pending Captions switch; undefined = the clip's saved choice. */
    captions?: boolean
  ) =>
    request<{ url: string }>(`/clips/${clipId}/preview`, {
      method: 'POST',
      body: JSON.stringify({
        edit,
        caption_lines: captionLines ?? null,
        crop: crop ?? null,
        caption_style: captionStyle ?? null,
        watermark: watermark === undefined ? null : watermark,
        // undefined = unchanged, null = preview without the split
        gaming: gaming ?? null,
        gaming_off: gaming === null,
        speaker_edits: speakerEdits ?? null,
        captions: captions ?? null
      })
    }),
  /** A frame of the clip's SOURCE video, `at` (0-1) of the way through, to
   *  draw the Gaming / Reaction webcam and game area on. */
  sourceFrameUrl: (clipId: number, at = 0.5) => `${API_BASE}/clips/${clipId}/source-frame?at=${at}`,
  /** A frame of a video that hasn't been processed yet (a link or a file on
   *  this computer), for setting up a Gaming / Reaction split before processing. */
  videoFrameUrl: (source: { url?: string; path?: string }, at = 0.5) =>
    `${API_BASE}/sources/frame?at=${at}` +
    (source.path ? `&path=${encodeURIComponent(source.path)}` : `&url=${encodeURIComponent(source.url ?? '')}`),
  /** The layout editor's view of a video: its frames, who is on them, a
   *  suggested webcam and border snapping, for a video not processed yet (a
   *  link or file) or for one clip. */
  layoutFrameUrl: (source: LayoutSource, at: number) =>
    'clipId' in source
      ? `${API_BASE}/clips/${source.clipId}/source-frame?at=${at}`
      : `${API_BASE}/sources/frame?at=${at}${layoutQuery(source)}`,
  layoutPeople: (source: LayoutSource, at: number) =>
    request<FramePeople>(
      'clipId' in source ? `/clips/${source.clipId}/people?at=${at}` : `/sources/people?at=${at}${layoutQuery(source)}`
    ),
  layoutSuggest: (source: { url?: string; path?: string }) =>
    request<{ cam: FrameBox | null; panels?: FrameBox[] }>(`/sources/suggest?${layoutQuery(source).slice(1)}`),
  layoutPanels: (clipId: number) => request<{ panels: FrameBox[] }>(`/clips/${clipId}/panels`),
  layoutSnap: (source: LayoutSource, box: FrameBox) =>
    request<{ box: FrameBox; bordered: boolean[] }>(
      'clipId' in source
        ? `/clips/${source.clipId}/snap?box=${box.join(',')}`
        : `/sources/snap?box=${box.join(',')}${layoutQuery(source)}`
    ),
  /** The layout remembered for the creator an uploaded file is filed under. */
  creatorGamingLayoutByName: (name: string) =>
    request<{ layout: GamingSettings | null }>(`/creators/gaming-layout?name=${encodeURIComponent(name)}`),
  creatorGamingLayout: (clipId: number) =>
    request<{ creator_id: number | null; layout: GamingSettings | null }>(
      `/clips/${clipId}/creator-gaming-layout`
    ),
  /** Remember a layout for this clip's creator (null forgets it). */
  saveCreatorGamingLayout: (clipId: number, layout: GamingSettings | null) =>
    request<{ creator_id: number; layout: GamingSettings | null }>(
      `/clips/${clipId}/creator-gaming-layout`,
      { method: 'PUT', body: JSON.stringify({ layout }) }
    ),

  languages: () =>
    request<{
      languages: {
        code: string
        name: string
        native: string
        can_dub: boolean
        caption_font: string | null
      }[]
      dubbing_available: boolean
    }>('/languages'),
  translateClips: (body: {
    clip_ids: number[]
    languages: string[]
    stage?: 'translate' | 'export'
    folder?: string
    include_video?: boolean
    burn?: boolean
    dub?: boolean
    subtitles?: boolean
    post_text?: boolean
    voices?: Record<string, string>
  }) =>
    newFilesRequest<{ job_id: number; languages: string[]; clips: number }>('/translate', body),
  translations: (clipId: number) =>
    request<{ source: CaptionLine[]; translations: Translation[] }>(
      `/clips/${clipId}/translations`
    ),
  saveTranslation: (clipId: number, language: string, lines: CaptionLine[]) =>
    request<{ saved: string; lines: number }>(`/clips/${clipId}/translations/${language}`, {
      method: 'PUT',
      body: JSON.stringify({ lines })
    }),
  glossary: (clipId: number) =>
    request<{ protected: string[]; ignored: string[]; mine: string[] }>(
      `/clips/${clipId}/glossary`
    ),
  ruleTerm: (clipId: number, term: string, rule: 'protect' | 'ignore' | 'auto') =>
    request<{ term: string; rule: string }>(`/clips/${clipId}/glossary`, {
      method: 'POST',
      body: JSON.stringify({ term, rule })
    }),
  discardTranslation: (clipId: number, language: string) =>
    request<{ discarded: string }>(`/clips/${clipId}/translations/${language}`, {
      method: 'DELETE'
    }),

  /** The dubbing voices for a language, from the engine chosen in Settings →
   *  Voice. `message` is the line to show when that voice app is closed. */
  voicesFor: (language: string) =>
    request<{
      voices: VoiceOption[]
      default: string | null
      engine?: string
      message?: string
    }>(`/voices?language=${encodeURIComponent(language)}`),
  // Settings → Voice: the built-in voice, or the person's own voice app.
  // The engine talks to that app; this window never does.
  // Where Clips Kitty keeps its files (Settings, #313): server/storage_api.py.
  // The changing routes take the session header, like the voice routes.
  storageLocation: (measure = false) =>
    request<StorageLocation>(`/storage/location${measure ? '?measure=1' : ''}`),
  storageCheck: (path: string) =>
    voiceRequest<StorageCheck>('/storage/location/check', { method: 'POST', body: JSON.stringify({ path }) }),
  storagePrepare: () =>
    voiceRequest<{ ready: boolean; busy: StorageBusy[] }>('/storage/location/prepare', { method: 'POST' }),
  storageResume: () => voiceRequest<{ ok: boolean }>('/storage/location/resume', { method: 'POST' }),
  storageUse: (path: string) =>
    voiceRequest<{ path: string; clips: number | null }>('/storage/location/use', {
      method: 'POST',
      body: JSON.stringify({ path })
    }),
  storageRemoveOld: () =>
    voiceRequest<{ freed_bytes: number; removed: number; kept: string[] }>('/storage/location/remove-old', {
      method: 'POST'
    }),
  storageForgetPartial: () =>
    voiceRequest<{ removed: number; kept: string }>('/storage/location/forget-partial', { method: 'POST' }),
  voice: () => voiceRequest<VoiceStatus>('/voice'),
  /** Settings → AI → Connect AI apps (step K6): the switch that lets the
   *  person's own AI apps edit the project open on the Editor page, and the
   *  lines to paste into those apps. */
  aiApps: () => voiceRequest<AIAppsState>('/editor/ai-apps'),
  setAIApps: (on: boolean) =>
    voiceRequest<AIAppsState>('/editor/ai-apps', { method: 'PUT', body: JSON.stringify({ on }) }),
  /** Save any of the voice choices; what is left out stays as it is. */
  setVoice: (changes: {
    engine?: string
    voices?: Record<string, string | null>
    custom_address?: string
    fallback_to_builtin?: boolean
    elevenlabs_model?: string
    openrouter_model?: string
  }) => voiceRequest<VoiceStatus>('/voice/engine', { method: 'POST', body: JSON.stringify(changes) }),
  /** The chosen engine's voices for a language (or `engine`'s). `strict`:
   *  never the built-in voices in place of a closed voice app (the
   *  voice-over pane). */
  voiceList: (language: string, engine?: string, strict = false) =>
    voiceRequest<VoiceList>(
      `/voice/voices?language=${encodeURIComponent(language)}` +
        (engine ? `&engine=${encodeURIComponent(engine)}` : '') +
        (strict ? '&strict=true' : '')
    ),
  /** ElevenLabs on the person's own key: checked with ElevenLabs, then kept
   *  on this PC. No answer ever carries the key, only its last four. */
  setElevenLabsKey: (apiKey: string) =>
    voiceRequest<VoiceStatus & { message: string }>('/voice/elevenlabs/key', {
      method: 'PUT',
      body: JSON.stringify({ api_key: apiKey })
    }),
  removeElevenLabsKey: () => voiceRequest<VoiceStatus>('/voice/elevenlabs/key', { method: 'DELETE' }),
  elevenLabsModels: () =>
    voiceRequest<{ models: { id: string; name: string }[]; model: string; default: string }>('/voice/elevenlabs/models'),
  /** The voice makers offered through OpenRouter, with today's prices (its
   *  public list: no key is sent and nothing is paid). */
  openRouterVoices: () => voiceRequest<VoiceMakers>('/voice/openrouter/models'),
  /** "Hear this voice": a short sample, as a URL an audio player can load. */
  voiceSample: async (language: string, voice?: string | null) => {
    const got = await voiceRequest<{ url: string }>(
      `/voice/preview?language=${encodeURIComponent(language)}` +
        (voice ? `&voice=${encodeURIComponent(voice)}` : '')
    )
    return `${API_BASE}${got.url}`
  },
  // A plain URL, not a blob: the app's CSP allows media from the API only.
  voicePreviewUrl: (language: string, voice?: string) =>
    `${API_BASE}/voices/preview?language=${encodeURIComponent(language)}` +
    (voice ? `&voice=${encodeURIComponent(voice)}` : ''),

  models: () => request<ModelsInfo>('/models'),
  // Settings → AI: local first, or a cloud provider on the user's own key.
  ai: () => request<AIStatus>('/ai'),
  putAIKey: (provider: string, apiKey: string) =>
    request<AIStatus & { message: string }>(`/ai/providers/${provider}/key`, {
      method: 'PUT',
      body: JSON.stringify({ api_key: apiKey })
    }),
  deleteAIKey: (provider: string) =>
    request<AIStatus>(`/ai/providers/${provider}/key`, { method: 'DELETE' }),
  aiModels: (provider: string, refresh = false, kind: 'text' | 'stt' = 'text') =>
    request<AIModelList>(
      `/ai/providers/${provider}/models?kind=${kind}${refresh ? '&refresh=true' : ''}`
    ),
  /** Choose a voice model; one not known to return word timings is checked
   *  with a short test clip first, and only saved if it does. */
  /** Begin "Sign in with OpenRouter": the page for the user's own browser.
   *  It comes back to the engine, which keeps the key; poll ai() for it. */
  connectAI: (provider: string) =>
    request<{ url: string }>(`/ai/providers/${provider}/connect`, { method: 'POST' }),
  checkVoiceModel: (provider: string, model: string) =>
    request<AIStatus & { ok: boolean; message: string }>(`/ai/providers/${provider}/stt-check`, {
      method: 'POST',
      body: JSON.stringify({ model })
    }),
  testAI: (provider: string, model: string) =>
    request<{ ok: boolean; kind?: string; message: string }>(`/ai/providers/${provider}/test`, {
      method: 'POST',
      body: JSON.stringify({ model })
    }),
  // A plan the user already pays for, signed in to instead of a key.
  signIn: (provider: string) => request<AISignIn>(`/ai/signin/${provider}`),
  startSignIn: (provider: string, device = false) =>
    request<{ auth_url?: string; verification_url?: string; user_code?: string }>(
      `/ai/signin/${provider}/start`,
      { method: 'POST', body: JSON.stringify({ device }) }
    ),
  cancelSignIn: (provider: string) =>
    request<AISignIn>(`/ai/signin/${provider}/cancel`, { method: 'POST' }),
  signOut: (provider: string) =>
    request<AIStatus & { message: string }>(`/ai/signin/${provider}/sign-out`, { method: 'POST' }),
  signInModels: (provider: string) => request<AIModelList>(`/ai/signin/${provider}/models`),
  setPlanAutomation: (provider: string, allowed: boolean) =>
    request<AISignIn>(`/ai/signin/${provider}/automation`, {
      method: 'POST',
      body: JSON.stringify({ allowed })
    }),
  testSignIn: (provider: string, model: string) =>
    request<{ ok: boolean; kind?: string; message: string }>(`/ai/signin/${provider}/test`, {
      method: 'POST',
      body: JSON.stringify({ model })
    }),
  // Settings > Advanced settings > Local server (LM Studio and others), #363.
  // Guarded by the session secret, like the voice routes.
  localServer: () => voiceRequest<LocalServerView>('/ai/local-server'),
  saveLocalServer: (patch: { address?: string; model?: string }) =>
    voiceRequest<LocalServerView>('/ai/local-server', { method: 'PUT', body: JSON.stringify(patch) }),
  putLocalServerKey: (apiKey: string) =>
    voiceRequest<LocalServerView>('/ai/local-server/key', {
      method: 'PUT',
      body: JSON.stringify({ api_key: apiKey })
    }),
  deleteLocalServerKey: () => voiceRequest<LocalServerView>('/ai/local-server/key', { method: 'DELETE' }),
  localServerModels: () =>
    voiceRequest<{ notice?: string; note?: string; models: { id: string; name: string; tools: boolean | null }[] }>(
      '/ai/local-server/models'
    ),
  testLocalServer: (model = '') =>
    voiceRequest<LocalServerTest>('/ai/local-server/test', { method: 'POST', body: JSON.stringify({ model }) }),
  useLocalServer: (on: boolean) =>
    voiceRequest<AIStatus & { local_server_view: LocalServerView }>('/ai/local-server/use', {
      method: 'POST',
      body: JSON.stringify({ on })
    }),
  activateAI: (provider: string, model = '') =>
    request<AIStatus>('/ai/activate', {
      method: 'POST',
      body: JSON.stringify({ provider, model })
    }),
  setTranscription: (backend: string, model = '') =>
    request<AIStatus>('/ai/transcription', {
      method: 'POST',
      body: JSON.stringify({ backend, model })
    }),
  activateModel: (tag: string) =>
    request<{ active: string }>('/models/activate', { method: 'POST', body: JSON.stringify({ tag }) }),
  /** `already` when that tag was downloading anyway: nothing new is started. */
  pullModel: (tag: string) =>
    request<{ started: string; already?: boolean }>('/models/pull', { method: 'POST', body: JSON.stringify({ tag }) }),
  /** Downloads running now and how the recent ones ended, to catch up on
   *  model_pull events a window missed. */
  pullStatus: () => request<{ pulls: ModelPull[] }>('/models/pulls'),
  /** The graphics-card speech model for AMD and Intel cards: whether this PC
   *  uses it, whether it is here, and how its download is going. */
  gpuSpeech: () => request<GpuSpeech>('/models/gpu-speech'),
  gpuSpeechDownload: () =>
    request<{ started: boolean; already?: boolean; installed?: boolean }>('/models/gpu-speech/download', {
      method: 'POST'
    }),
  gpuSpeechCancel: () => request<{ cancelled: boolean }>('/models/gpu-speech/cancel', { method: 'POST' }),
  deleteModel: (tag: string) => request<{ deleted: string }>(`/models/${tag}`, { method: 'DELETE' }),

  creators: () =>
    request<{ creators: CreatorSummary[]; suggestions: CreatorSuggestion[] }>('/creators'),
  creatorDetail: (id: number) => request<CreatorDetail>(`/creators/${id}`),
  mergeCreators: (fromId: number, intoId: number) =>
    request<{ merged: number; into: number }>('/creators/merge', {
      method: 'POST',
      body: JSON.stringify({ from_id: fromId, into_id: intoId })
    }),
  splitCreatorAccount: (accountId: number) =>
    request<{ new_creator_id: number }>(`/creators/split/${accountId}`, { method: 'POST' }),
  addCreatorAccount: (creatorId: number, platform: string, channel: string) =>
    request<{ account_id: number }>(`/creators/${creatorId}/accounts`, {
      method: 'POST',
      body: JSON.stringify({ platform, channel })
    }),
  deleteCreatorKnowledge: (creatorId: number, knowledgeId: number) =>
    request<{ deleted: number }>(`/creators/${creatorId}/knowledge/${knowledgeId}`, {
      method: 'DELETE'
    }),
  /** Forget the unconfirmed catchphrases and dormant facts in one go. */
  clearUnusedKnowledge: (creatorId: number) =>
    request<{ deleted: number }>(`/creators/${creatorId}/knowledge`, { method: 'DELETE' }),
  setCreatorLearning: (creatorId: number, enabled: boolean) =>
    request<{ learning_enabled: boolean }>(`/creators/${creatorId}/learning`, {
      method: 'POST',
      body: JSON.stringify({ enabled })
    }),
  /** Save "About this creator". The answer is the text as it was stored
   *  (tidied, cut to 600 characters). */
  setCreatorDescription: (creatorId: number, description: string) =>
    request<{ creator_id: number; description: string }>(`/creators/${creatorId}/description`, {
      method: 'POST',
      body: JSON.stringify({ description })
    }),
  setCreatorBranding: (creatorId: number, brandingId: number | null) =>
    request<{ default_branding_id: number | null }>(`/creators/${creatorId}/branding`, {
      method: 'POST',
      body: JSON.stringify({ branding_id: brandingId })
    }),
  deleteCreator: (creatorId: number) =>
    request<{ deleted: number; name: string; videos_unlinked: number }>(
      `/creators/${creatorId}`,
      { method: 'DELETE' }
    ),
  wipeCreatorMemory: (creatorId: number) =>
    request<{ wiped: number }>(`/creators/${creatorId}/memory`, { method: 'DELETE' }),

  branding: () => request<BrandingProfile[]>('/branding'),
  createBranding: (name: string, config: WatermarkConfig) =>
    request<{ id: number }>('/branding', {
      method: 'POST',
      body: JSON.stringify({ name, config })
    }),
  updateBranding: (id: number, name: string, config: WatermarkConfig) =>
    request<{ id: number }>(`/branding/${id}`, {
      method: 'PUT',
      body: JSON.stringify({ name, config })
    }),
  deleteBranding: (id: number) =>
    request<{ deleted: number }>(`/branding/${id}`, { method: 'DELETE' }),
  uploadBrandingAsset: (path: string) =>
    request<{ asset: string }>('/branding/asset', {
      method: 'POST',
      body: JSON.stringify({ path })
    }),
  brandingAssetUrl: (name: string) => `${API_BASE}/branding/asset/${name}`,

  settings: () => request<Settings>('/settings'),
  // youtube_cookies_text: a cookies.txt's contents, kept by the engine in the data folder (#136)
  // `export` goes through saveExportDefault, which sends the header it needs.
  patchSettings: (patch: Partial<Omit<Settings, 'export'>> & { youtube_cookies_text?: string }) =>
    request<{ ok: boolean }>('/settings', { method: 'PATCH', body: JSON.stringify(patch) }),

  // ---- YouTube publishing ----
  // Every route here 404s while the feature is disabled, which is why callers
  // check youtubeStatus() first rather than treating an error as a fault.

  youtubeStatus: () => request<YouTubeStatus>('/youtube/status'),
  patchYoutubeSettings: (patch: Partial<YouTubeSettings>) =>
    request<{ settings: YouTubeSettings; status: YouTubeStatus }>('/youtube/settings', {
      method: 'PATCH',
      body: JSON.stringify(patch)
    }),
  /** Bring your own Google Cloud project. The secret goes straight into the
   *  encrypted store and is never returned by any route. */
  putYoutubeCredentials: (clientId: string, clientSecret: string) =>
    request<{ ok: boolean; client_id_tail: string }>('/youtube/credentials', {
      method: 'PUT',
      body: JSON.stringify({ client_id: clientId, client_secret: clientSecret })
    }),
  deleteYoutubeCredentials: () =>
    request<{ cleared: boolean }>('/youtube/credentials', { method: 'DELETE' }),
  /** Starts the browser consent on a background thread; poll pollYoutubeConnect. */
  /** Each consent ADDS a channel. To publish to a second channel, run this
   *  again and pick the other one on Google's channel chooser. */
  startYoutubeConnect: (playlists: boolean, add = false) =>
    request<{ state: string }>('/youtube/connect', {
      method: 'POST',
      body: JSON.stringify({ playlists, add })
    }),
  pollYoutubeConnect: () =>
    request<{
      state: string
      channel?: YouTubeChannel | null
      error?: string
      status?: YouTubeStatus
    }>('/youtube/connect'),
  /** Omit channelId to disconnect every channel. */
  youtubeDisconnect: (channelId?: string) =>
    request<{ disconnected: boolean; status?: YouTubeStatus }>('/youtube/disconnect', {
      method: 'POST',
      body: JSON.stringify({ channel_id: channelId ?? null })
    }),
  setDefaultYoutubeAccount: (channelId: string) =>
    request<{ status: YouTubeStatus }>('/youtube/default-account', {
      method: 'PATCH',
      body: JSON.stringify({ channel_id: channelId })
    }),

  youtubeCategories: (region: string) =>
    request<{ categories: VideoCategory[] }>(`/youtube/categories?region=${region}`),
  youtubePlaylists: () => request<{ playlists: Playlist[] }>('/youtube/playlists'),
  youtubeUploads: (limit = 20) =>
    request<{ uploads: PublishRecord[] }>(`/youtube/uploads?limit=${limit}`),

  clipPublishStatus: (clipId: number) =>
    request<{ upload: PublishRecord | null; job: PublishJobRow | null }>(
      `/clips/${clipId}/publish`
    ),
  /** With render_first ("Apply edits & upload"), the clip is rendered
   *  first, so the person is asked when its file is a Clips Kitty Editor
   *  export, as Apply asks (lib/projectExportPrompt.ts). */
  publishClip: (clipId: number, body: Record<string, unknown>) =>
    body.render_first
      ? renderRequest<{ publish_job_id: number; render_job_id: number | null }>(
          `/clips/${clipId}/publish`,
          body,
          'POST',
          (b) => ({ ...b, render_first: { ...(b.render_first as Record<string, unknown>), replace_project_edits: true } })
        )
      : request<{ publish_job_id: number; render_job_id: number | null }>(`/clips/${clipId}/publish`, {
          method: 'POST',
          body: JSON.stringify(body)
        }),
  cancelPublish: (jobId: number) =>
    request<{ cancelled?: boolean; cancelling?: boolean }>(`/publish/${jobId}/cancel`, {
      method: 'POST'
    }),

  /** A frame from the clip, for the thumbnail picker. Needs img-src in the CSP.
   *  Pass the clip's media_version: an editor export keeps the clip's id, and
   *  the URL then changes with the file. The engine ignores it. */
  clipFrameUrl: (clipId: number, t: number, version?: string) =>
    `${API_BASE}/clips/${clipId}/frame?t=${t.toFixed(3)}` +
    (version ? `&v=${encodeURIComponent(version)}` : ''),
  /** `image` is base64 data, not a path: the backend never receives a filename
   *  for the thumbnail, so it never has to trust one. */
  chooseThumbnail: (clipId: number, body: { image?: string; t?: number; generated?: number }) =>
    request<{ thumbnail: string }>(`/clips/${clipId}/thumbnail`, {
      method: 'POST',
      body: JSON.stringify(body)
    }),
  /** Make thumbnail candidates from the clip itself, on this machine: a frame
   *  with a face in it, cropped to 16:9, with the hook burned across it.
   *  Returns how many were made; zero is a normal answer for a clip with no
   *  readable frames, and the fixed suggestions are still there. */
  generateThumbnails: (clipId: number, count = 3) =>
    request<{ generated: number }>(`/clips/${clipId}/thumbnail/generate?count=${count}`, {
      method: 'POST'
    }),
  generatedThumbnailUrl: (clipId: number, index: number) =>
    `${API_BASE}/clips/${clipId}/thumbnail/generated/${index}`,

  // ---- Upload-Post: publishing to several platforms at once ----
  // Same rule as the YouTube routes: everything except /status 404s while the
  // feature is off, so callers check uploadPostStatus() first rather than
  // treating an error as a fault. The API key is never returned by any of
  // these — the status carries has_key and a four-character tail instead.

  uploadPostStatus: () => request<UploadPostStatus>('/uploadpost/status'),
  patchUploadPostSettings: (patch: Record<string, unknown>) =>
    request<UploadPostStatus>('/uploadpost/settings', {
      method: 'PATCH',
      body: JSON.stringify(patch)
    }),
  /** Stores the key, then proves it works before reporting success. A key
   *  that fails validation is discarded rather than left looking connected. */
  putUploadPostKey: (apiKey: string) =>
    request<UploadPostStatus & { plan: string; email: string }>('/uploadpost/key', {
      method: 'PUT',
      body: JSON.stringify({ api_key: apiKey })
    }),
  deleteUploadPostKey: () =>
    request<UploadPostStatus & { removed: boolean }>('/uploadpost/key', { method: 'DELETE' }),
  /** A hosted Upload-Post page for linking social accounts, good for 48 hours.
   *  Opened in the real browser — Clips Kitty never sees a social password. */
  uploadPostConnect: (username?: string) =>
    request<{ url: string; expires_hours: number; profile: string }>('/uploadpost/connect', {
      method: 'POST',
      body: JSON.stringify({ username: username ?? '' })
    }),
  uploadPostProfiles: () =>
    request<{ profiles: { username: string }[] }>('/uploadpost/profiles'),
  /** Which platforms are linked. Polled after sending someone to the
   *  connection page, so setup finishes on its own. */
  uploadPostConnections: () =>
    request<{ profile: string; connected: string[] }>('/uploadpost/connections'),
  /** One upload, several platforms. Returns straight away with a request_id;
   *  poll refreshUploadPost until `done`. */
  uploadPostPublish: (
    clipId: number,
    body: {
      discord_destination_id?: number | null
      platforms: string[]
      title: string
      description?: string
      tags?: string[]
      first_comment?: string
      thumbnail?: boolean
      overrides?: Record<string, Record<string, string>>
      scheduled_date?: string
      timezone?: string
      add_to_queue?: boolean
      /** "Post to": an existing Upload-Post profile; empty uses Settings'. */
      profile?: string
      remember_profile?: boolean
    }
  ) =>
    request<FanOut>(`/uploadpost/clips/${clipId}/publish`, {
      method: 'POST',
      body: JSON.stringify(body)
    }),
  refreshUploadPost: (requestId: string) =>
    request<FanOut>(`/uploadpost/refresh/${encodeURIComponent(requestId)}`, { method: 'POST' }),
  /** Re-runs only the platforms that failed, reusing the media already
   *  uploaded — never a second upload, which would duplicate the successes. */
  retryUploadPost: (requestId: string) =>
    request<FanOut>(`/uploadpost/retry/${encodeURIComponent(requestId)}`, { method: 'POST' }),
  uploadPostCapabilities: () =>
    request<{ platforms: Capabilities }>('/uploadpost/capabilities'),
  /** Several clips, each uploaded once and fanned out. `every_hours` spaces
   *  them through Upload-Post's scheduler rather than firing a burst. */
  uploadPostBatch: (body: {
    discord_destination_id?: number | null
    clip_ids: number[]
    platforms: string[]
    every_hours?: number
    /** A daily plan around the posts already scheduled, as WoopSocial's. */
    per_day?: number
    gap_hours?: number
    /** Clip id to the platforms it should skip, as WoopSocial's. */
    exclude?: Record<string, string[]>
    start_at?: string
    timezone?: string
    add_to_queue?: boolean
    profile?: string
    remember_profile?: boolean
  }) =>
    request<{
      started: { clip_id: number; request_id: string }[]
      skipped: { clip_id: number; reason: string }[]
    }>('/uploadpost/batch', { method: 'POST', body: JSON.stringify(body) }),
  clipUploadPostRows: (clipId: number) =>
    request<{ platforms: PlatformRow[] }>(`/uploadpost/clips/${clipId}`),
  /** Where a clip went, through any provider and the direct YouTube upload.
   *  Answers whichever providers are switched on. */
  clipPosts: (clipId: number) =>
    request<{ clip_id: number; posts: PlatformRow[] }>(`/clips/${clipId}/posts`),

  // ---- WoopSocial: the second provider ----
  // Same job as Upload-Post, different account. Routes mirror each other so
  // the panel can drive either without special-casing.

  woopSocialStatus: () => request<UploadPostStatus>('/woopsocial/status'),
  patchWoopSocialSettings: (patch: Record<string, unknown>) =>
    request<UploadPostStatus>('/woopsocial/settings', {
      method: 'PATCH',
      body: JSON.stringify(patch)
    }),
  putWoopSocialKey: (apiKey: string) =>
    request<UploadPostStatus & { projects: number }>('/woopsocial/key', {
      method: 'PUT',
      body: JSON.stringify({ api_key: apiKey })
    }),
  deleteWoopSocialKey: () =>
    request<UploadPostStatus & { removed: boolean }>('/woopsocial/key', { method: 'DELETE' }),
  woopSocialConnections: () => request<{ connected: string[]; accounts?: WoopAccount[] }>('/woopsocial/connections'),
  /** WoopSocial authorises one platform at a time, so the caller names it. */
  woopSocialConnect: (platform: string) =>
    request<{ url: string; platform: string }>('/woopsocial/connect', {
      method: 'POST',
      body: JSON.stringify({ platform })
    }),
  woopSocialPublish: (
    clipId: number,
    body: {
      discord_destination_id?: number | null
      platforms: string[]
      title: string
      description?: string
      tags?: string[]
      overrides?: Record<string, Record<string, string>>
      scheduled_date?: string
      /** "Post to": platform to account id ("all" or absent: every account). */
      accounts?: Record<string, string>
    }
  ) =>
    request<FanOut>(`/woopsocial/clips/${clipId}/publish`, {
      method: 'POST',
      body: JSON.stringify(body)
    }),
  refreshWoopSocial: (postId: string) =>
    request<FanOut>(`/woopsocial/refresh/${encodeURIComponent(postId)}`, { method: 'POST' }),
  /** Several clips through WoopSocial, spaced by their own scheduler so a
   *  run lasting days survives the app being closed. */
  woopSocialBatch: (body: {
    discord_destination_id?: number | null
    clip_ids: number[]
    platforms: string[]
    every_hours?: number
    start_at?: string
    /** A daily budget, which is the shape posting limits actually take:
     *  WoopSocial allows five YouTube posts a day. Sending 37 at once
     *  failed 32 of them. */
    per_day?: number
    gap_hours?: number
    /** Clip id to the platforms it should skip, for the handful a stricter
     *  platform should not get. */
    exclude?: Record<string, string[]>
    /** Added to every clip in the run, on top of each clip's own. */
    hashtags?: string[]
    /** "Post to": platform to account id, or several ("all" or absent: every
     *  account). */
    accounts?: Record<string, string | string[]>
    /** 'card': a platform with several accounts and none ticked is refused. */
    channel_rule?: 'card'
  }) =>
    request<{
      started: { clip_id: number; request_id: string; scheduled_for: string }[]
      skipped: { clip_id: number; reason: string }[]
      /** Kept in the schedule and sent by the app itself: waiting for room,
       *  or tried again after a hiccup. */
      waiting?: { clip_id: number; reason: string; scheduled_for: string }[]
    }>('/woopsocial/batch', { method: 'POST', body: JSON.stringify(body) }),

  /** What is due, soonest first. Only rows that were given a time. */
  woopSocialSchedule: () =>
    request<{
      posts: {
        clip_id: number
        platform: string
        state: string
        scheduled_for: string
        post_url: string
        error: string
        title: string
      }[]
    }>('/woopsocial/schedule'),

  /** Ask WoopSocial what became of everything still in the air. Without it
   *  rows sit at "processing" forever and a slow queue is indistinguishable
   *  from a batch that failed. */
  woopSocialRefresh: () =>
    request<{ checked: number; updated: number; still_waiting: number; failed: number }>(
      '/woopsocial/refresh',
      { method: 'POST' }
    ),

  /** Every provider's posts still in the plan, soonest first. Posts removed
   *  on the service are left out. */
  publishSchedule: (provider = '') =>
    request<{ posts: SchedulePost[] }>(
      `/publish/schedule${provider ? `?provider=${encodeURIComponent(provider)}` : ''}`
    ),
  /** Read what WoopSocial and Upload-Post really have and update the rows.
   *  Read only on the services' side. */
  publishSync: (provider = '', retryWaiting = false) =>
    request<PublishSyncResult>('/publish/sync', {
      method: 'POST',
      body: JSON.stringify({ provider, retry_waiting: retryWaiting })
    }),
  /** When the next `count` clips would go out on a daily plan: the times the
   *  batch routes use, around the posts already scheduled. */
  publishSlots: (provider: string, count: number, perDay: number, gapHours: number) =>
    request<{ times: string[]; queued: number }>(
      `/publish/slots?provider=${provider}&count=${count}&per_day=${perDay}&gap_hours=${gapHours}`
    ),
  /** What the posting schedule did lately, for an Activity feed that wasn't
   *  open when it happened. */
  publishActivity: () => request<{ events: StudioEvent[] }>('/publish/activity'),
  /** The app's own uploads on WoopSocial, from its own records. */
  woopSocialSpace: () => request<WoopSpace>('/woopsocial/space'),
  /** "Free up space": removes the WoopSocial copies of clips already posted.
   *  A dry run only counts them. Clips in Clips Kitty are never touched. */
  woopSocialFreeSpace: (dryRun: boolean) =>
    request<WoopFreeResult>('/woopsocial/space/free', {
      method: 'POST',
      body: JSON.stringify({ dry_run: dryRun })
    }),
  /** Try a failed or waiting post again, on either provider; the service is
   *  asked first so nothing posts twice. */
  publishRetry: (clipId: number, platforms: string[] = [], accounts?: Record<string, string>) =>
    request<{
      results: {
        sent: boolean
        reason: string
        platform?: string
        /** The channels to pick from, when the post can't tell by itself. */
        choose?: { id: string; name: string }[]
      }[]
    }>('/publish/retry', {
      method: 'POST',
      body: JSON.stringify({ clip_id: clipId, platforms, ...(accounts ? { accounts } : {}) })
    }),

  // ---- watched channels ----
  // A channel posts, its video is queued once, and its clips are published,
  // asked about, or left alone. Off until switched on.

  automation: () => request<AutomationStatus>('/automation'),
  setAutomation: (patch: { enabled?: boolean; delete_sources?: boolean }) =>
    request<AutomationStatus>('/automation', {
      method: 'PATCH',
      body: JSON.stringify(patch)
    }),
  watches: () => request<Watch[]>('/automation/watches'),
  /** What the watcher is doing right now, and its last few steps. */
  automationActivity: () => request<AutomationActivity>('/automation/activity'),
  /** When the next posts would go out with these settings. Reserves nothing. */
  automationSlots: (perDay: number, gapHours: number, dayStart: string, count = 3) =>
    request<{ times: string[]; already_scheduled: number }>(
      `/automation/slots?per_day=${perDay}&gap_hours=${gapHours}&day_start=${encodeURIComponent(
        dayStart
      )}&count=${count}`
    ),
  /** `publish` sets what happens to its clips in the same step, so a
   *  hands-off channel is set up once. */
  addWatch: (
    platform: WatchPlatform,
    channel: string,
    publish?: Partial<WatchPublish>,
    options?: Partial<JobOptions>,
    clips?: { min_views: number; lookback_days: number; backfill: boolean; max_pending: number },
    /** false: on the list, but switched off. */
    enabled = true
  ) =>
    request<Watch & { created: boolean }>('/automation/watches', {
      method: 'POST',
      body: JSON.stringify({
        platform,
        channel,
        ...clips,
        enabled,
        ...(publish ? { publish } : {}),
        ...(options ? { options } : {})
      })
    }),
  patchWatch: (
    id: number,
    patch: {
      enabled?: boolean
      /** A watched folder's creator, "" for none. */
      name?: string
      preset?: string
      options?: Partial<JobOptions> & { clear?: string[] }
      publish?: WatchPublish
      backlog?: Watch['backlog']
      min_minutes?: number
      min_views?: number
      lookback_days?: number
      backfill?: boolean
      max_pending?: number
    }
  ) =>
    request<Watch>(`/automation/watches/${id}`, {
      method: 'PATCH',
      body: JSON.stringify(patch)
    }),
  deleteWatch: (id: number) =>
    request<{ deleted: boolean }>(`/automation/watches/${id}`, { method: 'DELETE' }),
  checkWatch: (id: number) =>
    request<{ checking: boolean }>(`/automation/watches/${id}/check`, { method: 'POST' }),
  watchItems: (watchId: number, limit = 100) =>
    request<WatchItem[]>(`/automation/items?watch_id=${watchId}&limit=${limit}`),
  /** Clip a video the watch set aside (back catalogue, missed, too short). */
  clipWatchItem: async (id: number) =>
    request<WatchItem>(`/automation/items/${id}/queue`, { method: 'POST', headers: await sessionHeaders() }),
  /** Publish with the watch's settings. Also the retry: only what is not
   *  already sent, or on its way, goes out. */
  publishWatchItem: async (id: number) =>
    request<WatchItem>(`/automation/items/${id}/publish`, { method: 'POST', headers: await sessionHeaders() }),
  skipWatchItem: (id: number) =>
    request<WatchItem>(`/automation/items/${id}/skip`, { method: 'POST' }),

  // ---- watched folders ----
  // Settings, On/Off, removing and "look now" go through the watch's own calls above.

  watchedFolders: () => request<WatchedFolder[]>('/automation/folders'),
  addFolder: (body: {
    path: string
    publish: Partial<WatchPublish>
    options: Partial<JobOptions>
    export_folder: string
  }) =>
    request<WatchedFolder & { created: boolean }>('/automation/folders', {
      method: 'POST',
      body: JSON.stringify(body)
    }),
  folderRecordings: (id: number, alreadyThere: boolean, limit: number) =>
    request<{ total: number; items: WatchItem[] }>(
      `/automation/folders/${id}/recordings?already_there=${alreadyThere}&limit=${limit}`
    ),

  // ---- Remote rendering (Settings -> Advanced settings) ----
  remoteRender: () => request<RemoteRenderState>('/remote-render'),
  setRemoteRender: (patch: { enabled?: boolean; mode?: string; port?: number }) =>
    request<RemoteRenderState>('/remote-render', { method: 'PUT', body: JSON.stringify(patch) }),
  renderPairingCode: () =>
    request<{ code: string; expires_in: number; addresses: string[]; port: number; fingerprint: string }>(
      '/remote-render/pairing-code',
      { method: 'POST' }
    ),
  removeRenderWorker: (id: string) =>
    request<RemoteRenderState>(`/remote-render/workers/${encodeURIComponent(id)}`, { method: 'DELETE' }),
  holdRenderWorker: (id: string, held: boolean) =>
    request<RemoteRenderState>(`/remote-render/workers/${encodeURIComponent(id)}/hold`, {
      method: 'POST',
      body: JSON.stringify({ held })
    }),
  setThisPcWorker: (patch: {
    enabled?: boolean
    main?: string
    code?: string
    max_jobs?: number
    draining?: boolean
  }) => request<RemoteRenderState>('/remote-render/this-pc', { method: 'PUT', body: JSON.stringify(patch) }),
  unpairThisPc: () => request<RemoteRenderState>('/remote-render/this-pc/unpair', { method: 'POST' }),
  renderLocally: (videoId: string) =>
    request<{ released: number }>(`/remote-render/videos/${encodeURIComponent(videoId)}/render-locally`, {
      method: 'POST'
    })
}

/** The server's own words from a failed request, for showing to a person.
 *  request() throws "400 /path: {"detail":"..."}"; this returns the detail. */
export function errorText(e: unknown): string {
  const raw = e instanceof Error ? e.message : String(e)
  const body = raw.slice(raw.indexOf(': ') + 2)
  try {
    const parsed = JSON.parse(body) as { detail?: unknown }
    if (typeof parsed.detail === 'string') return parsed.detail
  } catch {
    // not JSON: fall through to the raw text
  }
  return raw
}

// ---- Clips Kitty Editor (editor suite step K2) ------------------------------

/** One of the editor's projects, as the engine keeps it
 *  (docs/editor-suite/api/k2-editor.md). */
export interface EditorProject {
  id: string
  name: string
  kind: 'clip' | 'video' | 'file'
  state: 'building' | 'ready' | 'failed'
  progress: number
  message: string
  created_at: string
  last_opened_at: string
  shape?: string
  /** "Same as the video": the video's own picture size, kept beside the
   *  named shape (a hand-picked shape has none). */
  source_size?: [number, number] | null
  clip?: { id: number; video_id: string } | null
  video_id?: string | null
  notes?: string[]
  exports?: { file: string; at: string; result: string; path: string; seconds: number }[]
  clip_changed?: boolean
  clip_gone?: boolean
  media_missing?: boolean
  damaged?: boolean
  /** What the Layout picker shows (KG): a gaming clip's layout, a framing
   *  (Auto, Letterbox or Center), or null for a project with no layout to
   *  pick (Longform, Vertical Live, Podcast, sport, made from an export). */
  layout?: EditorLayout | null
  /** POST /editor/projects/{id}/open only: exports found in the project's
   *  out folder after the app stopped, taken in now. */
  recovered?: EditorTakeIn[]
}

export type EditorFraming = 'track' | 'letterbox' | 'center' | 'two_boxes'

export type EditorLayout = { kind: 'gaming'; gaming: GamingSettings } | { kind: 'framing'; crop: EditorFraming }

/** What the engine answered when it took an export in (E4), or what the
 *  main process says of an export that did not finish. */
export interface EditorTakeIn {
  project_id?: string
  result: 'replaced_clip' | 'kept_beside' | 'saved_to_folder' | 'failed' | 'cancelled'
  clip_id?: number
  path?: string
  folder?: string
  file?: string
  seconds?: number
  again?: boolean
  error?: string
  /** replaced_clip only (step KC): "followed" when the words typed on the
   *  editor's captions were saved as the clip's caption lines, "kept" when
   *  they no longer match the clip's lines, which then stay as they were. */
  captions?: 'followed' | 'kept'
}

/** 'source' is "Same as the video": the video's own picture size (FL3). */
export type EditorShape = 'source' | '16:9' | '9:16' | '1:1' | '4:5'

/** POST /agent/attachment: AI Chat's attached video, as the engine read it. */
export interface AttachmentCheck {
  name: string
  seconds: number
  width: number
  height: number
  orientation: string
}

/** What /agent/chat did with an attached video (server/attachments.py). */
export interface AttachmentOutcome {
  /** inqueue: sent again while its run is waiting or going; nothing queued. */
  state: 'queued' | 'already' | 'inqueue' | 'edit' | 'refused' | 'unused'
  name: string
  seconds: number
  job_id?: number
  video_id?: string
  /** already: the Shorts it has. */
  clips?: number
  /** edit: the editor's shape. */
  shape?: EditorShape
  /** Also opened in the editor in the same reply (with a run or a refusal). */
  open?: EditorShape
  /** refused: why, in plain words. */
  reason?: string
}

export type EditorOpenRequest =
  | { kind: 'clip'; clip_id: number; fresh?: boolean }
  | { kind: 'video'; video_id: string; shape: EditorShape }
  | { kind: 'file'; path: string; shape: EditorShape }

/** An editor route's refusal: its status, the engine's `reason` when it gave
 *  one, and its plain sentence. */
export class EditorRouteError extends Error {
  constructor(
    readonly status: number,
    readonly reason: string,
    message: string
  ) {
    super(message)
  }
}

async function editorRequest<T>(path: string, init?: RequestInit): Promise<T> {
  let res: Response
  try {
    res = await fetch(`${API_BASE}${path}`, { ...init, headers: await sessionHeaders() })
  } catch {
    throw new EditorRouteError(0, 'offline', '')
  }
  if (!res.ok) {
    const body = (await res.json().catch(() => null)) as { detail?: unknown } | null
    const detail = body?.detail as unknown
    const message =
      typeof detail === 'string' ? detail : String((detail as { message?: unknown } | null)?.message ?? '')
    const reason = String((detail as { reason?: unknown } | null)?.reason ?? '')
    throw new EditorRouteError(res.status, reason, message)
  }
  return res.json() as Promise<T>
}

/** The editor's routes. All of them need the desktop app's session. */
export const editorApi = {
  status: () =>
    editorRequest<{ found: boolean; version: string; message: string; reason: string }>('/editor/status'),
  open: (req: EditorOpenRequest) =>
    editorRequest<{ project: EditorProject; created: boolean }>('/editor/projects/open', {
      method: 'POST',
      body: JSON.stringify(req)
    }),
  projects: () => editorRequest<{ projects: EditorProject[] }>('/editor/projects'),
  project: (id: string) => editorRequest<EditorProject>(`/editor/projects/${id}`),
  reopen: (id: string, exportFolder?: string) =>
    editorRequest<EditorProject>(`/editor/projects/${id}/open`, {
      method: 'POST',
      body: JSON.stringify(exportFolder ? { export_folder: exportFolder } : {})
    }),
  remove: (id: string) => editorRequest<{ deleted: boolean }>(`/editor/projects/${id}`, { method: 'DELETE' }),
  /** The job list, to follow a language-tabs job (KF). */
  jobs: () => editorRequest<Job[]>('/jobs'),
  /** Other languages as tabs (KF): the languages with a tab, and those made but not added yet. */
  languages: (id: string) =>
    editorRequest<{ tabs: { timeline: string; language: string }[]; pending: string[]; characters?: number }>(
      `/editor/projects/${id}/languages`
    ),
  /** names: each new tab's name, as the editor showed the language ("Spanish (Español)"). */
  makeLanguages: (
    id: string,
    body: { languages: string[]; dub: boolean; voices?: Record<string, string>; names?: Record<string, string> }
  ) =>
    editorRequest<{ job_id: number; languages: string[] }>(`/editor/projects/${id}/languages`, {
      method: 'POST',
      body: JSON.stringify(body)
    }),
  /** The Layout picker (KG): queue the project's rebuild in a gaming layout or a framing. */
  layout: (id: string, body: { gaming: GamingSettings } | { crop: EditorFraming }) =>
    editorRequest<{ job_id: number; layout: EditorLayout }>(`/editor/projects/${id}/layout`, {
      method: 'POST',
      body: JSON.stringify(body)
    }),
  applyLayout: (id: string) =>
    editorRequest<{ layout: EditorLayout | null }>(`/editor/projects/${id}/layout/apply`, { method: 'POST' }),
  /** Forget the layout made with `layout`: the person was told it did not go
   *  in, so it must never go in at the next open (black-box run 2, X2). */
  dropLayout: (id: string) =>
    editorRequest<{ dropped: boolean }>(`/editor/projects/${id}/layout`, { method: 'DELETE' }),
  /** The layout put into the editor while it shows the project (step KL): one
   *  undo step there. A 409 with reason "not_live" means use applyLayout. */
  applyLayoutLive: (id: string) =>
    editorRequest<{ layout: EditorLayout | null; live: boolean; rev: number | null }>(
      `/editor/projects/${id}/layout/apply_live`,
      { method: 'POST' }
    ),
  /** Put in the animations queued for the project (HF-L), with the editor's window closed. */
  applyAnimations: (id: string) =>
    editorRequest<{ added: number; removed: number }>(`/editor/projects/${id}/animations/apply`, {
      method: 'POST'
    }),
  applyLanguages: (id: string) =>
    editorRequest<{ added: { timeline: string; language: string; voice: boolean }[] }>(
      `/editor/projects/${id}/languages/apply`,
      { method: 'POST' }
    )
}

export interface SchedulePost {
  clip_id: number
  platform: string
  state: string
  scheduled_for: string
  /** When a post with no set time was sent ('' for one with a time). */
  sent_at: string
  post_url: string
  error: string
  title: string
  provider: string
  request_id: string
  account_label: string
  error_kind: string
  retries: number
  retry_at: string
  /** The WoopSocial copy of this clip was freed (the clip is still here). */
  freed: boolean
}

export interface PublishSyncResult {
  checked: number
  changed: number
  removed: number
  published: number
  failed: number
  time_changed: number
  errors: number
  notes: string[]
  /** The clips whose post was removed on a service, once per clip. */
  removed_posts?: { clip_id: number; provider: string; title: string }[]
}

export interface WoopSpace {
  copies: number
  bytes: number
  bytes_unknown: number
  freeable_hint: number
  recently_freed: { clip_id: number; title: string; freed_at: string; reason: string }[]
}

export interface WoopFreeResult {
  freed: { clip_id: number; title: string; bytes: number }[]
  bytes: number
  /** Copies freed, and how many clips they are copies of. */
  count: number
  clips: number
  candidates: number
  dry_run: boolean
  error?: string
}
