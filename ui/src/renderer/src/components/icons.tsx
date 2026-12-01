/** Tiny inline SVG icon set — one visual language across the editor instead
 *  of mixed-weight emoji. Stroke-based, inherits currentColor, no external
 *  dependency (the CSP blocks remote assets anyway). */

interface IconProps {
  size?: number
  className?: string
}

function base(
  props: IconProps,
  children: React.ReactNode,
  viewBox = '0 0 24 24'
): JSX.Element {
  const { size = 14, className } = props
  return (
    <svg
      width={size}
      height={size}
      viewBox={viewBox}
      fill="none"
      stroke="currentColor"
      strokeWidth={2}
      strokeLinecap="round"
      strokeLinejoin="round"
      className={`inline-block shrink-0 ${className ?? ''}`}
      aria-hidden
    >
      {children}
    </svg>
  )
}

export const Scissors = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <circle cx="6" cy="6" r="3" />
      <circle cx="6" cy="18" r="3" />
      <path d="M8.1 8.1 20 20M8.1 15.9 20 4M14.7 9.3l-2.6 2.6" />
    </>
  )

export const Undo = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <path d="M3 7v6h6" />
      <path d="M21 17a9 9 0 0 0-15-6.7L3 13" />
    </>
  )

export const Keyboard = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <rect x="2" y="6" width="20" height="12" rx="2" />
      <path d="M6 10h.01M10 10h.01M14 10h.01M18 10h.01M8 14h8" />
    </>
  )

export const TrimStart = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <path d="M4 4v16" />
      <path d="M20 12H9" />
      <path d="m13 8-4 4 4 4" />
    </>
  )

export const TrimEnd = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <path d="M20 4v16" />
      <path d="M4 12h11" />
      <path d="m11 8 4 4-4 4" />
    </>
  )

export const Trash = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <path d="M3 6h18" />
      <path d="M8 6V4a1 1 0 0 1 1-1h6a1 1 0 0 1 1 1v2" />
      <path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6" />
      <path d="M10 11v6M14 11v6" />
    </>
  )

export const Star = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <path d="M12 2l3.09 6.26L22 9.27l-5 4.87 1.18 6.88L12 17.77l-6.18 3.25L7 14.14 2 9.27l6.91-1.01L12 2z" />
  )

export const Zap = (p: IconProps = {}): JSX.Element =>
  base(p, <path d="M13 2 3 14h7l-1 8 12-13h-8l1-7z" />)

export const Ban = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <circle cx="12" cy="12" r="9" />
      <path d="m5.6 5.6 12.8 12.8" />
    </>
  )

export const Pencil = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <path d="M17 3a2.8 2.8 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5Z" />
      <path d="m15 5 4 4" />
    </>
  )

export const Badge = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <rect x="3" y="3" width="18" height="18" rx="3" />
      <circle cx="9" cy="9" r="2" />
      <path d="m21 15-4-4-8 8" />
    </>
  )

export const Rotate = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <path d="M21 12a9 9 0 1 1-2.6-6.4" />
      <path d="M21 3v5h-5" />
    </>
  )

export const Folder = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <path d="M4 20h16a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.7-.9L9.2 3.9A2 2 0 0 0 7.5 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z" />
  )

export const Refresh = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <path d="M3 12a9 9 0 0 1 15-6.7L21 8" />
      <path d="M21 3v5h-5" />
      <path d="M21 12a9 9 0 0 1-15 6.7L3 16" />
      <path d="M3 21v-5h5" />
    </>
  )

export const Palette = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <path d="M12 22a10 10 0 1 1 10-10c0 2.2-1.8 3-3 3h-2.4a2.6 2.6 0 0 0-1.9 4.4c.4.4.6.9.6 1.4a1.9 1.9 0 0 1-2 1.9z" />
      <circle cx="7.5" cy="11.5" r=".5" />
      <circle cx="10.5" cy="7.5" r=".5" />
      <circle cx="15.5" cy="7.5" r=".5" />
    </>
  )

export const Sparkle = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <path d="M12 3v0l1.9 5.1L19 10l-5.1 1.9L12 17l-1.9-5.1L5 10l5.1-1.9Z" />
      <path d="M19 15l.9 2.1L22 18l-2.1.9L19 21l-.9-2.1L16 18l2.1-.9Z" />
    </>
  )

export const Note = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <path d="M9 18V5l12-2v13" />
      <circle cx="6" cy="18" r="3" />
      <circle cx="18" cy="16" r="3" />
    </>
  )

export const Film = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <rect x="3" y="3" width="18" height="18" rx="2" />
      <path d="M7 3v18M17 3v18M3 8h4M3 16h4M17 8h4M17 16h4" />
    </>
  )

export const Chat = (p: IconProps = {}): JSX.Element =>
  base(p, <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" />)

export const Bug = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <rect x="8" y="6" width="8" height="12" rx="4" />
      <path d="M9 6a3 3 0 0 1 6 0M3 13h5M16 13h5M4 7l4 2M20 7l-4 2M4 19l4-2M20 19l-4-2" />
    </>
  )

export const Bulb = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <path d="M9 18h6M10 21h4" />
      <path d="M12 3a6 6 0 0 1 4 10.5c-.7.6-1 1.5-1 2.5h-6c0-1-.3-1.9-1-2.5A6 6 0 0 1 12 3z" />
    </>
  )

export const TrendUp = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <path d="M3 17l6-6 4 4 8-8" />
      <path d="M15 7h6v6" />
    </>
  )

export const Image = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <rect x="3" y="3" width="18" height="18" rx="2" />
      <circle cx="8.5" cy="8.5" r="1.5" />
      <path d="M21 15l-5-5-11 11" />
    </>
  )

/** YouTube publishing. A play triangle in the platform's rounded rectangle,
 *  drawn in the same stroke language as the rest of the set rather than the
 *  filled brand mark, so it sits with its neighbours in the tab strip. */
export const YouTube = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <rect x="2" y="5" width="20" height="14" rx="4" />
      <path d="M10 9.2v5.6l4.8-2.8z" />
    </>
  )

/** Fullscreen: four corners pulled out, as on a video player. */
export const Maximize = (p: IconProps = {}): JSX.Element =>
  base(p, <path d="M4 9V4h5M20 9V4h-5M4 15v5h5M20 15v5h-5" />)

/** Out of fullscreen: the corners pushed back in. */
export const Restore = (p: IconProps = {}): JSX.Element =>
  base(p, <path d="M9 4v5H4M15 4v5h5M9 20v-5H4M15 20v-5h5" />)

/** Minimise to a bar. */
export const Minimize = (p: IconProps = {}): JSX.Element => base(p, <path d="M5 18h14" />)

export const LayoutDashboard = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <rect x="3" y="3" width="8" height="9" rx="1.5" />
      <rect x="13" y="3" width="8" height="5" rx="1.5" />
      <rect x="13" y="10" width="8" height="11" rx="1.5" />
      <rect x="3" y="14" width="8" height="7" rx="1.5" />
    </>
  )

export const ListQueue = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <path d="M8 6h13M8 12h13M8 18h13" />
      <circle cx="4" cy="6" r="1" />
      <circle cx="4" cy="12" r="1" />
      <circle cx="4" cy="18" r="1" />
    </>
  )

export const RadarWatch = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <circle cx="12" cy="12" r="9" />
      <circle cx="12" cy="12" r="4" />
      <circle cx="12" cy="12" r="1" />
    </>
  )

export const Users = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <circle cx="9" cy="8" r="3.5" />
      <path d="M3 20c0-3.3 2.7-5.5 6-5.5s6 2.2 6 5.5" />
      <circle cx="17" cy="9" r="2.5" />
      <path d="M16.5 14.8c2.4.4 4.5 2 4.5 5.2" />
    </>
  )

export const MarketplaceGrid = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <rect x="3" y="3" width="7.5" height="7.5" rx="1.5" />
      <rect x="13.5" y="3" width="7.5" height="7.5" rx="1.5" />
      <rect x="3" y="13.5" width="7.5" height="7.5" rx="1.5" />
      <rect x="13.5" y="13.5" width="7.5" height="7.5" rx="1.5" />
    </>
  )

export const CpuCube = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <path d="M12 2.5 20.5 7.2v9.6L12 21.5 3.5 16.8V7.2Z" />
      <path d="M12 21.5V12M20.5 7.2 12 12 3.5 7.2" />
    </>
  )

export const SlidersCog = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <path d="M4 6h16M4 12h16M4 18h16" />
      <circle cx="9" cy="6" r="2" fill="currentColor" />
      <circle cx="15" cy="12" r="2" fill="currentColor" />
      <circle cx="10" cy="18" r="2" fill="currentColor" />
    </>
  )

export const PanelLeft = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <rect x="3" y="3" width="18" height="18" rx="2" />
      <path d="M9 3v18" />
    </>
  )

export const ChevronDown = (p: IconProps = {}): JSX.Element =>
  base(p, <path d="m6 9 6 6 6-6" />)

export const ChevronRight = (p: IconProps = {}): JSX.Element =>
  base(p, <path d="m9 6 6 6-6 6" />)

export const Check = (p: IconProps = {}): JSX.Element =>
  base(p, <path d="M20 6 9 17l-5-5" />)

export const AlertTriangle = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <path d="m10.3 3.9-8 14a2 2 0 0 0 1.7 3h16a2 2 0 0 0 1.7-3l-8-14a2 2 0 0 0-3.4 0Z" />
      <path d="M12 9v4M12 17h.01" />
    </>
  )

export const Heart = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <path d="M19.5 12.6 12 20l-7.5-7.4A4.8 4.8 0 0 1 12 6.3a4.8 4.8 0 0 1 7.5 6.3Z" />
  )

export const ExternalLink = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <path d="M15 3h6v6" />
      <path d="M10 14 21 3" />
      <path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6" />
    </>
  )

export const ShieldCheck = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10Z" />
      <path d="m9 12 2 2 4-4" />
    </>
  )

export const Layers = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <path d="m12 2 9 4.5L12 11 3 6.5 12 2Z" />
      <path d="m3 12 9 4.5 9-4.5M3 17.5 12 22l9-4.5" />
    </>
  )

export const Play = (p: IconProps = {}): JSX.Element =>
  base(p, <polygon points="6 4 20 12 6 20 6 4" />)

export const Plus = (p: IconProps = {}): JSX.Element =>
  base(p, <path d="M12 5v14M5 12h14" />)

export const Copy = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <rect x="9" y="9" width="13" height="13" rx="2" />
      <path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1" />
    </>
  )

export const Clock = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <circle cx="12" cy="12" r="9" />
      <path d="M12 7v5l3 2" />
    </>
  )

export const Download = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <path d="M12 3v12" />
      <path d="m7 10 5 5 5-5" />
      <path d="M5 21h14" />
    </>
  )

export const Sliders = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <path d="M4 21v-7M4 10V3M12 21v-9M12 8V3M20 21v-5M20 12V3" />
      <path d="M2 14h4M10 8h4M18 16h4" />
    </>
  )

export const Close = (p: IconProps = {}): JSX.Element =>
  base(p, <path d="M18 6 6 18M6 6l12 12" />)

export const Stop = (p: IconProps = {}): JSX.Element =>
  base(p, <rect x="6" y="6" width="12" height="12" rx="1.5" />)

export const LayoutFrame = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <rect x="3" y="3" width="18" height="18" rx="2" />
      <path d="M3 9h18M12 9v12" />
    </>
  )

export const TypeIcon = (p: IconProps = {}): JSX.Element =>
  base(p, <path d="M4 7V4h16v3M9 20h6M12 4v16" />)

export const SubtitlesIcon = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <rect x="2" y="5" width="20" height="14" rx="2" />
      <path d="M6 13h4M12 13h6M6 16h8M16 16h2" />
    </>
  )

export const Save = (p: IconProps = {}): JSX.Element =>
  base(
    p,
    <>
      <path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2z" />
      <polyline points="17 21 17 13 7 13 7 21" />
      <polyline points="7 3 7 8 15 8" />
    </>
  )
