/** AI Chat's microphone (components/MicButton.tsx): the pieces that are not
 *  drawing, so they can be tested without a window.
 *
 *  - The recording is made here, in the window, with the browser's own
 *    MediaRecorder (audio only). Electron lets only the app's own page have
 *    the microphone (ui/src/main/mediaPermissions.ts).
 *  - It is turned into text by the engine, on this PC, with the app's own
 *    Whisper (POST /agent/dictate, server/dictation.py). Nothing is uploaded
 *    and nothing is kept.
 *  - The words are put in the message box at the cursor for the person to
 *    check. Nothing here ever sends a message.
 */

/** The window stops a recording by itself after this long (the engine
 *  refuses much more, server/dictation.py MAX_SECONDS). */
export const RECORD_SECONDS = 120

type Translate = (text: string) => string

/** "0:07", "1:30": how long it has been listening. */
export function elapsedLabel(seconds: number): string {
  const whole = Math.max(0, Math.floor(Number.isFinite(seconds) ? seconds : 0))
  const m = Math.floor(whole / 60)
  const s = whole % 60
  return `${m}:${s < 10 ? '0' : ''}${s}`
}

/** The message box after the dictated words are put in at the cursor (or in
 *  place of the selected text), with a space either side where words would
 *  otherwise run together. `caret` is where the cursor goes: after them. */
export function insertAtCursor(
  value: string,
  words: string,
  start: number | null | undefined,
  end: number | null | undefined
): { value: string; caret: number } {
  const text = words.trim()
  const len = value.length
  const a = Math.min(Math.max(0, start ?? len), len)
  const b = Math.min(Math.max(a, end ?? a), len)
  if (!text) return { value, caret: b }
  const before = value.slice(0, a)
  const after = value.slice(b)
  const lead = before && !/\s$/.test(before) ? ' ' : ''
  const trail = after && !/^[\s.,!?;:)]/.test(after) ? ' ' : ''
  const inserted = lead + text + trail
  return { value: before + inserted + after, caret: a + lead.length + text.length }
}

/** A plain line for why the microphone could not be opened, from the
 *  error getUserMedia gave. The app's own page is always allowed by the
 *  app, so a refusal there is Windows (Settings > Privacy > Microphone). */
export function micProblem(error: unknown, t: Translate): string {
  const name = String((error as { name?: unknown } | null)?.name ?? '')
  if (name === 'NotFoundError' || name === 'DevicesNotFoundError' || name === 'OverconstrainedError') {
    return t('No microphone was found. Plug one in and try again.')
  }
  if (name === 'NotAllowedError' || name === 'PermissionDeniedError' || name === 'SecurityError') {
    return t(
      'Windows is blocking the microphone. Turn it on in Settings > Privacy > Microphone, then try again.'
    )
  }
  if (name === 'NotReadableError' || name === 'TrackStartError' || name === 'AbortError') {
    return t('The microphone could not be opened. Another app may be using it.')
  }
  if (name === 'NoMediaRecorder') return t('This window cannot record sound.')
  return t('The microphone could not be opened.')
}

/** The recording format: Opus in WebM, which Chromium records and the
 *  engine's Whisper reads. The first one the recorder supports. */
export function pickMimeType(isSupported: (type: string) => boolean): string {
  for (const type of ['audio/webm;codecs=opus', 'audio/webm', 'audio/ogg;codecs=opus']) {
    try {
      if (isSupported(type)) return type
    } catch {
      /* the next one */
    }
  }
  return ''
}

/** What a recorder needs from the window: passed in, so tests can stand in. */
export interface RecorderDeps {
  getUserMedia: (constraints: MediaStreamConstraints) => Promise<MediaStream>
  MediaRecorder?: typeof MediaRecorder
}

/** One recording in progress. `stop()` gives the recorded sound; `cancel()`
 *  drops it. Either way the microphone is let go (its light goes off). */
export interface Recording {
  stop: () => Promise<Blob>
  cancel: () => void
}

/** Opens the microphone (audio only) and starts recording. Throws what
 *  getUserMedia threw, for micProblem. */
export async function startRecording(deps: RecorderDeps): Promise<Recording> {
  const Recorder = deps.MediaRecorder
  if (!Recorder) throw Object.assign(new Error('no MediaRecorder'), { name: 'NoMediaRecorder' })
  const stream = await deps.getUserMedia({
    audio: { echoCancellation: true, noiseSuppression: true, channelCount: 1 },
    video: false
  })
  const release = (): void => stream.getTracks().forEach((track) => track.stop())
  let recorder: MediaRecorder
  try {
    const mimeType = pickMimeType((type) => Recorder.isTypeSupported(type))
    recorder = new Recorder(stream, mimeType ? { mimeType } : undefined)
  } catch (e) {
    release()
    throw e
  }
  const chunks: Blob[] = []
  recorder.ondataavailable = (e: BlobEvent): void => {
    if (e.data && e.data.size > 0) chunks.push(e.data)
  }
  recorder.start(250)
  let done = false
  return {
    stop: () =>
      new Promise<Blob>((resolve) => {
        if (done) {
          resolve(new Blob(chunks, { type: recorder.mimeType || 'audio/webm' }))
          return
        }
        done = true
        recorder.onstop = (): void => {
          release()
          resolve(new Blob(chunks, { type: recorder.mimeType || 'audio/webm' }))
        }
        try {
          recorder.stop()
        } catch {
          release()
          resolve(new Blob(chunks, { type: recorder.mimeType || 'audio/webm' }))
        }
      }),
    cancel: () => {
      if (done) return
      done = true
      recorder.onstop = null
      try {
        recorder.stop()
      } catch {
        /* already stopped */
      }
      release()
      chunks.length = 0
    }
  }
}
