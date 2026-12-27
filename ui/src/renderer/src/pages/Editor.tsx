/** The Editor page (editor suite K2, U2 to U5).
 *
 *  Clips Kitty Editor (a separate program, based on Concat) is drawn by the
 *  main process INSIDE this window, over this page's editor area. With no
 *  project shown the page lists recent projects and the two ways to start one
 *  here; with a project shown it is a 36 px strip of the app's own and the
 *  area, which the editor covers. A project being opened shows that strip
 *  and area at once, never the lists (FL3: "Open in editor" goes straight
 *  to the clip).
 *
 *  The editor is a native window above the web page, so nothing of the app's
 *  own may be drawn into the area while it shows: things that would hold the
 *  cover (lib/editorCover.ts), questions are native dialogs, notices go in
 *  the strip. The page's state lives in lib/editor.ts, so leaving the page
 *  and coming back shows the work as it was. */
import { useEffect, useRef, useState } from 'react'
import { PanelToggle, useAssistantPlace } from '../components/AssistantPanel'
import GamingLayoutEditor from '../components/GamingLayoutEditor'
import PublishAllDialog from '../components/PublishAllDialog'
import FramingPicker from '../components/editor/FramingPicker'
import { api, editorApi, type EditorFraming, type EditorProject, type EditorShape } from '../lib/api'
import {
  appPointerRecent,
  changeLayout,
  clearEditorNotice,
  clearOpenError,
  closeEditorProject,
  editorStore,
  ensureEditorShown,
  markNotesSeen,
  noteSentences,
  openEditorProject,
  openInEditor,
  refreshShownProject,
  rereadShownProject,
  restartEditor,
  showEditorNotice,
  useEditorStore
} from '../lib/editor'
import { subscribePanel } from '../lib/assistantPanel'
import { areaToPhysical, throttled } from '../lib/editorBounds'
import { useEditorCover, useEditorCoverHolds } from '../lib/editorCover'
import { isUndoKey, keepsOwnUndo } from '../lib/editorKeys'
import { editorWhere } from '../lib/editorPlace'
import { sendAnimationsOffer } from '../lib/editorAnimations'
import { sendVoiceOffer } from '../lib/editorVoice'
import { offerFor, sendOffer } from '../lib/editorLanguages'
import { publishState } from '../lib/editorOpening'
import { t } from '../lib/i18n'
import { readPublishSetup, type PublishSetup } from '../lib/publishSetup'
import { useEvents } from '../lib/useEvents'
import type { Clip, GamingSettings, StudioEvent, Video } from '../lib/types'

/** About 30 bounds a second at most while the page area changes size. */
const BOUNDS_EVERY_MS = 33

/** "Same as the video" first, and the default (FL3): a video starts in its
 *  own shape; the other four are there to change it. */
export const SHAPES: { value: EditorShape; label: string }[] = [
  { value: 'source', label: 'Same as the video' },
  { value: '16:9', label: '16:9' },
  { value: '9:16', label: '9:16' },
  { value: '1:1', label: '1:1' },
  { value: '4:5', label: '4:5' }
]

/** The shape select, shared by both ways to start a project here. */
export function ShapeSelect({
  value,
  onChange,
  id
}: {
  value: EditorShape
  onChange: (shape: EditorShape) => void
  id?: string
}): JSX.Element {
  return (
    <select
      id={id}
      className="input !w-44 text-sm"
      value={value}
      onChange={(e) => onChange(e.target.value as EditorShape)}
      aria-label={t('Shape')}
      title={t(
        'The shape of the video you make. Same as the video keeps its own shape. Or pick 16:9 wide, 9:16 tall, 1:1 square or 4:5 portrait.'
      )}
    >
      {SHAPES.map((s) => (
        <option key={s.value} value={s.value}>
          {s.value === 'source' ? t('Same as the video') : s.label}
        </option>
      ))}
    </select>
  )
}

/** A project's shape as the shape box says it. A project made with "Same
 *  as the video" is kept under its named shape plus the video's own size
 *  (source_size), so that size is what tells it from the same shape picked
 *  by hand (F1 N-2). */
export function shapeLabel(project: Pick<EditorProject, 'shape' | 'source_size'>): string {
  if (project.shape === 'source' || project.source_size) return t('Same as the video')
  return project.shape ?? ''
}

const KIND_ICON: Record<EditorProject['kind'], { icon: string; label: string }> = {
  clip: { icon: '✂', label: 'A clip' },
  video: { icon: '▭', label: 'A whole video' },
  file: { icon: '⇪', label: 'A file from your PC' }
}

function when(iso: string): string {
  const date = new Date(iso)
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleString()
}

/** Recent projects, "Edit a whole video", "Edit a file from your PC". */
function ProjectLists(): JSX.Element {
  const store = useEditorStore()
  // AI Chat is told no clip is open here.
  useAssistantPlace(editorWhere(null))
  const [projects, setProjects] = useState<EditorProject[]>([])
  const [videos, setVideos] = useState<Video[]>([])
  const [videoId, setVideoId] = useState('')
  const [videoShape, setVideoShape] = useState<EditorShape>('source')
  const [fileShape, setFileShape] = useState<EditorShape>('source')
  const [listError, setListError] = useState('')

  const load = (): void => {
    editorApi
      .projects()
      .then((r) => {
        setProjects(r.projects)
        setListError('')
      })
      .catch(() => setListError(t('The projects could not be read.')))
  }
  useEffect(() => {
    load()
    api
      .videos()
      .then((v) => {
        setVideos(v)
        if (v.length) setVideoId((current) => current || v[0].video_id)
      })
      .catch(() => setVideos([]))
  }, [])
  useEvents((e: StudioEvent) => {
    if ((e.type as string) === 'editor_project' && e.state !== 'building') load()
  })
  // A project that finished being made or opening shows at the top.
  useEffect(load, [store.opening === null])

  const remove = async (p: EditorProject): Promise<void> => {
    if (!window.confirm(t('Delete this project? Videos you exported from it stay.'))) return
    try {
      await editorApi.remove(p.id)
    } catch (e) {
      const reason = (e as { reason?: string }).reason
      setListError(
        reason === 'open_in_editor'
          ? t('This project is open in the editor. Close it first.')
          : reason === 'building'
            ? t('This project is still being made.')
            : t('The project could not be deleted.')
      )
    }
    load()
  }

  const pickFile = async (): Promise<void> => {
    // No clips are made on this path: the dialog says so (FL2 D6).
    const path = await window.studio.pickVideoFile(t('Choose a video to edit'))
    if (path) void openInEditor({ kind: 'file', path, shape: fileShape })
  }

  return (
    <div className="p-6 space-y-5 max-w-4xl">
      <h2 className="text-2xl font-bold">{t('Editor')}</h2>
      {/* A project being opened, or one that could not be opened, shows in
          the strip (ProjectView), never here (F1). Always there, so a notice that appears is read out (a live region
          added together with its text is not). */}
      <p role="status" className="text-sm text-accent empty:hidden" title={store.notice?.tooltip}>
        {store.notice && !store.notice.failure ? store.notice.text : null}
      </p>
      <p role="alert" className="text-sm text-amber-400 empty:hidden" title={store.notice?.tooltip}>
        {store.notice?.failure ? store.notice.text : null}
      </p>

      <section className="card space-y-2" aria-labelledby="editor-recent">
        <h3 id="editor-recent" className="font-semibold">
          {t('Recent projects')}
        </h3>
        {listError && <p className="text-sm text-amber-400">{listError}</p>}
        {projects.length === 0 ? (
          <p className="text-sm text-muted">{t('No projects yet.')}</p>
        ) : (
          <ul className="divide-y divide-raised/60">
            {projects.map((p) => (
              <li key={p.id} className="flex items-center gap-3 py-1.5">
                <span aria-hidden title={t(KIND_ICON[p.kind]?.label ?? 'A clip')} className="w-5 text-center text-muted">
                  {KIND_ICON[p.kind]?.icon ?? '✂'}
                </span>
                <button
                  type="button"
                  className="flex-1 min-w-0 text-left text-sm hover:text-accent truncate disabled:opacity-60"
                  onClick={() => void openEditorProject(p.id)}
                  disabled={p.state === 'building' || !!p.damaged}
                  title={p.state === 'failed' ? p.message : t(KIND_ICON[p.kind]?.label ?? 'A clip')}
                >
                  {p.name || t('Untitled project')}
                  {/* Two projects of one video in different shapes have the
                      same name: the shape tells them apart (F1 N-2). */}
                  {p.kind !== 'clip' && p.shape && <span className="text-muted"> · {shapeLabel(p)}</span>}
                  {p.state === 'failed' && <span className="text-amber-400"> · {t('Not finished')}</span>}
                  {p.clip_gone && <span className="text-muted"> · {t('Clip deleted')}</span>}
                </button>
                {p.state === 'building' ? (
                  <div className="w-24 h-1.5 rounded bg-raised overflow-hidden" aria-label={t('Being made')}>
                    <div className="h-full bg-accent" style={{ width: `${Math.round((p.progress || 0) * 100)}%` }} />
                  </div>
                ) : (
                  <span className="text-xs text-muted tabular-nums shrink-0">{when(p.last_opened_at)}</span>
                )}
                <button
                  type="button"
                  className="text-xs text-muted hover:text-red-400 shrink-0"
                  onClick={() => void remove(p)}
                  disabled={p.state === 'building'}
                  aria-label={t('Delete project')}
                  title={t('Delete project')}
                >
                  ✕
                </button>
              </li>
            ))}
          </ul>
        )}
      </section>

      <section className="card space-y-2" aria-labelledby="editor-whole">
        <h3 id="editor-whole" className="font-semibold">
          {t('Edit a whole video')}
        </h3>
        <div className="flex flex-wrap gap-2 items-center">
          <select
            className="input !w-80 text-sm"
            value={videoId}
            onChange={(e) => setVideoId(e.target.value)}
            aria-label={t('Library video')}
            disabled={videos.length === 0}
          >
            {videos.length === 0 && <option value="">{t('No videos yet')}</option>}
            {videos.map((v) => (
              <option key={v.video_id} value={v.video_id}>
                {v.title || v.video_id}
              </option>
            ))}
          </select>
          <ShapeSelect value={videoShape} onChange={setVideoShape} />
          <button
            type="button"
            className="btn-accent !py-1.5 text-sm"
            disabled={!videoId || store.opening !== null}
            onClick={() => void openInEditor({ kind: 'video', video_id: videoId, shape: videoShape })}
          >
            {t('Open')}
          </button>
        </div>
      </section>

      <section className="card space-y-2" aria-labelledby="editor-file">
        <h3 id="editor-file" className="font-semibold">
          {t('Edit a file from your PC')}
        </h3>
        <div className="flex flex-wrap gap-2 items-center">
          <ShapeSelect value={fileShape} onChange={setFileShape} />
          <button
            type="button"
            className="btn-ghost !py-1.5 text-sm"
            disabled={store.opening !== null}
            onClick={() => void pickFile()}
            title={t('Open a video file in the editor. Nothing is added to the Library and no AI runs.')}
          >
            {t('Choose a file…')}
          </button>
        </div>
      </section>
    </div>
  )
}

/** Whether the shown project is a clip's: the editor's Export is its Save
 *  then (it saves the edit into the clip in Clips), so the app's own words
 *  say Save too (fix-1205). A whole video or a file keeps Export: it makes a
 *  new file in the export folder. */
function clipShown(store: ReturnType<typeof editorStore>): boolean {
  return !!store.shownId && store.project?.id === store.shownId && store.project?.kind === 'clip'
}

/** The state at the strip's right: "Saved", "Saving…", "Exporting 42%"
 *  ("Saving the clip 42%" for a clip project). */
function stateText(store: ReturnType<typeof editorStore>): string {
  const rt = store.runtime
  // Nothing shown yet (a project being opened): what the editor said of an
  // earlier project is not this one's (F1 U-2).
  if (!rt.running || !store.shownId) return ''
  if (rt.exporting) {
    return `${clipShown(store) ? t('Saving the clip') : t('Exporting')} ${Math.round(rt.exporting.fraction * 100)}%`
  }
  return rt.dirty ? t('Saving…') : t('Saved')
}

/** What a screen reader is told of an export: its start and each quarter,
 *  not every half second of it. Empty when no export runs. */
export function exportAnnouncement(store: ReturnType<typeof editorStore>): string {
  const exporting = store.runtime.running ? store.runtime.exporting : null
  if (!exporting) return ''
  const quarter = Math.min(3, Math.floor(Math.max(0, exporting.fraction) * 4)) * 25
  return `${clipShown(store) ? t('Saving the clip') : t('Exporting')} ${quarter}%`
}

/** A project shown: the strip and the area the editor covers. */
function ProjectView({
  approvals,
  onShowApprovals
}: {
  approvals: number
  onShowApprovals: () => void
}): JSX.Element {
  const store = useEditorStore()
  const holds = useEditorCoverHolds()
  // Publish (FL3): the same one-clip window as the Clips page's, through the
  // same provider, and on under the same rule: it opens whether or not a
  // provider is set up, and the window itself says what is (review fix S1,
  // F1 U-4). The editor is hidden while it is open (the cover rule).
  const [publishSetup, setPublishSetup] = useState<PublishSetup | null>(null)
  const [publishClip, setPublishClip] = useState<Clip | null>(null)
  useEditorCover(publishClip !== null)
  // Layout (KG): a gaming clip's layouts, or Auto / Letterbox / Center, in a
  // window of their own; the editor is hidden while it is open.
  const [layoutOpen, setLayoutOpen] = useState(false)
  const [layoutBusy, setLayoutBusy] = useState(false)
  useEditorCover(layoutOpen)
  const layoutButton = useRef<HTMLButtonElement>(null)
  const layoutReading = useRef(false)
  const area = useRef<HTMLDivElement>(null)
  const projectsButton = useRef<HTMLButtonElement>(null)
  const publishButton = useRef<HTMLButtonElement>(null)
  const rt = store.runtime
  const bridge = window.studio.editor

  // Where the editor goes: the area's rectangle in physical pixels, rounded
  // inwards (lib/editorBounds), on every change of size, place or screen
  // scale. AI Chat's panel opening, closing or being dragged
  // changes the area's width, so the editor follows it. Docked left, the
  // panel also moves the area's left edge, and switching sides moves the
  // area without changing its size, which no ResizeObserver sees: so any
  // change of the panel sends too. At most one send per frame and about 30
  // a second while dragging, the last always.
  useEffect(() => {
    const el = area.current
    if (!el || !bridge) return
    let frame = 0
    const send = throttled(() => {
      cancelAnimationFrame(frame)
      frame = requestAnimationFrame(() => {
        void bridge.setBounds(areaToPhysical(el.getBoundingClientRect(), window.devicePixelRatio || 1))
      })
    }, BOUNDS_EVERY_MS)
    send()
    const observer = new ResizeObserver(send)
    observer.observe(el)
    if (el.parentElement) observer.observe(el.parentElement)
    window.addEventListener('resize', send)
    let media = window.matchMedia(`(resolution: ${window.devicePixelRatio}dppx)`)
    const onScale = (): void => {
      media.removeEventListener('change', onScale)
      media = window.matchMedia(`(resolution: ${window.devicePixelRatio}dppx)`)
      media.addEventListener('change', onScale)
      send()
    }
    media.addEventListener('change', onScale)
    const stopMeasure = bridge.onMeasure(send)
    const stopPanel = subscribePanel(send)
    return () => {
      stopPanel()
      send.cancel()
      cancelAnimationFrame(frame)
      observer.disconnect()
      window.removeEventListener('resize', send)
      media.removeEventListener('change', onScale)
      stopMeasure()
    }
  }, [bridge, store.shownId])

  // Shown only while this page is up, a project is shown and nothing of the
  // app's own is open over the area. Hidden when the page is left: the
  // editor and its work stay as they are.
  const wanted = !!store.shownId && holds === 0
  useEffect(() => {
    void bridge?.setVisible(wanted)
  }, [bridge, wanted])
  useEffect(() => () => void bridge?.setVisible(false), [bridge])

  // Started again when it is not running (closed after a while hidden), but
  // not after an error or a crash: the page then says so and offers to.
  useEffect(() => {
    if (store.shownId && !rt.running && !rt.error && rt.ended !== 'unexpected') void ensureEditorShown()
  }, [store.shownId, rt.running, rt.error, rt.ended])

  // Coming back to the page: the shown project is read again, so the Export
  // sheet's line follows a clip deleted meanwhile (FL2 F4).
  useEffect(() => {
    void refreshShownProject()
  }, [])

  // A click in the editor takes the keys: no button of the page stays
  // focused (Space would press it). Ctrl+F6 in the editor gives them back,
  // and focus goes to "Projects". (Switching to another program and back
  // is not reported as the editor letting go: the main process gives the
  // keys back to the editor then, FL2 D1.)
  const wasFocused = useRef(false)
  useEffect(() => {
    if (rt.focused) {
      ;(document.activeElement as HTMLElement | null)?.blur?.()
    } else if (wasFocused.current && !appPointerRecent()) {
      // The keys came back without a click in the app: Ctrl+F6.
      projectsButton.current?.focus()
    }
    wasFocused.current = rt.focused
  }, [rt.focused])

  // Ctrl+F6 in the app's page gives the keys to the editor again, the way
  // back from Ctrl+F6 in the editor (FL2 D1), while it is shown. Given when
  // F6 is let go: an F6 still down would reach the editor, which takes
  // Ctrl+F6 as leaving again.
  const editorUp = wanted && rt.visible
  useEffect(() => {
    if (!editorUp) return
    let pressed = false
    const onDown = (e: KeyboardEvent): void => {
      if (e.key !== 'F6') return
      pressed = e.ctrlKey && !e.altKey && !e.shiftKey && !e.metaKey
      if (pressed) e.preventDefault()
    }
    const onUp = (e: KeyboardEvent): void => {
      if (e.key !== 'F6' || !pressed) return
      pressed = false
      e.preventDefault()
      void bridge?.focus()
    }
    document.addEventListener('keydown', onDown)
    document.addEventListener('keyup', onUp)
    return () => {
      document.removeEventListener('keydown', onDown)
      document.removeEventListener('keyup', onUp)
    }
  }, [bridge, editorUp])

  // Ctrl+Z pressed on the app's page is the editor's undo, as if pressed there:
  // AI Chat's replies say it takes a change back, and the keys are in its
  // message box then. A field with text of its own keeps it. One press at a
  // time, none left out.
  useEffect(() => {
    if (!editorUp) return
    let last: Promise<unknown> = Promise.resolve()
    const onUndo = (e: KeyboardEvent): void => {
      if (e.defaultPrevented || !isUndoKey(e) || keepsOwnUndo(document.activeElement as HTMLInputElement | null)) return
      e.preventDefault()
      last = last.then(() => bridge?.undo?.()).catch(() => undefined)
    }
    document.addEventListener('keydown', onUndo)
    return () => document.removeEventListener('keydown', onUndo)
  }, [bridge, editorUp])

  const shownProject = store.shownId && store.project?.id === store.shownId ? store.project : null
  const publish = publishState(shownProject)
  // AI Chat is told which clip is open in the editor (a gaming clip
  // says so), and the project is read again when a request did something,
  // so a deleted clip or a changed Publish state shows.
  useAssistantPlace(editorWhere(shownProject, !!store.shownId), () => void refreshShownProject())
  // Why Publish is off, or null when it is on. Off only for the clip's own
  // state: the publishing setup is read when it is clicked. Publish is only
  // ever on a clip project, where the editor's button says Save (fix-1205).
  const exportWhy: string | null = rt.exporting
    ? t('Wait for the save to finish.')
    : publish === 'export_first'
      ? t('Save first: Publish sends the clip in your Library.')
      : publish === 'kept_beside'
        ? t(
            'Your last save was kept next to this clip, not as its video, because the clip was changed meanwhile. Publish would send the other video, so it is off.'
          )
        : publish === 'clip_changed'
          ? t(
              'This clip was changed after you last saved, so its video in your Library is not your edit. Publish would send that video, so it is off.'
            )
          : null
  const publishOff = exportWhy
  const openPublish = async (): Promise<void> => {
    // Off (aria-disabled, so Tab still reaches it and its reason is read
    // out): the click does nothing (F1 U-6).
    if (publishOff !== null) return
    const id = shownProject?.id
    const clipId = shownProject?.clip?.id
    const videoId = shownProject?.clip?.video_id
    if (!id || clipId === undefined || !videoId) return
    // Read again first: the clip may have changed since the strip was drawn.
    await rereadShownProject(id)
    const now = editorStore()
    if (now.shownId !== id || publishState(now.project) !== 'ready') return
    let clips: Clip[]
    try {
      clips = await api.clips(videoId)
    } catch {
      // Not read (Clips Kitty busy or starting): the clip may well be there.
      if (editorStore().shownId === id) {
        showEditorNotice({ text: t('Clips Kitty could not read the clip. Try again in a moment.'), failure: true })
      }
      return
    }
    if (editorStore().shownId !== id) return
    const clip = clips.find((c) => c.id === clipId)
    if (clip) {
      // Through the provider set up now, as the Clips page's window is.
      const setup = await readPublishSetup()
      if (editorStore().shownId !== id) return
      setPublishSetup(setup)
      setPublishClip(clip)
      return
    }
    showEditorNotice({ text: t('This clip is no longer in the Library.'), failure: true })
    // Read again, so the project says its clip is gone and Publish goes away.
    await rereadShownProject(id)
  }

  // Other languages (step "langs"): subtitles and dubbing are made in the
  // editor itself, on its Text & Captions > Other languages page, never from
  // this strip. That page is there for a clip project whose clip is there
  // (as Publish is); the editor is told whenever that changes.
  const languagesOffered = offerFor(shownProject)
  useEffect(() => {
    sendOffer()
  }, [store.shownId, languagesOffered])
  // Library > Animations (Animations by hand) is offered for the same projects.
  useEffect(() => {
    void sendAnimationsOffer().catch(() => undefined)
  }, [store.shownId, languagesOffered])
  // Its Text to speech pane speaks with the app's voices (the voice-over
  // tool) for every project it shows.
  useEffect(() => {
    void sendVoiceOffer().catch(() => undefined)
  }, [store.shownId])

  // Layout (KG): there for a clip project with a layout to pick.
  const layout = shownProject?.layout ?? null
  // After a layout change went in, the keys go to the editor, so Ctrl+Z
  // there takes it back at once, with no click first (UX check of step KL:
  // after Done the keys were on the app's page and Ctrl+Z did nothing).
  // Only when the person has not put them somewhere since (AI Chat's box,
  // a button of the app) and the app is the window in use: their choice
  // wins, and another program is never interrupted.
  const giveKeysAfterChange = (): void => {
    const active = document.activeElement
    const unchosen =
      !active ||
      active === document.body ||
      active === layoutButton.current ||
      (area.current?.contains(active) ?? false)
    if (unchosen && document.hasFocus()) void bridge?.focus()
  }

  const pickLayout = async (
    body: { gaming: GamingSettings } | { crop: EditorFraming },
    remember = false
  ): Promise<void> => {
    const id = shownProject?.id
    const clipId = shownProject?.clip?.id
    if (!id) return
    setLayoutBusy(true)
    try {
      if (remember && clipId !== undefined && 'gaming' in body) {
        // "Remember for this creator's next videos", as the old clip editor did.
        await api.saveCreatorGamingLayout(clipId, body.gaming).catch(() => {
          showEditorNotice({ text: t('The layout could not be remembered for this creator.'), failure: true })
        })
      }
      const failed = await changeLayout(id, body, (text) => {
        if (editorStore().shownId === id) showEditorNotice({ text })
      })
      // Its failure is said here, and only here: the Queue page does not
      // list Layout changes (core/queue.py HIDDEN_TYPES).
      if (editorStore().shownId === id) {
        if (failed) showEditorNotice({ text: failed, failure: true })
        else {
          clearEditorNotice()
          giveKeysAfterChange()
        }
      }
    } finally {
      setLayoutBusy(false)
    }
  }

  const notes = noteSentences(store.project?.notes)
  const showNotes = notes.length > 0 && !store.notesSeen
  const status = stateText(store)
  const announced = exportAnnouncement(store)
  const covered = holds > 0

  let message: { text: string; tooltip?: string; button: string; action: () => void } | null = null
  // While a project is being opened (none shown yet) the area only says
  // "Opening the editor…": what the editor said of an earlier run is not news.
  if (!store.shownId) {
    // An open that failed says why in the strip, and here the way back (F1 F-1).
    message =
      store.openError && !store.opening
        ? {
            text: t('Go back to your projects to open another one.'),
            button: `← ${t('Projects')}`,
            action: () => void closeEditorProject()
          }
        : null
  } else if (rt.software) {
    message = {
      text: t('The editor cannot use this PC’s graphics card, so it cannot be shown here.'),
      tooltip: t('Updating the graphics driver usually fixes this.'),
      button: t('Try again'),
      action: () => void restartEditor()
    }
  } else if (rt.error === 'cannot_start' || rt.error === 'missing' || rt.error === 'no_project') {
    message = {
      text: rt.error === 'missing' ? t('The editor is not installed with this copy of Clips Kitty.') : t('The editor could not start.'),
      tooltip: t('If it keeps happening, restart Clips Kitty.'),
      button: t('Try again'),
      action: () => void restartEditor()
    }
  } else if (rt.ended === 'unexpected') {
    message = {
      text: t('The editor closed unexpectedly. Your work is saved as you go.'),
      button: t('Open again'),
      action: () => void ensureEditorShown()
    }
  }

  return (
    <div className="flex-1 min-h-0 flex flex-col">
      <div className="h-9 shrink-0 flex items-center gap-3 px-3 border-b border-raised/60 bg-surface text-sm">
        <button
          ref={projectsButton}
          type="button"
          className="px-2 py-0.5 rounded-md bg-raised hover:bg-raised/70 shrink-0 whitespace-nowrap"
          onClick={() => void closeEditorProject()}
          title={
            store.shownId
              ? t('Save and close this project')
              : store.opening
                ? t('Stop opening it and go back to your projects. A project being made is still made and stays in Recent projects.')
                : t('Back to your projects')
          }
        >
          ← {t('Projects')}
        </button>
        {store.shownId && (
          <span className="font-medium truncate min-w-[3rem] max-w-[16rem]" title={store.project?.name}>
            {store.project?.name}
          </span>
        )}
        {store.opening && (
          <span className="flex items-center gap-2 min-w-0 text-muted" role="status">
            <span className="truncate">
              {store.opening.name
                ? t('Getting “{name}” ready…').replace('{name}', store.opening.name)
                : t('Getting the project ready…')}{' '}
              {Math.round(store.opening.progress * 100)}%
            </span>
            <span className="w-24 h-1.5 shrink-0 rounded bg-raised overflow-hidden" aria-hidden="true">
              <span
                className="block h-full bg-accent transition-all"
                style={{ width: `${Math.round(Math.min(1, Math.max(0.02, store.opening.progress)) * 100)}%` }}
              />
            </span>
          </span>
        )}
        {!store.shownId && !store.opening && store.openError && (
          <span role="alert" className="text-amber-400 truncate min-w-0 shrink-[100]" title={store.openError}>
            {store.openError}
          </span>
        )}
        {showNotes && (
          // The notice shrinks before the title and "Projects" (shrink-[100]);
          // its ✕ always shows.
          <span className="flex items-center gap-1 min-w-0 shrink-[100] text-muted" title={notes.join('\n')}>
            <span className="truncate">{t('Some things from the clip are not carried over.')}</span>
            <button
              type="button"
              className="underline shrink-0"
              onClick={markNotesSeen}
              aria-label={t('Dismiss: {notice}').replace('{notice}', t('Some things from the clip are not carried over.'))}
            >
              ✕
            </button>
          </span>
        )}
        {/* Only with a project shown: during an open the cards themselves are
            up (App.tsx draws them while no project is shown). */}
        {store.shownId && approvals > 0 && (
          <button type="button" className="px-2 py-0.5 rounded-md bg-accent/20 text-accent shrink-0 whitespace-nowrap" onClick={onShowApprovals}>
            {t('Clip approvals')} ({approvals})
          </button>
        )}
        {/* Publish and the project's state together at the right (mockup 03). */}
        <span className="ml-auto flex items-center gap-3 shrink-0">
          {layout && (
            <button
              ref={layoutButton}
              type="button"
              className="px-2 py-0.5 rounded-md bg-raised hover:bg-raised/70 aria-disabled:opacity-50 aria-disabled:cursor-not-allowed"
              onClick={() => {
                if (layoutBusy || layoutReading.current) return
                // Read the layout the editor has now first: an undo (Ctrl+Z)
                // there may have taken a live change back since the last read,
                // and the picker must show that one (black-box run 2, X1).
                layoutReading.current = true
                void rereadShownProject(shownProject?.id).finally(() => {
                  layoutReading.current = false
                  setLayoutOpen(true)
                })
              }}
              aria-disabled={layoutBusy}
              title={
                layoutBusy
                  ? t('The layout is being changed.')
                  : layout.kind === 'gaming'
                    ? t('Change how the webcam and the game are laid out. Your cuts and captions stay.')
                    : t('Change how the video fills the Short: Auto (AI), Letterbox, Center or Two boxes. Your cuts and captions stay.')
              }
            >
              {t('Layout…')}
            </button>
          )}
          {publish !== 'none' && (
            <button
              ref={publishButton}
              type="button"
              className="px-2 py-0.5 rounded-md bg-accent/20 text-accent hover:bg-accent/30 aria-disabled:opacity-50 aria-disabled:cursor-not-allowed"
              onClick={() => void openPublish()}
              aria-disabled={publishOff !== null}
              title={publishOff || t('Send this clip to your social accounts, as you last saved it.')}
            >
              ↗ {t('Publish')}
            </button>
          )}
          <span className="text-muted whitespace-nowrap">{status}</span>
          {/* The AI Chat toggle every page has at its top right: here in the
              app's strip, never under the editor's window. */}
          <PanelToggle />
        </span>
        {/* An export's start and each quarter, not every poll of it. */}
        <span className="sr-only" aria-live="polite">
          {announced}
        </span>
      </div>
      {/* The notice on its own row under the strip: it wraps, never cut
          off, so the person can always read why a change did or did not go
          in (UX check of step KL). Its live regions are always there, so a
          notice that appears (an export taken in) is read out: role="status",
          or role="alert" when something went wrong. They are also what shows
          it, so its words are there once (F1 U-5). Without a notice the row
          takes no room. */}
      <div
        className={
          store.notice
            ? 'shrink-0 flex items-start gap-2 px-3 py-1 border-b border-raised/60 bg-surface text-sm'
            : 'shrink-0 flex'
        }
      >
        <span role="status" className="text-accent min-w-0 break-words empty:hidden" title={store.notice?.tooltip ?? store.notice?.text}>
          {store.notice && !store.notice.failure ? store.notice.text : ''}
        </span>
        <span role="alert" className="text-amber-400 min-w-0 break-words empty:hidden" title={store.notice?.tooltip ?? store.notice?.text}>
          {store.notice?.failure ? store.notice.text : ''}
        </span>
        {store.notice && (
          <span className="shrink-0 whitespace-nowrap">
            {store.notice.revealProject && (
              <button
                type="button"
                className="ml-2 underline"
                onClick={() => void window.studio.editor?.reveal(store.notice?.revealProject ?? '', -1)}
              >
                {t('Show in folder')}
              </button>
            )}{' '}
            <button
              type="button"
              className="underline text-muted"
              onClick={clearEditorNotice}
              title={t('Dismiss')}
              aria-label={t('Dismiss: {notice}').replace('{notice}', store.notice.text)}
            >
              ✕
            </button>
          </span>
        )}
      </div>
      <div
        ref={area}
        // Behind a window of the app's own (Publish), Tab never reaches it.
        tabIndex={covered ? -1 : 0}
        role="application"
        aria-label={t('Editor. Press Enter to use it, Ctrl+F6 to come back.')}
        className="flex-1 min-h-0 relative bg-base outline-none focus-visible:ring-2 focus-visible:ring-accent"
        onKeyDown={(e) => {
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault()
            void bridge?.focus()
          }
        }}
      >
        {message ? (
          <div className="absolute inset-0 grid place-items-center p-6">
            <div className="text-center space-y-3 max-w-md">
              <p title={message.tooltip}>{message.text}</p>
              <button type="button" className="btn-accent !py-1.5 text-sm" onClick={message.action} title={message.tooltip}>
                {message.button}
              </button>
            </div>
          </div>
        ) : (
          (!store.shownId || !rt.visible) &&
          !covered && (
            <p className="absolute inset-0 grid place-items-center text-muted text-sm" role="status">
              {t('Opening the editor…')}
            </p>
          )
        )}
      </div>
      {publishClip && publishSetup && (
        <PublishAllDialog
          clips={[publishClip]}
          provider={publishSetup.provider}
          providerReady={publishSetup.ready}
          youtube={publishSetup.youtube}
          onClose={() => setPublishClip(null)}
          returnFocus={publishButton}
        />
      )}
      {layoutOpen && shownProject && layout?.kind === 'gaming' && shownProject.clip && (
        <GamingLayoutEditor
          source={{ clipId: shownProject.clip.id }}
          context="clip"
          settings={layout.gaming}
          remember={false}
          onClose={() => setLayoutOpen(false)}
          onDone={(next, remember) => void pickLayout({ gaming: next }, remember)}
        />
      )}
      {layoutOpen && shownProject && layout?.kind === 'framing' && (
        <FramingPicker
          current={layout.crop}
          onClose={() => setLayoutOpen(false)}
          onPick={(crop) => {
            setLayoutOpen(false)
            void pickLayout({ crop })
          }}
          returnFocus={layoutButton}
        />
      )}
    </div>
  )
}

export default function Editor({
  approvals,
  onShowApprovals
}: {
  approvals: number
  onShowApprovals: () => void
}): JSX.Element {
  const store = useEditorStore()
  // Entered again (the sidebar, another page): an old failed open's reason
  // goes, so the page never stays on a failure the person left (F1).
  useEffect(() => {
    clearOpenError()
  }, [])
  // A project being opened goes straight to its strip and area (FL3): the
  // lists show only with nothing shown or being opened. An open that failed
  // says why in the area, with "Projects" as the way back (F1).
  return store.shownId || store.opening || store.openError ? (
    <ProjectView approvals={approvals} onShowApprovals={onShowApprovals} />
  ) : (
    <ProjectLists />
  )
}
