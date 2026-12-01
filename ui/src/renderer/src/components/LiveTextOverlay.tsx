import { useEffect, useRef, useState } from 'react'
import type { HookStyle, LiveOverlay } from '../lib/types'
import { bakedToOrig } from './TimelineEditor'

type TokenTone = 'base' | 'gold' | 'red'

const RED_WORDS = new Set([
  'LOST', 'CRASHED', 'CAUGHT', 'BANNED', 'EXPOSED', 'BROKE', 'BUSTED',
  'STOLEN', 'GONE', 'DEAD', 'WRECKED', 'FAILED', 'TRAP', 'KILLED',
  'ARRESTED', 'RUINED', 'SCAM', 'DIES', 'DIE', 'WRONG', 'RAGE'
])
const GOLD_WORDS = new Set([
  'INSANE', 'WINNING', 'WON', 'WIN', 'FIRST', 'FREE', 'SECRET', 'HUGE',
  'RECORD', 'MILLION', 'IMPOSSIBLE', 'FASTEST', 'REAL', 'JACKPOT',
  'GLITCH', 'CRAZY', 'WILD', 'STARS', 'HEIST', 'LINE', 'NEED', 'RICH',
  'CLUTCH', 'LEGENDARY'
])

/** Mirror `video_editor/overlay.py:classify_hook_tokens` 1:1 so the live DOM
 *  preview highlights the exact same 1–2 high-stakes tokens as the render. */
export function classifyHookTokens(text: string): { tok: string; tone: TokenTone }[] {
  const clean = text.replace(/[\\{}]/g, '').trim().toUpperCase()
  const words = clean.split(/\s+/).filter(Boolean)
  if (words.length === 0) return []

  const scored: { prio: number; idx: number; tone: TokenTone }[] = []
  words.forEach((tok, idx) => {
    const bare = tok.replace(/^[^\w$]+|[^\w%]+$/g, '')
    if (!bare) return
    if (RED_WORDS.has(bare)) scored.push({ prio: 3, idx, tone: 'red' })
    else if (bare.includes('$') || /\d/.test(bare)) scored.push({ prio: 2, idx, tone: 'gold' })
    else if (GOLD_WORDS.has(bare)) scored.push({ prio: 1, idx, tone: 'gold' })
  })

  scored.sort((a, b) => (b.prio - a.prio) || (a.idx - b.idx))
  const picked = new Map<number, TokenTone>()
  for (const item of scored.slice(0, 2)) picked.set(item.idx, item.tone)
  return words.map((tok, idx) => ({ tok, tone: picked.get(idx) ?? 'base' }))
}

function splitHookLines(
  tokens: { tok: string; tone: TokenTone }[],
  maxLineChars = 18
): { tok: string; tone: TokenTone }[][] {
  if (tokens.length === 0) return []
  const fullLen = tokens.reduce((acc, x) => acc + x.tok.length, 0) + tokens.length - 1
  if (tokens.length <= 2 || fullLen <= maxLineChars) return [tokens]

  let bestSplit = Math.max(1, Math.floor(tokens.length / 2))
  let bestDiff = Number.POSITIVE_INFINITY
  for (let i = 1; i < tokens.length; i++) {
    const l1 = tokens.slice(0, i).reduce((a, x) => a + x.tok.length, 0) + (i - 1)
    const l2 = tokens.slice(i).reduce((a, x) => a + x.tok.length, 0) + (tokens.length - i - 1)
    const diff = Math.abs(l1 - l2)
    if (diff < bestDiff) {
      bestDiff = diff
      bestSplit = i
    }
  }
  return [tokens.slice(0, bestSplit), tokens.slice(bestSplit)]
}

/** Live DOM rendition of PENDING burned-in text — the hook title and
 *  restyled/corrected captions — drawn over the editor video in the same
 *  place and proportions the render will burn them (ASS styles are
 *  calibrated on a 1920-tall canvas; everything here scales by
 *  boxHeight/1920, which holds for portrait and landscape alike).
 *  Shown only while those changes are pending, so users see caption style,
 *  text fixes, censoring and hooks instantly instead of waiting for the
 *  ~1 minute Update-preview render. */
export default function LiveTextOverlay({
  videoRef,
  overlay
}: {
  videoRef: React.RefObject<HTMLVideoElement>
  overlay: LiveOverlay | null
}): JSX.Element | null {
  const boxRef = useRef<HTMLDivElement>(null)
  const [box, setBox] = useState({ w: 0, h: 0 })
  const [t, setT] = useState(0) // playhead in original-clip seconds

  useEffect(() => {
    const el = boxRef.current
    if (!el) return
    const ro = new ResizeObserver(() => setBox({ w: el.clientWidth, h: el.clientHeight }))
    ro.observe(el)
    return () => ro.disconnect()
  }, [overlay === null])

  // Follow playback on rAF (timeupdate is too coarse for 1-3 word captions).
  const bakedKeep = overlay?.bakedKeep
  useEffect(() => {
    if (!overlay) return
    let raf = 0
    const tick = (): void => {
      raf = requestAnimationFrame(tick)
      const el = videoRef.current
      if (!el) return
      const tOrig = bakedToOrig(el.currentTime, bakedKeep)
      setT((prev) => (Math.abs(prev - tOrig) > 0.02 ? tOrig : prev))
    }
    raf = requestAnimationFrame(tick)
    return () => cancelAnimationFrame(raf)
  }, [videoRef, bakedKeep, overlay === null])

  if (!overlay || (!overlay.hook && !overlay.captions)) return null

  const s = box.h / 1920 // ASS & Pillow styles are calibrated at a 1920-tall canvas

  // The hook burns at 0..seconds of the FINAL cut — convert the original-
  // timeline playhead to elapsed kept-time under the current edit.
  const elapsed = overlay.keep.reduce((acc, [a, b]) => acc + Math.max(0, Math.min(t, b) - a), 0)
  const showHook = overlay.hook && overlay.hook.text && elapsed <= overlay.hook.seconds

  const line = overlay.captions?.lines.find((l) => t >= l.start && t <= l.end)
  const st = overlay.captions?.style
  // The other speaker's line, in their colour (lib/speakerTurns.ts marks it).
  const lineColor = st && line?.speaker && st.second_speaker ? st.second_speaker_color : st?.color
  const capSize = st ? Math.max(40, Math.min(140, st.font_size)) * s : 0
  const capPos: React.CSSProperties =
    st?.caption_y !== undefined
      ? { top: `${st.caption_y * 100}%`, transform: 'translateY(-50%)' }
      : st?.position === 'top'
        ? { top: 140 * s }
        : st?.position === 'middle'
          ? { top: '50%', transform: 'translateY(-50%)' }
          : { bottom: 440 * s }

  // Frosted strip over text that's ALREADY burned into the preview file, so
  // the old caption/hook doesn't ghost through behind the pending one.
  const burnedLine = overlay.burned?.lines.find((l) => t >= l.start && t <= l.end)
  const maskBand = (
    position: string,
    fontSizeAss: number,
    marginAss: number,
    burnedCaptionY?: number
  ): JSX.Element => {
    const size = Math.max(40, Math.min(140, fontSizeAss)) * s
    const band: React.CSSProperties =
      burnedCaptionY !== undefined
        ? { top: `${burnedCaptionY * 100}%`, transform: 'translateY(-50%)', height: size * 3 }
        : position === 'top'
          ? { top: Math.max(0, marginAss * s - size * 0.45), height: size * 3.1 }
          : position === 'middle'
            ? { top: '50%', transform: 'translateY(-50%)', height: size * 3 }
            : { bottom: Math.max(0, marginAss * s - size * 0.35), height: size * 3 }
    return (
      <div
        className="absolute inset-x-0"
        style={{
          ...band,
          margin: `0 ${44 * s}px`,
          borderRadius: 12 * s,
          backdropFilter: 'blur(16px)',
          background: 'rgba(0,0,0,0.35)'
        }}
      />
    )
  }

  const outline = (px: number): React.CSSProperties => ({
    WebkitTextStroke: `${Math.max(1, px)}px black`,
    textShadow: `0 ${Math.max(1, 2 * s)}px ${Math.max(2, 6 * s)}px rgba(0,0,0,0.88)`
  })

  const renderHookNode = (): JSX.Element | null => {
    if (!showHook || !overlay.hook) return null
    const styleName: HookStyle = overlay.hook.style ?? 'viral_pop'
    const lines = splitHookLines(classifyHookTokens(overlay.hook.text), 18)
    if (lines.length === 0) return null

    const palette: Record<TokenTone, string> =
      styleName === 'tiktok_card'
        ? { base: '#0F172A', red: '#FF3B30', gold: '#D97706' }
        : { base: '#FFFFFF', red: '#FF3B30', gold: '#FFE600' }

    const renderLines = (withOutline: boolean): JSX.Element[] =>
      lines.map((ln, li) => (
        <span key={li} className="block">
          {ln.map((item, wi) => (
            <span
              key={wi}
              style={{
                color: palette[item.tone],
                ...(withOutline ? outline(3.2 * s) : {})
              }}
            >
              {item.tok + (wi < ln.length - 1 ? ' ' : '')}
            </span>
          ))}
        </span>
      ))

    if (styleName === 'tiktok_card') {
      return (
        <div
          className="absolute inset-x-0 flex justify-center pointer-events-none"
          style={{ top: 70 * s, padding: `0 ${40 * s}px` }}
        >
          <p
            className="text-center font-black leading-tight"
            style={{
              fontFamily: '"Segoe UI Black", "Arial Black", sans-serif',
              fontSize: `${46 * s}px`,
              background: 'rgba(255,255,255,0.98)',
              borderRadius: `${18 * s}px`,
              padding: `${20 * s}px ${34 * s}px`,
              boxShadow: `0 ${6 * s}px ${20 * s}px rgba(0,0,0,0.38)`
            }}
          >
            {renderLines(false)}
          </p>
        </div>
      )
    }

    if (styleName === 'glass_pill') {
      return (
        <div
          className="absolute inset-x-0 flex justify-center pointer-events-none"
          style={{ top: 70 * s, padding: `0 ${40 * s}px` }}
        >
          <p
            className="text-center font-black leading-tight"
            style={{
              fontFamily: '"Segoe UI Black", "Arial Black", sans-serif',
              fontSize: `${46 * s}px`,
              background: 'rgba(10,14,22,0.83)',
              border: `${Math.max(1, 1.5 * s)}px solid rgba(255,255,255,0.23)`,
              borderRadius: `${18 * s}px`,
              padding: `${20 * s}px ${34 * s}px`,
              backdropFilter: 'blur(12px)',
              boxShadow: `0 ${6 * s}px ${22 * s}px rgba(0,0,0,0.48)`
            }}
          >
            {renderLines(false)}
          </p>
        </div>
      )
    }

    // Default: viral_pop (clean floating heavy typography, zero background rectangle)
    return (
      <div
        className="absolute inset-x-0 flex justify-center pointer-events-none"
        style={{ top: 92 * s, padding: `0 ${88 * s}px` }}
      >
        <p
          className="text-center font-black leading-tight"
          style={{
            fontFamily: '"Segoe UI Black", "Arial Black", sans-serif',
            fontSize: `${58 * s}px`
          }}
        >
          {renderLines(true)}
        </p>
      </div>
    )
  }

  return (
    <div ref={boxRef} className="absolute inset-0 z-10 pointer-events-none overflow-hidden">
      {/* masks go first so pending text draws on top of them */}
      {burnedLine &&
        overlay.burned &&
        maskBand(
          overlay.burned.style.position,
          overlay.burned.style.font_size,
          overlay.burned.style.position === 'top' ? 140 : 440,
          overlay.burned.style.caption_y
        )}
      {overlay.burnedHook &&
        elapsed <= overlay.burnedHook.seconds &&
        maskBand('top', 58, 92)}
      {renderHookNode()}
      {line && st && (
        <p
          className="absolute inset-x-0 text-center leading-snug"
          style={{
            ...capPos,
            fontFamily: st.font,
            fontSize: `${capSize}px`,
            fontWeight: 700,
            color: lineColor,
            padding: `0 ${60 * s}px`,
            ...outline(3.5 * s)
          }}
        >
          {st.highlight ? (
            // Which word is being said right now. The burn uses Whisper's
            // real word timings; the preview has only the line's span, so it
            // splits it by word length — the same fallback the burn uses for
            // hand-edited text.
            (() => {
              const words = line.text.split(/\s+/).filter(Boolean)
              const weights = words.map((w) => Math.max(1, w.length))
              const total = weights.reduce((a, b) => a + b, 0)
              const span = Math.max(0.05, line.end - line.start)
              let acc = line.start
              const bounds = weights.map((wgt) => {
                const a = acc
                acc += (span * wgt) / total
                return a
              })
              let hot = -1
              bounds.forEach((b, i) => {
                if (t >= b) hot = i
              })
              return words.map((w, i) => (
                <span key={i} style={{ color: i === hot ? st.highlight_color : lineColor }}>
                  {(st.uppercase ? w.toUpperCase() : w) + (i < words.length - 1 ? ' ' : '')}
                </span>
              ))
            })()
          ) : st.uppercase ? (
            line.text.toUpperCase()
          ) : (
            line.text
          )}
        </p>
      )}
      {overlay.captions && (
        <span className="absolute top-2 right-2 bg-black/60 text-white/80 text-[10px] px-1.5 py-0.5 rounded">
          caption preview — Apply burns it in
        </span>
      )}
    </div>
  )
}
