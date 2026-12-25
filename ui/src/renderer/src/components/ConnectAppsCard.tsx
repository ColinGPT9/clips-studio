import { useCallback, useEffect, useRef, useState } from 'react'
import { api, type AIAppsState } from '../lib/api'
import { t } from '../lib/i18n'

/** Settings → AI → "Connect AI apps" (editor suite step K6): the person's
 *  OWN AI apps on this PC (Claude Code, Claude Desktop, Codex, any app that
 *  starts MCP servers) work with Clips Kitty.
 *
 *  The card only shows lines to copy: Clips Kitty never installs, signs in to
 *  or includes another app. The lines come from the engine (GET
 *  /editor/ai-apps), built from the real install, never typed in here.
 *
 *  The switch "Let AI apps edit the open project" is off by default. While it
 *  is on, the editor on the Editor page lets those apps change the project it
 *  shows (each change with a notice, one Ctrl+Z each). Nothing is counted.
 */

type Tab = 'claude_code' | 'claude_desktop' | 'codex' | 'other'
const TABS: Tab[] = ['claude_code', 'claude_desktop', 'codex', 'other']

function tabName(tab: Tab): string {
  return {
    claude_code: t('Claude Code'),
    claude_desktop: t('Claude Desktop'),
    codex: t('Codex'),
    other: t('Other apps')
  }[tab]
}

function howTo(tab: Tab): string {
  return {
    claude_code: t('Run these in a terminal:'),
    claude_desktop: t(
      'In Claude Desktop, open Settings, then Developer, then Edit Config. Put these in the file (inside "mcpServers" if it already has one), save it and restart Claude Desktop:'
    ),
    codex: t('Add these to config.toml in the .codex folder of your user folder, then restart Codex:'),
    other: t('Any app that starts MCP servers on this PC (stdio) can start these:')
  }[tab]
}

function statusLine(state: AIAppsState): string {
  if (!state.on) return ''
  if (state.serving) return t('On. AI apps can edit the project open on the Editor page.')
  if (state.reason === 'taken')
    return t('Another Clips Kitty Editor window is already open to AI apps. Close it, then turn this off and on again.')
  if (state.reason === 'old_editor') return t('Update Clips Kitty Editor to let AI apps edit it.')
  if (state.reason === 'failed')
    return t('Clips Kitty Editor could not open itself to AI apps. Turn this off and on again.')
  return t('On. Open a project on the Editor page so AI apps can edit it.')
}

export default function ConnectAppsCard(): JSX.Element {
  const [state, setState] = useState<AIAppsState | null>(null)
  const [error, setError] = useState('')
  const [tab, setTab] = useState<Tab>('claude_code')
  const [copied, setCopied] = useState(false)
  const working = useRef(false)
  const tabRefs = useRef<Record<Tab, HTMLButtonElement | null>>({
    claude_code: null,
    claude_desktop: null,
    codex: null,
    other: null
  })

  const load = useCallback(() => {
    api
      .aiApps()
      .then((s) => {
        setState(s)
        setError('')
      })
      .catch((e: unknown) => setError(e instanceof Error ? e.message : String(e)))
  }, [])

  useEffect(() => {
    load()
    // While it is on, the line under the switch follows the Editor page.
    const timer = window.setInterval(() => {
      if (!document.hidden) load()
    }, 5000)
    return () => window.clearInterval(timer)
  }, [load])

  const toggle = (): void => {
    if (!state || working.current) return
    working.current = true
    api
      .setAIApps(!state.on)
      .then((s) => {
        setState(s)
        setError('')
      })
      .catch((e: unknown) => setError(e instanceof Error ? e.message : String(e)))
      .finally(() => {
        working.current = false
      })
  }

  const text = state?.lines ? state.lines[tab] : ''

  const copy = (): void => {
    if (!text) return
    void navigator.clipboard.writeText(text).then(
      () => {
        setCopied(true)
        window.setTimeout(() => setCopied(false), 2000)
      },
      () => setCopied(false)
    )
  }

  const onTabKey = (e: React.KeyboardEvent<HTMLButtonElement>): void => {
    const i = TABS.indexOf(tab)
    let next = -1
    if (e.key === 'ArrowRight') next = (i + 1) % TABS.length
    else if (e.key === 'ArrowLeft') next = (i - 1 + TABS.length) % TABS.length
    else if (e.key === 'Home') next = 0
    else if (e.key === 'End') next = TABS.length - 1
    if (next < 0) return
    e.preventDefault()
    setTab(TABS[next])
    setCopied(false)
    tabRefs.current[TABS[next]]?.focus()
  }

  const on = state?.on === true

  return (
    <div className="card space-y-3" aria-label={t('Connect AI apps')}>
      <div className="flex items-center gap-2">
        <h3 className="font-semibold">{t('Connect AI apps')}</h3>
        <span
          className="text-muted text-xs cursor-help"
          tabIndex={0}
          role="img"
          aria-label={t('Why not ChatGPT or Claude in the browser?')}
          title={t("ChatGPT and Claude on the web can't reach an app on your PC. Use an AI app that runs on your PC instead.")}
        >
          ⓘ
        </span>
      </div>
      <p className="text-xs text-muted">
        {t(
          "Let AI apps you already use on this PC, like Claude Code, Claude Desktop or Codex, work with Clips Kitty. They run on your own app and account. Clips Kitty doesn't install, sign in to or include any of them."
        )}
      </p>

      <label className="flex items-center gap-3 w-fit">
        <button
          type="button"
          role="switch"
          aria-checked={on}
          aria-label={t('Let AI apps edit the open project')}
          disabled={!state}
          onClick={toggle}
          title={t(
            "While this is on, AI apps you connect below can change the project open on the Editor page. Each change shows a notice in the editor, and Ctrl+Z takes it back. AI apps can't open other projects, export or reach files outside the project. Off by default."
          )}
          className={`relative inline-flex h-5 w-9 shrink-0 items-center rounded-full transition-colors ${
            on ? 'bg-accent' : 'bg-white/15'
          }`}
        >
          <span
            className={`inline-block size-4 rounded-full bg-white transition-transform ${on ? 'translate-x-4' : 'translate-x-0.5'}`}
          />
        </button>
        <span className="text-sm">{t('Let AI apps edit the open project')}</span>
      </label>
      <p className="text-xs text-muted" aria-live="polite">
        {state ? statusLine(state) : ''}
        {error ? <span className="text-error">{error}</span> : null}
      </p>

      <ul className="text-xs text-muted space-y-1">
        <li>
          <span className="text-ink">{t('Clips Kitty')}</span>
          {': '}
          {t('find videos, make clips and plan posts. Works whenever Clips Kitty is open.')}
        </li>
        {state?.lines?.editor === false ? (
          <li>{t("Clips Kitty Editor isn't installed, so only Clips Kitty's own tools can be connected.")}</li>
        ) : (
          <li>
            <span className="text-ink">{t('Clips Kitty Editor')}</span>
            {': '}
            {t('edit the project open on the Editor page. Needs the switch above.')}
          </li>
        )}
      </ul>

      <div role="tablist" aria-label={t('AI apps')} className="flex flex-wrap gap-1">
        {TABS.map((name) => (
          <button
            key={name}
            ref={(el) => {
              tabRefs.current[name] = el
            }}
            type="button"
            role="tab"
            id={`connect-tab-${name}`}
            aria-selected={tab === name}
            aria-controls="connect-panel"
            tabIndex={tab === name ? 0 : -1}
            onKeyDown={onTabKey}
            onClick={() => {
              setTab(name)
              setCopied(false)
            }}
            className={`px-2.5 py-1 rounded text-xs ${tab === name ? 'bg-white/10 text-ink' : 'text-muted hover:text-ink'}`}
          >
            {tabName(name)}
          </button>
        ))}
      </div>
      <div role="tabpanel" id="connect-panel" aria-labelledby={`connect-tab-${tab}`} className="space-y-2">
        <p className="text-xs text-muted">{howTo(tab)}</p>
        <pre
          className="text-[11px] bg-black/30 rounded p-2 overflow-x-auto whitespace-pre select-text"
          aria-label={t('Lines to copy')}
          tabIndex={0}
        >
          {text}
        </pre>
        <button type="button" className="btn-ghost !py-1 !px-3 text-xs" disabled={!text} onClick={copy}>
          {copied ? t('Copied') : t('Copy')}
        </button>
      </div>
    </div>
  )
}
