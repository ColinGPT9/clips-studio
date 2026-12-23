import { appendFileSync, mkdirSync, openSync, renameSync, writeSync } from 'node:fs'
import { join } from 'node:path'

/** The engine's log: <data>/logs/engine.log, beside ollama.log.
 *
 *  The installed engine used to start with its output thrown away, so when
 *  it died before answering (#272, #341) nothing anywhere said why. Its
 *  stderr goes here now: Python's start-up tracebacks and uvicorn's own
 *  errors, such as a port it can't bind. Not its stdout, where uvicorn writes
 *  a line for every request it serves.
 *
 *  Each start keeps the run before as engine.prev.log and begins a new log,
 *  so the two files only ever hold two runs. If the old log can't be moved
 *  (an engine left over from a crash may still hold it open), this run is
 *  added to it instead. Returns null when no log can be opened, and the
 *  engine then starts with its output thrown away, as it always used to. */
export function openEngineLog(dir: string, restart = false): number | null {
  try {
    mkdirSync(dir, { recursive: true })
    // A restart after an early exit (see shouldRestartEngine) adds to this
    // run's log: moving it aside would put the crash that caused the restart
    // where the run before it was, and lose that one.
    if (!restart) {
      try {
        renameSync(join(dir, 'engine.log'), join(dir, 'engine.prev.log'))
      } catch {
        // No log yet, or it is still held open: add to it this time.
      }
    }
    const fd = openSync(join(dir, 'engine.log'), 'a')
    try {
      const what = restart ? 'restarted the engine' : 'started the engine'
      writeSync(fd, `\n--- ${new Date().toISOString()} Clips Kitty ${what} ---\n`)
    } catch {
      // Only a marker between runs; the log works without it.
    }
    return fd
  } catch {
    return null
  }
}

/** Add a line of the app's own to the engine's log, such as how it exited. */
export function noteEngineLog(dir: string, line: string): void {
  try {
    appendFileSync(join(dir, 'engine.log'), `${line}\n`)
  } catch {
    // Only a note; the console has it too.
  }
}

/** Add a line of the app's own to Ollama's log (ollama.log in the same
 *  folder), such as the bundled runtime failing to start or how it exited.
 *  Until now only the console had those, which an installed app never shows. */
export function noteOllamaLog(dir: string, line: string): void {
  try {
    appendFileSync(join(dir, 'ollama.log'), `${line}\n`)
  } catch {
    // Only a note; the console has it too.
  }
}

/** How soon after starting an exit counts as the engine dying on start-up. */
export const EARLY_EXIT_MS = 30_000

/** Should an engine that just exited be started again?
 *
 *  Only once, only for a failure (a non-zero code), and only when it died
 *  within EARLY_EXIT_MS of starting: something passing at start-up, such as
 *  a port still held by an engine left over from a crash, or an antivirus
 *  scan holding the files (#341). An engine that ran for a while and then
 *  stopped is not restarted, and neither is one this app stopped itself or
 *  that has already had its one restart, so this can never loop. */
export function shouldRestartEngine(exit: {
  code: number | null
  ranMs: number
  restarted: boolean
  stopping: boolean
}): boolean {
  if (exit.stopping || exit.restarted) return false
  if (exit.code === null || exit.code === 0) return false
  // 78: its data folder is missing or holds another library (main.py). A
  // restart can't fix that; the page says what to do instead.
  if (exit.code === 78) return false
  return exit.ranMs >= 0 && exit.ranMs < EARLY_EXIT_MS
}

/** Seconds before each new start of an engine that stopped while channels are
 *  watched. The last one repeats. */
export const REVIVE_AFTER_S: readonly number[] = [5, 15, 60, 300, 900]
/** An engine that ran this long was fine: the waits begin at the first again. */
export const GOOD_RUN_MS = 10 * 60_000

/** While channels are watched the PC may stand alone for days, so an engine
 *  that stopped, whatever way, is started again: how many seconds from now, or
 *  null when it isn't. `tries` is how often that was done since its last good
 *  run. Not one this app stopped itself, nor one whose files are missing. */
export function restartWait(exit: {
  code: number | null
  ranMs: number
  tries: number
  stopping: boolean
  needed: boolean
}): number | null {
  if (exit.stopping || !exit.needed || exit.code === 78) return null
  return REVIVE_AFTER_S[Math.min(exit.ranMs >= GOOD_RUN_MS ? 0 : exit.tries, REVIVE_AFTER_S.length - 1)]
}
