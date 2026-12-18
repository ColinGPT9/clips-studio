import { useEffect, useRef, useState } from 'react'
import { api } from '../lib/api'
import { activeLocale, languageLabel, sortByLabel, t } from '../lib/i18n'
import type { VoiceEngine, VoiceList, VoiceOption, VoiceStatus } from '../lib/types'

/** Settings → Voice: who speaks when the app speaks (a dub, and the
 *  voice-over tool in the editor's Text to speech pane).
 *
 *  The built-in voice is the default and needs nothing. Voicebox, VoiceStudio
 *  or another voice app on this PC are for people who already run one: the
 *  app never installs, starts or changes them. Everything shown here comes
 *  from the engine (GET /voice, GET /voice/voices), which is also the only
 *  thing that ever talks to a voice app; this window never does.
 *
 *  ElevenLabs is a paid service on the person's own key: the key is typed
 *  here, checked with ElevenLabs by the engine and kept on this PC; this
 *  window only ever learns whether one is saved and its last four
 *  characters. The card says plainly that it is paid from their account.
 *  Choosing ElevenLabs before a key is saved only opens the key box: the
 *  usual voice (and the dubs) stay as they are until the key is saved and
 *  ElevenLabs accepts it, then ElevenLabs becomes the usual voice.
 *
 *  Explanations are tooltips. The one line of text is whether the chosen
 *  voice app can be reached, in the engine's own words.
 *
 *  Keyboard: no control here is disabled while a change is being saved. A
 *  browser drops the focus of a control that becomes disabled, which would
 *  stop the arrow keys after one step and send a screen reader to the top of
 *  the page. A second change made while one is still being saved is ignored
 *  instead (the card says it is busy with aria-busy).
 */

const TIP: Record<VoiceEngine['id'], string> = {
  builtin: 'Speaks on this PC. Nothing to install or open.',
  voicebox: 'Uses the voices you made in your own Voicebox app. Voicebox has to be open.',
  voicestudio: 'Uses the voices of your own VoiceStudio app. VoiceStudio has to be open.',
  custom: 'Uses another voice app that runs on this PC. Enter its address below.',
  elevenlabs: 'Uses ElevenLabs with your own key. A paid service: it uses your own ElevenLabs account and credits.'
}

function message(e: unknown): string {
  return e instanceof Error ? e.message : String(e)
}

/** The engine's ElevenLabs lines say where to fix things ("in Settings >
 *  Voice"), which is this card: here they say it in the card's own words,
 *  pointing at the key box below. Any other line is the engine's own. */
export function hereWording(line: string): string {
  if (line.startsWith('Add your ElevenLabs key')) return 'Paste your ElevenLabs key below.'
  if (line.startsWith('ElevenLabs did not accept your key')) return 'ElevenLabs did not accept your key. Paste it again below.'
  return line
}

function optionLabel(v: VoiceOption): string {
  return [
    v.name,
    v.country,
    v.quality,
    v.commercial_ok === false && t('not for monetised videos'),
    v.ready === false && t('not downloaded in Voicebox')
  ]
    .filter(Boolean)
    .join(' · ')
}

export default function VoiceCard(): JSX.Element {
  const [status, setStatus] = useState<VoiceStatus | null>(null)
  const [list, setList] = useState<VoiceList | null>(null)
  const [language, setLanguage] = useState(() => activeLocale())
  const [address, setAddress] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [player, setPlayer] = useState('')
  const [elKey, setElKey] = useState('')
  const [elNote, setElNote] = useState('')
  const [elModels, setElModels] = useState<{ id: string; name: string }[]>([])
  // ElevenLabs was chosen while no key is saved: the key box shows, and the
  // usual voice is kept until a key is saved and works.
  const [elPending, setElPending] = useState(false)
  // Why the key was not saved, shown right under the key box.
  const [keyError, setKeyError] = useState('')
  // Bumped after every change, so the voice list follows it.
  const [version, setVersion] = useState(0)
  const card = useRef<HTMLDivElement>(null)
  // The same as `busy`, readable at once by a second key press.
  const working = useRef(false)

  /** Start a change, unless one is running. */
  const begin = (): boolean => {
    if (working.current) return false
    working.current = true
    setBusy(true)
    setError('')
    return true
  }

  /** Finish a change. When the control that had the focus is gone ("Check
   *  again" leaves with its line), the focus goes to the chosen voice app
   *  rather than to the top of the page. */
  const end = (focused: Element | null): void => {
    working.current = false
    setBusy(false)
    requestAnimationFrame(() => {
      const box = card.current
      if (!box || !focused || focused.isConnected || document.activeElement !== document.body) return
      box.querySelector<HTMLInputElement>('input[type="radio"]:checked')?.focus()
    })
  }

  const run = async (fn: () => Promise<VoiceStatus>, onError: (text: string) => void = setError): Promise<void> => {
    if (!begin()) return
    const focused = card.current?.contains(document.activeElement) ? document.activeElement : null
    setError('')
    try {
      const next = await fn()
      setStatus(next)
      setAddress(next.settings.custom_address)
      setVersion((n) => n + 1)
    } catch (e) {
      onError(message(e))
    } finally {
      end(focused)
    }
  }

  useEffect(() => {
    void run(() => api.voice())
  }, []) // eslint-disable-line react-hooks/exhaustive-deps

  const builtin = status?.engines.find((e) => e.id === 'builtin')
  // Every language a voice here can speak. A voice app does not say which
  // languages its voices speak, so it is offered the same list.
  // Named and sorted in the app's language (lib/languageNames.ts).
  const languages = sortByLabel([
    ...new Set(['en', ...(builtin?.kokoro?.languages ?? []), ...(builtin?.piper?.languages ?? [])])
  ])
  const shown = languages.includes(language) ? language : 'en'

  useEffect(() => {
    if (!status) return
    let stale = false
    api
      .voiceList(shown)
      .then((got) => !stale && setList(got))
      .catch((e) => {
        if (stale) return
        setList(null)
        setError(message(e))
      })
    return () => {
      stale = true
    }
  }, [status === null, shown, version]) // eslint-disable-line react-hooks/exhaustive-deps

  if (!status) {
    return (
      <div className="card text-sm text-muted" aria-label={t('Voice')}>
        {error ? t(error) : t('Loading…')}
      </div>
    )
  }

  const chosen = status.engines.find((e) => e.id === status.engine)
  const eleven = status.engines.find((e) => e.id === 'elevenlabs')

  // The ElevenLabs part of the card shows while ElevenLabs is the usual
  // voice, or while it was chosen and waits for its key.
  const elShown = !!eleven && (status.engine === 'elevenlabs' || elPending)
  const saveKey = (): void => {
    const key = elKey.trim()
    if (!key) return
    setKeyError('')
    void run(async () => {
      let next: VoiceStatus = await api.setElevenLabsKey(key)
      const note = (next as VoiceStatus & { message?: string }).message ?? ''
      setElKey('')
      setElNote(note)
      // Chosen before the key was saved: ElevenLabs becomes the usual voice
      // only now, with a key that ElevenLabs accepted.
      if (elPending && next.engine !== 'elevenlabs') next = await api.setVoice({ engine: 'elevenlabs' })
      setElPending(false)
      return next
    }, (text) => setKeyError(text))
  }
  const removeKey = (): void => {
    setElNote('')
    setKeyError('')
    void run(() => api.removeElevenLabsKey())
  }
  const loadModels = (): void => {
    api
      .elevenLabsModels()
      .then((got) => setElModels(got.models))
      .catch((e) => setError(message(e)))
  }
  const voices = list?.voices ?? []
  const selected = voices.find((v) => v.id === list?.default)
  // Whether the chosen voice can speak right now, in the engine's words
  // ("Open Voicebox to use it."). Empty when it can. ElevenLabs' line is
  // shown under its key box instead, in the card's own words.
  const line = list?.message || chosen?.message || ''
  const elLine = status.engine === 'elevenlabs' ? hereWording(line) : ''
  const shownLine = status.engine === 'elevenlabs' ? '' : line
  const paidSample = status.engine === 'elevenlabs'

  const unchanged = address.trim() === status.settings.custom_address
  const saveAddress = (): void => {
    if (!unchanged) void run(() => api.setVoice({ custom_address: address.trim() }))
  }

  const hear = async (): Promise<void> => {
    if (!begin()) return
    try {
      setPlayer(await api.voiceSample(shown, list?.default))
    } catch (e) {
      setPlayer('')
      setError(message(e))
    } finally {
      end(null)
    }
  }

  return (
    <div ref={card} className="card space-y-3" aria-label={t('Voice')} aria-busy={busy}>
      <h3 className="font-semibold">{t('Voice')}</h3>

      <div className="space-y-1.5" role="radiogroup" aria-label={t('Voice')}>
        {status.engines.map((e) => (
          <label
            key={e.id}
            className="flex items-center gap-2 text-sm cursor-pointer"
            title={[t(TIP[e.id]), e.licence_note && t(e.licence_note)].filter(Boolean).join(' ')}
          >
            <input
              type="radio"
              name="voice-engine"
              className="size-4 accent-[#38BDF8] shrink-0"
              checked={elPending ? e.id === 'elevenlabs' : status.engine === e.id}
              title={[t(TIP[e.id]), e.licence_note && t(e.licence_note)].filter(Boolean).join(' ')}
              onChange={() => {
                if (working.current) return
                setPlayer('')
                setKeyError('')
                // ElevenLabs with no key saved: only the key box opens. The
                // usual voice changes once a key is saved and works.
                if (e.id === 'elevenlabs' && !e.has_key) {
                  setElPending(true)
                  return
                }
                setElPending(false)
                void run(() => api.setVoice({ engine: e.id }))
              }}
            />
            <span>{t(e.name)}</span>
            {e.optional && e.ready && <span className="text-[11px] text-success">● {t('Ready')}</span>}
          </label>
        ))}
      </div>

      {status.engine === 'custom' && (
        <div className="flex items-center gap-2">
          <input
            className="input flex-1 !py-1 text-sm min-w-0"
            value={address}
            placeholder="http://127.0.0.1:8880"
            onChange={(e) => setAddress(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && saveAddress()}
            spellCheck={false}
            autoComplete="off"
            aria-label={t("Your voice app's address")}
            title={t('The address your voice app shows. It has to be on this PC.')}
          />
          <button
            className="btn-ghost !py-1 !px-3 text-xs aria-disabled:opacity-40 aria-disabled:cursor-not-allowed"
            aria-disabled={unchanged}
            onClick={saveAddress}
          >
            {t('Save')}
          </button>
        </div>
      )}

      {shownLine && (
        <p className="text-xs text-warn flex items-center gap-2 flex-wrap" role="status" aria-live="polite">
          <span>{t(shownLine)}</span>
          {chosen?.optional && !chosen.cloud && (
            <button className="text-accent hover:underline" onClick={() => void run(() => api.voice())}>
              {t('Check again')}
            </button>
          )}
        </p>
      )}

      {elShown && eleven && (
        <div className="space-y-1.5">
          <p className="text-xs text-muted">{t('ElevenLabs is a paid service. It uses your own ElevenLabs account and credits.')}</p>
          {elPending && (
            <p className="text-xs text-muted" role="status" aria-live="polite">
              {t('Paste your ElevenLabs key below. Your voice changes to ElevenLabs once the key works.')}
            </p>
          )}
          <label htmlFor="voice-elevenlabs-key" className="label block">
            {t('Your ElevenLabs key')}
          </label>
          <div className="flex items-center gap-2">
            <input
              id="voice-elevenlabs-key"
              type="password"
              className="input flex-1 !py-1 text-sm min-w-0"
              value={elKey}
              placeholder={eleven.has_key ? `${t('Key ending')} ••••${eleven.key_tail || ''}` : t('Paste your key here')}
              onChange={(e) => setElKey(e.target.value)}
              onKeyDown={(e) => e.key === 'Enter' && saveKey()}
              spellCheck={false}
              autoComplete="off"
              aria-label={t('Your ElevenLabs key')}
              title={t('Find it in your ElevenLabs account under API keys. It stays on this PC and is sent only to ElevenLabs.')}
            />
            <button
              className="btn-ghost !py-1 !px-3 text-xs aria-disabled:opacity-40 aria-disabled:cursor-not-allowed"
              aria-disabled={!elKey.trim()}
              onClick={saveKey}
              title={t('Checks the key with ElevenLabs, then keeps it on this PC.')}
            >
              {t('Save')}
            </button>
            {eleven.has_key && (
              <button
                className="btn-ghost !py-1 !px-3 text-xs"
                onClick={removeKey}
                title={t('Removes the key from this PC.')}
              >
                {t('Remove')}
              </button>
            )}
          </div>
          {keyError && (
            <p className="text-xs text-red-400" role="alert">
              {t(hereWording(keyError))}
            </p>
          )}
          {!keyError && elLine && !elPending && (
            <p className="text-xs text-warn" role="status" aria-live="polite">
              {t(elLine)}
            </p>
          )}
          <div role="status" aria-live="polite">
            {eleven.has_key && (
              <p className="text-xs text-success">
                {t('Key ending')} ••••{eleven.key_tail || ''}
                {elNote && <span className="text-muted"> · {t(elNote)}</span>}
              </p>
            )}
          </div>
          {eleven.has_key && (
            <label
              className="flex items-center gap-2 text-xs"
              title={t('The ElevenLabs model that speaks. Their default suits long voice-overs.')}
            >
              <span>{t('Model')}</span>
              <select
                className="input !w-auto !py-1 text-xs"
                value={status.settings.elevenlabs_model || 'eleven_multilingual_v2'}
                onFocus={() => elModels.length === 0 && loadModels()}
                onChange={(e) => void run(() => api.setVoice({ elevenlabs_model: e.target.value }))}
                aria-label={t('ElevenLabs model')}
              >
                {(elModels.length ? elModels : [{ id: status.settings.elevenlabs_model || 'eleven_multilingual_v2',
                  name: status.settings.elevenlabs_model || 'Eleven Multilingual v2' }]).map((m) => (
                  <option key={m.id} value={m.id}>
                    {m.name}
                  </option>
                ))}
              </select>
            </label>
          )}
        </div>
      )}

      {chosen?.optional && !chosen.cloud && (
        <label
          className="flex items-center gap-2 text-xs cursor-pointer"
          title={t(
            'Off: the job stops and says why, so you never get a different voice than the one you picked. On: the built-in voice speaks instead.'
          )}
        >
          <input
            type="checkbox"
            checked={status.settings.fallback_to_builtin}
            onChange={(e) => void run(() => api.setVoice({ fallback_to_builtin: e.target.checked }))}
          />
          <span>{t('Use the built-in voice when it is closed')}</span>
        </label>
      )}

      <div className="space-y-1.5">
        <p className="label" title={t('The voice that speaks when you have not picked another one. One for each language.')}>
          {t('Default voice')}
        </p>
        <div className="flex items-center gap-2 flex-wrap text-xs">
          <select
            className="input !w-auto !py-1 text-xs"
            value={shown}
            onChange={(e) => {
              setPlayer('')
              setList(null)
              setLanguage(e.target.value)
            }}
            aria-label={t('Language')}
          >
            {languages.map((code) => (
              <option key={code} value={code}>
                {languageLabel(code)}
              </option>
            ))}
          </select>
          <select
            className="input flex-1 min-w-40 !py-1 text-xs"
            value={list?.default ?? ''}
            disabled={voices.length === 0}
            onChange={(e) => {
              if (working.current) return
              setPlayer('')
              void run(() => api.setVoice({ voices: { [shown]: e.target.value } }))
            }}
            aria-label={t('Default voice')}
          >
            {voices.length === 0 && <option value="">{list ? t('No voices') : t('Loading…')}</option>}
            {voices.map((v) => (
              <option key={v.id} value={v.id} disabled={v.ready === false}>
                {optionLabel(v)}
              </option>
            ))}
          </select>
          <button
            className="px-2 py-1 rounded-md bg-raised text-muted hover:text-ink disabled:opacity-50"
            disabled={voices.length === 0}
            onClick={() => void hear()}
            title={paidSample ? t('Uses a few ElevenLabs credits the first time you hear each voice.') : undefined}
          >
            ▶ {t('Hear this voice')}
          </button>
        </div>
        {selected?.commercial_ok === false && (
          <span
            className="inline-block text-[10px] font-semibold uppercase tracking-wide rounded px-1.5 py-0.5 bg-raised text-muted"
            title={t("This voice's licence does not allow videos that earn money.")}
          >
            {t('not for monetised videos')}
          </span>
        )}
        {player && (
          <audio
            key={player}
            src={player}
            controls
            autoPlay
            className="h-8 w-full"
            onError={() => setError(t('That voice could not be played.'))}
          />
        )}
      </div>

      {error && (
        <p className="text-xs text-red-400" role="alert">
          {t(error)}
        </p>
      )}
    </div>
  )
}
