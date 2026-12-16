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
export function openEngineLog(dir: string): number | null {
  try {
    mkdirSync(dir, { recursive: true })
    try {
      renameSync(join(dir, 'engine.log'), join(dir, 'engine.prev.log'))
    } catch {
      // No log yet, or it is still held open: add to it this time.
    }
    const fd = openSync(join(dir, 'engine.log'), 'a')
    try {
      writeSync(fd, `\n--- ${new Date().toISOString()} Clips Kitty started the engine ---\n`)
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
