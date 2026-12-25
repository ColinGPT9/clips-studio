import { useEffect, useRef, useState } from 'react'
import { cloudModelLabel } from '../lib/activeModel'
import { api } from '../lib/api'
import { untilAnswered } from '../lib/engineAnswer'
import { t } from '../lib/i18n'
import { AI_CHANGED, openAISetup, tellAIChanged } from '../lib/aiSetup'
import { speedNote } from '../lib/modelSpeed'
import type { InstalledModel } from '../lib/types'

/** Always-visible model selector in the sidebar: switch the active LLM
 *  from anywhere in the app without opening the Models page. */
export default function ModelSwitcher(): JSX.Element {
  const [installed, setInstalled] = useState<InstalledModel[]>([])
  const [active, setActive] = useState('')
  const [switching, setSwitching] = useState(false)
  const [vram, setVram] = useState<number | null>(null)
  // A cloud model on the user's own key, as "OpenRouter · model", or "".
  const [cloud, setCloud] = useState('')
  // The person's own local server: no key, and set in Advanced settings.
  const [server, setServer] = useState(false)

  // The app's AI as last read, to notice a change made outside this window's
  // own buttons (a tool using the API, a download that became the model).
  const known = useRef('')

  const refresh = async (): Promise<boolean> => {
    let changed = false
    try {
      const status = await api.ai()
      const now = `${status.active.provider}/${status.active.model}`
      changed = known.current !== '' && known.current !== now
      known.current = now
      setCloud(cloudModelLabel(status, t))
      setServer(!!status.active.server)
    } catch {
      setCloud('')
    }
    try {
      const info = await api.models()
      setInstalled(info.installed)
      setActive(info.active.replace(/^ollama\//, ''))
    } catch {
      setInstalled([])
    }
    return changed
  }

  useEffect(() => {
    const follow = (): void => void refresh()
    follow()
    // Always on screen, so it is also where a change nobody announced is seen.
    const id = setInterval(() => void refresh().then((changed) => changed && tellAIChanged()), 30000)
    window.addEventListener(AI_CHANGED, follow)
    return () => {
      clearInterval(id)
      window.removeEventListener(AI_CHANGED, follow)
    }
  }, [])

  // Read the card once, so the note can warn when a model will not fit it —
  // by far the biggest speed cliff there is. Best-effort: without a reading
  // the note still describes relative speed.
  useEffect(
    () =>
      untilAnswered(
        () => api.systemStats(),
        (s) => setVram(s.gpu?.vram_total ?? null)
      ),
    []
  )

  const onChange = async (tag: string): Promise<void> => {
    setSwitching(true)
    try {
      await api.activateModel(tag)
      setActive(tag)
      tellAIChanged()
    } catch {
      await refresh()
    } finally {
      setSwitching(false)
    }
  }

  if (cloud) {
    // Chosen in Settings → AI, so that is where it is changed. Picking a local
    // model from a dropdown here would quietly switch the user off their cloud
    // provider, which is exactly the kind of surprise this must not spring.
    return (
      <div className="px-3 pb-2">
        <label className="label px-2">AI model</label>
        <button
          className="input mt-1 text-sm text-left truncate"
          title={cloud}
          onClick={() => (server ? openAISetup('local_server') : window.dispatchEvent(new Event('open-settings')))}
        >
          {cloud}
        </button>
        <p className="mt-1 px-2 text-[11px] leading-snug text-muted">
          {server ? t('Your own server · change in Advanced settings') : t('Your own key · change in Settings')}
        </p>
      </div>
    )
  }

  if (installed.length === 0) return <></>

  const current = installed.find((m) => m.name === active)
  const note = current ? speedNote(current, installed, vram) : null

  return (
    <div className="px-3 pb-2">
      <label className="label px-2">AI model</label>
      <select
        className="input mt-1 text-sm"
        value={active}
        disabled={switching}
        onChange={(e) => onChange(e.target.value)}
      >
        {installed.map((m) => (
          <option key={m.name} value={m.name}>
            {m.name} ({m.size_gb.toFixed(1)} GB)
          </option>
        ))}
      </select>
      {note && (
        <p
          className={`mt-1 px-2 text-[11px] leading-snug ${
            note.tone === 'warn'
              ? 'text-red-400'
              : note.tone === 'slow'
                ? 'text-amber-400'
                : 'text-muted'
          }`}
        >
          {note.tone !== 'ok' && <span aria-hidden="true">⚠ </span>}
          {note.text}
        </p>
      )}
      {/* Only when the chosen model will not fit the card: the one case where
          a cloud model on the user's own key is the plain answer. */}
      {note?.tone === 'warn' && (
        <button
          className="mt-0.5 px-2 text-[11px] text-accent hover:underline text-left"
          onClick={() => openAISetup('openrouter')}
        >
          Or run it in the cloud with OpenRouter →
        </button>
      )}
    </div>
  )
}
