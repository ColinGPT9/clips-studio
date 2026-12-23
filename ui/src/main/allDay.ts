// Running all day for watched channels and folders: the PC is kept awake while there is
// something to watch, and a dead engine is started again (index.ts asks
// `needed` and engineLog.ts restartWait).
//
// What the engine is doing comes from GET /automation, which
// ./campaignBrowser.ts asks once a minute anyway; the last answer is kept, so
// it still counts while the engine is down. Nothing here asks anything itself.
import { readFileSync, writeFileSync } from 'node:fs'
import { join } from 'node:path'

/** Electron's powerSaveBlocker, the part used here. */
export interface Blocker {
  start: (type: 'prevent-app-suspension') => number
  stop: (id: number) => unknown
}

export interface AllDay {
  /** An answer of GET /automation, or null when the engine gave none. */
  heard: (status: Record<string, unknown> | null) => void
  /** Whether channels or folders are watched, or posts or links of a campaign are left. */
  needed: () => boolean
  keepAwake: () => boolean
  setKeepAwake: (on: boolean) => boolean
  /** On the way out: the PC may sleep again. */
  release: () => void
}

/** Watching is on with at least one channel on, a watched folder is on (those
 *  have their own On/Off), or Clipto Mining has something left to do. */
export function isNeeded(status: Record<string, unknown>): boolean {
  const some = (n: unknown): boolean => typeof n === 'number' && n > 0
  return (status.enabled === true && some(status.watching)) || some(status.folders_watching) || status.clipto === true
}

export function setupAllDay(deps: { folder: string; blocker: Blocker }): AllDay {
  const file = join(deps.folder, 'awake.json')
  let on = true // Watched channels and folders are there to work on their own.
  try {
    on = JSON.parse(readFileSync(file, 'utf-8')).keepAwake !== false
  } catch {
    // Never set, or unreadable: on.
  }
  let needed = false
  let held: number | null = null
  let over = false
  const settle = (): void => {
    const want = on && needed && !over
    if (want && held === null) held = deps.blocker.start('prevent-app-suspension') // the screen may still turn off
    else if (!want && held !== null) {
      deps.blocker.stop(held)
      held = null
    }
  }
  return {
    heard: (status) => {
      if (!status) return
      needed = isNeeded(status)
      settle()
    },
    needed: () => needed,
    keepAwake: () => on,
    setKeepAwake: (next) => {
      on = next
      try {
        writeFileSync(file, JSON.stringify({ keepAwake: on }))
      } catch {
        // Not saved: it still applies until the app quits.
      }
      settle()
      return on
    },
    release: () => {
      over = true
      settle()
    }
  }
}
