import { useEffect, useRef, useState } from 'react'
import { API_BASE, api } from '../lib/api'
import type { Clip, LiveOverlay, TranslationPreview, WatermarkConfig } from '../lib/types'
import { ChevronRight, Scissors, YouTube } from './icons'
import LiveTextOverlay from './LiveTextOverlay'
import TimelineEditor from './TimelineEditor'
import { DEFAULT_CAPTION_STYLE } from './CaptionStyleControls'
import { youtubeEnabledSync } from '../lib/youtube'
import { t } from '../lib/i18n'

/** Live, draggable watermark preview over the editor video. Shows the
 *  text/logo where it will burn in, updates as the controls change, and
 *  drag repositions it (switching to a 'custom' point) so a static
 *  watermark can be placed off anything important. */
function WatermarkOverlay({
  config,
  onChange,
  isEditing = false,
  splitLayout = false
}: {
  config: WatermarkConfig
  onChange: (patch: Partial<WatermarkConfig>) => void
  isEditing?: boolean
  splitLayout?: boolean
}): JSX.Element {
  const boxRef = useRef<HTMLDivElement>(null)
  const [box, setBox] = useState({ w: 0, h: 0 })
  const dragging = useRef(false)

  useEffect(() => {
    const el = boxRef.current
    if (!el) return
    const ro = new ResizeObserver(() => setBox({ w: el.clientWidth, h: el.clientHeight }))
    ro.observe(el)
    return () => ro.disconnect()
  }, [])

  const pos = config.position ?? 'bottom_right'
  const pad = (config.padding ?? 0.04) * 100
  const opacity = config.opacity ?? 0.85
  const moving = pos === 'moving'

  const place = (p: string): React.CSSProperties => {
    const s: React.CSSProperties = { position: 'absolute' }
    if (p === 'safe_top_center') {
      s.left = '50%'
      s.top = `${(splitLayout ? 0.355 : 0.16) * 100}%`
      s.transform = 'translate(-50%, -50%)'
      return s
    }
    if (p === 'custom') {
      s.left = `${(config.x ?? 0.5) * 100}%`
      s.top = `${(config.y ?? 0.5) * 100}%`
      s.transform = 'translate(-50%, -50%)'
      return s
    }
    if (p.includes('top')) s.top = `${pad}%`
    if (p.includes('bottom')) s.bottom = `${pad}%`
    if (p.includes('left')) s.left = `${pad}%`
    if (p.includes('right')) s.right = `${pad}%`
    if (p === 'center') {
      s.top = '50%'
      s.left = '50%'
      s.transform = 'translate(-50%, -50%)'
    }
    return s
  }

  const Mark = ({ ghost }: { ghost?: boolean }): JSX.Element => {
    const showImg = (config.type === 'image' || config.type === 'both') && config.image_asset
    const showTxt = (config.type === 'text' || config.type === 'both') && config.text
    return (
      <div
        className="flex flex-col items-center gap-0.5 leading-none pointer-events-none"
        style={{ opacity: ghost ? opacity * 0.4 : opacity }}
      >
        {showImg && (
          <img
            src={api.brandingAssetUrl(config.image_asset!)}
            alt=""
            style={{ width: `${(config.scale ?? 0.18) * box.w}px` }}
            className="max-w-none"
            draggable={false}
          />
        )}
        {showTxt && (
          <span
            style={{
              color: config.color ?? '#FFFFFF',
              fontFamily: config.font,
              fontSize: `${Math.max(8, (config.font_size ?? 42) * (box.h / 1920))}px`,
              textShadow: config.shadow ? '0 1px 3px rgba(0,0,0,0.9)' : 'none',
              transform: config.rotation ? `rotate(${config.rotation}deg)` : undefined,
              fontWeight: 700,
              whiteSpace: 'nowrap'
            }}
          >
            {config.text}
          </span>
        )}
      </div>
    )
  }

  const startDrag = (e: React.PointerEvent): void => {
    if (moving) return
    dragging.current = true
    ;(e.target as HTMLElement).setPointerCapture(e.pointerId)
  }
  const onMove = (e: React.PointerEvent): void => {
    if (!dragging.current) return
    const r = boxRef.current?.getBoundingClientRect()
    if (!r) return
    const x = Math.max(0.02, Math.min(0.98, (e.clientX - r.left) / r.width))
    const y = Math.max(0.02, Math.min(0.98, (e.clientY - r.top) / r.height))
    onChange({ position: 'custom', x: Number(x.toFixed(3)), y: Number(y.toFixed(3)) })
  }

  return (
    <div ref={boxRef} className="absolute inset-0 z-10 pointer-events-none">
      {moving ? (
        // Two faint ghosts at the side edge-centres show the L/R travel.
        <>
          <div style={{ position: 'absolute', top: '50%', left: `${pad}%`, transform: 'translateY(-50%)' }}>
            <Mark ghost />
          </div>
          <div style={{ position: 'absolute', top: '50%', right: `${pad}%`, transform: 'translateY(-50%)' }}>
            <Mark ghost />
          </div>
          <span className="absolute bottom-14 left-1/2 -translate-x-1/2 text-[10px] text-white/80 bg-black/40 px-1.5 py-0.5 rounded">
            moves left ↔ right
          </span>
        </>
      ) : (
        <div
          style={place(pos)}
          className={`pointer-events-auto cursor-move touch-none rounded transition-all ${
            isEditing
              ? 'ring-2 ring-accent/70 bg-black/40 p-1 shadow-lg'
              : 'ring-1 ring-white/0 hover:ring-white/40'
          }`}
          onPointerDown={startDrag}
          onPointerMove={onMove}
          onPointerUp={() => (dragging.current = false)}
          title={t('Drag to reposition')}
        >
          {isEditing && (
            <span className="block text-[9px] text-accent font-semibold tracking-wide uppercase mb-0.5 text-center">
              Watermark (Drag)
            </span>
          )}
          <Mark />
        </div>
      )}
    </div>
  )
}

/** Input types that are controls, not somewhere text is typed. */
const NOT_TYPING = new Set(['range', 'checkbox', 'radio', 'color', 'button', 'submit', 'reset', 'file'])

/** Full-page editing workspace. */
export default function EditorView({
  clip,
  onClose,
  onChanged
}: {
  clip: Clip
  onClose: () => void
  onChanged: () => void
}): JSX.Element {
  const videoRef = useRef<HTMLVideoElement>(null)
  const [previewSrc, setPreviewSrc] = useState<string | null>(null)
  const [clipVersion, setClipVersion] = useState(Date.now())
  const [watermark, setWatermark] = useState<WatermarkConfig | null>(clip.render_opts?.watermark ?? null)
  const [activeEditorTab, setActiveEditorTab] = useState<string>('captions')
  const [liveOverlay, setLiveOverlay] = useState<LiveOverlay | null>(null)
  const [isLandscape, setIsLandscape] = useState(!!clip.render_opts?.profile)

  const storedWatermark = clip.render_opts?.watermark ?? null
  const isWatermarkDirty = JSON.stringify(watermark) !== JSON.stringify(storedWatermark)
  const isWatermarkTab = activeEditorTab === 'watermark'
  // Only show the live draggable overlay if:
  // 1) The user is on the Watermark tab to interactively position it, OR
  // 2) The watermark has pending unsaved edits (or the clip had no watermark baked in).
  // Otherwise, the underlying video already has the watermark burned into the frames, so omit the duplicate.
  const showWatermarkOverlay =
    Boolean(watermark) &&
    !previewSrc &&
    (isWatermarkTab || isWatermarkDirty || !storedWatermark)

  const reloadClip = (): void => {
    setPreviewSrc(null)
    setClipVersion(Date.now())
    if (videoRef.current) {
      videoRef.current.load()
    }
  }

  const [translated, setTranslated] = useState<TranslationPreview | null>(null)

  useEffect(() => {
    setPreviewSrc(null)
    setClipVersion(Date.now())
    setWatermark(clip.render_opts?.watermark ?? null)
    setLiveOverlay(null)
    setTranslated(null)
    setIsLandscape(!!clip.render_opts?.profile)
  }, [clip.id])

  /** What LiveTextOverlay draws. A translated language being previewed wins
   *  over the pending-edit overlay: it is what the creator asked to look at,
   *  and it reuses the same masking so the English already burned into the
   *  clip file is blurred out underneath instead of ghosting through. */
  const captionStyle = { ...DEFAULT_CAPTION_STYLE, ...clip.render_opts?.caption_style }
  const overlay: LiveOverlay | null = translated
    ? {
        hook: null,
        captions: {
          lines: translated.lines,
          // The subtitle's own style, except that a non-Latin script forces
          // a font that has the glyphs — exactly what the burn does.
          style: { ...translated.style, font: translated.font ?? translated.style.font }
        },
        bakedKeep: liveOverlay?.bakedKeep,
        keep: liveOverlay?.keep ?? [],
        burned:
          (clip.render_opts?.captions ?? clip.render_opts?.job_captions ?? true) !== false &&
          translated.source.length > 0
            ? { lines: translated.source, style: captionStyle }
            : null,
        burnedHook: null
      }
    : liveOverlay

  // The header's YouTube button just asks the timeline editor to open its
  // YouTube tab. activeTab lives down there, and lifting it up here for one
  // button would be a lot of plumbing for a shortcut.
  const [tabRequest, setTabRequest] = useState<{ tab: 'youtube'; n: number } | null>(null)
  const [ytEnabled, setYtEnabled] = useState(youtubeEnabledSync())
  useEffect(() => {
    let alive = true
    api
      .youtubeStatus()
      .then((s) => alive && setYtEnabled(Boolean(s.enabled)))
      .catch(() => {
        /* leave the mirror's answer alone */
      })
    return () => {
      alive = false
    }
  }, [])

  useEffect(() => {
    const onKey = (e: KeyboardEvent): void => {
      // Not while typing: Escape in a text field gives up what is being
      // typed there, never the whole editor and every edit made in it. Only
      // fields that take text count: a slider or a checkbox keeps focus once
      // clicked, and Escape from there still leaves the editor as it always did.
      const t = e.target as HTMLElement | null
      const typing =
        !!t &&
        (t.tagName === 'TEXTAREA' ||
          t.isContentEditable ||
          (t instanceof HTMLInputElement && !NOT_TYPING.has(t.type)))
      if (e.key === 'Escape' && !typing) onClose()
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])

  return (
    <div className="space-y-4">
      <div className="flex items-center gap-3 px-4 py-2.5 rounded-xl bg-surface border border-white/[0.08]">
        <button
          onClick={onClose}
          className="btn-ghost !px-3 !py-1.5 text-xs inline-flex items-center gap-1.5 shrink-0"
        >
          <ChevronRight size={13} className="rotate-180" />
          Back to clips
        </button>
        <div className="h-4 w-px bg-white/[0.1] shrink-0" />
        <p className="font-semibold text-sm text-ink truncate inline-flex items-center gap-2 min-w-0">
          <Scissors size={14} className="text-accent shrink-0" />
          <span className="truncate">{clip.title || clip.hook || 'Untitled clip'}</span>
        </p>
        <span className="text-[11px] px-2 py-0.5 rounded bg-raised border border-white/[0.06] text-muted tabular-nums shrink-0">
          {Math.round(clip.end_s - clip.start_s)}s · {isLandscape ? '16:9' : '9:16'}
        </span>
        {/* Nothing at all when publishing is switched off in Settings. */}
        {ytEnabled && (
          <button
            onClick={() => setTabRequest({ tab: 'youtube', n: (tabRequest?.n ?? 0) + 1 })}
            className="ml-auto shrink-0 btn-ghost !px-3 !py-1.5 text-xs inline-flex items-center gap-1.5"
            title={t('Publish this clip to YouTube')}
          >
            <YouTube size={14} /> YouTube
          </button>
        )}
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-5 gap-5 items-start">
        <div className="lg:col-span-2 sticky top-6 space-y-2">
          <div
            className={`relative mx-auto max-w-full rounded-xl border border-white/[0.1] bg-black shadow-2xl overflow-hidden ${
              isLandscape ? 'w-full aspect-video' : 'h-[74vh] aspect-[9/16]'
            }`}
          >
            <video
              key={previewSrc ? `preview-${previewSrc}` : `clip-${clip.id}-${clipVersion}`}
              ref={videoRef}
              src={previewSrc ? `${API_BASE}${previewSrc}` : `${api.mediaUrl(clip.id)}?v=${clipVersion}`}
              controls
              autoPlay
              className="absolute inset-0 w-full h-full object-contain rounded-xl bg-base"
              aria-label={t('Editing preview')}
            />
            {/* Live watermark overlay — only shown when editing on the Watermark tab or when edits are dirty. */}
            {showWatermarkOverlay && watermark && (
              <WatermarkOverlay
                config={watermark}
                onChange={(patch) => setWatermark({ ...watermark, ...patch })}
                isEditing={isWatermarkTab}
                splitLayout={
                  clip.render_opts?.gaming?.layout === 'split' ||
                  clip.render_opts?.gaming?.preset === 'split' ||
                  clip.render_opts?.gaming?.preset === 'split_fit'
                }
              />
            )}
            {/* Pending hook / caption text — or a translated language being
                auditioned — drawn live over the video. */}
            {!previewSrc && <LiveTextOverlay videoRef={videoRef} overlay={overlay} />}
            {translated && !previewSrc && (
              <span className="absolute bottom-2 left-2 z-20 bg-black/70 text-white/85 text-[10px] px-2 py-0.5 rounded">
                {translated.language.toUpperCase()} preview — this is how the burn will look
              </span>
            )}
            {previewSrc && (
              <span className="absolute top-2 left-2 z-20 bg-accent/90 text-black text-[10px] font-bold px-2 py-0.5 rounded">
                PREVIEW — all edits applied (not saved until Apply)
              </span>
            )}
          </div>
          {isLandscape && (
            <p className="text-center text-xs text-muted">Longform clip — 1920×1080 horizontal</p>
          )}
        </div>
        <div className="lg:col-span-3 min-w-0 space-y-4">
          <TimelineEditor
            clip={clip}
            videoRef={videoRef}
            onChanged={onChanged}
            onPreview={setPreviewSrc}
            onReloadClip={reloadClip}
            onLiveOverlay={setLiveOverlay}
            onTranslationPreview={setTranslated}
            onActiveTabChange={setActiveEditorTab}
            watermark={watermark}
            setWatermark={setWatermark}
            tabRequest={tabRequest ?? undefined}
            isLandscape={isLandscape}
            setIsLandscape={setIsLandscape}
          />
        </div>
      </div>
    </div>
  )
}
