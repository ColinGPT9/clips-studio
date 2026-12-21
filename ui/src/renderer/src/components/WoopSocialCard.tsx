import { useEffect, useRef, useState } from 'react'
import { api } from '../lib/api'
import { t } from '../lib/i18n'
import { keyStoredText } from '../lib/keyStorage'
import { PLATFORMS, WOOPSOCIAL_PLATFORMS, platformLabel } from '../lib/uploadpost'
import { woopTargetLabel, type WoopAccount } from '../lib/woopTargets'
import WoopSocialSpace from './WoopSocialSpace'

/** Settings for publishing through WoopSocial.
 *
 *  The provider Clips Kitty leads with, and the default in the editor.
 *  Bring-your-own-key like the other one: the creator's own account, their
 *  own connected socials, their own allowance. Clips Kitty holds no shared
 *  key and pays for nothing.
 *
 *  Why this one first: their free plan connects two accounts with API
 *  access, which covers most creators outright. Not unlimited, whatever their
 *  pricing page says: YouTube is about five posts a day (see the warning
 *  below the setup steps).
 *  Upload-Post reaches more destinations and does thumbnails, first comments
 *  and a posting queue, so it stays available below as the alternative.
 *
 *  Two rules this card must never break: display the key back, or claim an
 *  affiliate relationship that does not exist. The key is write-only over
 *  the API, and the referral CTA appears only once a URL is configured.
 */

const SIGNUP = 'https://woopsocial.com/'
const DASHBOARD = 'https://app.woopsocial.com/api-access'

type Status = {
  enabled: boolean
  has_key: boolean
  key_tail: string
  platforms: string[]
  common_description: string
  affiliate_url: string
  storage: string
  /** Send a clip over WoopSocial's 100 MB as a smaller copy (off unless ticked). */
  smaller_copy?: boolean
}

const empty: Status = {
  enabled: false,
  has_key: false,
  key_tail: '',
  platforms: [],
  common_description: '',
  affiliate_url: '',
  storage: '',
  smaller_copy: false
}

export default function WoopSocialCard(): JSX.Element {
  const [status, setStatus] = useState<Status>(empty)
  const [apiKey, setApiKey] = useState('')
  const [showKey, setShowKey] = useState(false)
  const [busy, setBusy] = useState(false)
  const [notice, setNotice] = useState('')
  const [error, setError] = useState('')
  const [connected, setConnected] = useState<string[]>([])
  const [accounts, setAccounts] = useState<WoopAccount[]>([])
  const [offered, setOffered] = useState('')
  const [affiliateDraft, setAffiliateDraft] = useState('')
  const mounted = useRef(true)

  const load = (): void => {
    api
      .woopSocialStatus()
      .then((s) => {
        if (!mounted.current) return
        setStatus(s as unknown as Status)
        setAffiliateDraft(s.affiliate_url)
        // Only when it's on and has a key: asked otherwise, the engine
        // answers "not enabled", an error in the log each time Settings opens.
        if (s.enabled && s.has_key)
          api
            .woopSocialConnections()
            .then((got) => {
              if (!mounted.current) return
              setConnected(got.connected)
              setAccounts(got.accounts ?? [])
            })
            .catch(() => {
              /* the linked accounts show once WoopSocial answers */
            })
      })
      .catch(() => {
        /* backend not up yet */
      })
  }

  useEffect(() => {
    mounted.current = true
    load()
    return () => {
      mounted.current = false
    }
  }, [])

  const say = (m: string): void => {
    setError('')
    setNotice(m)
  }
  const failed = (e: unknown): void => {
    setNotice('')
    setError(String(e).replace(/^Error:\s*/, ''))
  }

  const toggle = async (enabled: boolean): Promise<void> => {
    try {
      setStatus((await api.patchWoopSocialSettings({ enabled })) as unknown as Status)
    } catch (e) {
      failed(e)
    }
  }

  /** A clip over the 100 MB WoopSocial takes is sent as a smaller copy,
   *  made when it is published (publish/woopsocial.py). */
  const setSmallerCopy = async (on: boolean): Promise<void> => {
    try {
      setStatus((await api.patchWoopSocialSettings({ smaller_copy: on })) as unknown as Status)
    } catch (e) {
      failed(e)
    }
  }

  const saveKey = async (value?: string): Promise<void> => {
    const key = (value ?? apiKey).trim()
    if (!key || busy) return
    setBusy(true)
    setOffered('')
    try {
      const got = await api.putWoopSocialKey(key)
      setStatus(got as unknown as Status)
      setApiKey('')
      setShowKey(false)
      say(t('Connected.'))
      load()
    } catch (e) {
      failed(e)
    } finally {
      setBusy(false)
    }
  }

  const removeKey = async (): Promise<void> => {
    if (busy) return
    setBusy(true)
    try {
      setStatus((await api.deleteWoopSocialKey()) as unknown as Status)
      setConnected([])
      say(t('API key removed.'))
    } catch (e) {
      failed(e)
    } finally {
      setBusy(false)
    }
  }

  /** WoopSocial authorises one platform at a time rather than offering one
   *  hosted page for all of them, so each gets its own button. */
  const connect = async (platform: string): Promise<void> => {
    if (busy) return
    setBusy(true)
    try {
      const got = await api.woopSocialConnect(platform)
      const opened = await window.studio.openExternal(got.url)
      if (opened) {
        say(
          `${t('Opened')} ${platformLabel(platform)} ${t('in your browser. Come back when it is linked.')}`
        )
        window.addEventListener(
          'focus',
          () => {
            api
              .woopSocialConnections()
              .then((c) => {
                if (!mounted.current) return
                setConnected(c.connected)
                setAccounts(c.accounts ?? [])
              })
              .catch(() => {})
          },
          { once: true }
        )
      } else {
        failed(t('Could not open your browser.'))
      }
    } catch (e) {
      failed(e)
    } finally {
      setBusy(false)
    }
  }

  const saveAffiliate = async (): Promise<void> => {
    const url = affiliateDraft.trim()
    if (url === status.affiliate_url) return
    if (url && !/^https:\/\//i.test(url)) {
      failed(t('That needs to be a full https:// link.'))
      return
    }
    try {
      setStatus(
        (await api.patchWoopSocialSettings({ affiliate_url: url })) as unknown as Status
      )
      say(url ? t('Referral link saved.') : t('Referral link cleared.'))
    } catch (e) {
      failed(e)
    }
  }

  const watchForKey = (): void => {
    window.addEventListener(
      'focus',
      () => {
        window.studio
          .readClipboardKey()
          .then((found) => mounted.current && found && setOffered(found))
          .catch(() => {})
      },
      { once: true }
    )
  }

  const open = (url: string) => () => {
    void window.studio.openExternal(url)
    if (!status.has_key) watchForKey()
  }

  const affiliate = status.affiliate_url.trim()
  const mine = PLATFORMS.filter((p) => WOOPSOCIAL_PLATFORMS.includes(p.id))
  // On the tick box too, so keyboard and screen-reader users get it.
  const smallerCopyTip = t('WoopSocial takes clips up to 100 MB. With this on, a bigger clip is sent as a copy under about 95 MB: the same size picture if it still looks good, or 720p if not. It is deleted once it is sent, and your clip stays as it is.')

  return (
    <section className="card space-y-3" aria-label="WoopSocial publishing">
      <div className="flex items-start justify-between gap-4">
        <div>
          <h3 className="font-semibold">{t('Publish through WoopSocial')}</h3>
          <p className="text-xs text-muted mt-1 max-w-xl">
            {t(
              'Send a clip to YouTube, TikTok, Instagram and more in one go, through your own WoopSocial account. Their free plan connects two accounts. Your accounts are connected on WoopSocial, not here, so Clips Kitty never asks for a social password.'
            )}
          </p>
        </div>
        <label className="inline-flex items-center gap-2 text-sm shrink-0">
          <input
            type="checkbox"
            checked={status.enabled}
            disabled={busy}
            onChange={(e) => void toggle(e.target.checked)}
            aria-label={t('Enable publishing through WoopSocial')}
          />
          {status.enabled ? t('On') : t('Off')}
        </label>
      </div>

      {status.enabled && (
        <>
          <p className="text-[11px] text-muted border-l-2 border-raised pl-2">
            {t(
              'Publishing this way sends the clip and its details to WoopSocial, which delivers them to the platforms you pick. Everything else in Clips Kitty still runs on your PC.'
            )}
          </p>

          <div className="space-y-2">
            <label className="label block" htmlFor="woopsocial-key">
              {t('API key')}
            </label>
            {status.has_key ? (
              <div className="flex items-center gap-2 flex-wrap">
                <span className="text-sm text-success">
                  ● {t('Key saved')}
                  {status.key_tail && <span className="text-muted"> ····{status.key_tail}</span>}
                </span>
                <button className="btn-ghost !py-1 !px-3 text-xs" onClick={() => void removeKey()}>
                  {t('Remove')}
                </button>
                {status.storage && (
                  <span className="text-[11px] text-muted">
                    {keyStoredText(status.storage)}
                  </span>
                )}
              </div>
            ) : (
              <>
                {offered && (
                  <div className="flex items-center gap-2 flex-wrap border border-accent/40 bg-accent/10 rounded-lg p-2 mb-2">
                    <span className="text-xs">
                      {t('Found a key on your clipboard')}{' '}
                      <span className="text-muted">····{offered.slice(-4)}</span>
                    </span>
                    <button
                      className="btn-accent !py-1 !px-3 text-xs"
                      disabled={busy}
                      onClick={() => void saveKey(offered)}
                    >
                      {t('Use it')}
                    </button>
                    <button
                      className="btn-ghost !py-1 !px-3 text-xs"
                      onClick={() => setOffered('')}
                    >
                      {t('No thanks')}
                    </button>
                  </div>
                )}
                <div className="flex gap-2 flex-wrap">
                  <input
                    id="woopsocial-key"
                    className="input flex-1 !py-1 text-sm min-w-52"
                    type={showKey ? 'text' : 'password'}
                    value={apiKey}
                    placeholder={t('Paste your WoopSocial API key')}
                    onChange={(e) => setApiKey(e.target.value)}
                    autoComplete="off"
                    spellCheck={false}
                  />
                  <button
                    className="btn-ghost !py-1 !px-3 text-xs"
                    onClick={() => setShowKey((v) => !v)}
                  >
                    {showKey ? t('Hide') : t('Show')}
                  </button>
                  <button
                    className="btn-accent !py-1 !px-3 text-xs"
                    disabled={busy || !apiKey.trim()}
                    onClick={() => void saveKey()}
                  >
                    {busy ? t('Checking…') : t('Save and check')}
                  </button>
                </div>
              </>
            )}
          </div>

          {status.has_key && (
            <div className="space-y-2">
              <p className="label">{t('Connected accounts')}</p>
              <div className="flex flex-wrap gap-2">
                {mine.map((p) => {
                  const on = connected.includes(p.id)
                  return (
                    <button
                      key={p.id}
                      className={`px-2.5 py-1 rounded-lg text-xs border ${
                        on
                          ? 'border-success/50 text-success'
                          : 'border-raised text-muted hover:text-ink'
                      }`}
                      disabled={busy}
                      onClick={() => void connect(p.id)}
                      title={on ? t('Connected - click to reconnect') : t('Click to connect')}
                    >
                      {on ? '● ' : '○ '}
                      {on ? woopTargetLabel(p.id, accounts) : p.label}
                    </button>
                  )
                })}
              </div>
              <p className="text-[11px] text-muted">
                {t(
                  'Each opens WoopSocial in your browser. Their free plan allows two connected accounts.'
                )}
              </p>
            </div>
          )}

          {!status.has_key && (
            <div className="border border-raised rounded-lg p-3 space-y-2">
              {/* Numbered, because "copy your API key from their dashboard"
                  is one sentence that assumes the reader has met an API key
                  before. Most creators have not, and that is the step they
                  stop on. Each step keeps its button beside it. */}
              <p className="text-sm font-medium">{t('Set up posting in 3 steps')}</p>
              <ol className="space-y-2">
                <li className="flex items-start gap-2">
                  <span className="text-xs text-muted shrink-0 mt-1">1.</span>
                  <div className="min-w-0">
                    <p className="text-xs text-ink">{t('Make a free WoopSocial account.')}</p>
                    <button
                      className="btn-accent !py-1 !px-3 text-xs mt-1"
                      onClick={open(affiliate || SIGNUP)}
                    >
                      {t('Create a free account ↗')}
                    </button>
                  </div>
                </li>
                <li className="flex items-start gap-2">
                  <span className="text-xs text-muted shrink-0 mt-1">2.</span>
                  <div className="min-w-0">
                    <p className="text-xs text-ink">
                      {t('On their site open API access, then create a key and copy it.')}
                    </p>
                    <button
                      className="btn-ghost !py-1 !px-3 text-xs mt-1"
                      onClick={open(DASHBOARD)}
                    >
                      {t('Open API access ↗')}
                    </button>
                  </div>
                </li>
                <li className="flex items-start gap-2">
                  <span className="text-xs text-muted shrink-0 mt-1">3.</span>
                  <p className="text-xs text-ink">
                    {t('Paste the key in the box above and press Save and check.')}
                  </p>
                </li>
              </ol>
              {/* Their own pricing page says "unlimited posts". YouTube is
                  not: they ration one Google Cloud project between all their
                  users. Saying nothing here is how 37 clips went out at once
                  and 32 were rejected. */}
              <p className="text-xs text-warn">
                {t(
                  'Worth knowing: YouTube allows about 5 posts a day on the free plan. Use the posts-a-day setting when you publish and Clips Kitty spreads them out for you.'
                )}
              </p>
              {affiliate && (
                <p className="text-[11px] text-muted">
                  {t(
                    'Affiliate link - Clips Kitty may earn a commission if you sign up through it, at no extra cost to you.'
                  )}
                </p>
              )}
            </div>
          )}

          {status.has_key && (
            <details className="text-[11px] text-muted">
              <summary className="cursor-pointer">{t('Affiliate referral link')}</summary>
              <input
                className="input !py-1 text-xs w-full mt-1.5"
                value={affiliateDraft}
                placeholder="https://…"
                onChange={(e) => setAffiliateDraft(e.target.value)}
                onBlur={() => void saveAffiliate()}
                aria-label="WoopSocial affiliate referral URL"
              />
            </details>
          )}

          <label
            className="flex items-center gap-2 cursor-pointer text-sm"
            title={smallerCopyTip}
          >
            <input
              type="checkbox"
              className="size-4 accent-[#38BDF8]"
              title={smallerCopyTip}
              checked={Boolean(status.smaller_copy)}
              disabled={busy}
              onChange={(e) => void setSmallerCopy(e.target.checked)}
            />
            {t('Make a smaller copy when a clip is over 100 MB')}
          </label>

          {status.has_key && status.enabled && <WoopSocialSpace />}

          <div className="text-[11px] text-muted">
            {t('Can publish to:')} {mine.map((p) => p.label).join(', ')}.{' '}
            {t('Bluesky needs Upload-Post instead.')}
          </div>
        </>
      )}

      {notice && <p className="text-xs text-success">{notice}</p>}
      {error && <p className="text-xs text-error">{error}</p>}
    </section>
  )
}
