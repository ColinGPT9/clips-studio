import { useEffect, useState } from 'react'
import type { CaptionStyle } from '../lib/types'
import { t } from '../lib/i18n'

export const DEFAULT_CAPTION_STYLE: Required<CaptionStyle> = {
  font: 'Impact',
  font_size: 84,
  color: '#FFFFFF',
  position: 'bottom',
  words_per_caption: 2,
  uppercase: true,
  highlight: true,
  highlight_color: '#FFE600',
  second_speaker: false,
  second_speaker_color: '#5CE1FF',
  caption_y: 0.88,
  caption_y_explicit: false
}

/** Fonts on every stock Windows install — matches video/captions.py FONTS. */
export const CAPTION_FONTS = [
  'Arial',
  'Arial Black',
  'Impact',
  'Verdana',
  'Tahoma',
  'Trebuchet MS',
  'Segoe UI',
  'Georgia',
  'Comic Sans MS',
  'Courier New'
]

/** Live example of how the burned-in captions will look (9:16 mock). */
function CaptionExample({ style }: { style: Required<CaptionStyle> }): JSX.Element {
  // Show one caption group of exactly words_per_caption words — the same
  // grouping the burn-in uses, so changing the setting changes the example.
  const sample = ['your', 'captions', 'look', 'like', 'this', 'onscreen']
  const words = sample.slice(0, Math.max(1, Math.min(6, style.words_per_caption)))
  const text = style.uppercase ? words.join(' ').toUpperCase() : words.join(' ')
  // Cycle the highlight through the words so the example shows the effect
  // moving, which is the whole point of it.
  const [hot, setHot] = useState(0)
  useEffect(() => {
    if (!style.highlight) return
    const id = setInterval(() => setHot((h) => (h + 1) % words.length), 550)
    return () => clearInterval(id)
  }, [style.highlight, words.length])
  const align =
    style.caption_y !== undefined
      ? ''
      : style.position === 'top'
        ? 'items-start'
        : style.position === 'middle'
          ? 'items-center'
          : 'items-end'
  return (
    <div
      className={`relative rounded-lg bg-gradient-to-br from-slate-700 via-slate-800 to-slate-900 aspect-[9/16] max-h-44 mx-auto w-auto flex ${align} justify-center overflow-hidden`}
      aria-label={t('Caption style example')}
    >
      <p
        className="text-center px-2 py-4 leading-tight w-full"
        style={{
          fontFamily: `'${style.font}', sans-serif`,
          color: style.color,
          // 84px at 1920 tall ≈ scale into this ~176px-tall mock
          fontSize: `${(style.font_size / 1920) * 176 * 2.2}px`,
          fontWeight: 700,
          WebkitTextStroke: '0.8px black',
          textShadow: '1px 1px 2px rgba(0,0,0,0.9)',
          ...(style.caption_y !== undefined
            ? { position: 'absolute', top: `${style.caption_y * 100}%`, transform: 'translateY(-50%)', left: 0, right: 0 }
            : {})
        }}
      >
        {style.highlight
          ? words.map((w, i) => (
              <span key={i} style={{ color: i === hot ? style.highlight_color : style.color }}>
                {(style.uppercase ? w.toUpperCase() : w) + (i < words.length - 1 ? ' ' : '')}
              </span>
            ))
          : text}
        {/* The other speaker's caption, as it follows the main speaker's:
            the two colours side by side are what is being chosen. */}
        {style.second_speaker && (
          <span className="block" style={{ color: style.second_speaker_color }}>
            {style.uppercase ? 'SECOND SPEAKER' : 'second speaker'}
          </span>
        )}
      </p>
    </div>
  )
}

/** The caption style controls (colour, size, position, words, casing),
 *  shared between the Generate bar (style for all new clips) and the
 *  per-clip caption editor. */
export default function CaptionStyleControls({
  idPrefix,
  style,
  onChange,
  hideWordsPerCaption = false,
  hideSecondSpeaker = false
}: {
  idPrefix: string
  style: Required<CaptionStyle>
  onChange: <K extends keyof CaptionStyle>(key: K, value: CaptionStyle[K]) => void
  /** Translated subtitles inherit their grouping from the lines they
   *  replace, so regrouping does nothing there — hide it rather than offer
   *  a control that silently has no effect. */
  hideWordsPerCaption?: boolean
  /** Translated subtitles are burned in one colour, whoever is talking. */
  hideSecondSpeaker?: boolean
}): JSX.Element {
  return (
    <>
      <div className="grid grid-cols-2 gap-3">
        <div className="col-span-2">
          <label htmlFor={`${idPrefix}-font`} className="label">
            Font
          </label>
          <select
            id={`${idPrefix}-font`}
            className="input mt-1"
            value={style.font}
            style={{ fontFamily: `'${style.font}', sans-serif` }}
            onChange={(e) => onChange('font', e.target.value)}
          >
            {CAPTION_FONTS.map((f) => (
              <option key={f} value={f} style={{ fontFamily: `'${f}', sans-serif` }}>
                {f}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label htmlFor={`${idPrefix}-color`} className="label">
            Text colour
          </label>
          <input
            id={`${idPrefix}-color`}
            type="color"
            className="mt-1 h-9 w-full rounded-lg bg-raised cursor-pointer"
            value={style.color}
            onChange={(e) => onChange('color', e.target.value.toUpperCase())}
          />
        </div>
        <div>
          <label htmlFor={`${idPrefix}-size`} className="label">
            Size ({style.font_size})
          </label>
          <input
            id={`${idPrefix}-size`}
            type="range"
            min={40}
            max={140}
            className="mt-3 w-full accent-[#38BDF8]"
            value={style.font_size}
            onChange={(e) => onChange('font_size', Number(e.target.value))}
          />
        </div>
        <div>
          <label htmlFor={`${idPrefix}-pos`} className="label">
            Position
          </label>
          <select
            id={`${idPrefix}-pos`}
            className="input mt-1"
            value={style.position}
            onChange={(e) => {
              const pos = e.target.value as CaptionStyle['position']
              onChange('position', pos)
              onChange('caption_y_explicit', true)
              if (pos === 'top') onChange('caption_y', 0.15)
              else if (pos === 'middle') onChange('caption_y', 0.50)
              else if (pos === 'bottom') onChange('caption_y', 0.88)
            }}
          >
            <option value="bottom">Bottom</option>
            <option value="middle">Middle</option>
            <option value="top">Top</option>
          </select>
        </div>
        {!hideWordsPerCaption && (
          <div>
            <label htmlFor={`${idPrefix}-words`} className="label">
              Words per caption
            </label>
            <select
              id={`${idPrefix}-words`}
              className="input mt-1"
              value={style.words_per_caption}
              onChange={(e) => onChange('words_per_caption', Number(e.target.value))}
            >
              {[1, 2, 3, 4, 5, 6].map((n) => (
                <option key={n} value={n}>
                  {n}
                </option>
              ))}
            </select>
          </div>
        )}
        <div className="col-span-2 space-y-1.5 pt-2 border-t border-slate-700/60">
          <div className="flex items-center justify-between text-xs text-muted">
            <span className="font-semibold text-slate-300">
              Vertical Position ({Math.round((style.caption_y ?? 0.88) * 100)}%)
            </span>
            <div className="flex items-center gap-1">
              <button
                type="button"
                className={`px-1.5 py-0.5 rounded text-[10px] transition-colors ${
                  Math.abs((style.caption_y ?? 0.88) - 0.35) < 0.04
                    ? 'bg-sky-500 text-black font-semibold'
                    : 'bg-slate-800 text-slate-300 hover:bg-slate-700'
                }`}
                onClick={() => {
                  onChange('caption_y', 0.35)
                  onChange('position', 'middle')
                  onChange('caption_y_explicit', true)
                }}
              >
                Upper Blur (35%)
              </button>
              <button
                type="button"
                className={`px-1.5 py-0.5 rounded text-[10px] transition-colors ${
                  Math.abs((style.caption_y ?? 0.88) - 0.50) < 0.04
                    ? 'bg-sky-500 text-black font-semibold'
                    : 'bg-slate-800 text-slate-300 hover:bg-slate-700'
                }`}
                onClick={() => {
                  onChange('caption_y', 0.50)
                  onChange('position', 'middle')
                  onChange('caption_y_explicit', true)
                }}
              >
                Center (50%)
              </button>
              <button
                type="button"
                className={`px-1.5 py-0.5 rounded text-[10px] transition-colors ${
                  Math.abs((style.caption_y ?? 0.88) - 0.88) < 0.04
                    ? 'bg-sky-500 text-black font-semibold'
                    : 'bg-slate-800 text-slate-300 hover:bg-slate-700'
                }`}
                onClick={() => {
                  onChange('caption_y', 0.88)
                  onChange('position', 'bottom')
                  onChange('caption_y_explicit', true)
                }}
              >
                Lower Blur (88%)
              </button>
            </div>
          </div>
          <input
            id={`${idPrefix}-caption-y`}
            type="range"
            min={10}
            max={92}
            className="w-full accent-[#38BDF8] h-1.5"
            value={Math.round((style.caption_y ?? 0.88) * 100)}
            onChange={(e) => {
              const val = Number(e.target.value) / 100
              onChange('caption_y', val)
              onChange('caption_y_explicit', true)
              if (val < 0.30) onChange('position', 'top')
              else if (val > 0.70) onChange('position', 'bottom')
              else onChange('position', 'middle')
            }}
          />
        </div>
      </div>
      <label className="flex items-center gap-2 cursor-pointer text-sm">
        <input
          type="checkbox"
          className="size-4 accent-[#38BDF8]"
          checked={style.uppercase}
          onChange={(e) => onChange('uppercase', e.target.checked)}
        />
        UPPERCASE captions
      </label>

      <div className="flex items-center gap-3">
        <label className="flex items-center gap-2 cursor-pointer text-sm">
          <input
            type="checkbox"
            className="size-4 accent-[#38BDF8]"
            checked={style.highlight}
            onChange={(e) => onChange('highlight', e.target.checked)}
          />
          Highlight each word as it&apos;s said
        </label>
        {style.highlight && (
          <input
            type="color"
            aria-label={t('Highlight colour')}
            className="h-7 w-10 rounded-md bg-raised cursor-pointer shrink-0"
            value={style.highlight_color}
            onChange={(e) => onChange('highlight_color', e.target.value.toUpperCase())}
          />
        )}
      </div>

      {!hideSecondSpeaker && (
        <div className="flex items-center gap-3">
          <label
            className="flex items-center gap-2 cursor-pointer text-sm"
            title={t(
              "When two people talk in a clip, the main speaker keeps the text colour and the other person's captions take this one. A clip with one voice looks the same as always."
            )}
          >
            <input
              type="checkbox"
              className="size-4 accent-[#38BDF8]"
              checked={style.second_speaker}
              onChange={(e) => onChange('second_speaker', e.target.checked)}
            />
            Second speaker in another colour
          </label>
          {style.second_speaker && (
            <input
              type="color"
              aria-label={t("Second speaker's colour")}
              className="h-7 w-10 rounded-md bg-raised cursor-pointer shrink-0"
              value={style.second_speaker_color}
              onChange={(e) => onChange('second_speaker_color', e.target.value.toUpperCase())}
            />
          )}
        </div>
      )}

      <div>
        <p className="label mb-1">Example</p>
        <CaptionExample style={style} />
      </div>
    </>
  )
}
