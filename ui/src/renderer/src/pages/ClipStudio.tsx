import { t } from '../lib/i18n'
import { useEffect, useMemo, useRef, useState } from 'react'
import NoClipsExplanation from '../components/NoClipsExplanation'
import ClipDirectionNote from '../components/ClipDirectionNote'
import PluginStepsNote from '../components/PluginStepsNote'
import SportsNote from '../components/SportsNote'
import ClipCard from '../components/ClipCard'
import ClipEditor from '../components/ClipEditor'
import BulkCampaignDrawer from '../components/BulkCampaignDrawer'
import EditorView from '../components/EditorModal'
import ProcessingBar from '../components/ProcessingBar'
import PublishAllDialog from '../components/PublishAllDialog'
import ScheduleView from '../components/ScheduleView'
import { api } from '../lib/api'
import type { Provider } from '../lib/uploadpost'
import { getExportFolder } from '../lib/exportFolder'
import { useEvents } from '../lib/useEvents'
import { useJobWatch } from '../lib/useJobWatch'
import type { StudioTarget } from '../App'
import type { Clip, StudioEvent, Video } from '../lib/types'
import { TEMPLATES, getAllTemplates } from '../lib/templates'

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
  const [editingClipId, setEditingClipId] = useState<number | null>(null)
  const [videoSearch, setVideoSearch] = useState('')
  // Publishing is only offered once Upload-Post is switched on AND a key
  // is stored — the same rule the editor tab follows.
  const [publishReady, setPublishReady] = useState(false)
  // Which provider a batch goes through. WoopSocial when it is set up.
  const [publishProvider, setPublishProvider] = useState<Provider>('woopsocial')
  const [publishing, setPublishing] = useState(false)
  const [clipType, setClipType] = useState<'all' | 'shorts' | 'longform'>('all')
  const [workflowFolder, setWorkflowFolder] = useState<'all' | 'raw' | 'edited' | 'post_ready' | 'live'>('all')
  const [sortBy, setSortBy] = useState<'viral' | 'monetized' | 'time' | 'recent' | 'duration'>('viral')
  const [selectedClipIds, setSelectedClipIds] = useState<Set<number>>(new Set())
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
      // A re-rendered clip (clip_replaced, below): the open editor and the
      // selected card move to its new id with the list that has it, in the
      // same update. Every refresh does it, as the job's own 'done' can
      // bring that list before the one clip_replaced asked for; moved by
      // that one alone, the editor looked for its clip by the old id in
      // the new list and closed until it came.
      const follow = (id: number | null): number | null => {
        const to = id === null ? undefined : moved.current.get(id)
        return to !== undefined && c.some((x) => x.id === to) ? to : id
      }
      setEditingClipId(follow)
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
    // Either provider makes batch publishing available.
    Promise.allSettled([api.woopSocialStatus(), api.uploadPostStatus()]).then(
      ([woop, up]) => {
        const wsReady =
          woop.status === 'fulfilled' && Boolean(woop.value.enabled && woop.value.has_key)
        const upReady =
          up.status === 'fulfilled' && Boolean(up.value.enabled && up.value.has_key)
        setPublishReady(wsReady || upReady)
        setPublishProvider(wsReady ? 'woopsocial' : 'uploadpost')
      }
    )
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

  useEffect(() => {
    if (activeVideo) refreshClips(activeVideo)
    if (pendingClip.current === null) setSelectedClip(null)
    setExportNotice(null)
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
    // A re-render puts the clip back under a new id (server/jobs.py
    // _rerender_clip). The open editor and the selected card follow it:
    // looked for by the old one, the editor lost its clip as soon as the
    // list was read again (#147). The move is noted at once: the event
    // comes ahead of the job's 'done', so whichever refresh brings the new
    // list first moves them with it (refreshClips). Moved here, before any
    // list has the new id, the editor would close until one did.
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
  const editingClip = useMemo(
    () => clips.find((c) => c.id === editingClipId) ?? null,
    [clips, editingClipId]
  )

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

  const folderCounts = useMemo(() => {
    let raw = 0
    let edited = 0
    let postReady = 0
    let live = 0
    for (const c of clips) {
      if (c.exported_at) postReady++
      if (c.status === 'published' || c.status === 'live' || !!c.scheduled_for) live++
      if (c.render_opts?.gaming || c.render_opts?.caption_style || c.render_opts?.edit) edited++
      else if (!c.exported_at) raw++
    }
    return { all: clips.length, raw, edited, postReady, live }
  }, [clips])

  const shownClips = useMemo(() => {
    const filtered = clips.filter((c) => {
      // 1. Format filter
      if (clipType === 'longform' && !c.render_opts?.profile) return false
      if (clipType === 'shorts' && c.render_opts?.profile) return false

      // 2. Workflow folder filter
      if (workflowFolder === 'raw') {
        return !c.exported_at && !c.render_opts?.gaming && !c.render_opts?.caption_style && !c.render_opts?.edit
      }
      if (workflowFolder === 'edited') {
        return !!(c.render_opts?.gaming || c.render_opts?.caption_style || c.render_opts?.edit)
      }
      if (workflowFolder === 'post_ready') {
        return !!c.exported_at
      }
      if (workflowFolder === 'live') {
        return c.status === 'published' || c.status === 'live' || !!c.scheduled_for
      }
      return true
    })

    return [...filtered].sort((a, b) => {
      if (sortBy === 'viral') {
        return (b.score ?? 0) - (a.score ?? 0)
      }
      if (sortBy === 'monetized') {
        const aMon = (a.end_s - a.start_s) >= 60 ? 1 : 0
        const bMon = (b.end_s - b.start_s) >= 60 ? 1 : 0
        if (bMon !== aMon) return bMon - aMon
        return (b.score ?? 0) - (a.score ?? 0)
      }
      if (sortBy === 'time') {
        return a.start_s - b.start_s
      }
      if (sortBy === 'recent') {
        return b.id - a.id
      }
      if (sortBy === 'duration') {
        return (b.end_s - b.start_s) - (a.end_s - a.start_s)
      }
      return 0
    })
  }, [clips, clipType, workflowFolder, sortBy])

  const toggleSelectClip = (id: number): void => {
    setSelectedClipIds((prev) => {
      const next = new Set(prev)
      if (next.has(id)) next.delete(id)
      else next.add(id)
      return next
    })
  }

  const selectAll = (): void => {
    setSelectedClipIds(new Set(shownClips.map((c) => c.id)))
  }

  const deselectAll = (): void => {
    setSelectedClipIds(new Set())
  }

  const selectTopViral = (count = 10): void => {
    const top = [...shownClips]
      .sort((a, b) => (b.score ?? 0) - (a.score ?? 0))
      .slice(0, count)
      .map((c) => c.id)
    setSelectedClipIds(new Set(top))
  }

  const toExport = useMemo(() => shownClips.filter((c) => !c.exported_at), [shownClips])

  // Every clip under the current format filter that isn't starred yet, into
  // the same folder single exports use. Exporting stars them.
  const exportAll = async (): Promise<void> => {
    const targets = selectedClipIds.size > 0
      ? shownClips.filter((c) => selectedClipIds.has(c.id) && !c.exported_at)
      : toExport

    if (targets.length === 0) {
      if (selectedClipIds.size > 0) alert('All selected clips are already exported / starred.')
      return
    }
    const folder = await getExportFolder()
    const skipped = (selectedClipIds.size > 0 ? selectedClipIds.size : shownClips.length) - targets.length
    setExportingAll(true)
    setExportNotice(null)
    try {
      const res = await api.exportBatch(
        targets.map((c) => c.id),
        folder
      )
      const n = res.exported.length
      const missing = targets.length - n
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

  const [bulkApplying, setBulkApplying] = useState(false)
  const [showCampaignDrawer, setShowCampaignDrawer] = useState(false)
  const [stagingReview, setStagingReview] = useState(false)
  const [templatesList, setTemplatesList] = useState(() => getAllTemplates())
  const [globalTemplateId, setGlobalTemplateId] = useState<string>('viral_split_70_30')

  useEffect(() => {
    const onUpdate = (): void => setTemplatesList(getAllTemplates())
    window.addEventListener('custom-gaming-layouts-changed', onUpdate)
    return () => window.removeEventListener('custom-gaming-layouts-changed', onUpdate)
  }, [])

  const applyGlobalTemplateBulk = async (): Promise<void> => {
    const tmpl = templatesList.find((t) => t.id === globalTemplateId) ?? templatesList[0]
    if (!tmpl || shownClips.length === 0) return

    const targets = selectedClipIds.size > 0
      ? shownClips.filter((c) => selectedClipIds.has(c.id))
      : shownClips

    const isSelective = selectedClipIds.size > 0
    const confirmed = window.confirm(
      `Apply template "${tmpl.name}" style to ${targets.length} ${isSelective ? 'selected' : 'all shown'} clip(s) and queue batch re-render?\n\nPer-clip webcam, game boxes, and hook banners are preserved.`
    )
    if (!confirmed) return
    setBulkApplying(true)
    setExportNotice(null)
    try {
      const ro = tmpl.renderOpts
      const patch: Record<string, unknown> = {}
      if (ro.gaming) {
        patch.gaming_style = {
          ...(ro.gaming.preset ? { preset: ro.gaming.preset } : {}),
          ...(ro.gaming.divider !== undefined ? { divider: ro.gaming.divider } : {}),
          ...(ro.gaming.order ? { order: ro.gaming.order } : {}),
          ...(ro.gaming.game_fit ? { game_fit: ro.gaming.game_fit } : {}),
          ...(ro.gaming.game_anchor ? { game_anchor: ro.gaming.game_anchor } : {}),
          ...(ro.gaming.safe ? { safe: ro.gaming.safe } : {}),
          ...(ro.gaming.caption_y !== undefined ? { caption_y: ro.gaming.caption_y } : {})
        }
      }
      if (ro.watermark) {
        patch.watermark = ro.watermark
      }
      if (ro.caption_style?.caption_y !== undefined) {
        patch.caption_y = ro.caption_style.caption_y
      }
      const res = await api.batchRenderClips(
        targets.map((c) => c.id),
        patch
      )
      setExportNotice(
        `Queued batch re-render for ${res.queued} clip(s) with "${tmpl.name}" (Job #${res.job_id}).`
      )
      if (activeVideo) await refreshClips(activeVideo)
    } catch (e) {
      setExportNotice(`Bulk template error: ${e instanceof Error ? e.message : String(e)}`)
    } finally {
      setBulkApplying(false)
    }
  }

  const stageSelectedForReview = async (): Promise<void> => {
    const targets = selectedClipIds.size > 0
      ? shownClips.filter((c) => selectedClipIds.has(c.id))
      : shownClips
    if (targets.length === 0) return
    setStagingReview(true)
    setExportNotice(null)
    try {
      const res = await api.stageReviewClips(targets.map((c) => c.id))
      setExportNotice(`Staged ${targets.length} clip(s) + _meta files into ${res.folder}`)
    } catch (e) {
      setExportNotice(`Stage failed: ${e instanceof Error ? e.message : String(e)}`)
    } finally {
      setStagingReview(false)
    }
  }

  if (editingClip) {
    return (
      <div className="p-6">
        <EditorView
          clip={editingClip}
          onClose={() => setEditingClipId(null)}
          onChanged={() => activeVideo && refreshClips(activeVideo)}
        />
      </div>
    )
  }

  return (
    <div className="p-6 space-y-5">
      <h2 className="text-2xl font-bold">Clip Editor</h2>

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

      {videos.length > 0 && (
        <div className="grid grid-cols-1 xl:grid-cols-5 gap-5 items-start">
          <div className="xl:col-span-3 space-y-3">
            {/* Workflow Status Folders */}
            <div className="flex items-center gap-1.5 p-1 bg-raised/40 rounded-lg border border-raised/60 text-xs overflow-x-auto">
              <span className="text-[11px] font-bold text-muted uppercase tracking-wider px-2">Folders:</span>
              {[
                ['all', `📁 All (${folderCounts.all})`],
                ['raw', `⚡ Raw (${folderCounts.raw})`],
                ['edited', `🎨 Edited (${folderCounts.edited})`],
                ['post_ready', `🚀 Post Ready (${folderCounts.postReady})`],
                ['live', `🌐 Live (${folderCounts.live})`]
              ].map(([fKey, fLabel]) => (
                <button
                  key={fKey}
                  type="button"
                  onClick={() => {
                    setWorkflowFolder(fKey as any)
                    setSelectedClipIds(new Set())
                  }}
                  className={`px-2.5 py-1 rounded-md transition-colors whitespace-nowrap text-xs ${
                    workflowFolder === fKey
                      ? 'bg-accent text-white font-semibold shadow-sm'
                      : 'text-muted hover:text-ink hover:bg-raised'
                  }`}
                >
                  {fLabel}
                </button>
              ))}
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <div className="flex gap-1" role="group" aria-label={t("Filter clips by format")}>
                {[
                  ['all', 'All'],
                  ['shorts', '📱 Shorts'],
                  ['longform', '▭ Longform']
                ].map(([value, label]) => (
                  <button
                    key={value}
                    onClick={() => setClipType(value as any)}
                    className={`px-2 py-1 rounded text-xs ${
                      clipType === value
                        ? 'bg-accent/20 text-accent font-medium border border-accent/30'
                        : 'bg-raised text-muted hover:text-ink'
                    }`}
                  >
                    {label}
                  </button>
                ))}
              </div>

              {/* Sort Selector */}
              <div className="flex items-center gap-1.5 bg-raised/50 px-2 py-1 rounded border border-raised/70 text-xs">
                <span className="text-muted font-medium">Sort:</span>
                <select
                  className="bg-base text-xs rounded px-1.5 py-0.5 border border-raised text-ink cursor-pointer"
                  value={sortBy}
                  onChange={(e) => setSortBy(e.target.value as any)}
                >
                  <option value="viral">🔥 Viral Score</option>
                  <option value="monetized">🟢 Monetized (&gt;60s)</option>
                  <option value="time">⏱️ Stream Order</option>
                  <option value="recent">🕒 Most Recent</option>
                  <option value="duration">⏳ Duration</option>
                </select>
              </div>

              {/* Multi-Select Helpers */}
              <div className="flex items-center gap-1 bg-raised/50 px-1.5 py-1 rounded border border-raised/70 text-xs">
                <button
                  type="button"
                  className="text-[11px] px-1.5 py-0.5 rounded hover:bg-raised text-ink"
                  onClick={selectAll}
                  title="Select all shown clips"
                >
                  Select All
                </button>
                <button
                  type="button"
                  className="text-[11px] px-1.5 py-0.5 rounded hover:bg-raised text-muted hover:text-ink"
                  onClick={deselectAll}
                  disabled={selectedClipIds.size === 0}
                  title="Clear selection"
                >
                  Deselect ({selectedClipIds.size})
                </button>
                <button
                  type="button"
                  className="text-[11px] px-1.5 py-0.5 rounded hover:bg-raised text-amber-400 font-medium"
                  onClick={() => selectTopViral(10)}
                  title="Select top 10 highest viral score clips"
                >
                  Top 10 Viral 🔥
                </button>
              </div>

              {/* Global Template Selector & Bulk Re-render */}
              <div className="flex items-center gap-1.5 bg-raised/50 px-2 py-1 rounded border border-raised/80 text-xs">
                <span className="text-muted font-medium">Template:</span>
                <select
                  className="bg-base text-xs rounded px-2 py-0.5 border border-raised text-ink cursor-pointer max-w-[130px] truncate"
                  value={globalTemplateId}
                  onChange={(e) => setGlobalTemplateId(e.target.value)}
                >
                  {templatesList.map((t) => (
                    <option key={t.id} value={t.id}>
                      {t.name}
                    </option>
                  ))}
                </select>
                <button
                  className="btn-accent !py-0.5 !px-2 text-xs font-semibold"
                  onClick={applyGlobalTemplateBulk}
                  disabled={bulkApplying || shownClips.length === 0}
                  title={
                    selectedClipIds.size > 0
                      ? `Batch apply template to ${selectedClipIds.size} selected clip(s)`
                      : `Batch apply template to all ${shownClips.length} shown clip(s)`
                  }
                >
                  {bulkApplying
                    ? 'Applying…'
                    : selectedClipIds.size > 0
                      ? `Apply to Selected (${selectedClipIds.size}) ⚡`
                      : `Apply to All (${shownClips.length}) ⚡`}
                </button>
              </div>

              <button
                type="button"
                className="btn-accent !py-1 !px-2.5 text-xs font-semibold"
                onClick={() => setShowCampaignDrawer(true)}
                disabled={shownClips.length === 0}
                title="Apply sponsor logo overlay and campaign music in bulk"
              >
                {selectedClipIds.size > 0
                  ? `🎨 Campaign Pack (${selectedClipIds.size})`
                  : `🎨 Campaign Pack (${shownClips.length})`}
              </button>

              <button
                type="button"
                className="btn-ghost !py-1 !px-2.5 text-xs"
                onClick={() => void stageSelectedForReview()}
                disabled={stagingReview || shownClips.length === 0}
                title="Copy .mp4 + _meta files into queue/02_pending_review for HITL approval"
              >
                {stagingReview
                  ? 'Staging…'
                  : selectedClipIds.size > 0
                    ? `📋 Stage (${selectedClipIds.size})`
                    : `📋 Stage (${shownClips.length})`}
              </button>

              <button
                className="btn-accent !py-1 !px-3 text-xs ml-auto font-medium"
                onClick={exportAll}
                disabled={exportingAll || (selectedClipIds.size > 0 ? false : toExport.length === 0)}
                title={
                  selectedClipIds.size > 0
                    ? `Export ${selectedClipIds.size} selected clip(s)`
                    : `Export all unexported clip(s)`
                }
              >
                {exportingAll
                  ? 'Exporting…'
                  : selectedClipIds.size > 0
                    ? `Export Selected (${selectedClipIds.size}) 🚀`
                    : `Export all (${toExport.length})`}
              </button>
              {/* Deliberately not styled as a twin of Export beside it.
                  Export writes files you can delete; this posts publicly and
                  cannot be undone, so it is quieter to look at and opens a
                  confirm rather than acting on the click. */}
              {publishReady && (
                <>
                <button
                  className="btn-ghost !py-1 !px-3 text-xs"
                  onClick={() => setPublishing(true)}
                  disabled={shownClips.length === 0}
                  title={`Publish the ${shownClips.length} clip${shownClips.length === 1 ? '' : 's'} shown here to your social accounts`}
                >
                  {`Publish all (${shownClips.length}) ↗`}
                </button>
                <button
                  className="btn-ghost !py-1 !px-3 text-xs"
                  onClick={() => setShowSchedule(true)}
                  title={t("When each scheduled post is due, and what actually posted")}
                >
                  Schedule
                </button>
                </>
              )}
            </div>
            {exportNotice && <p className="text-sm text-accent">{exportNotice}</p>}
            {activeMatch && <SportsNote report={activeMatch} />}
            {activeDirection && <ClipDirectionNote direction={activeDirection} />}
            {activeOutcome?.steps?.length ? <PluginStepsNote outcome={activeOutcome} /> : null}
            <div className="grid grid-cols-2 md:grid-cols-3 gap-4">
              {shownClips.map((clip) => (
                <ClipCard
                  key={clip.id}
                  clip={clip}
                  selected={clip.id === selectedClip}
                  checked={selectedClipIds.has(clip.id)}
                  onToggleSelect={() => toggleSelectClip(clip.id)}
                  onClick={() => setSelectedClip(clip.id)}
                  onDelete={() => deleteClip(clip.id)}
                  onToggleExported={() => toggleExported(clip)}
                  onPublish={() => setPublishOne(clip)}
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
          <div className="xl:col-span-2 self-start xl:sticky xl:top-6 xl:max-h-[calc(100vh-3rem)] xl:overflow-y-auto">
            {current ? (
              <ClipEditor
                clip={current}
                onChanged={() => activeVideo && refreshClips(activeVideo)}
                onOpenEditor={() => setEditingClipId(current.id)}
                onPublish={publishReady ? () => setPublishOne(current) : undefined}
              />
            ) : (
              <div className="card text-muted text-sm">Select a clip to preview and edit it.</div>
            )}
          </div>
        </div>
      )}

      {showSchedule && <ScheduleView onClose={() => setShowSchedule(false)} />}

      {publishOne && (
        <PublishAllDialog
          clips={[publishOne]}
          provider={publishProvider}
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
          onClose={() => {
            setPublishing(false)
            if (activeVideo) refreshClips(activeVideo)
          }}
        />
      )}

      {showCampaignDrawer && (
        <BulkCampaignDrawer
          selectedClips={
            selectedClipIds.size > 0
              ? shownClips.filter((c) => selectedClipIds.has(c.id))
              : shownClips
          }
          onClose={() => setShowCampaignDrawer(false)}
          onApplied={(msg) => {
            setExportNotice(msg)
            if (activeVideo) void refreshClips(activeVideo)
          }}
        />
      )}
    </div>
  )
}
