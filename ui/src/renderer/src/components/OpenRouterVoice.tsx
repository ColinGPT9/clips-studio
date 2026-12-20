import { useEffect, useState } from 'react'
import { api, errorText } from '../lib/api'
import { t } from '../lib/i18n'
import { keyBoxWords, openRouterWords, priceWords, tellKeyChanged } from '../lib/openRouterVoice'
import type { VoiceEngine, VoiceMakers, VoiceStatus } from '../lib/types'

/** The OpenRouter part of Settings → Voice: its key when there is none yet,
 *  and which voice maker speaks, with about what a minute costs today.
 *
 *  The key is the one of Settings → AI, saved with that card's own routes
 *  (they check and keep it, and change no AI choice: clip picking, AI Chat
 *  and transcription stay as they are). There is never a second copy, so it
 *  is removed there, not here. With no key, the usual voice stays until the
 *  key works (the card's rule for ElevenLabs too); closing the card while
 *  the browser sign-in is open keeps the key and leaves the voice alone.
 */

const SIGN_IN_MS = 15 * 60 * 1000
const LOOK_EVERY_MS = 2000

type Run = (fn: () => Promise<VoiceStatus>, onError?: (text: string) => void) => Promise<void>

export default function OpenRouterVoice({
  row,
  usual,
  language,
  version,
  run,
  onSaved
}: {
  row: VoiceEngine
  /** OpenRouter is the saved voice already (else it becomes it with a key). */
  usual: boolean
  language: string
  version: number
  run: Run
  onSaved: () => void
}): JSX.Element {
  return (
    <div className="space-y-1.5">
      <p className="text-xs text-muted">{t('OpenRouter uses your own OpenRouter account and credits.')}</p>
      {row.has_key ? (
        <Makers row={row} language={language} version={version} run={run} />
      ) : (
        <AddKey usual={usual} run={run} onSaved={onSaved} />
      )}
    </div>
  )
}

function AddKey({ usual, run, onSaved }: { usual: boolean; run: Run; onSaved: () => void }): JSX.Element {
  const [key, setKey] = useState('')
  const [error, setError] = useState('')
  const [waiting, setWaiting] = useState(false)
  const [link, setLink] = useState('')
  const [copied, setCopied] = useState(false)

  // The key works: OpenRouter becomes the usual voice.
  const speakWithIt = async (): Promise<VoiceStatus> => {
    tellKeyChanged('voice')
    const next = await (usual ? api.voice() : api.setVoice({ engine: 'openrouter' }))
    onSaved()
    return next
  }

  const save = (): void => {
    const typed = key.trim()
    if (!typed) return
    setError('')
    void run(async () => {
      try {
        await api.putAIKey('openrouter', typed)
      } catch (e) {
        throw new Error(keyBoxWords(errorText(e)))
      }
      setKey('')
      return speakWithIt()
    }, setError)
  }

  const signIn = (): void => {
    setError('')
    api
      .connectAI('openrouter')
      .then(({ url }) => {
        setLink(url)
        setCopied(false)
        setWaiting(true)
        void window.studio.openExternal(url)
      })
      .catch((e) => setError(errorText(e)))
  }

  // Signing in ends in the browser; the key then appears in Settings → AI's
  // status (not GET /voice, which looks for the local voice apps each time).
  useEffect(() => {
    if (!waiting) return
    const started = Date.now()
    const timer = window.setInterval(() => {
      if (Date.now() - started > SIGN_IN_MS) {
        setWaiting(false)
        return
      }
      api
        .ai()
        .then((s) => {
          // Not stopped here: a change the card is busy saving would drop this
          // one. With the key this part of the card goes, and the timer with it.
          if (s.providers.find((p) => p.id === 'openrouter')?.has_key) void run(speakWithIt, setError)
        })
        .catch(() => undefined)
    }, LOOK_EVERY_MS)
    return () => window.clearInterval(timer)
  }, [waiting]) // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <>
      <div className="flex items-center gap-2 flex-wrap text-xs" role="status" aria-live="polite">
        {waiting ? (
          <>
            <span className="text-accent">{t('Waiting for you to approve Clips Kitty in your browser…')}</span>
            <button
              className="text-accent hover:underline"
              onClick={() =>
                void navigator.clipboard.writeText(link).then(
                  () => setCopied(true),
                  () => setCopied(false)
                )
              }
              title={t('For another browser, or a private window with a different OpenRouter account.')}
            >
              {copied ? t('Link copied') : t('Copy sign-in link')}
            </button>
            <button className="text-muted hover:underline" onClick={() => setWaiting(false)}>
              {t('Cancel')}
            </button>
          </>
        ) : (
          <>
            <button
              className="btn-accent !py-1 !px-3 text-xs"
              onClick={signIn}
              title={t('Opens OpenRouter in your browser. Approve Clips Kitty there: nothing to copy.')}
            >
              {t('Sign in with OpenRouter')}
            </button>
            <span className="text-muted">{t('or paste your key')}</span>
          </>
        )}
      </div>
      <label htmlFor="voice-openrouter-key" className="label block">
        {t('Your OpenRouter key')}
      </label>
      <div className="flex items-center gap-2">
        <input
          id="voice-openrouter-key"
          type="password"
          className="input flex-1 !py-1 text-sm min-w-0"
          value={key}
          placeholder={t('Paste your key here')}
          onChange={(e) => setKey(e.target.value)}
          onKeyDown={(e) => e.key === 'Enter' && save()}
          spellCheck={false}
          autoComplete="off"
          aria-label={t('Your OpenRouter key')}
          title={t('Find it in your OpenRouter account under Keys. It stays on this PC and is sent only to OpenRouter.')}
        />
        <button
          className="btn-ghost !py-1 !px-3 text-xs aria-disabled:opacity-40 aria-disabled:cursor-not-allowed"
          aria-disabled={!key.trim()}
          onClick={save}
          title={t('Checks the key with OpenRouter, then keeps it on this PC.')}
        >
          {t('Save')}
        </button>
      </div>
      {error && (
        <p className="text-xs text-red-400" role="alert">
          {t(error)}
        </p>
      )}
      <p className="text-xs text-muted">
        {usual
          ? t('Your AI settings stay as they are.')
          : t('Your voice changes to OpenRouter once the key works. Your AI settings stay as they are.')}
      </p>
    </>
  )
}

function Makers({
  row,
  language,
  version,
  run
}: {
  row: VoiceEngine
  language: string
  version: number
  run: Run
}): JSX.Element {
  const [list, setList] = useState<VoiceMakers | null>(null)
  const [error, setError] = useState('')

  useEffect(() => {
    let stale = false
    api
      .openRouterVoices()
      .then((got) => !stale && setList(got))
      .catch((e) => !stale && setError(errorText(e)))
    return () => {
      stale = true
    }
  }, [version])

  const makers = list?.models ?? []
  const chosen = makers.find((m) => m.id === row.model)
  const name = (m: { name: string; price: VoiceMakers['models'][number]['price'] }): string =>
    [m.name, priceWords(m.price)].filter(Boolean).join(' · ')
  const about = (m: VoiceMakers['models'][number]): string =>
    [t(m.licence_note), m.free && t('You get a small number of free requests a day. Each line of a voice-over uses one.')]
      .filter(Boolean)
      .join(' ')

  return (
    <>
      <p className="text-xs text-muted">{t('Same key as in Settings > AI. You can remove it there.')}</p>
      <label className="flex items-center gap-2 text-xs flex-wrap">
        <span>{t('Voice maker')}</span>
        <select
          className="input flex-1 min-w-40 !py-1 text-xs"
          value={row.model}
          onChange={(e) => {
            const picked = e.target.value
            setError('')
            void run(() => api.setVoice({ openrouter_model: picked }), (text) => setError(openRouterWords(text, language)))
          }}
          aria-label={t('Voice maker')}
          title={[
            t('About what a one-minute voice-over costs today. Other languages can differ.'),
            chosen && about(chosen)
          ]
            .filter(Boolean)
            .join(' ')}
        >
          {!chosen && (
            <option value={row.model} disabled={!!list}>
              {row.model_name}
            </option>
          )}
          {makers.map((m) => (
            <option key={m.id} value={m.id} title={about(m)}>
              {name(m)}
            </option>
          ))}
        </select>
      </label>
      {error && (
        <p className="text-xs text-red-400" role="alert">
          {t(error)}
        </p>
      )}
    </>
  )
}
