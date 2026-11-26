/** Where Clips Kitty Editor's native window goes: the Editor page's area, in
 *  physical pixels.
 *
 *  The editor is a child window of another program laid over the page, so
 *  nothing of the app can be drawn over it. Its edges are rounded inwards:
 *  at 125% or 150% screen scale it can come out one device pixel short of
 *  the area, never one pixel over the Ask Clips Kitty panel's edge (its drag
 *  handle) beside the page, or the strip above it.
 *
 *  No imports, so tests run it with plain Node.
 */

export interface AreaRect {
  left: number
  top: number
  right: number
  bottom: number
}

export interface PhysicalRect {
  x: number
  y: number
  width: number
  height: number
}

/** The area's CSS rectangle at a device pixel ratio, in whole device pixels
 *  inside it: left and top rounded up, right and bottom rounded down. A
 *  hair of floating-point noise (an exact edge computed as 999.9999998) is
 *  not taken for a fraction of a pixel. */
export function areaToPhysical(r: AreaRect, dpr: number): PhysicalRect {
  const scale = Number.isFinite(dpr) && dpr > 0 ? dpr : 1
  const up = (v: number): number => Math.ceil(v * scale - 1e-6)
  const down = (v: number): number => Math.floor(v * scale + 1e-6)
  const x = up(r.left)
  const y = up(r.top)
  return {
    x,
    y,
    width: Math.max(1, down(r.right) - x),
    height: Math.max(1, down(r.bottom) - y)
  }
}

/** Runs `fn` at most once every `ms`: the first call at once, the calls in
 *  between folded into one at the end, so the last change is always sent.
 *  A drag of the panel's edge then moves the editor about 30 times a second
 *  instead of on every pointer move. `cancel` drops a pending call. */
export function throttled(
  fn: () => void,
  ms: number,
  clock: { now: () => number; later: (run: () => void, wait: number) => unknown; clear: (id: unknown) => void } = {
    now: () => Date.now(),
    later: (run, wait) => setTimeout(run, wait),
    clear: (id) => clearTimeout(id as ReturnType<typeof setTimeout>)
  }
): { (): void; cancel: () => void } {
  let last = -Infinity
  let pending: unknown = null
  const run = (): void => {
    pending = null
    last = clock.now()
    fn()
  }
  const call = (): void => {
    if (pending !== null) return
    const wait = last + ms - clock.now()
    if (wait <= 0) run()
    else pending = clock.later(run, wait)
  }
  call.cancel = (): void => {
    if (pending !== null) clock.clear(pending)
    pending = null
  }
  return call
}
