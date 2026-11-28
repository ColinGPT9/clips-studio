import { useEffect, useMemo, useState } from 'react'
import { api } from '../lib/api'
import { getExportFolder, pickExportFolder, setExportFolder } from '../lib/exportFolder'
import { t } from '../lib/i18n'
import { getAllTemplates, type TemplatePreset } from '../lib/templates'
import type { Clip, WantedFeedPackage } from '../lib/types'
import ScoreBadge from './ScoreBadge'
import {
  AlertTriangle,
  Check,
  ChevronDown,
  ChevronRight,
  Clock,
  Copy,
  Download,
  ExternalLink,
  Folder,
  Palette,
  ShieldCheck,
  Sliders,
  Sparkle
} from './icons'

type PlatformTab = 'youtube_shorts' | 'meta_reels' | 'tiktok' | 'threads' | 'x'

const PLATFORM_TABS: { id: PlatformTab; label: string }[] = [
  { id: 'youtube_shorts', label: 'YT Shorts' },
  { id: 'meta_reels', label: 'Reels' },
  { id: 'tiktok', label: 'TikTok' },
  { id: 'threads', label: 'Threads' },
  { id: 'x', label: 'X' }
]

const PRESET_LABEL: Record<string, string> = {
  split: 'Split',
  split_fit: 'Split Fit',
  basecam: 'Basecam',
  half: 'Half',
  fullscreen: 'Fullscreen',
  blurred: 'Blurred',
  small_cam: 'Small Cam',
  circle_cam: 'Circle Cam',
  custom: 'Custom'
}

export function buildStyleOnlyPatch(tmpl: TemplatePreset): Record<string, unknown> {
  const patch: Record<string, unknown> = {}
  const g = tmpl.renderOpts.gaming
  if (g) {
    const styleOnly: Record<string, unknown> = {}
    for (const key of ['preset', 'divider', 'order', 'game_fit', 'game_anchor', 'safe', 'caption_y'] as const) {
      if (g[key] !== undefined) styleOnly[key] = g[key]
    }
    if (Object.keys(styleOnly).length > 0) patch.gaming_style = styleOnly
    if (g.caption_y !== undefined) patch.caption_y = g.caption_y
  }
  if (tmpl.renderOpts.caption_style?.caption_y !== undefined && patch.caption_y === undefined) {
    patch.caption_y = tmpl.renderOpts.caption_style.caption_y
  }
  if (tmpl.renderOpts.watermark !== undefined) {
    patch.watermark = tmpl.renderOpts.watermark
  }
  return patch
}

function platformCopyText(pkg: WantedFeedPackage, tab: PlatformTab): string {
  switch (tab) {
    case 'youtube_shorts': {
      const yt = pkg.platforms.youtube_shorts
      return `${yt.title}\n\n${yt.description}`
    }
    case 'meta_reels':
      return pkg.platforms.meta_reels.caption
    case 'tiktok':
      return pkg.platforms.tiktok.caption
    case 'threads': {
      const th = pkg.platforms.threads
      return `${th.part_1}\n\n${th.part_2}`
    }
    case 'x':
      return pkg.platforms.x.caption
  }
}

export default function ClipEditor({
  clip,
  onChanged,
  onOpenEditor,
  onPublish
}: {
  clip: Clip
  onChanged: () => void
  onOpenEditor: () => void
  onPublish?: () => void
}): JSX.Element {
  const [title, setTitle] = useState(clip.title)
  const [description, setDescription] = useState(clip.description)
  const [hashtags, setHashtags] = useState(clip.hashtags.join(' '))
  const [folder, setFolder] = useState('')
  const [busy, setBusy] = useState<null | 'save' | 'export' | 'stage' | 'style'>(null)
  const [notice, setNotice] = useState<{ kind: 'ok' | 'err'; text: string } | null>(null)

  const [pkg, setPkg] = useState<WantedFeedPackage | null>(null)
  const [pkgLoading, setPkgLoading] = useState(false)
  const [pkgError, setPkgError] = useState('')
  const [activeTab, setActiveTab] = useState<PlatformTab>('youtube_shorts')
  const [copiedKey, setCopiedKey] = useState<string | null>(null)
  const [metaOpen, setMetaOpen] = useState(false)

  const templates = useMemo(() => getAllTemplates().filter((tpl) => tpl.format === 'shorts'), [])
  const currentPreset = clip.render_opts?.gaming?.used_preset ?? clip.render_opts?.gaming?.preset ?? ''
  const [selectedTemplateId, setSelectedTemplateId] = useState(templates[0]?.id ?? 'viral_split_70_30')

  useEffect(() => {
    getExportFolder().then(setFolder)
  }, [])

  useEffect(() => {
    setTitle(clip.title)
    setDescription(clip.description)
    setHashtags(clip.hashtags.join(' '))
    setNotice(null)
    setCopiedKey(null)
    const match = templates.find((tpl) => tpl.renderOpts.gaming?.preset === currentPreset)
    if (match) setSelectedTemplateId(match.id)
  }, [clip.id, clip.title, clip.description, clip.hashtags, currentPreset, templates])

  useEffect(() => {
    let cancelled = false
    setPkgLoading(true)
    setPkgError('')
    api
      .clipPackage(clip.id)
      .then((data) => {
        if (!cancelled) {
          setPkg(data)
          setPkgLoading(false)
        }
      })
      .catch((err) => {
        if (!cancelled) {
          setPkg(null)
          setPkgError(err instanceof Error ? err.message : 'Failed to load package')
          setPkgLoading(false)
        }
      })
    return () => {
      cancelled = true
    }
  }, [clip.id])

  const duration = Math.round(clip.end_s - clip.start_s)
  const isLongform = Boolean(clip.render_opts?.profile)
  const formatLabel = clip.render_opts?.profile
    ? '16:9 Longform'
    : PRESET_LABEL[currentPreset] ?? '9:16 Short'
  const safety = pkg?.safety ?? clip.scores?.safety
  const musicRisk = Boolean(safety?.music_copyright_risk) && !safety?.music_stripped
  const goreWarn = Boolean(safety?.gore_safety_warning)
  const vocalPct =
    safety?.vocal_band_ratio !== undefined ? `${Math.round(safety.vocal_band_ratio * 100)}% vocal` : null

  const copyText = async (key: string, value: string): Promise<void> => {
    try {
      await navigator.clipboard.writeText(value)
      setCopiedKey(key)
      setTimeout(() => {
        setCopiedKey((curr) => (curr === key ? null : curr))
      }, 1400)
    } catch {
      setNotice({ kind: 'err', text: 'Clipboard unavailable' })
    }
  }

  const saveMetadata = async (): Promise<void> => {
    setBusy('save')
    setNotice(null)
    try {
      await api.patchClip(clip.id, {
        title,
        description,
        hashtags: hashtags
          .split(/\s+/)
          .map((x) => x.replace(/^#/, '').trim())
          .filter(Boolean)
      })
      setNotice({ kind: 'ok', text: t('Metadata saved') })
      onChanged()
    } catch (e) {
      setNotice({ kind: 'err', text: e instanceof Error ? e.message : t('Failed to save metadata') })
    } finally {
      setBusy(null)
    }
  }

  const applyStyleTemplate = async (): Promise<void> => {
    const tmpl = templates.find((tpl) => tpl.id === selectedTemplateId)
    if (!tmpl) return
    setBusy('style')
    setNotice(null)
    try {
      const res = await api.batchRenderClips([clip.id], buildStyleOnlyPatch(tmpl))
      const warnText = res.warnings.length > 0 ? ` (${res.warnings[0]})` : ''
      setNotice({ kind: 'ok', text: `Queued "${tmpl.name}" re-render (kept cam, game & hook)${warnText}` })
      onChanged()
    } catch (e) {
      setNotice({ kind: 'err', text: e instanceof Error ? e.message : 'Failed to queue style render' })
    } finally {
      setBusy(null)
    }
  }

  const stageOne = async (): Promise<void> => {
    setBusy('stage')
    setNotice(null)
    try {
      const res = await api.stageReviewClips([clip.id])
      setNotice({ kind: 'ok', text: `Staged ${res.staged.length} file(s) to queue/02_pending_review/` })
      onChanged()
    } catch (e) {
      setNotice({ kind: 'err', text: e instanceof Error ? e.message : 'Failed to stage for review' })
    } finally {
      setBusy(null)
    }
  }

  const exportOne = async (): Promise<void> => {
    setBusy('export')
    setNotice(null)
    try {
      const res = await api.exportClip(clip.id, folder)
      setNotice({ kind: 'ok', text: `Exported to ${res.exported[0] ?? folder}` })
      onChanged()
    } catch (e) {
      setNotice({ kind: 'err', text: e instanceof Error ? e.message : 'Export failed' })
    } finally {
      setBusy(null)
    }
  }

  const changeFolder = async (): Promise<void> => {
    const picked = await pickExportFolder()
    if (picked) {
      setExportFolder(picked)
      setFolder(picked)
    }
  }

  const platformBody = pkg ? platformCopyText(pkg, activeTab) : ''

  return (
    <aside className="bg-surface border border-white/[0.08] rounded-xl overflow-hidden flex flex-col">
      {/* Top header & Primary Studio CTA */}
      <div className="px-4 py-3 border-b border-white/[0.07] flex items-center justify-between gap-2 bg-base/40">
        <div className="flex items-center gap-2 min-w-0">
          <ScoreBadge score={clip.score} />
          <span className="text-xs font-medium text-ink tabular-nums">{duration}s</span>
          <span className="px-1.5 py-0.5 rounded bg-raised border border-white/[0.07] text-[11px] text-muted truncate">
            {formatLabel}
          </span>
        </div>
        <button
          type="button"
          className="btn-primary !px-3 !py-1.5 text-xs shrink-0 inline-flex items-center gap-1.5"
          onClick={onOpenEditor}
        >
          <Sliders size={13} />
          {t('Open Studio Editor')}
        </button>
      </div>

      <div className="p-4 space-y-4 overflow-y-auto max-h-[calc(100vh-12rem)]">
        {/* Compact Video Preview */}
        <div className="rounded-lg bg-base border border-white/[0.07] overflow-hidden">
          <video
            key={clip.id}
            src={api.mediaUrl(clip.id)}
            controls
            playsInline
            preload="metadata"
            className={`w-full max-h-[280px] mx-auto ${isLongform ? 'aspect-video object-contain' : 'object-contain'}`}
          />
        </div>

        {/* Safety Preflight Strip */}
        <div className="rounded-lg bg-base/60 border border-white/[0.07] p-2.5 space-y-1.5">
          <div className="flex items-center justify-between">
            <span className="text-[11px] font-medium text-muted uppercase tracking-wider">Safety Preflight</span>
            {pkg?.schedule_bst && (
              <span
                className="inline-flex items-center gap-1 text-[11px] text-muted tabular-nums"
                title={pkg.schedule_bst.rotation_deferred ? 'Deferred slot to avoid back-to-back conflict' : 'Target BST publish slot'}
              >
                <Clock size={11} />
                {pkg.schedule_bst.scheduled_bst} BST
                {pkg.schedule_bst.rotation_deferred ? ' (deferred)' : ''}
              </span>
            )}
          </div>
          <div className="flex flex-wrap gap-1.5 text-[11px]">
            {musicRisk ? (
              <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-warn/15 text-warn border border-warn/25 font-medium">
                <AlertTriangle size={11} /> Music Risk{vocalPct ? ` · ${vocalPct}` : ''}
              </span>
            ) : (
              <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-success/10 text-success border border-success/20 font-medium">
                <ShieldCheck size={11} /> {safety?.music_stripped ? 'Music Stripped' : 'Audio Clear'}
                {vocalPct ? ` · ${vocalPct}` : ''}
              </span>
            )}

            {goreWarn ? (
              <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-error/15 text-error border border-error/25 font-medium">
                <AlertTriangle size={11} /> Gore Warning
                {safety?.warning_range ? ` · ${safety.warning_range}` : ''}
              </span>
            ) : (
              <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-success/10 text-success border border-success/20 font-medium">
                <Check size={11} /> Visual Safe
              </span>
            )}

            {duration >= 60 ? (
              <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-success/10 text-success border border-success/20 font-medium tabular-nums">
                <Check size={11} /> 60s+ Monetizable
              </span>
            ) : (
              <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-raised text-muted border border-white/[0.06] tabular-nums">
                {duration}s Short (&lt;60s)
              </span>
            )}
          </div>
        </div>

        {/* WantedFeed Packaging Preview (Read-Only) */}
        <div className="rounded-lg bg-base/60 border border-white/[0.07] p-3 space-y-3">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-1.5">
              <Sparkle size={13} className="text-accent" />
              <span className="text-xs font-semibold text-ink">WantedFeed Package</span>
            </div>
            {pkg?.source && (
              <span className="text-[10px] px-1.5 py-0.5 rounded bg-raised border border-white/[0.06] text-muted">
                {pkg.source === 'disk' ? 'Saved _meta.json' : 'Live Preview'}
              </span>
            )}
          </div>

          {pkgLoading && <p className="text-xs text-muted">Generating packaging preview...</p>}
          {pkgError && <p className="text-xs text-error">{pkgError}</p>}

          {pkg && (
            <>
              {/* Mandatory Creator Credit */}
              <div className="flex items-center justify-between gap-2 rounded-md bg-surface/80 border border-white/[0.06] px-2.5 py-1.5">
                <span className="text-[11px] text-muted truncate" title={pkg.streamer.credit_line}>
                  {pkg.streamer.credit_line}
                </span>
                <button
                  type="button"
                  onClick={() => copyText('credit', pkg.streamer.credit_line)}
                  className="text-[11px] text-accent hover:underline inline-flex items-center gap-1 shrink-0"
                >
                  {copiedKey === 'credit' ? <Check size={11} /> : <Copy size={11} />}
                  {copiedKey === 'credit' ? 'Copied' : 'Copy'}
                </button>
              </div>

              {/* 3-Pattern Viral Titles */}
              <div className="space-y-1">
                <p className="text-[11px] font-medium text-muted">Title Formulas</p>
                {(
                  [
                    ['reaction', 'Reaction', pkg.titles.pattern_1_reaction],
                    ['mechanic', 'Mechanic', pkg.titles.pattern_2_mechanic],
                    ['contrast', 'Contrast', pkg.titles.pattern_3_contrast]
                  ] as const
                ).map(([key, label, value]) => (
                  <div
                    key={key}
                    className="flex items-center justify-between gap-2 rounded-md bg-surface/70 border border-white/[0.05] px-2 py-1.5 text-xs"
                  >
                    <div className="min-w-0">
                      <span className="text-[10px] uppercase tracking-wide text-muted mr-1.5">{label}</span>
                      <span className="text-ink break-words">{value}</span>
                    </div>
                    <div className="flex items-center gap-1.5 shrink-0">
                      <button
                        type="button"
                        onClick={() => setTitle(value)}
                        className="text-[10px] text-muted hover:text-ink px-1.5 py-0.5 rounded bg-raised"
                        title="Use in title field"
                      >
                        Use
                      </button>
                      <button
                        type="button"
                        onClick={() => copyText(`title_${key}`, value)}
                        className="text-muted hover:text-accent p-0.5"
                        aria-label={`Copy ${label} title`}
                      >
                        {copiedKey === `title_${key}` ? <Check size={12} className="text-success" /> : <Copy size={12} />}
                      </button>
                    </div>
                  </div>
                ))}
              </div>

              {/* 5-Platform Copy Tabs */}
              <div className="space-y-2">
                <div className="flex items-center gap-1 flex-wrap">
                  {PLATFORM_TABS.map((tab) => (
                    <button
                      key={tab.id}
                      type="button"
                      onClick={() => setActiveTab(tab.id)}
                      className={`px-2 py-1 rounded text-[11px] font-medium transition-colors ${
                        activeTab === tab.id
                          ? 'bg-accent text-base'
                          : 'bg-surface text-muted hover:text-ink border border-white/[0.06]'
                      }`}
                    >
                      {tab.label}
                    </button>
                  ))}
                </div>

                <div className="rounded-md bg-surface/80 border border-white/[0.06] p-2.5 space-y-2">
                  <div className="flex items-center justify-between gap-2 text-[10px] text-muted">
                    <span>
                      {activeTab === 'youtube_shorts' && `${pkg.platforms.youtube_shorts.account} · ${pkg.platforms.youtube_shorts.game_title}`}
                      {activeTab === 'meta_reels' && pkg.platforms.meta_reels.locked_tags.join(' ')}
                      {activeTab === 'tiktok' && `${pkg.platforms.tiktok.account} · ${pkg.platforms.tiktok.location}`}
                      {activeTab === 'threads' && `${pkg.platforms.threads.account} · Topic: ${pkg.platforms.threads.topic}`}
                      {activeTab === 'x' && pkg.platforms.x.account}
                    </span>
                    <button
                      type="button"
                      onClick={() => copyText(`plat_${activeTab}`, platformBody)}
                      className="inline-flex items-center gap-1 text-accent hover:underline font-medium shrink-0"
                    >
                      {copiedKey === `plat_${activeTab}` ? <Check size={11} /> : <Copy size={11} />}
                      {copiedKey === `plat_${activeTab}` ? 'Copied' : 'Copy Copy'}
                    </button>
                  </div>
                  <pre className="whitespace-pre-wrap font-sans text-xs text-ink/90 leading-relaxed max-h-36 overflow-y-auto">
                    {platformBody}
                  </pre>
                </div>
              </div>
            </>
          )}
        </div>

        {/* Style-Only Quick Re-Render (Preserves Hook / Cam / Game Box) */}
        {!isLongform && templates.length > 0 && (
          <div className="rounded-lg bg-base/60 border border-white/[0.07] p-3 space-y-2">
            <div className="flex items-center justify-between">
              <span className="inline-flex items-center gap-1.5 text-xs font-medium text-ink">
                <Palette size={13} className="text-accent" />
                Style Preset
              </span>
              <span className="text-[10px] text-muted">Preserves hook &amp; boxes</span>
            </div>
            <div className="flex items-center gap-2">
              <select
                value={selectedTemplateId}
                onChange={(e) => setSelectedTemplateId(e.target.value)}
                aria-label="Style preset"
                className="input flex-1 text-xs !py-1.5"
              >
                {templates.map((tpl) => (
                  <option key={tpl.id} value={tpl.id}>
                    {tpl.name}
                  </option>
                ))}
              </select>
              <button
                type="button"
                onClick={applyStyleTemplate}
                disabled={busy !== null}
                className="btn-ghost !px-3 !py-1.5 text-xs shrink-0"
              >
                {busy === 'style' ? 'Queuing...' : 'Apply'}
              </button>
            </div>
          </div>
        )}

        {/* Collapsible Clip Metadata Overrides */}
        <div className="rounded-lg bg-base/60 border border-white/[0.07] overflow-hidden">
          <button
            type="button"
            onClick={() => setMetaOpen((o) => !o)}
            className="w-full px-3 py-2 flex items-center justify-between text-xs font-medium text-muted hover:text-ink"
          >
            <span>Edit Title / Description / Tags</span>
            {metaOpen ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
          </button>
          {metaOpen && (
            <div className="p-3 pt-1 space-y-2.5 border-t border-white/[0.06]">
              <div>
                <label className="label">{t('Title')}</label>
                <input className="input text-xs" value={title} onChange={(e) => setTitle(e.target.value)} />
              </div>
              <div>
                <label className="label">{t('Description')}</label>
                <textarea
                  rows={2}
                  className="input text-xs"
                  value={description}
                  onChange={(e) => setDescription(e.target.value)}
                />
              </div>
              <div>
                <label className="label">{t('Hashtags')}</label>
                <input
                  className="input text-xs"
                  value={hashtags}
                  onChange={(e) => setHashtags(e.target.value)}
                  placeholder="gta6 rockstar gaming"
                />
              </div>
              <button
                type="button"
                onClick={saveMetadata}
                disabled={busy !== null}
                className="btn-ghost w-full text-xs !py-1.5"
              >
                {busy === 'save' ? t('Saving...') : t('Save Metadata')}
              </button>
            </div>
          )}
        </div>

        {notice && (
          <div
            className={`rounded-lg px-3 py-2 text-xs border ${
              notice.kind === 'ok'
                ? 'bg-success/10 text-success border-success/25'
                : 'bg-error/10 text-error border-error/25'
            }`}
          >
            {notice.text}
          </div>
        )}
      </div>

      {/* Quick HITL Footer Bar */}
      <div className="px-4 py-3 border-t border-white/[0.07] bg-base/50 space-y-2">
        <div className="flex items-center gap-2">
          <button
            type="button"
            className="btn-ghost flex-1 text-xs !py-1.5 inline-flex items-center justify-center gap-1.5"
            onClick={stageOne}
            disabled={busy !== null}
            title="Copy clip and _meta.json into queue/02_pending_review/ for human review"
          >
            <ShieldCheck size={13} />
            {busy === 'stage' ? 'Staging...' : 'Stage HITL'}
          </button>
          <button
            type="button"
            className="btn-ghost flex-1 text-xs !py-1.5 inline-flex items-center justify-center gap-1.5"
            onClick={exportOne}
            disabled={busy !== null}
          >
            <Download size={13} />
            {busy === 'export' ? 'Exporting...' : 'Export'}
          </button>
          {onPublish && (
            <button
              type="button"
              className="btn-ghost flex-1 text-xs !py-1.5 inline-flex items-center justify-center gap-1.5 text-accent"
              onClick={onPublish}
              disabled={busy !== null}
            >
              <ExternalLink size={13} />
              Publish
            </button>
          )}
        </div>
        {folder && (
          <div className="flex items-center justify-between text-[10px] text-muted px-0.5">
            <span className="inline-flex items-center gap-1 truncate" title={folder}>
              <Folder size={11} /> {folder}
            </span>
            <button type="button" onClick={changeFolder} className="hover:text-ink underline shrink-0 ml-2">
              Change
            </button>
          </div>
        )}
      </div>
    </aside>
  )
}
