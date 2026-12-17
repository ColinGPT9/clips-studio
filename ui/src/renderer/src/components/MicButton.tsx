import { useEffect, useRef, useState } from 'react'
import { api } from '../lib/api'
import { elapsedLabel, micProblem, RECORD_SECONDS, startRecording, type Recording } from '../lib/dictation'
import { t } from '../lib/i18n'
import { Mic } from './icons'

type MicState = 'idle' | 'opening' | 'listening' | 'working'

/** AI Chat's microphone, beside the message box: click to start, click
 *  again (or Esc) to stop. While it listens it says so, and for how long.
 *  The words come back from the app's own Whisper on this PC (lib/dictation)
 *  and go to `onText`, which puts them in the box. It never sends anything:
 *  the person reads the words and presses Ask. `onNote` shows a plain line
 *  when something went wrong ('' clears it). */
export default function MicButton({
  disabled,
  onText,
  onNote
}: {
  disabled?: boolean
  onText: (text: string) => void
  onNote: (text: string) => void
}): JSX.Element {
  const [state, setState] = useState<MicState>('idle')
  const [seconds, setSeconds] = useState(0)
  const recording = useRef<Recording | null>(null)
  const startedAt = useRef(0)
  const alive = useRef(true)

  useEffect(() => {
    alive.current = true
    return () => {
      // Leaving the page or closing the panel: the microphone is let go and
      // the recording dropped.
      alive.current = false
      recording.current?.cancel()
      recording.current = null
    }
  }, [])

  const stop = async (): Promise<void> => {
    const now = recording.current
    if (!now) return
    recording.current = null
    setState('working')
    try {
      const audio = await now.stop()
      if (audio.size === 0) {
        if (alive.current) onNote(t('Nothing was recorded. Try again.'))
        return
      }
      const text = await api.dictate(audio)
      if (!alive.current) return
      if (text.trim()) onText(text.trim())
      else onNote(t('No words were heard. Try again a little closer to the microphone.'))
    } catch (e) {
      if (alive.current) onNote((e as Error).message || t('The words could not be worked out. Try again.'))
    } finally {
      if (alive.current) setState('idle')
    }
  }

  const start = async (): Promise<void> => {
    onNote('')
    setState('opening')
    try {
      const media = navigator.mediaDevices
      if (!media?.getUserMedia) throw Object.assign(new Error('no microphone'), { name: 'NotFoundError' })
      const rec = await startRecording({
        getUserMedia: (c) => media.getUserMedia(c),
        MediaRecorder: typeof MediaRecorder === 'undefined' ? undefined : MediaRecorder
      })
      if (!alive.current) {
        rec.cancel()
        return
      }
      recording.current = rec
      startedAt.current = Date.now()
      setSeconds(0)
      setState('listening')
    } catch (e) {
      if (!alive.current) return
      setState('idle')
      onNote(micProblem(e, t))
    }
  }

  // The clock while listening, and the stop at the limit.
  useEffect(() => {
    if (state !== 'listening') return
    const tick = setInterval(() => {
      const s = (Date.now() - startedAt.current) / 1000
      setSeconds(s)
      if (s >= RECORD_SECONDS) void stop()
    }, 250)
    return () => clearInterval(tick)
  }, [state])

  // Esc stops, like a second click.
  useEffect(() => {
    if (state !== 'listening') return
    const onKey = (e: KeyboardEvent): void => {
      if (e.key !== 'Escape') return
      e.preventDefault()
      e.stopPropagation()
      void stop()
    }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  }, [state])

  const listening = state === 'listening'
  const label = listening
    ? t('Stop listening and put the words in the box (Esc)')
    : state === 'working'
      ? t('Turning your words into text…')
      : t('Speak instead of typing. The words stay on your PC.')

  return (
    <button
      type="button"
      className={`btn-ghost !px-2 !py-1 shrink-0 inline-flex items-center gap-1.5 ${
        listening ? '!text-red-400 border border-red-400/60' : ''
      }`}
      aria-label={label}
      aria-pressed={listening}
      title={label}
      data-chat-mic
      data-state={state}
      disabled={(disabled && !listening) || state === 'opening' || state === 'working'}
      onClick={() => void (listening ? stop() : start())}
    >
      {listening && <span className="h-2 w-2 rounded-full bg-red-500 animate-pulse" aria-hidden />}
      <Mic size={16} />
      {listening && (
        <span className="text-xs tabular-nums">
          {t('Listening')} {elapsedLabel(seconds)}
        </span>
      )}
      {state === 'working' && <span className="text-xs">{t('Writing…')}</span>}
    </button>
  )
}
