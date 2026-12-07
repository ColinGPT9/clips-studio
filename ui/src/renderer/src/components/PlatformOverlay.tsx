/** What TikTok, Instagram Reels and YouTube Shorts draw over a Short, for the
 *  layout editor's preview: the top bar, the column of buttons down the right,
 *  the name, caption and sound at the bottom.
 *
 *  Positions are on the 1080x1920 canvas, measured (September 2026) from
 *  replicas of each app's feed on a phone taller than 9:16, where the apps fill
 *  the height (kreatli.com's safe zone checkers). The icons are open-licensed
 *  sets in each app's style (below), not the apps' own artwork. The safe zones in gaming/layouts.json are drawn from the
 *  same measurements, so the face check agrees with what you see here.
 *
 *  The shapes, icons and look live in one table, ../lib/platformUi.json, which
 *  Clips Kitty Editor's Phone preview gets too (ui/src/main/editorPlatforms.ts),
 *  so the two always draw the same thing. Icons on a 24x24 grid, in each app's
 *  own style but not its artwork (which isn't licensed for reuse):
 *   - Material Icons, (c) Google, Apache License 2.0: the filled glyphs TikTok's
 *     feed uses, and YouTube's own icon family for Shorts;
 *   - Lucide, (c) Lucide Contributors (portions (c) Cole Bemis, Feather), ISC
 *     licence: the thin rounded outline style of Instagram's Reels.
 *  The notices are in third_party/icons/NOTICE.md and NOTICE. */
import platformUi from '../lib/platformUi.json'

export type Shape =
  | { k: 'icon'; icon: string; x: number; y: number; s: number; label?: string; labelY?: number }
  | { k: 'text'; x: number; y: number; size: number; text: string; bold?: boolean; dim?: boolean; anchor?: 'start' | 'middle' }
  | { k: 'circle'; x: number; y: number; r: number; ring?: boolean }
  | { k: 'square'; x: number; y: number; s: number }
  | { k: 'pill'; x: number; y: number; w: number; h: number; text: string }

export type Glyph = { d: string[]; circles: [number, number, number][]; stroke: boolean; flip: boolean }

export interface PlatformLook {
  topScrim: { top: number; height: number; from: number; to: number }
  bottomScrim: { top: number; height: number; from: number; to: number }
  opacity: number
  shadow: { dy: number; blur: number; opacity: number }
  ink: string
  chip: string
  pillInk: string
  dim: number
  labelSize: number
  labelWeight: number
  iconStroke: number
  pillTextSize: number
  pillTextWeight: number
  ringWidth: number
  squareBorder: number
  squareRadius: number
  textWeight: number
  boldWeight: number
  pillTextDy: number
}

/** The one table (platformUi.json), typed. */
export interface PlatformUiTable {
  about: string
  look: PlatformLook
  icons: Record<string, Glyph>
  shapes: Record<string, Shape[]>
}

export const PLATFORM_TABLE = platformUi as unknown as PlatformUiTable
const LOOK = PLATFORM_TABLE.look
const ICONS = PLATFORM_TABLE.icons

export const PLATFORM_UI: Record<string, Shape[]> = PLATFORM_TABLE.shapes

function IconShape({ s }: { s: Extract<Shape, { k: 'icon' }> }): JSX.Element {
  const g = ICONS[s.icon]
  const k = s.s / 24
  const paint = g.stroke
    ? { fill: 'none', stroke: LOOK.ink, strokeWidth: LOOK.iconStroke, strokeLinecap: 'round' as const, strokeLinejoin: 'round' as const }
    : { fill: LOOK.ink }
  const flip = g.flip ? ' translate(24 0) scale(-1 1)' : ''
  return (
    <g>
      <g transform={`translate(${s.x - s.s / 2} ${s.y - s.s / 2}) scale(${k})${flip}`}>
        {g.d.map((d, i) => (
          <path key={i} d={d} {...paint} />
        ))}
        {(g.circles ?? []).map(([cx, cy, r], i) => (
          <circle key={`c${i}`} cx={cx} cy={cy} r={r} {...paint} />
        ))}
      </g>
      {s.label && (
        <text x={s.x} y={s.labelY} fontSize={LOOK.labelSize} fontWeight={LOOK.labelWeight} fill={LOOK.ink} textAnchor="middle">
          {s.label}
        </text>
      )}
    </g>
  )
}

/** The app's UI over a Short, sized to the preview (pointer events pass through). */
export default function PlatformOverlay({ platform }: { platform: string }): JSX.Element | null {
  const shapes = PLATFORM_UI[platform]
  if (!shapes) return null
  return (
    <svg
      className="absolute inset-0 w-full h-full pointer-events-none"
      viewBox="0 0 1080 1920"
      preserveAspectRatio="none"
      aria-hidden="true"
      style={{ fontFamily: 'system-ui, -apple-system, Segoe UI, Roboto, sans-serif' }}
    >
      <defs>
        <linearGradient id="ui-scrim" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="black" stopOpacity={LOOK.bottomScrim.from} />
          <stop offset="1" stopColor="black" stopOpacity={LOOK.bottomScrim.to} />
        </linearGradient>
        <linearGradient id="ui-scrim-top" x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor="black" stopOpacity={LOOK.topScrim.from} />
          <stop offset="1" stopColor="black" stopOpacity={LOOK.topScrim.to} />
        </linearGradient>
        <filter id="ui-shadow" x="-10%" y="-10%" width="120%" height="120%">
          <feDropShadow dx="0" dy={LOOK.shadow.dy} stdDeviation={LOOK.shadow.blur} floodColor="black" floodOpacity={LOOK.shadow.opacity} />
        </filter>
      </defs>
      <rect x="0" y={LOOK.topScrim.top} width="1080" height={LOOK.topScrim.height} fill="url(#ui-scrim-top)" />
      <rect x="0" y={LOOK.bottomScrim.top} width="1080" height={LOOK.bottomScrim.height} fill="url(#ui-scrim)" />
      <g filter="url(#ui-shadow)" opacity={LOOK.opacity}>
        {shapes.map((s, i) => {
          if (s.k === 'icon') return <IconShape key={i} s={s} />
          if (s.k === 'text')
            return (
              <text
                key={i}
                x={s.x}
                y={s.y}
                fontSize={s.size}
                fontWeight={s.bold ? LOOK.boldWeight : LOOK.textWeight}
                fill={LOOK.ink}
                fillOpacity={s.dim ? LOOK.dim : 1}
                textAnchor={s.anchor ?? 'start'}
              >
                {s.text}
              </text>
            )
          if (s.k === 'circle')
            return (
              <circle
                key={i}
                cx={s.x}
                cy={s.y}
                r={s.r}
                fill={LOOK.chip}
                stroke={LOOK.ink}
                strokeWidth={s.ring ? LOOK.ringWidth : 0}
              />
            )
          if (s.k === 'square')
            return <rect key={i} x={s.x - s.s / 2} y={s.y - s.s / 2} width={s.s} height={s.s} rx={LOOK.squareRadius} fill={LOOK.chip} stroke={LOOK.ink} strokeWidth={LOOK.squareBorder} />
          return (
            <g key={i}>
              <rect x={s.x} y={s.y} width={s.w} height={s.h} rx={s.h / 2} fill={LOOK.ink} />
              <text x={s.x + s.w / 2} y={s.y + s.h / 2 + LOOK.pillTextDy} fontSize={LOOK.pillTextSize} fontWeight={LOOK.pillTextWeight} fill={LOOK.pillInk} textAnchor="middle">
                {s.text}
              </text>
            </g>
          )
        })}
      </g>
    </svg>
  )
}
