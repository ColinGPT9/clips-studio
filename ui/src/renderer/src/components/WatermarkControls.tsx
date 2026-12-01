import { api } from '../lib/api'
import { CAPTION_FONTS } from './CaptionStyleControls'
import { Folder, Rotate } from './icons'
import type { WatermarkConfig } from '../lib/types'
import { t } from '../lib/i18n'

const POSITIONS: {
  id: NonNullable<WatermarkConfig['position']>
  label: JSX.Element | string
  title: string
}[] = [
  { id: 'top_left', label: '↖', title: 'top left' },
  { id: 'top_right', label: '↗', title: 'top right' },
  { id: 'center', label: '⊙', title: 'center' },
  { id: 'bottom_left', label: '↙', title: 'bottom left' },
  { id: 'bottom_right', label: '↘', title: 'bottom right' },
  {
    id: 'moving',
    label: <Rotate />,
    title:
      'Moving — drifts in a small circle at one side edge, then jumps to the other. ' +
      'Hard to crop out, and it never crosses the middle of the shot.'
  }
]

export const DEFAULT_WATERMARK: WatermarkConfig = {
  type: 'image',
  image_asset: '28b4dc654df23460.png',
  text: '@YourChannel',
  font: 'Arial Black',
  font_size: 42,
  color: '#FFFFFF',
  opacity: 0.85,
  position: 'top_right',
  padding: 0.04,
  scale: 0.18,
  rotation: 0,
  shadow: true
}

/** Live 9:16 (or 16:9) preview showing where/how the watermark will burn in. */
function Preview({
  config,
  landscape,
  splitLayout
}: {
  config: WatermarkConfig
  landscape?: boolean
  splitLayout?: boolean
}): JSX.Element {
  const pos = config.position ?? 'bottom_right'
  const padPct = (config.padding ?? 0.04) * 100
  const moving = pos === 'moving'
  const place: React.CSSProperties = { position: 'absolute', opacity: config.opacity ?? 0.85 }
  if (moving) {
    // TELEPORTS between the LEFT and RIGHT edge-centres (not top/bottom —
    // the platform UI covers those), orbiting a small circle at each. The
    // side switch is steps(1) so it jumps rather than sweeping through the
    // middle; the orbit runs on the inner element, since both animate
    // transform and would otherwise fight.
    place.top = '50%'
    place.right = `${padPct}%`
    place.transform = 'translateY(-50%)'
    place.animation = 'wm-side 6.8s steps(1) infinite'
  } else if (pos === 'safe_top_center') {
    place.left = '50%'
    place.top = `${(splitLayout ? 0.355 : 0.16) * 100}%`
    place.transform = 'translate(-50%, -50%)'
  } else if (pos === 'custom') {
    place.left = `${(config.x ?? 0.5) * 100}%`
    place.top = `${(config.y ?? 0.5) * 100}%`
    place.transform = 'translate(-50%, -50%)'
  } else {
    if (pos.includes('top')) place.top = `${padPct}%`
    if (pos.includes('bottom')) place.bottom = `${padPct}%`
    if (pos.includes('left')) place.left = `${padPct}%`
    if (pos.includes('right')) place.right = `${padPct}%`
    if (pos === 'center') {
      place.top = '50%'
      place.left = '50%'
      place.transform = 'translate(-50%, -50%)'
    }
  }
  const showImg = (config.type === 'image' || config.type === 'both') && config.image_asset
  const showTxt = (config.type === 'text' || config.type === 'both') && config.text

  return (
    <div
      className={`relative mx-auto rounded-lg overflow-hidden bg-gradient-to-br from-slate-600 to-slate-800 ${
        landscape ? 'aspect-video w-full max-w-[220px]' : 'aspect-[9/16] max-h-52'
      }`}
      aria-label={t('Watermark preview')}
    >
      {moving && (
        <style>{`@keyframes wm-side {
          0%   { top:50%; bottom:auto; left:auto; right:${padPct}%; transform:translateY(-50%); }
          50%  { top:50%; bottom:auto; left:${padPct}%; right:auto; transform:translateY(-50%); }
        }
        @keyframes wm-orbit {
          0%   { transform: translate(3px, 0); }
          25%  { transform: translate(0, 3px); }
          50%  { transform: translate(-3px, 0); }
          75%  { transform: translate(0, -3px); }
          100% { transform: translate(3px, 0); }
        }`}</style>
      )}
      <div style={place}>
        <div
          className="flex flex-col items-center gap-0.5 leading-none"
          style={moving ? { animation: 'wm-orbit 3.4s linear infinite' } : undefined}
        >
          {showImg && (
            <img
              src={api.brandingAssetUrl(config.image_asset!)}
              alt=""
              style={{ width: `${(config.scale ?? 0.18) * (landscape ? 220 : 117)}px` }}
              className="max-w-none"
            />
          )}
          {showTxt && (
            <span
              style={{
                color: config.color ?? '#FFFFFF',
                fontFamily: config.font,
                fontSize: `${Math.max(7, (config.font_size ?? 42) * 0.16)}px`,
                textShadow: config.shadow ? '0 1px 2px rgba(0,0,0,0.9)' : 'none',
                transform: config.rotation ? `rotate(${config.rotation}deg)` : undefined,
                fontWeight: 700
              }}
            >
              {config.text}
            </span>
          )}
        </div>
      </div>
    </div>
  )
}

export default function WatermarkControls({
  config,
  onChange,
  landscape,
  splitLayout
}: {
  config: WatermarkConfig
  onChange: (patch: Partial<WatermarkConfig>) => void
  landscape?: boolean
  splitLayout?: boolean
}): JSX.Element {
  const withImage = config.type === 'image' || config.type === 'both'
  const withText = config.type === 'text' || config.type === 'both'

  const upload = async (): Promise<void> => {
    let path: string | null = null
    try {
      if (window.studio && window.studio.platform !== 'browser' && window.studio.pickImageFile) {
        path = await window.studio.pickImageFile()
      } else {
        path = window.prompt(
          'Enter absolute path to logo image (PNG/JPG/WebP) on this machine:',
          'D:\\autoclip-data\\Code_Generated_Image.png'
        )
      }
      if (!path) return
      const { asset } = await api.uploadBrandingAsset(path)
      onChange({ image_asset: asset, type: config.type === 'text' ? 'both' : config.type || 'image' })
    } catch (e) {
      alert(`Couldn't add that image: ${e instanceof Error ? e.message : String(e)}`)
    }
  }

  return (
    <div className="grid grid-cols-1 sm:grid-cols-[1fr_auto] gap-4 items-start">
      <div className="space-y-3">
        <div className="flex items-center gap-2 text-xs">
          <span className="label">Type</span>
          {(['text', 'image', 'both'] as const).map((t) => (
            <button
              key={t}
              onClick={() => onChange({ type: t })}
              className={`px-2.5 py-1 rounded-md capitalize ${
                config.type === t ? 'bg-accent/20 text-accent font-medium' : 'bg-raised text-muted hover:text-ink'
              }`}
            >
              {t}
            </button>
          ))}
        </div>

        {withImage && (
          <div className="flex items-center gap-2 text-xs flex-wrap">
            <button className="bg-raised px-2.5 py-1.5 rounded-md hover:bg-raised/70 flex items-center" onClick={upload}>
              <Folder className="mr-1.5" />
              {config.image_asset ? 'Replace logo' : 'Upload logo (PNG)'}
            </button>
            <button
              type="button"
              className="bg-accent/20 text-accent border border-accent/40 px-2.5 py-1.5 rounded-md hover:bg-accent/30 font-medium"
              onClick={() =>
                onChange({
                  image_asset: '28b4dc654df23460.png',
                  type: config.type === 'text' ? 'both' : config.type || 'image',
                  position: config.position ?? 'top_right'
                })
              }
              title="Use D:\autoclip-data\Code_Generated_Image.png"
            >
              ⚡ Use Code_Generated_Image.png
            </button>
            {config.image_asset && (
              <span className="text-emerald-400 font-medium truncate">
                ✓ {config.image_asset === '28b4dc654df23460.png' ? 'Default Logo Active' : 'Logo added'}
              </span>
            )}
          </div>
        )}

        {withText && (
          <div className="space-y-2">
            <input
              className="input !py-1.5 text-sm w-full"
              value={config.text ?? ''}
              placeholder="@YourChannel"
              onChange={(e) => onChange({ text: e.target.value })}
            />
            <div className="flex gap-2 flex-wrap text-xs items-center">
              <select
                className="bg-base border border-raised rounded px-1.5 py-1"
                value={config.font}
                onChange={(e) => onChange({ font: e.target.value })}
              >
                {CAPTION_FONTS.map((f) => (
                  <option key={f} value={f}>
                    {f}
                  </option>
                ))}
              </select>
              <label className="flex items-center gap-1">
                Size
                <input
                  type="number"
                  min={12}
                  max={120}
                  value={config.font_size ?? 42}
                  onChange={(e) => onChange({ font_size: Number(e.target.value) })}
                  className="bg-base border border-raised rounded px-1 py-1 w-14"
                />
              </label>
              <label className="flex items-center gap-1">
                Colour
                <input
                  type="color"
                  value={config.color ?? '#FFFFFF'}
                  onChange={(e) => onChange({ color: e.target.value })}
                  className="h-7 w-9 bg-raised rounded cursor-pointer border border-raised"
                />
              </label>
              <label className="flex items-center gap-1 cursor-pointer">
                <input
                  type="checkbox"
                  checked={config.shadow ?? true}
                  onChange={(e) => onChange({ shadow: e.target.checked })}
                />
                Shadow
              </label>
            </div>
          </div>
        )}

        {/* safe-zone preset + position + sliders */}
        <div className="flex items-center gap-2 text-xs flex-wrap">
          <span className="label">Preset</span>
          <select
            className="bg-base border border-raised rounded px-2 py-1 text-xs"
            aria-label={t('Watermark preset')}
            value={
              config.position === 'safe_top_center' ||
              (config.position === 'custom' &&
                Math.abs((config.x ?? 0.5) - 0.5) < 0.02 &&
                (Math.abs((config.y ?? 0.5) - 0.16) < 0.02 ||
                  Math.abs((config.y ?? 0.5) - 0.355) < 0.02))
                ? 'safe_top_center'
                : ''
            }
            onChange={(e) => {
              if (e.target.value === 'safe_top_center') {
                onChange({
                  position: 'safe_top_center',
                  opacity: splitLayout ? 0.55 : 0.45,
                  scale: splitLayout ? 0.22 : 0.24
                })
              } else {
                onChange({ position: 'custom', x: config.x ?? 0.5, y: config.y ?? 0.5 })
              }
            }}
          >
            <option value="">{t('Custom / Manual')}</option>
            <option value="safe_top_center">
              {splitLayout
                ? t('Safe Split Seam (35.5% Y, 55%)')
                : t('Safe Top-Center (16% Y, 45%)')}
            </option>
          </select>
        </div>

        <div className="flex items-center gap-2 text-xs flex-wrap">
          <span className="label">Position</span>
          {POSITIONS.map((p) => (
            <button
              key={p.id}
              onClick={() => onChange({ position: p.id })}
              className={`w-7 h-7 rounded-md text-sm ${
                config.position === p.id ? 'bg-accent/20 text-accent' : 'bg-raised text-muted hover:text-ink'
              }`}
              title={p.title}
            >
              {p.label}
            </button>
          ))}
          {config.position === 'moving' && (
            <span className="text-[11px] text-muted">
              circles at one edge, then jumps to the other — never the middle
            </span>
          )}
        </div>
        <label className="flex items-center gap-2 text-xs">
          Opacity
          <input
            type="range"
            min={20}
            max={100}
            value={Math.round((config.opacity ?? 0.85) * 100)}
            onChange={(e) => onChange({ opacity: Number(e.target.value) / 100 })}
            className="flex-1 accent-[#38BDF8]"
          />
          <span className="tabular-nums w-8">{Math.round((config.opacity ?? 0.85) * 100)}%</span>
        </label>
        {withImage && (
          <label className="flex items-center gap-2 text-xs">
            Logo size
            <input
              type="range"
              min={6}
              max={45}
              value={Math.round((config.scale ?? 0.18) * 100)}
              onChange={(e) => onChange({ scale: Number(e.target.value) / 100 })}
              className="flex-1 accent-[#38BDF8]"
            />
            <span className="tabular-nums w-8">{Math.round((config.scale ?? 0.18) * 100)}%</span>
          </label>
        )}
        <label className="flex items-center gap-2 text-xs">
          Edge padding
          <input
            type="range"
            min={0}
            max={12}
            value={Math.round((config.padding ?? 0.04) * 100)}
            onChange={(e) => onChange({ padding: Number(e.target.value) / 100 })}
            className="flex-1 accent-[#38BDF8]"
          />
          <span className="tabular-nums w-8">{Math.round((config.padding ?? 0.04) * 100)}%</span>
        </label>
      </div>

      <Preview config={config} landscape={landscape} splitLayout={splitLayout} />
    </div>
  )
}
