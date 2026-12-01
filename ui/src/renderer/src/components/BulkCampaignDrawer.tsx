import { useEffect, useMemo, useState } from 'react'
import { api } from '../lib/api'
import type { CampaignMusicConfig, CampaignOverlayConfig, Clip } from '../lib/types'
import { AlertTriangle, ChevronDown, ChevronRight, Film, Image as ImageIcon, Layers, Note } from './icons'

const SLOT_COORDS: Record<
  NonNullable<CampaignOverlayConfig['slot']>,
  { label: string; x: number; y: number; scale: number }
> = {
  bottom_blur_shelf: { label: 'Bottom Blur Shelf (50% X, 75% Y)', x: 0.5, y: 0.75, scale: 0.45 },
  top_left_safe: { label: 'Top-Left Safe (22% X, 44% Y)', x: 0.22, y: 0.44, scale: 0.26 },
  bottom_left_safe: { label: 'Bottom-Left Safe (24% X, 75% Y)', x: 0.24, y: 0.75, scale: 0.35 },
  custom: { label: 'Custom X / Y', x: 0.5, y: 0.75, scale: 0.45 }
}

type KeyPreset = 'none' | 'chromakey' | 'colorkey'

export default function BulkCampaignDrawer({
  selectedClips,
  onClose,
  onApplied
}: {
  selectedClips: Clip[]
  onClose: () => void
  onApplied: (notice: string) => void
}): JSX.Element {
  const [overlays, setOverlays] = useState<{ asset: string; kind: 'image' | 'video' }[]>([])
  const [audioTracks, setAudioTracks] = useState<{ asset: string; kind: 'audio' }[]>([])
  const [watermarkMode, setWatermarkMode] = useState<'keep' | 'safe_top_center' | 'hide'>('keep')

  // Overlay state
  const [overlayAsset, setOverlayAsset] = useState<string>('')
  const [slot, setSlot] = useState<NonNullable<CampaignOverlayConfig['slot']>>('bottom_blur_shelf')
  const [ox, setOx] = useState(0.5)
  const [oy, setOy] = useState(0.75)
  const [oScale, setOScale] = useState(0.45)
  const [oOpacity, setOOpacity] = useState(1.0)
  const [keyMode, setKeyMode] = useState<KeyPreset>('none')
  const [similarity, setSimilarity] = useState(0.22)
  const [blend, setBlend] = useState(0.12)
  const [showKeyTune, setShowKeyTune] = useState(false)
  const [clearOverlay, setClearOverlay] = useState(false)

  // Music state
  const [musicAsset, setMusicAsset] = useState<string>('')
  const [origVolume, setOrigVolume] = useState(1.0)
  const [musicVolume, setMusicVolume] = useState(0.15)
  const [duck, setDuck] = useState(true)
  const [startOffset, setStartOffset] = useState(0)
  const [stripOriginalMusic, setStripOriginalMusic] = useState(false)
  const [clearMusic, setClearMusic] = useState(false)

  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const copyrightRiskCount = useMemo(
    () =>
      selectedClips.filter((c) => {
        const s = c.scores as unknown as { safety?: { music_copyright_risk?: boolean } } | null
        return Boolean(s?.safety?.music_copyright_risk)
      }).length,
    [selectedClips]
  )

  const refreshAssets = async (): Promise<void> => {
    try {
      const res = await api.campaignAssets()
      setOverlays(res.overlays)
      setAudioTracks(res.audio)
    } catch {
      /* backend busy */
    }
  }

  useEffect(() => {
    void refreshAssets()
  }, [])

  const pickAndUploadOverlay = async (kind: 'image' | 'video'): Promise<void> => {
    let path: string | null = null
    if (kind === 'image' && window.studio?.pickImageFile) {
      path = await window.studio.pickImageFile()
    } else if (kind === 'video' && window.studio?.pickVideoFile) {
      path = await window.studio.pickVideoFile()
    } else {
      path = window.prompt(
        kind === 'image'
          ? 'Enter absolute path to PNG/WebP overlay:'
          : 'Enter absolute path to green/black-screen MP4/WebM overlay:'
      )
    }
    if (!path) return
    try {
      setError(null)
      const up = await api.uploadCampaignOverlayAsset(path)
      await refreshAssets()
      setOverlayAsset(up.asset)
      setClearOverlay(false)
      if (up.kind === 'video' && keyMode === 'none') {
        setKeyMode('chromakey')
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    }
  }

  const pickAndUploadAudio = async (): Promise<void> => {
    let path: string | null = null
    if (window.studio?.pickAudioFile) {
      path = await window.studio.pickAudioFile()
    } else {
      path = window.prompt('Enter absolute path to MP3/WAV/M4A music track:')
    }
    if (!path) return
    try {
      setError(null)
      const up = await api.uploadCampaignAudioAsset(path)
      await refreshAssets()
      setMusicAsset(up.asset)
      setClearMusic(false)
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    }
  }

  // Client-side fast collision hints matching backend safe zones
  const liveWarnings = useMemo(() => {
    if (!overlayAsset || clearOverlay) return [] as string[]
    const w: string[] = []
    const halfW = oScale / 2
    const halfH = Math.max(0.025, (oScale * 0.28) / 2)
    if (ox + halfW > 0.80) w.push('May overlap right-edge TikTok/Shorts buttons (x > 0.80)')
    if (oy + halfH > 0.82) w.push('May overlap bottom UI caption bar (y > 0.82)')
    if (oy - halfH < 0.12) w.push('May overlap top curiosity hook pill (y < 0.12)')
    if (Math.abs(oy - 0.52) < 0.065) w.push('Near default split caption line (y = 0.52)')
    if (Math.abs(oy - 0.355) < 0.05 && watermarkMode !== 'hide') {
      w.push('Near @WANTEDFEED split-seam watermark (y = 0.355)')
    }
    return w
  }, [overlayAsset, clearOverlay, ox, oy, oScale, watermarkMode])

  const submitBatch = async (): Promise<void> => {
    setBusy(true)
    setError(null)
    try {
      const patch: Record<string, unknown> = {}
      if (watermarkMode !== 'keep') {
        patch.watermark_mode = watermarkMode
      }
      if (clearOverlay) {
        patch.campaign_overlay = null
      } else if (overlayAsset) {
        const co: CampaignOverlayConfig = {
          asset: overlayAsset,
          slot,
          x: ox,
          y: oy,
          scale: oScale,
          opacity: oOpacity,
          key_mode: keyMode,
          key_color: keyMode === 'colorkey' ? '0x000000' : '0x00FF00',
          similarity,
          blend,
          despill: keyMode === 'chromakey'
        }
        patch.campaign_overlay = co
      }
      if (clearMusic) {
        patch.campaign_music = null
      } else if (musicAsset || Math.abs(origVolume - 1.0) >= 0.01 || stripOriginalMusic) {
        const cm: CampaignMusicConfig = {
          ...(musicAsset ? { asset: musicAsset } : {}),
          music_volume: musicVolume,
          orig_volume: origVolume,
          duck,
          start_offset: startOffset,
          strip_original_music: stripOriginalMusic
        }
        patch.campaign_music = cm
      }
      if (Object.keys(patch).length === 0) {
        setError('Choose a watermark mode, campaign overlay, or music setting to apply.')
        setBusy(false)
        return
      }
      const res = await api.batchRenderClips(
        selectedClips.map((c) => c.id),
        patch
      )
      const warnText = res.warnings.length > 0 ? ` Warnings: ${res.warnings.join('; ')}` : ''
      onApplied(`Queued batch re-render for ${res.queued} clip(s) (Job #${res.job_id}).${warnText}`)
      onClose()
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e))
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="fixed inset-0 z-50 bg-black/70 backdrop-blur-sm flex items-center justify-end">
      <div className="bg-surface border-l border-white/[0.08] w-full max-w-xl h-full overflow-y-auto p-6 space-y-5 shadow-2xl">
        <div className="flex items-center justify-between border-b border-white/[0.07] pb-3.5">
          <div className="flex items-center gap-2.5">
            <span className="p-2 rounded-lg bg-accent/15 text-accent">
              <Layers size={16} />
            </span>
            <div>
              <h3 className="text-base font-semibold text-ink tabular-nums">
                Campaign Pack ({selectedClips.length} clip{selectedClips.length === 1 ? '' : 's'})
              </h3>
              <p className="text-xs text-muted">
                Applies overlay logo + music mix in batch without altering clip cam, game boxes, or hooks.
              </p>
            </div>
          </div>
          <button
            type="button"
            onClick={onClose}
            className="btn-ghost !py-1 !px-2.5 text-xs"
          >
            Close
          </button>
        </div>

        {/* 1. Watermark Override */}
        <div className="rounded-xl bg-base/55 border border-white/[0.07] p-4 space-y-2.5">
          <div className="label">1. @WANTEDFEED Watermark</div>
          <div className="grid grid-cols-3 gap-2 text-xs">
            {(
              [
                ['keep', 'Keep Existing'],
                ['safe_top_center', 'Force Split-Seam'],
                ['hide', 'Hide (Sponsor Only)']
              ] as const
            ).map(([m, lbl]) => (
              <button
                key={m}
                type="button"
                onClick={() => setWatermarkMode(m)}
                className={`px-2 py-1.5 rounded-lg border text-center transition-colors ${
                  watermarkMode === m
                    ? 'bg-accent/15 border-accent/50 text-accent font-semibold'
                    : 'bg-raised/70 border-white/[0.07] text-muted hover:text-ink'
                }`}
              >
                {lbl}
              </button>
            ))}
          </div>
        </div>

        {/* 2. Campaign Logo / Video Overlay */}
        <div className="rounded-xl bg-base/55 border border-white/[0.07] p-4 space-y-3">
          <div className="flex items-center justify-between">
            <div className="label flex items-center gap-1.5">
              <ImageIcon size={12} /> 2. Campaign Overlay (PNG / Chromakey Video)
            </div>
            <label className="flex items-center gap-1.5 text-[11px] text-muted cursor-pointer">
              <input
                type="checkbox"
                checked={clearOverlay}
                onChange={(e) => setClearOverlay(e.target.checked)}
              />
              Remove existing overlay
            </label>
          </div>

          <div className="flex flex-wrap gap-2 items-center text-xs">
            <select
              className="input flex-1 min-w-[180px] !py-1.5 text-xs"
              value={overlayAsset}
              disabled={clearOverlay}
              onChange={(e) => {
                setOverlayAsset(e.target.value)
                setClearOverlay(false)
              }}
            >
              <option value="">— No campaign overlay —</option>
              {overlays.map((o) => (
                <option key={o.asset} value={o.asset}>
                  [{o.kind === 'video' ? 'Video' : 'Image'}] {o.asset}
                </option>
              ))}
            </select>
            <button
              type="button"
              onClick={() => void pickAndUploadOverlay('image')}
              className="btn-ghost !py-1.5 !px-2.5 text-xs"
            >
              <ImageIcon size={13} /> PNG/WebP
            </button>
            <button
              type="button"
              onClick={() => void pickAndUploadOverlay('video')}
              className="btn-ghost !py-1.5 !px-2.5 text-xs"
            >
              <Film size={13} /> MP4/WebM
            </button>
          </div>

          {overlayAsset && !clearOverlay && (
            <div className="grid grid-cols-1 sm:grid-cols-[1fr_110px] gap-3 items-start pt-1">
              <div className="space-y-2.5 text-xs">
                <label className="block space-y-1">
                  <span className="text-muted">Safe Placement Slot</span>
                  <select
                    className="w-full bg-raised border border-raised rounded px-2 py-1"
                    value={slot}
                    onChange={(e) => {
                      const nextSlot = e.target.value as NonNullable<CampaignOverlayConfig['slot']>
                      setSlot(nextSlot)
                      if (nextSlot !== 'custom') {
                        setOx(SLOT_COORDS[nextSlot].x)
                        setOy(SLOT_COORDS[nextSlot].y)
                        setOScale(SLOT_COORDS[nextSlot].scale)
                      }
                    }}
                  >
                    {Object.entries(SLOT_COORDS).map(([k, v]) => (
                      <option key={k} value={k}>
                        {v.label}
                      </option>
                    ))}
                  </select>
                </label>

                <div className="grid grid-cols-2 gap-2">
                  <label className="space-y-0.5">
                    <span className="text-muted">X ({Math.round(ox * 100)}%)</span>
                    <input
                      type="range"
                      min={10}
                      max={85}
                      value={Math.round(ox * 100)}
                      onChange={(e) => {
                        setSlot('custom')
                        setOx(Number(e.target.value) / 100)
                      }}
                      className="w-full accent-[#38BDF8]"
                    />
                  </label>
                  <label className="space-y-0.5">
                    <span className="text-muted">Y ({Math.round(oy * 100)}%)</span>
                    <input
                      type="range"
                      min={10}
                      max={90}
                      value={Math.round(oy * 100)}
                      onChange={(e) => {
                        setSlot('custom')
                        setOy(Number(e.target.value) / 100)
                      }}
                      className="w-full accent-[#38BDF8]"
                    />
                  </label>
                </div>

                <div className="grid grid-cols-2 gap-2">
                  <label className="space-y-0.5">
                    <span className="text-muted">Width ({Math.round(oScale * 100)}%)</span>
                    <input
                      type="range"
                      min={10}
                      max={80}
                      value={Math.round(oScale * 100)}
                      onChange={(e) => setOScale(Number(e.target.value) / 100)}
                      className="w-full accent-[#38BDF8]"
                    />
                  </label>
                  <label className="space-y-0.5">
                    <span className="text-muted">Opacity ({Math.round(oOpacity * 100)}%)</span>
                    <input
                      type="range"
                      min={20}
                      max={100}
                      value={Math.round(oOpacity * 100)}
                      onChange={(e) => setOOpacity(Number(e.target.value) / 100)}
                      className="w-full accent-[#38BDF8]"
                    />
                  </label>
                </div>

                <div className="space-y-1.5">
                  <span className="text-muted">Transparency / Chroma Key Mode</span>
                  <div className="grid grid-cols-3 gap-1.5">
                    {(
                      [
                        ['none', 'Transparent PNG'],
                        ['chromakey', 'Green Screen'],
                        ['colorkey', 'Black Screen']
                      ] as const
                    ).map(([km, kl]) => (
                      <button
                        key={km}
                        type="button"
                        onClick={() => setKeyMode(km)}
                        className={`px-2 py-1 rounded border text-[11px] ${
                          keyMode === km
                            ? 'bg-accent/20 border-accent text-accent font-medium'
                            : 'bg-raised border-raised text-muted hover:text-ink'
                        }`}
                      >
                        {kl}
                      </button>
                    ))}
                  </div>
                  {keyMode !== 'none' && (
                    <div>
                      <button
                        type="button"
                        onClick={() => setShowKeyTune((v) => !v)}
                        className="text-[11px] text-accent hover:underline inline-flex items-center gap-1"
                      >
                        {showKeyTune ? <ChevronDown size={11} /> : <ChevronRight size={11} />}
                        {showKeyTune ? 'Hide fine-tune key' : 'Fine-tune key'}
                      </button>
                      {showKeyTune && (
                        <div className="grid grid-cols-2 gap-2 mt-1.5">
                          <label className="space-y-0.5">
                            <span className="text-muted">Similarity ({similarity.toFixed(2)})</span>
                            <input
                              type="range"
                              min={5}
                              max={60}
                              value={Math.round(similarity * 100)}
                              onChange={(e) => setSimilarity(Number(e.target.value) / 100)}
                              className="w-full accent-[#38BDF8]"
                            />
                          </label>
                          <label className="space-y-0.5">
                            <span className="text-muted">Blend ({blend.toFixed(2)})</span>
                            <input
                              type="range"
                              min={0}
                              max={40}
                              value={Math.round(blend * 100)}
                              onChange={(e) => setBlend(Number(e.target.value) / 100)}
                              className="w-full accent-[#38BDF8]"
                            />
                          </label>
                        </div>
                      )}
                    </div>
                  )}
                </div>
              </div>

              {/* 9:16 mini safe-zone map */}
              <div className="relative aspect-[9/16] w-[105px] mx-auto rounded bg-slate-900 border border-raised overflow-hidden text-[8px] text-white/60">
                <div className="absolute inset-x-0 top-0 h-[32%] bg-sky-500/15 border-b border-sky-400/30 flex items-center justify-center">
                  Cam
                </div>
                <div
                  className="absolute inset-x-2 border-y border-yellow-400/40 text-center text-yellow-300/70"
                  style={{ top: '49%', height: '6%' }}
                >
                  Captions
                </div>
                <div className="absolute right-0 top-[45%] bottom-[18%] w-[20%] bg-red-500/15 border-l border-red-400/30 flex items-center justify-center">
                  UI
                </div>
                <div className="absolute inset-x-0 bottom-0 h-[18%] bg-red-500/15 border-t border-red-400/30 flex items-center justify-center">
                  UI
                </div>
                <div
                  className="absolute bg-emerald-400/80 border border-emerald-200 rounded-sm flex items-center justify-center text-black font-bold"
                  style={{
                    left: `${ox * 100}%`,
                    top: `${oy * 100}%`,
                    width: `${oScale * 100}%`,
                    height: `${Math.max(5, oScale * 28)}%`,
                    transform: 'translate(-50%, -50%)',
                    opacity: oOpacity
                  }}
                >
                  LOGO
                </div>
              </div>
            </div>
          )}

          {liveWarnings.length > 0 && (
            <div className="text-[11px] text-warn bg-warn/10 border border-warn/30 rounded-lg px-2.5 py-1.5 flex items-center gap-1.5">
              <AlertTriangle size={12} className="shrink-0" />
              <span>{liveWarnings.join(' · ')}</span>
            </div>
          )}
        </div>

        {/* 3. Campaign Music / Audio */}
        <div className="rounded-xl bg-base/55 border border-white/[0.07] p-4 space-y-3">
          <div className="flex items-center justify-between">
            <div className="label flex items-center gap-1.5">
              <Note size={12} /> 3. Campaign Music / Sound Track
            </div>
            <label className="flex items-center gap-1.5 text-[11px] text-muted cursor-pointer">
              <input
                type="checkbox"
                checked={clearMusic}
                onChange={(e) => setClearMusic(e.target.checked)}
              />
              Remove campaign music
            </label>
          </div>

          <div className="flex flex-wrap gap-2 items-center text-xs">
            <select
              className="input flex-1 min-w-[180px] !py-1.5 text-xs"
              value={musicAsset}
              disabled={clearMusic}
              onChange={(e) => {
                setMusicAsset(e.target.value)
                setClearMusic(false)
              }}
            >
              <option value="">— No campaign track —</option>
              {audioTracks.map((a) => (
                <option key={a.asset} value={a.asset}>
                  {a.asset}
                </option>
              ))}
            </select>
            <button
              type="button"
              onClick={() => void pickAndUploadAudio()}
              className="btn-ghost !py-1.5 !px-2.5 text-xs"
            >
              <Note size={13} /> MP3/WAV/M4A
            </button>
          </div>

          {!clearMusic && (
            <div className="space-y-2.5 text-xs">
              <div className="grid grid-cols-2 gap-3">
                <label className="space-y-0.5">
                  <span className="text-muted">
                    Original Clip Volume ({Math.round(origVolume * 100)}%)
                  </span>
                  <input
                    type="range"
                    min={0}
                    max={150}
                    value={Math.round(origVolume * 100)}
                    onChange={(e) => setOrigVolume(Number(e.target.value) / 100)}
                    className="w-full accent-[#38BDF8]"
                  />
                </label>
                <label className="space-y-0.5">
                  <span className="text-muted">Music Volume ({Math.round(musicVolume * 100)}%)</span>
                  <input
                    type="range"
                    min={0}
                    max={40}
                    value={Math.round(musicVolume * 100)}
                    onChange={(e) => setMusicVolume(Number(e.target.value) / 100)}
                    className="w-full accent-[#38BDF8]"
                  />
                </label>
              </div>

              <div className="flex flex-wrap items-center gap-4">
                <label className="flex items-center gap-1.5 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={duck}
                    onChange={(e) => setDuck(e.target.checked)}
                  />
                  Auto-duck music under voice
                </label>
                <label className="flex items-center gap-1.5">
                  <span className="text-muted">Start Offset (s)</span>
                  <input
                    type="number"
                    min={0}
                    max={600}
                    step={0.5}
                    value={startOffset}
                    onChange={(e) => setStartOffset(Math.max(0, Number(e.target.value) || 0))}
                    className="w-16 bg-raised border border-raised rounded px-1.5 py-0.5"
                  />
                </label>
              </div>

              <div
                className={`p-2 rounded border ${
                  copyrightRiskCount > 0
                    ? 'bg-amber-500/10 border-amber-500/40 text-amber-200'
                    : 'bg-raised/40 border-raised text-muted'
                }`}
              >
                <label className="flex items-center gap-2 cursor-pointer">
                  <input
                    type="checkbox"
                    checked={stripOriginalMusic}
                    onChange={(e) => setStripOriginalMusic(e.target.checked)}
                  />
                  <span>
                    Strip original in-game music with Demucs (CPU intensive, runs before campaign mix)
                  </span>
                </label>
                {copyrightRiskCount > 0 && (
                  <p className="text-[11px] mt-1 text-warn font-medium flex items-center gap-1">
                    <AlertTriangle size={11} className="shrink-0" />
                    {copyrightRiskCount} selected clip(s) flagged with music_copyright_risk.
                  </p>
                )}
              </div>
            </div>
          )}
        </div>

        {error && (
          <div className="text-xs text-red-400 bg-red-500/10 border border-red-500/30 rounded px-3 py-2">
            {error}
          </div>
        )}

        <div className="flex items-center justify-end gap-2 pt-2 border-t border-raised">
          <button
            type="button"
            onClick={onClose}
            className="px-3 py-1.5 rounded bg-raised text-xs hover:bg-raised/70"
          >
            Cancel
          </button>
          <button
            type="button"
            disabled={busy || selectedClips.length === 0}
            onClick={() => void submitBatch()}
            className="btn-accent !py-1.5 !px-4 text-xs font-semibold"
          >
            {busy ? 'Queueing Batch…' : `Apply & Re-render (${selectedClips.length})`}
          </button>
        </div>
      </div>
    </div>
  )
}
