import { t } from '../lib/i18n'
import { useEffect, useMemo, useRef, useState } from 'react'
import { useAssistantPlace } from '../components/AssistantPanel'
import NoClipsExplanation from '../components/NoClipsExplanation'
import ClipDirectionNote from '../components/ClipDirectionNote'
import PluginStepsNote from '../components/PluginStepsNote'
import SportsNote from '../components/SportsNote'
import ClipCard from '../components/ClipCard'
import ClipEditor from '../components/ClipEditor'
import ProcessingBar from '../components/ProcessingBar'
import PublishAllDialog from '../components/PublishAllDialog'
import ScheduleView from '../components/ScheduleView'
import ExportProgress from '../components/ExportProgress'
import { api } from '../lib/api'
import type { Provider } from '../lib/uploadpost'
import { getExportFolder } from '../lib/exportFolder'
import { isActive } from '../lib/exportJobs'
import { useEvents } from '../lib/useEvents'
import { useExportJobs } from '../lib/useExportJobs'
import { useJobWatch } from '../lib/useJobWatch'
import { openInEditor } from '../lib/editor'
import { readPublishSetup, type PublishSetup } from '../lib/publishSetup'
import { useEditorFound } from '../lib/editorStatus'
import type { StudioTarget } from '../App'
import type { Clip, ExportJob, StudioEvent, Video } from '../lib/types'

/** Browse and edit the clips of processed videos. New videos are started from
 *  the Dashboard; clicking a clip there navigates here with it selected. */
export default function ClipStudio({
  target,
  onTargetConsumed
}: {
  target: StudioTarget | null
  onTargetConsumed: () => void
}): JSX.Element {
  const [videos, setVideos] = useState<Video[]>([])
  const [activeVideo, setActiveVideo] = useState<string | null>(null)
  const [clips, setClips] = useState<Clip[]>([])
  const [selectedClip, setSelectedClip] = useState<number | null>(null)
  // One clip published on its own. The same dialog as Publish all,
  // handed a list of one, so the platform picker and the daily budget
  // do not need a second implementation.
  const [publishOne, setPublishOne] = useState<Clip | null>(null)
  const [showSchedule, setShowSchedule] = useState(false)
  // Clips Kitty Editor: every Edit opens it (Quick edit is gone, KC). While
  // it is not found, Edit is off and says why.
  const editorFound = useEditorFound()
  const [videoSearch, setVideoSearch] = useState('')
  // Publishing (lib/publishSetup.ts), as the Editor page's Publish: Publish
  // and Publish all are always there, and the setup is read again when one
  // is clicked. With nothing set up, the window says how to connect an
  // account (and holds YouTube's direct upload for one clip when it is on).
  const [publishSetup, setPublishSetup] = useState<PublishSetup>({
    ready: false,
    provider: 'woopsocial',
    youtube: false,
    schedule: false
  })
  const publishReady = publishSetup.ready
  // Which provider a batch goes through. WoopSocial when it is set up.
  const publishProvider: Provider = publishSetup.provider
  const openPublish = async (open: () => void): Promise<void> => {
    try {
      setPublishSetup(await readPublishSetup())
    } catch {
      /* not read: the window says how to set one up */
    }
    open()
  }
  const [publishing, setPublishing] = useState(false)
  const [clipType, setClipType] = useState<'all' | 'shorts' | 'longform'>('all')
  const [exportingAll, setExportingAll] = useState(false)
  const [exportNotice, setExportNotice] = useState<string | null>(null)
  const pendingClip = useRef<number | null>(null)
  // A re-rendered clip's old id and its new one (clip_replaced, below).
  const moved = useRef(new Map<number, number>())
  const lastEventAt = useRef(Date.now())
  // Only while something is in flight, so an idle page never polls.
  const busy = videos.some((v) => v.status !== 'done' && v.status !== 'failed')

  const refreshVideos = async (): Promise<void> => {
    try {
      const v = await api.videos()
      setVideos(v)
      if (!activeVideo && !target && v.length > 0) setActiveVideo(v[0].video_id)
    } catch {
      /* backend starting up */
    }
  }

  const deleteClip = async (clipId: number): Promise<void> => {
    try {
      await api.deleteClip(clipId)
      if (selectedClip === clipId) setSelectedClip(null)
      setClips((cur) => cur.filter((c) => c.id !== clipId)) // drop it immediately
    } catch (e) {
      window.alert(`Could not delete: ${e instanceof Error ? e.message : String(e)}`)
    }
  }

  // The star on a card: mark or unmark a clip as exported by hand.
  const toggleExported = async (clip: Clip): Promise<void> => {
    try {
      const updated = await api.patchClip(clip.id, { exported: !clip.exported_at })
      setClips((cur) => cur.map((c) => (c.id === updated.id ? updated : c)))
    } catch (e) {
      window.alert(`Could not update: ${e instanceof Error ? e.message : String(e)}`)
    }
  }

  const refreshClips = async (videoId: string): Promise<void> => {
    try {
      const c = await api.clips(videoId)
      setClips(c)
      // A re-rendered clip (clip_replaced, below): the selected card moves
      // to its new id with the list that has it, in the same update. Every
      // refresh does it, as the job's own 'done' can bring that list before
      // the one clip_replaced asked for.
      const follow = (id: number | null): number | null => {
        const to = id === null ? undefined : moved.current.get(id)
        return to !== undefined && c.some((x) => x.id === to) ? to : id
      }
      setSelectedClip(follow)
      if (pendingClip.current !== null) {
        if (c.some((x) => x.id === pendingClip.current)) setSelectedClip(pendingClip.current)
        pendingClip.current = null
      }
    } catch {
      setClips([])
    }
  }

  useEffect(() => {
    // Which provider the windows send through (lib/publishSetup.ts): read
    // when the page is shown, again when the app window regains focus or
    // becomes visible (an account connected in Settings, or in the browser
    // for WoopSocial, then shows Schedule at once), and on each click.
    let gone = false
    const read = (): void => {
      readPublishSetup()
        .then((setup) => {
          if (!gone) setPublishSetup(setup)
        })
        .catch(() => {
          /* not read: kept as it was */
        })
    }
    const onVisible = (): void => {
      if (document.visibilityState === 'visible') read()
    }
    read()
    window.addEventListener('focus', read)
    document.addEventListener('visibilitychange', onVisible)
    return () => {
      gone = true
      window.removeEventListener('focus', read)
      document.removeEventListener('visibilitychange', onVisible)
    }
  }, [])

  useEffect(() => {
    refreshVideos()
  }, [])

  // Navigated here from a Dashboard clip link: jump to that video + clip.
  useEffect(() => {
    if (!target) return
    pendingClip.current = target.clipId ?? null
    setActiveVideo(target.videoId)
    onTargetConsumed()
  }, [target])

  // Exports made in the background (Settings → Export set to anything but
  // Original). The engine stars a clip as its file is made, so the list is
  // read again as each one is done.
  const exports = useExportJobs((job) => {
    if (job.status === 'done' && activeVideo) void refreshClips(activeVideo)
  })
  const batchJobs = (exports.batch?.keys ?? [])
    .map((key) => exports.jobs.get(key))
    .filter((job): job is ExportJob => job !== undefined)
  const batchRunning = batchJobs.some(isActive)

  useEffect(() => {
    if (activeVideo) refreshClips(activeVideo)
    if (pendingClip.current === null) setSelectedClip(null)
    setExportNotice(null)
    exports.clearFinishedBatch()
  }, [activeVideo])

  useEvents((e: StudioEvent) => {
    lastEventAt.current = Date.now()
    if (e.type === 'progress' && (e.stage === 'render' || e.stage === 'done') && e.video_id) {
      refreshVideos()
      if (activeVideo === e.video_id || !activeVideo) {
        if (!activeVideo) setActiveVideo(e.video_id)
        refreshClips(e.video_id)
      }
    }
    if (e.type === 'job' && e.status === 'done' && activeVideo) refreshClips(activeVideo)
    // Clips Kitty Editor's export taken in as a clip's video: its card and
    // player show the new file.
    if ((e.type as string) === 'clip_file_replaced' && activeVideo) refreshClips(activeVideo)
    // A re-render puts the clip back under a new id (server/jobs.py
    // _rerender_clip). The selected card follows it (#147). The move is
    // noted at once: the event comes ahead of the job's 'done', so
    // whichever refresh brings the new list first moves it (refreshClips).
    if (e.type === 'clip_replaced') {
      if (e.old === undefined || e.new === undefined) return
      moved.current.set(e.old, e.new)
      if (activeVideo) void refreshClips(activeVideo)
    }
  })

  // Same reason as the Dashboard: the terminal event can be dropped for a
  // client that falls behind, and this page would then keep showing the clip
  // list from before the render.
  useJobWatch({
    active: busy,
    lastEventAt,
    onSettled: () => {
      refreshVideos()
      if (activeVideo) refreshClips(activeVideo)
    }
  })

  const current = useMemo(() => clips.find((c) => c.id === selectedClip) ?? null, [clips, selectedClip])
  // The direction given with this video's job, and what came of it.
  const activeDirection = videos.find((v) => v.video_id === activeVideo)?.outcome?.intent ?? null
  // A Sports job: what the match gave.
  const activeMatch = videos.find((v) => v.video_id === activeVideo)?.outcome?.sport ?? null
  // Rate & understand: what the Marketplace plugins chosen for it did.
  const activeOutcome = videos.find((v) => v.video_id === activeVideo)?.outcome ?? null

  const shownVideos = useMemo(() => {
    const q = videoSearch.trim().toLowerCase()
    if (!q) return videos
    return videos.filter(
      (v) =>
        (v.title || '').toLowerCase().includes(q) ||
        (v.channel_name || '').toLowerCase().includes(q) ||
        (v.creator_name || '').toLowerCase().includes(q)
    )
  }, [videos, videoSearch])

  // The videos by creator, so a long library reads as a short list of names.
  // A creator is the Creators page's profile, which joins one person's
  // channels across platforms; a video with no profile yet goes by its
  // channel's name. Creators in the order of their newest video, videos with
  // neither at the end.
  const creatorGroups = useMemo(() => {
    const byCreator = new Map<string, { key: string; label: string; list: typeof shownVideos }>()
    for (const v of shownVideos) {
      const channel = (v.channel_name || '').trim()
      const key = v.creator_id != null ? `creator:${v.creator_id}` : channel ? `channel:${channel}` : ''
      const label = (v.creator_name || '').trim() || channel || 'Other videos'
      const group = byCreator.get(key) ?? { key, label, list: [] }
      group.list.push(v)
      byCreator.set(key, group)
    }
    return [...byCreator.values()].sort((a, b) => Number(a.key === '') - Number(b.key === ''))
  }, [shownVideos])
  // The creator whose list of videos is open, if any; a click elsewhere closes it.
  const [openCreator, setOpenCreator] = useState<string | null>(null)
  const creatorsRow = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (openCreator === null) return
    const away = (e: MouseEvent): void => {
      if (creatorsRow.current && !creatorsRow.current.contains(e.target as Node)) setOpenCreator(null)
    }
    document.addEventListener('mousedown', away)
    return () => document.removeEventListener('mousedown', away)
  }, [openCreator])

  const shownClips = useMemo(
    () =>
      clips.filter((c) =>
        clipType === 'all'
          ? true
          : clipType === 'longform'
            ? !!c.render_opts?.profile
            : !c.render_opts?.profile
      ),
    [clips, clipType]
  )
  const toExport = useMemo(() => shownClips.filter((c) => !c.exported_at), [shownClips])

  // Every clip under the current format filter that isn't starred yet, into
  // the same folder single exports use. Exporting stars them.
  const exportAll = async (): Promise<void> => {
    if (toExport.length === 0) return
    const folder = await getExportFolder()
    const skipped = shownClips.length - toExport.length
    setExportingAll(true)
    setExportNotice(null)
    try {
      const res = await api.exportBatch(
        toExport.map((c) => c.id),
        folder
      )
      if (res.jobs?.length) {
        // Settings → Export chose a size or quality of its own: each clip is
        // made in the background, and the bar below follows them.
        exports.start(res.jobs, { folder, starred: skipped, missing: res.skipped?.length ?? 0 })
        return
      }
      const n = res.exported.length
      const missing = toExport.length - n
      setExportNotice(
        `Exported ${n} clip${n === 1 ? '' : 's'} to ${folder}.` +
          (skipped > 0 ? ` Skipped ${skipped} already starred as exported.` : '') +
          (missing > 0 ? ` ${missing} had no video file to copy.` : '')
      )
      if (activeVideo) await refreshClips(activeVideo)
    } catch (e) {
      setExportNotice(`Export failed: ${e instanceof Error ? e.message : String(e)}`)
    } finally {
      setExportingAll(false)
    }
  }

  // AI Chat (the panel at the right edge) is told which clip is
  // selected, so "add a lower third to this clip" needs no id, and the clips
  // are read again when it has done something. With none selected it says
  // so, or the model answers about the first card.
  const openClip = current
  const activeTitle = videos.find((v) => v.video_id === activeVideo)?.title
  const boxWhere = openClip
    ? `the Clips page, with clip ${openClip.id} ("${(openClip.title || openClip.hook || '').slice(0, 80)}") of video ${openClip.video_id} selected`
    : activeVideo
      ? `the Clips page, looking at the clips of video ${activeVideo}${activeTitle ? ` ("${activeTitle.slice(0, 80)}")` : ''}, no clip is selected`
      : 'the Clips page, no clip is selected'
  useAssistantPlace(boxWhere, () => {
    void refreshVideos()
    if (activeVideo) void refreshClips(activeVideo)
  })

  return (
    <div className="p-6 space-y-5">
      <h2 className="text-2xl font-bold">{t('Clips')}</h2>

      <ProcessingBar />

      {videos.length === 0 ? (
        <div className="card text-muted text-sm">
          No videos yet — head to the <span className="text-accent">Dashboard</span> and paste a
          link to make clips.
        </div>
      ) : (
        <input
          type="search"
          className="input !w-72"
          placeholder={t("Search your videos or channels…")}
          aria-label={t("Search processed videos by title or channel")}
          value={videoSearch}
          onChange={(e) => setVideoSearch(e.target.value)}
        />
      )}

      {shownVideos.length > 0 && (
        <div ref={creatorsRow} className="flex gap-2 flex-wrap">
          {creatorGroups.map(({ key, label, list }) => {
            const open = openCreator === key
            const current = list.some((v) => v.video_id === activeVideo)
            return (
              <div key={key || '(none)'} className="relative">
                <button
                  type="button"
                  aria-haspopup="listbox"
                  aria-expanded={open}
                  onClick={() => setOpenCreator(open ? null : key)}
                  className={`px-3 py-1.5 rounded-lg text-sm max-w-64 truncate ${
                    current ? 'bg-accent/15 text-accent' : 'bg-raised text-muted hover:text-ink'
                  }`}
                >
                  {label} ({list.length}) {open ? '▾' : '▸'}
                </button>
                {open && (
                  <ul
                    role="listbox"
                    aria-label={label}
                    className="absolute z-40 mt-1 left-0 min-w-64 max-w-96 max-h-80 overflow-y-auto rounded-lg bg-surface border border-raised shadow-xl p-1"
                  >
                    {list.map((v) => (
                      <li key={v.video_id}>
                        <button
                          type="button"
                          role="option"
                          aria-selected={activeVideo === v.video_id}
                          title={v.title || v.video_id}
                          onClick={() => {
                            setActiveVideo(v.video_id)
                            setOpenCreator(null)
                          }}
                          className={`w-full text-left px-3 py-2 rounded-md text-sm truncate hover:bg-raised ${
                            activeVideo === v.video_id ? 'text-accent' : 'text-ink'
                          }`}
                        >
                          {v.title || v.video_id}
                        </button>
                      </li>
                    ))}
                  </ul>
                )}
              </div>
            )
          })}
        </div>
      )}

      {/* Columns by the page's own width (a container query), not the
          window's: AI Chat's panel takes its share of the window.
          The container wraps only the grid, so the page's dialogs (fixed to
          the window) are not inside it. */}
      {videos.length > 0 && (
        <div className="@container">
        <div className="grid grid-cols-1 @5xl:grid-cols-5 gap-5 items-start">
          <div className="@5xl:col-span-3 space-y-3">
            <div className="flex flex-wrap items-center gap-2">
              <div className="flex gap-1.5" role="group" aria-label={t("Filter clips by format")}>
                {(
                  [
                    ['all', 'All'],
                    ['shorts', '📱 Shorts'],
                    ['longform', '▭ Longform']
                  ] as const
                ).map(([value, label]) => (
                  <button
                    key={value}
                    onClick={() => setClipType(value)}
                    className={`px-2.5 py-1 rounded-md text-xs ${
                      clipType === value
                        ? 'bg-accent/20 text-accent font-medium'
                        : 'bg-raised text-muted hover:text-ink'
                    }`}
                  >
                    {label}
                  </button>
                ))}
              </div>
              <button
                className="btn-accent !py-1 !px-3 text-xs ml-auto"
                onClick={exportAll}
                disabled={exportingAll || batchRunning || toExport.length === 0}
                title={
                  toExport.length === 0
                    ? 'Every clip here is already starred as exported'
                    : `Export the ${toExport.length} clip${toExport.length === 1 ? '' : 's'} here that are not starred yet`
                }
              >
                {exportingAll || batchRunning ? 'Exporting…' : `Export all (${toExport.length})`}
              </button>
              {/* Deliberately not styled as a twin of Export beside it.
                  Export writes files you can delete; this posts publicly and
                  cannot be undone, so it is quieter to look at and opens a
                  confirm rather than acting on the click. */}
              <button
                className="btn-ghost !py-1 !px-3 text-xs"
                onClick={() => void openPublish(() => setPublishing(true))}
                disabled={shownClips.length === 0}
                title={`Publish the ${shownClips.length} clip${shownClips.length === 1 ? '' : 's'} shown here to your social accounts`}
              >
                {`Publish all (${shownClips.length}) ↗`}
              </button>
              {publishSetup.schedule && (
                <button
                  className="btn-ghost !py-1 !px-3 text-xs"
                  onClick={() => setShowSchedule(true)}
                  title={t("When each scheduled post is due, and what actually posted")}
                >
                  Schedule
                </button>
              )}
            </div>
            {exportNotice && <p className="text-sm text-accent">{exportNotice}</p>}
            {exports.batch && batchJobs.length > 0 && (
              <ExportProgress jobs={batchJobs} onCancel={exports.cancel} batch={exports.batch} />
            )}
            {activeMatch && <SportsNote report={activeMatch} />}
            {activeDirection && <ClipDirectionNote direction={activeDirection} />}
            {activeOutcome?.steps?.length ? <PluginStepsNote outcome={activeOutcome} /> : null}
            <div className="grid grid-cols-2 @xl:grid-cols-3 gap-4">
              {shownClips.map((clip) => (
                <ClipCard
                  key={clip.id}
                  clip={clip}
                  selected={clip.id === selectedClip}
                  onClick={() => setSelectedClip(clip.id)}
                  onDelete={() => deleteClip(clip.id)}
                  onToggleExported={() => toggleExported(clip)}
                  onPublish={() => void openPublish(() => setPublishOne(clip))}
                  onEdit={() => void openInEditor({ kind: 'clip', clip_id: clip.id })}
                  editReady={editorFound}
                />
              ))}
              {clips.length === 0 && (
                <div className="col-span-full">
                  <NoClipsExplanation
                    outcome={videos.find((v) => v.video_id === activeVideo)?.outcome}
                  />
                </div>
              )}
            </div>
          </div>
          {/* sticky + self-start so the preview/player stays pinned while the
              clip grid scrolls; its containing block is the tall grid, giving
              it room to travel (an inner sticky can't — the cell is only as
              tall as its content). */}
          <div className="@5xl:col-span-2 self-start @5xl:sticky @5xl:top-6 @5xl:max-h-[calc(100vh-5.25rem)] @5xl:overflow-y-auto">
            {current ? (
              <ClipEditor
                clip={current}
                onChanged={() => activeVideo && refreshClips(activeVideo)}
                onEdit={() => void openInEditor({ kind: 'clip', clip_id: current.id })}
                editReady={editorFound}
                onPublish={() => void openPublish(() => setPublishOne(current))}
                exports={exports}
              />
            ) : (
              <div className="card text-muted text-sm">Select a clip to preview and edit it.</div>
            )}
          </div>
        </div>
        </div>
      )}

      {showSchedule && <ScheduleView onClose={() => setShowSchedule(false)} />}

      {publishOne && (
        <PublishAllDialog
          clips={[publishOne]}
          provider={publishProvider}
          providerReady={publishReady}
          youtube={publishSetup.youtube}
          onClose={() => {
            setPublishOne(null)
            if (activeVideo) refreshClips(activeVideo)
          }}
        />
      )}

      {publishing && (
        <PublishAllDialog
          clips={shownClips}
          provider={publishProvider}
          providerReady={publishReady}
          onClose={() => {
            setPublishing(false)
            if (activeVideo) refreshClips(activeVideo)
          }}
        />
      )}
    </div>
  )
}
