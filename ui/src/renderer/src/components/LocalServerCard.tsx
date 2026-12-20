import { useCallback, useEffect, useId, useRef, useState } from 'react'
import { AI_CHANGED, LOCAL_SERVER_HINT, OPEN_LOCAL_SERVER, tellAIChanged as tellTheApp } from '../lib/aiSetup'
import { api } from '../lib/api'
import { t } from '../lib/i18n'
import type { LocalServerTest, LocalServerView } from '../lib/types'

// tellTheApp: the sidebar and AI Chat (docked beside Settings) re-check. What
// AI Chat can do depends on the address, the key and the last Test too.

/** The Test that is running, and the address it is about. Kept outside the
 *  section, so leaving Settings and coming back shows it and its answer. */
let running: { at: string; answer: Promise<LocalServerTest> } | null = null

function message(e: unknown): string {
  return t(e instanceof Error ? e.message : String(e))
}

/** Settings > Advanced settings > Local server (LM Studio and others), #363.
 *  An AI app the person already runs on this PC or their home network. Closed
 *  by default: the normal setup is Ollama in the AI card, and nothing here
 *  changes until the switch is turned on. Clips Kitty installs, downloads and
 *  starts nothing: it only connects. The engine makes every request. */
export default function LocalServerCard(): JSX.Element {
  const [open, setOpen] = useState(false)
  const [view, setView] = useState<LocalServerView | null>(null)
  const [address, setAddress] = useState('')
  const [models, setModels] = useState<{ id: string; name: string }[]>([])
  const [listError, setListError] = useState('')
  // The saved model is not one this server lists (the address was changed).
  const [notice, setNotice] = useState('')
  // Some of its models have names the app can't use.
  const [note, setNote] = useState('')
  const [needsKey, setNeedsKey] = useState(false)
  const [key, setKey] = useState('')
  // The saved key was for the address before this one, so the engine forgot it.
  const [keyGone, setKeyGone] = useState(false)
  const [error, setError] = useState('')
  // A refused address: said right under the field, and what was typed stays
  // there to be fixed. Nothing else runs on the old address meanwhile.
  const [addressError, setAddressError] = useState('')
  const [busy, setBusy] = useState(false)
  const [testing, setTesting] = useState(false)
  const [result, setResult] = useState<LocalServerTest | null>(null)
  const ref = useRef<HTMLDivElement>(null)
  // The address being saved. Leaving the field saves it, often by clicking
  // the next thing (Test), so nothing is switched off while it saves: that
  // lost the click. What was clicked waits for the save instead.
  const saving = useRef<Promise<void>>(Promise.resolve())
  // The address last refused, while it is still what the field holds.
  const refused = useRef<string | null>(null)
  /** Waits for an address being saved. False while the field holds a refused
   *  address: a click was meant for the address typed, not for the old one,
   *  and the refusal must stay on screen until the typo is fixed. */
  const addressSaved = async (): Promise<boolean> => {
    await saving.current
    return refused.current === null
  }
  const ids = useId()
  const addressHelp = `${ids}-address-help`
  const addressProblem = `${ids}-address-problem`
  const switchHelp = `${ids}-switch-help`

  // Every control is switched off while a save runs, and a switched-off
  // control loses the keyboard focus to the page. It goes back to the control
  // it was on, so the focus ring and a screen reader keep their place.
  const focusBack = useRef<HTMLElement | null>(null)

  // The address last shown from the engine. `load` also runs on every
  // AI_CHANGED, and must not undo an address being typed or a ticked box.
  const shown = useRef('')
  const load = useCallback(async () => {
    try {
      const next = await api.localServer()
      const before = shown.current
      shown.current = next.address
      setView(next)
      setAddress((typed) => (typed.trim() === before ? next.address : typed))
      if (next.has_key) setNeedsKey(true)
    } catch {
      // an engine without the feature: nothing to show
    }
  }, [])

  // An address where nothing runs takes seconds to say so: its late answer
  // must not empty the list of the address saved since.
  const asked = useRef(0)
  const refreshModels = useCallback(async () => {
    if (!(await addressSaved())) return
    const mine = ++asked.current
    setListError('')
    setNotice('')
    setNote('')
    try {
      const listed = await api.localServerModels()
      if (mine !== asked.current) return
      setModels(listed.models)
      setNotice(listed.notice ? t(listed.notice) : '')
      setNote(listed.note ? t(listed.note) : '')
    } catch (e) {
      if (mine !== asked.current) return
      setModels([])
      setListError(message(e))
      // A green Test is about a server that answered then: not beside "Couldn't reach".
      setResult((was) => (was?.ok ? null : was))
    }
  }, [])

  useEffect(() => {
    void load()
    const follow = (): void => void load()
    const reveal = (): void => {
      try {
        sessionStorage.removeItem(LOCAL_SERVER_HINT)
      } catch {
        // nothing to clear
      }
      setOpen(true)
      setTimeout(() => ref.current?.scrollIntoView({ behavior: 'smooth', block: 'center' }), 50)
    }
    window.addEventListener(AI_CHANGED, follow)
    window.addEventListener(OPEN_LOCAL_SERVER, reveal)
    try {
      if (sessionStorage.getItem(LOCAL_SERVER_HINT)) reveal()
    } catch {
      // storage unavailable: Settings still opens, just with the section closed
    }
    return () => {
      window.removeEventListener(AI_CHANGED, follow)
      window.removeEventListener(OPEN_LOCAL_SERVER, reveal)
    }
  }, [load])

  useEffect(() => {
    if (open && view) void refreshModels()
    // Only when opened, or when the saved address or model changes.
  }, [open, view?.address, view?.model])

  useEffect(() => {
    if (busy) return
    const was = focusBack.current
    focusBack.current = null
    const now = document.activeElement
    if (was && was.isConnected && (!now || now === document.body)) was.focus()
  }, [busy])

  const run = async (fn: () => Promise<LocalServerView | null>, always = false): Promise<boolean> => {
    const had = document.activeElement
    if (had instanceof HTMLElement && ref.current?.contains(had)) focusBack.current = had
    setBusy(true)
    try {
      if (!(await addressSaved()) && !always) return false
      setError('')
      const next = await fn()
      if (next) setView(next)
      return true
    } catch (e) {
      setError(message(e))
      return false
    } finally {
      setBusy(false)
    }
  }

  const sent = useRef<string | null>(null)
  const saveAddress = (): void => {
    const value = address.trim()
    // Enter saves, and leaving the field after it must not save again.
    // A refused address is said once; leaving the field again doesn't resend it.
    if (!view || value === view.address || value === sent.current || value === refused.current) return
    sent.current = value
    setResult(null)
    setError('')
    setAddressError('')
    saving.current = api
      .saveLocalServer({ address: value })
      .then((next) => {
        refused.current = null
        shown.current = next.address
        setKeyGone(view.has_key && !next.has_key)
        setView(next)
        tellTheApp()
      })
      .catch((e: unknown) => {
        // Kept in the field, so a typo is fixed instead of typed again.
        setAddressError(message(e))
        refused.current = value
      })
      .finally(() => {
        sent.current = null
      })
  }

  /** Saves a key typed in the field; true when there was none to save. Enter,
   *  Save, Refresh and Test all do it: a typed key is meant to be used. */
  const saveKey = async (): Promise<boolean> => {
    if (!key.trim()) return true
    if (!(await run(() => api.putLocalServerKey(key)))) return false
    setKey('')
    setResult(null) // that Test was without this key
    tellTheApp()
    void refreshModels() // a list refused without the key comes now
    return true
  }

  const chooseModel = async (model: string): Promise<void> => {
    setResult(null)
    if (await run(() => api.saveLocalServer({ model }))) tellTheApp()
  }

  /** Waits for the running Test and shows its answer. */
  const follow = async (): Promise<void> => {
    if (!running) return
    const { at, answer } = running
    setTesting(true)
    try {
      const got = await answer
      // The address can be changed while a Test runs: this is about the old one.
      if (shown.current === at) setResult(got)
      tellTheApp() // green or not; this section's own "Last test" follows too
      void refreshModels() // and the list and its notes: the server's models may have changed
    } catch (e) {
      setError(message(e))
    } finally {
      setTesting(false)
    }
  }

  const test = async (): Promise<void> => {
    if (testing || running) return // a second press while one runs is ignored
    setTesting(true)
    try {
      if (!(await addressSaved()) || !(await saveKey())) return
      setError('')
      setResult(null)
      const mine = { at: shown.current, answer: api.testLocalServer() }
      running = mine
      const ended = (): void => {
        if (running === mine) running = null
      }
      mine.answer.then(ended, ended)
      await follow()
    } finally {
      setTesting(false)
    }
  }

  // Settings was left during a Test and opened again: show that Test.
  useEffect(() => {
    if (!running) return
    setOpen(true)
    void follow()
  }, [])

  const use = async (on: boolean): Promise<void> => {
    // Turning it off never waits for an address typo to be fixed.
    const ok = await run(async () => (await api.useLocalServer(on)).local_server_view, !on)
    if (ok) tellTheApp()
  }

  // A Test where everything worked ends with what to do next, and that depends
  // on the switch as it is now, not as it was when the Test ran.
  const summary = !result
    ? ''
    : !result.ok
      ? t(result.summary)
      : view?.in_use
        ? t('Everything works. Clip picking and AI Chat use this model.')
        : t('Everything works. Turn on "Use for clip picking and AI Chat" to use it.')

  /** The Test's own lines already have this sentence: not twice. */
  const saidByTest = (line: string): boolean => !!result?.steps.some((s) => t(s.message) === line)

  const tested = view && view.model ? view.tested[view.model] : undefined
  // The server in use is not answering now: no green "in use" beside a red
  // "Couldn't reach" line.
  const notAnswering =
    !!listError || !!result?.steps.some((s) => s.id === 'reachable' && !s.ok)
  const noModel = !!view && !view.in_use && !view.model

  return (
    <div ref={ref} className="space-y-3 border-t border-raised/60 pt-3">
      <button
        type="button"
        className="flex items-center gap-2 text-sm font-medium"
        aria-expanded={open}
        onClick={() => setOpen(!open)}
        title={t(
          'Use an AI app you already run, like LM Studio or Jan, instead of Ollama. For people who already have one set up.'
        )}
      >
        <span aria-hidden>{open ? '▾' : '▸'}</span>
        {t('Local server (LM Studio and others)')}
        {view?.in_use &&
          (open && notAnswering ? (
            <span className="text-xs text-warn">{t('in use, not answering')}</span>
          ) : (
            <span className="text-xs text-success">{t('in use')}</span>
          ))}
      </button>

      {open && !view && <p className="text-sm text-muted">{t('Loading…')}</p>}

      {open && view && (
        <div className="space-y-3 pl-5">
          <p className="text-xs text-muted">
            {t('Only needed if you already run an AI app like LM Studio or Jan. Clips Kitty doesn\'t install one.')}
          </p>
          <label className="block space-y-1">
            <span className="text-sm">{t('Address')}</span>
            <input
              className="input !py-1 text-sm"
              value={address}
              placeholder={view.default_address}
              disabled={busy}
              aria-invalid={addressError ? true : undefined}
              aria-describedby={addressError ? `${addressProblem} ${addressHelp}` : addressHelp}
              onChange={(e) => {
                setAddress(e.target.value)
                if (refused.current !== null && e.target.value.trim() !== refused.current) {
                  refused.current = null
                  setAddressError('')
                }
              }}
              onBlur={saveAddress}
              onKeyDown={(e) => {
                if (e.key === 'Enter') saveAddress()
              }}
            />
          </label>
          {addressError && (
            <p id={addressProblem} role="alert" className="text-xs text-red-400">
              {addressError}
            </p>
          )}
          <p id={addressHelp} className="text-xs text-muted">
            {t('Usual ports: LM Studio 1234, Jan 1337, KoboldCpp 5001, llama-server 8080, Ollama 11434.')}
          </p>

          <label className="flex items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={needsKey}
              disabled={busy}
              onChange={(e) => {
                setNeedsKey(e.target.checked)
                setKey('') // a key typed and then hidden must not be saved
                if (e.target.checked || !view.has_key) return
                void run(() => api.deleteLocalServerKey()).then((ok) => {
                  if (!ok) return
                  setResult(null) // that Test was with the key
                  tellTheApp()
                })
              }}
            />
            {t('This server needs a key')}
          </label>
          {needsKey && (
            <div className="flex gap-2 items-center">
              <input
                type="password"
                className="input !py-1 text-sm"
                value={key}
                placeholder={view.has_key ? `••••${view.key_tail}` : t('Server key')}
                aria-label={t('Server key')}
                disabled={busy}
                onChange={(e) => setKey(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') void saveKey()
                }}
              />
              <button
                type="button"
                className="btn-ghost text-sm"
                disabled={busy || !key.trim()}
                onClick={() => void saveKey()}
              >
                {t('Save')}
              </button>
            </div>
          )}
          {needsKey && keyGone && !view.has_key && (
            <p className="text-xs text-muted">
              {t('The saved key was for the other address, so it was removed. Enter the key for this one.')}
            </p>
          )}

          <div className="flex gap-2 items-center">
            <select
              className="input !py-1 text-sm"
              value={view.model}
              aria-label={t('Model')}
              disabled={busy}
              onChange={(e) => void chooseModel(e.target.value)}
            >
              <option value="">{t('Pick a model')}</option>
              {view.model && !models.some((m) => m.id === view.model) && (
                <option value={view.model}>{view.model}</option>
              )}
              {models.map((m) => (
                <option key={m.id} value={m.id}>
                  {m.name}
                </option>
              ))}
            </select>
            <button
              type="button"
              className="btn-ghost text-sm"
              disabled={busy}
              onClick={() => {
                if (key.trim()) return void saveKey()
                setResult((was) => (was?.ok ? was : null)) // the server may be well by now
                void refreshModels()
              }}
            >
              {t('Refresh')}
            </button>
            <button type="button" className="btn-ghost text-sm" disabled={busy} onClick={() => void test()}>
              {testing ? t('Testing...') : t('Test')}
            </button>
          </div>
          {/* Said aloud by a screen reader when it changes: a Test ending, a list refreshed. */}
          <div role="status" aria-live="polite" className="space-y-3 empty:hidden">
            {listError && !saidByTest(listError) && <p className="text-xs text-muted">{listError}</p>}
            {notice && !saidByTest(notice) && <p className="text-xs text-red-400">{notice}</p>}
            {note && <p className="text-xs text-muted">{note}</p>}
            {testing && (
              <p className="text-xs text-muted">{t('The first answer can take a minute while your server loads the model.')}</p>
            )}

            {result && (
              <ul className="space-y-1 text-xs" aria-label={t('Test results')}>
                {result.steps.map((s) => (
                  <li key={s.id} className={s.ok ? 'text-success' : 'text-red-400'}>
                    <span
                      aria-hidden
                      title={
                        s.id === 'json' && !s.ok
                          ? t('Clip picking needs answers in JSON. Instruct models of 7B or more usually manage it.')
                          : undefined
                      }
                    >
                      {s.ok ? '✓' : '✗'}
                    </span>{' '}
                    {t(s.message)}
                  </li>
                ))}
                {/* A Test that stopped early sums up with the line just above. */}
                {!result.steps.some((s) => s.message === result.summary) && (
                  <li className="text-ink">{summary}</li>
                )}
              </ul>
            )}
            {!result && tested && !listError && (
              <p className="text-xs text-muted">
                {t('Last test:')}{' '}
                {tested.json
                  ? t('clip picking works')
                  : tested.short
                    ? t('the context length is too short')
                    : t('clip picking does not work')}
                ,{' '}
                {tested.tools === true
                  ? t('AI Chat works')
                  : tested.tools === false
                    ? t('AI Chat does not work')
                    : t('AI Chat not checked')}
              </p>
            )}
          </div>

          <label
            className={`flex items-center gap-2 text-sm ${noModel ? 'text-muted' : ''}`}
            title={t(
              'When on, Clips Kitty uses this server instead of the AI chosen above. Choosing another AI above turns this off.'
            )}
          >
            <input
              type="checkbox"
              checked={view.in_use}
              disabled={busy || noModel}
              aria-describedby={noModel ? switchHelp : undefined}
              onChange={(e) => void use(e.target.checked)}
            />
            {t('Use for clip picking and AI Chat')}
          </label>
          {noModel && (
            <p id={switchHelp} className="text-xs text-muted">
              {t('Pick a model first, then press Test.')}
            </p>
          )}
          <p className="text-xs text-muted">
            {t(view.privacy)}
            {view.loopback === false && (
              <>
                {' '}
                {t('Your transcripts go to the computer at this address on your network.')}
              </>
            )}
          </p>
          {error && (
            <p role="alert" className="text-xs text-red-400">
              {error}
            </p>
          )}
        </div>
      )}
    </div>
  )
}
